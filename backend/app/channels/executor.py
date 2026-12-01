"""
Action executor: carries out an action that the guardrails allowed.

Responsibilities, in order, for every outbound action:
1. Re-check the sandbox allow-list (defence in depth; the guardrails already did).
2. Build the content: the agent's text, a rendered offer, or the stored contract (whose
   hash must match the approved reference — a contract is never re-generated).
3. Append the mandatory disclosures and the signed unsubscribe link.
4. Deliver through the channel (email through a SendGrid → Resend fallback chain).
5. Record the outbound message in the conversation log.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from app.agents.channel_selector import select_channel
from app.agents.closer import PAYMENT_TERMS_AR, PAYMENT_TERMS_EN
from app.agents.orchestrator import ExecutionResult
from app.channels.base import DeliveryResult, OutboundChannel, OutboundMessage
from app.closing.invoicing import StripeInvoicing
from app.compliance.channel_policy import recipient_for
from app.compliance.disclosure import SenderIdentity, apply_disclosure
from app.compliance.guardrails import GuardrailContext
from app.compliance.unsubscribe import unsubscribe_url
from app.core.errors import PermanentError
from app.core.resilience.fallback import FallbackChain
from app.domain.actions import (
    OfferPrice,
    ProposedAction,
    ScheduleCall,
    SendContract,
    SendInvoice,
    SendMessage,
)
from app.domain.deal_state import DealStage
from app.domain.models import Channel, Language
from app.domain.workflow import ConversationMessage, MessageDirection

WHATSAPP_WINDOW = timedelta(hours=24)
_FIRST_CONTACT_STAGES = frozenset({DealStage.QUALIFIED, DealStage.PENDING_FIRST_APPROVAL})


class ConversationLog(Protocol):
    async def append(self, message: ConversationMessage) -> None: ...

    async def last_inbound_at(self, deal_id: UUID, channel: Channel) -> datetime | None: ...

    async def last_inbound_channel(self, deal_id: UUID) -> Channel | None: ...


class DocumentStore(Protocol):
    async def get(self, reference: str) -> str | None: ...


class ChannelExecutor:
    def __init__(
        self,
        *,
        identity: SenderIdentity,
        public_base_url: str,
        unsubscribe_key: bytes,
        log: ConversationLog,
        documents: DocumentStore,
        email: FallbackChain[OutboundChannel] | None = None,
        whatsapp: OutboundChannel | None = None,
        voice: OutboundChannel | None = None,
        fax: OutboundChannel | None = None,
        invoicing: StripeInvoicing | None = None,
        whatsapp_templates: Mapping[Language, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._identity = identity
        self._public = public_base_url
        self._unsub_key = unsubscribe_key
        self._log = log
        self._documents = documents
        self._email = email
        self._direct = {Channel.WHATSAPP: whatsapp, Channel.VOICE: voice, Channel.FAX: fax}
        self._invoicing = invoicing
        self._templates = dict(whatsapp_templates or {})
        self._clock = clock

    async def execute(self, action: ProposedAction, ctx: GuardrailContext) -> ExecutionResult:
        if isinstance(action, SendMessage):
            first = action.is_first_contact or ctx.deal.stage in _FIRST_CONTACT_STAGES
            return await self._deliver(
                ctx,
                action.action_id,
                action.channel,
                action.language,
                action.subject,
                action.body,
                first_contact=first,
            )
        if isinstance(action, OfferPrice):
            return await self._send_offer(action, ctx)
        if isinstance(action, SendContract):
            return await self._send_contract(action, ctx)
        if isinstance(action, SendInvoice):
            return await self._send_invoice(action, ctx)
        if isinstance(action, ScheduleCall):
            return await self._confirm_call(action, ctx)
        raise PermanentError(f"no executor for action '{action.kind}'")

    # ── Delivery ────────────────────────────────────────────────────────────
    async def _deliver(
        self,
        ctx: GuardrailContext,
        idempotency_key: UUID,
        channel: Channel,
        language: Language,
        subject: str | None,
        body: str,
        *,
        first_contact: bool,
    ) -> ExecutionResult:
        prospect = ctx.prospect
        recipient = recipient_for(channel, prospect)
        if recipient is None:
            raise PermanentError(f"prospect has no {channel.value} address")
        if (blocked := ctx.sandbox.check(channel, recipient)) is not None:
            raise PermanentError(blocked.message)

        unsub = (
            unsubscribe_url(self._public, self._unsub_key, prospect.tenant_id, prospect.id)
            if channel is Channel.EMAIL
            else None
        )
        text = body
        if channel is not Channel.VOICE:
            text = apply_disclosure(
                body,
                language=language,
                channel=channel,
                identity=self._identity,
                is_first_contact=first_contact,
                data_source=prospect.data_source,
                unsubscribe_url=unsub,
            )
        message = OutboundMessage(
            channel=channel,
            recipient=recipient,
            language=language,
            subject=subject,
            body=text,
            idempotency_key=idempotency_key,
            tenant_id=prospect.tenant_id,
            deal_id=ctx.deal.id,
            unsubscribe_url=unsub,
        )
        if channel is Channel.WHATSAPP:
            message = await self._whatsapp_details(message, ctx, first_contact)

        result = await self._send(message)
        await self._log.append(
            ConversationMessage(
                tenant_id=prospect.tenant_id,
                deal_id=ctx.deal.id,
                direction=MessageDirection.OUTBOUND,
                channel=channel,
                subject=subject,
                body=text,
                provider_message_id=result.provider_message_id,
            )
        )
        return ExecutionResult(
            provider_message_id=result.provider_message_id, detail=f"sent via {result.provider}"
        )

    async def _whatsapp_details(
        self, message: OutboundMessage, ctx: GuardrailContext, first_contact: bool
    ) -> OutboundMessage:
        last = await self._log.last_inbound_at(ctx.deal.id, Channel.WHATSAPP)
        window_open = last is not None and self._clock() - last < WHATSAPP_WINDOW
        if window_open:
            return message.model_copy(update={"conversation_window_open": True})
        template = self._templates.get(message.language)
        if not template:
            raise PermanentError("no approved WhatsApp template configured for this language")
        first_name = ctx.prospect.full_name.split()[0]
        return message.model_copy(
            update={
                "template_id": template,
                "template_variables": {"1": first_name, "2": self._identity.company_legal_name},
            }
        )

    async def _send(self, message: OutboundMessage) -> DeliveryResult:
        if message.channel is Channel.EMAIL:
            if self._email is None:
                raise PermanentError("email is not configured")
            result = await self._email.execute(lambda ch: ch.send(message), operation="email.send")
            return result.value
        adapter = self._direct.get(message.channel)
        if adapter is None:
            raise PermanentError(f"{message.channel.value} is not configured")
        return await adapter.send(message)

    # ── Offers, contracts, invoices, calls ──────────────────────────────────
    async def _reply_channel(self, ctx: GuardrailContext) -> Channel:
        choice = select_channel(
            prospect=ctx.prospect,
            deal=ctx.deal,
            consents=ctx.consents,
            is_suppressed=ctx.is_suppressed,
            sandbox=ctx.sandbox,
            at=ctx.now,
            last_inbound_channel=await self._log.last_inbound_channel(ctx.deal.id),
        )
        if choice.channel is None or choice.channel is Channel.VOICE:
            if choice.channel is None:
                raise PermanentError(choice.reason)
            return Channel.EMAIL
        return choice.channel

    async def _send_offer(self, action: OfferPrice, ctx: GuardrailContext) -> ExecutionResult:
        language = (
            ctx.prospect.language
            if ctx.prospect.language in ctx.project.brief.languages
            else Language.EN
        )
        product = ctx.project.brief.name
        amount = f"{action.price:,.2f} {action.currency}"
        if language is Language.AR:
            subject = f"عرض سعر — {product}"
            body = (
                f"مرحباً {ctx.prospect.full_name}،\n\nيسعدنا تقديم عرضنا لـ {product}: {amount}.\n"
                f"شروط الدفع: {PAYMENT_TERMS_AR[action.payment_term]}.\n"
                + (
                    "هذا عرض ملزم صالح لمدة 14 يوماً."
                    if action.binding
                    else "هذا عرض استرشادي قابل للنقاش."
                )
            )
        else:
            subject = f"Offer — {product}"
            body = (
                f"Hello {ctx.prospect.full_name},\n\n"
                f"We are pleased to offer {product} at {amount}.\n"
                f"Payment: {PAYMENT_TERMS_EN[action.payment_term]}.\n"
                + (
                    "This is a firm offer valid for 14 days."
                    if action.binding
                    else "This offer is indicative and open for discussion."
                )
            )
        channel = await self._reply_channel(ctx)
        return await self._deliver(
            ctx,
            action.action_id,
            channel,
            language,
            subject if channel is Channel.EMAIL else None,
            body,
            first_contact=False,
        )

    async def _send_contract(self, action: SendContract, ctx: GuardrailContext) -> ExecutionResult:
        text = await self._documents.get(action.document_ref)
        if text is None:
            raise PermanentError("the approved contract document is missing")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if not action.document_ref.endswith(digest[:16]):
            raise PermanentError("contract document does not match the approved reference")
        language = ctx.prospect.language
        subject = (
            f"اتفاقية بيع — {ctx.project.brief.name}"
            if language is Language.AR
            else f"Sales agreement — {ctx.project.brief.name}"
        )
        return await self._deliver(
            ctx, action.action_id, Channel.EMAIL, language, subject, text, first_contact=False
        )

    async def _send_invoice(self, action: SendInvoice, ctx: GuardrailContext) -> ExecutionResult:
        if self._invoicing is None:
            raise PermanentError("invoicing is not configured")
        email = ctx.prospect.email
        if email is None:
            raise PermanentError("an invoice needs the customer's email address")
        if (blocked := ctx.sandbox.check(Channel.EMAIL, email)) is not None:
            raise PermanentError(blocked.message)
        invoice_id = await self._invoicing.send_invoice(
            action_id=action.action_id,
            deal_id=ctx.deal.id,
            customer_email=email,
            customer_name=ctx.prospect.full_name,
            company=ctx.prospect.company_name,
            description=ctx.project.brief.name,
            amount=action.amount,
            currency=action.currency,
            payment_term=action.payment_term,
        )
        return ExecutionResult(provider_message_id=invoice_id, detail="invoice sent via stripe")

    async def _confirm_call(self, action: ScheduleCall, ctx: GuardrailContext) -> ExecutionResult:
        local = action.at.astimezone(ZoneInfo(ctx.prospect.timezone))
        when = local.strftime("%Y-%m-%d %H:%M")
        language = ctx.prospect.language
        body = (
            f"تأكيد: سنتصل بك في {when} بتوقيتك المحلي لمدة {action.duration_minutes} دقيقة تقريباً."
            if language is Language.AR
            else f"Confirmation: we will call you on {when} (your local time) for about "
            f"{action.duration_minutes} minutes."
        )
        channel = await self._reply_channel(ctx)
        subject = "تأكيد موعد المكالمة" if language is Language.AR else "Call confirmation"
        return await self._deliver(
            ctx,
            action.action_id,
            channel,
            language,
            subject if channel is Channel.EMAIL else None,
            body,
            first_contact=False,
        )
