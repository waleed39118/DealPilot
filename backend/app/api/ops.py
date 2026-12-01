"""Operations shared by webhooks, the unsubscribe page and the API."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from app.agents.negotiator import is_opt_out
from app.domain.actions import ChangeStage
from app.domain.deal_state import Actor, DealStage
from app.domain.models import Channel, Prospect
from app.domain.workflow import ConversationMessage, MessageDirection
from app.services import Services
from app.telemetry.events import ActivityEvent, EventType, Severity

logger = logging.getLogger(__name__)


async def opt_out(services: Services, prospect: Prospect, *, reason: str) -> int:
    """Suppress every contact detail, revoke consents and close open deals. Idempotent."""
    tenant = prospect.tenant_id
    for value in (prospect.email, prospect.phone):
        if value:
            await services.registry.suppress(tenant, value, reason)
    await services.consents.revoke_all(tenant, prospect.id, datetime.now(UTC))
    closed = 0
    for deal in await services.deals.open_for_prospect(tenant, prospect.id):
        ctx = await services.contexts.load(tenant, deal.id)
        if ctx is None:
            continue
        action = ChangeStage(
            deal_id=deal.id,
            rationale=reason,
            to_stage=DealStage.OPTED_OUT,
            proposed_by=Actor.SYSTEM,
        )
        await services.orchestrator(tenant).submit(action, ctx)
        closed += 1
    await services.settings_store.audit(
        tenant_id=tenant,
        actor="customer",
        action="opt_out",
        entity="prospect",
        entity_id=str(prospect.id),
        details={"reason": reason[:200], "deals_closed": closed},
    )
    return closed


async def receive_inbound(
    services: Services,
    prospect: Prospect,
    *,
    channel: Channel,
    body: str,
    subject: str | None = None,
    provider_message_id: str | None = None,
) -> str:
    """Store a customer message and queue the agent's response. Returns what happened."""
    if is_opt_out(body):
        await opt_out(services, prospect, reason=f"customer asked to stop via {channel.value}")
        return "opted_out"
    deals = await services.deals.open_for_prospect(prospect.tenant_id, prospect.id)
    if not deals:
        await services.bus.publish(
            ActivityEvent(
                tenant_id=prospect.tenant_id,
                type=EventType.MESSAGE_RECEIVED,
                severity=Severity.INFO,
                code="message.received_no_deal",
                summary=f"{prospect.full_name} ({prospect.company_name}) wrote; no open deal",
                push=True,
            )
        )
        return "no_open_deal"
    deal = deals[0]
    await services.conversations.append(
        ConversationMessage(
            tenant_id=prospect.tenant_id,
            deal_id=deal.id,
            direction=MessageDirection.INBOUND,
            channel=channel,
            subject=subject,
            body=body[:20_000],
            provider_message_id=provider_message_id,
        )
    )
    await services.jobs.enqueue(
        "deal.inbound",
        {"deal_id": str(deal.id)},
        tenant_id=prospect.tenant_id,
        dedupe_key=f"inbound:{provider_message_id}" if provider_message_id else None,
    )
    return "queued"
