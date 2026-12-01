"""
Provider webhooks. Every request is authenticated before anything is read or stored:
Twilio by request signature, SendGrid by ECDSA signature, Resend by Svix signature,
inbound email by a secret path token, and the voice WebSocket by a short-lived token that
only our own (signed) TwiML response hands out.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import Response

from app.api import voice_token
from app.api.deps import get_services
from app.api.ops import opt_out, receive_inbound
from app.channels.twilio import conversation_relay_twiml
from app.channels.voice_relay import VoiceSession
from app.compliance.disclosure import voice_opening_statement
from app.core.security.webhook_signatures import verify_resend, verify_sendgrid, verify_twilio
from app.domain.models import Channel, Language
from app.domain.workflow import ConversationMessage, MessageDirection
from app.services import Services

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks")
voice_router = APIRouter()

_EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response/>'
_EMAIL_IN_BRACKETS = re.compile(r"<([^<>@\s]+@[^<>\s]+)>")
_SUPPRESS_EVENTS = frozenset(
    {"bounce", "dropped", "spamreport", "unsubscribe", "group_unsubscribe"}
)
_RESEND_SUPPRESS = frozenset({"email.bounced", "email.complained"})


def _public_url(services: Services, request: Request) -> str:
    query = request.url.query
    return f"{services.settings.public_base_url}{request.url.path}" + (f"?{query}" if query else "")


async def _twilio_form(request: Request, services: Services) -> dict[str, str]:
    form = {key: str(value) for key, value in (await request.form()).items()}
    token = services.settings.twilio_auth_token
    if token is None or not verify_twilio(
        auth_token=token.get_secret_value(),
        url=_public_url(services, request),
        params=form,
        signature=request.headers.get("x-twilio-signature"),
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid signature")
    return form


# ── Twilio: inbound WhatsApp, delivery status, voice ─────────────────────────


@router.post("/twilio/inbound")
async def twilio_inbound(request: Request, services: Services = Depends(get_services)) -> Response:
    form = await _twilio_form(request, services)
    raw_sender = form.get("From", "")
    body = form.get("Body", "").strip()
    if not raw_sender.startswith("whatsapp:"):
        # Plain SMS is not a supported channel; carriers handle SMS STOP keywords themselves.
        logger.info("ignored non-WhatsApp inbound message %s", form.get("MessageSid"))
    elif body:
        sender = raw_sender.removeprefix("whatsapp:")
        for prospect in await services.prospects.find_any_tenant_by_contact(sender):
            outcome = await receive_inbound(
                services,
                prospect,
                channel=Channel.WHATSAPP,
                body=body,
                provider_message_id=form.get("MessageSid"),
            )
            logger.info("inbound whatsapp for prospect %s: %s", prospect.id, outcome)
    return Response(_EMPTY_TWIML, media_type="application/xml")


@router.post("/twilio/status")
async def twilio_status(request: Request, services: Services = Depends(get_services)) -> Response:
    form = await _twilio_form(request, services)
    if form.get("MessageStatus") in ("failed", "undelivered") or form.get("CallStatus") == "failed":
        logger.warning(
            "twilio delivery failed for %s (code %s)",
            form.get("MessageSid") or form.get("CallSid"),
            form.get("ErrorCode"),
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/twilio/voice")
async def twilio_voice(request: Request, services: Services = Depends(get_services)) -> Response:
    await _twilio_form(request, services)
    try:
        deal_id = UUID(request.query_params.get("deal_id", ""))
        language = Language(request.query_params.get("lang", "en"))
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid call parameters") from exc
    if services.identity is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "company identity is not configured")
    token = voice_token.make(services.unsubscribe_key, deal_id)
    ws_base = services.settings.public_base_url.replace("https://", "wss://", 1)
    twiml = conversation_relay_twiml(
        websocket_url=f"{ws_base}/voice/relay?deal_id={deal_id}&token={token}",
        greeting=voice_opening_statement(language, services.identity),
        language=language,
    )
    return Response(twiml, media_type="application/xml")


@voice_router.websocket("/voice/relay")
async def voice_relay(websocket: WebSocket) -> None:
    services: Services = websocket.app.state.services
    try:
        deal_id = UUID(websocket.query_params.get("deal_id", ""))
    except ValueError:
        await websocket.close(code=1008)
        return
    if not voice_token.verify(
        services.unsubscribe_key, deal_id, websocket.query_params.get("token", "")
    ):
        await websocket.close(code=1008)
        return
    deal = await services.deals.get_any_tenant(deal_id)
    ctx = await services.contexts.load(deal.tenant_id, deal_id) if deal else None
    if ctx is None or services.llm is None or services.identity is None:
        await websocket.close(code=1011)
        return
    await websocket.accept()
    session = VoiceSession(
        services.llm,
        project=ctx.project,
        company=services.identity.company_legal_name,
        language=ctx.prospect.language,
    )
    try:
        while not session.ended:
            message = json.loads(await websocket.receive_text())
            for reply in await session.handle(message):
                await websocket.send_text(json.dumps(reply, ensure_ascii=False))
    except (WebSocketDisconnect, json.JSONDecodeError):
        pass
    finally:
        transcript = "\n".join(f"{turn.role.value}: {turn.content}" for turn in session.transcript)
        if transcript:
            await services.conversations.append(
                ConversationMessage(
                    tenant_id=ctx.deal.tenant_id,
                    deal_id=deal_id,
                    direction=MessageDirection.INBOUND,
                    channel=Channel.VOICE,
                    body=transcript[:20_000],
                    provider_message_id=session.call_sid,
                )
            )
        if session.opted_out:
            await opt_out(services, ctx.prospect, reason="customer asked not to be called again")
        if websocket.client_state.name == "CONNECTED":
            await websocket.close()


# ── Email: provider events and inbound replies ───────────────────────────────


async def _suppress_email(services: Services, tenant_id: UUID, email: str, reason: str) -> None:
    await services.registry.suppress(tenant_id, email, reason)
    prospect = await services.prospects.find_by_contact(tenant_id, email)
    if prospect is not None and reason != "bounce":
        await opt_out(services, prospect, reason=reason)


@router.post("/email/sendgrid")
async def sendgrid_events(request: Request, services: Services = Depends(get_services)) -> Response:
    body = await request.body()
    key = services.settings.sendgrid_webhook_public_key
    if key is None or not verify_sendgrid(
        public_key=key.get_secret_value(),
        body=body,
        signature=request.headers.get("x-twilio-email-event-webhook-signature"),
        timestamp=request.headers.get("x-twilio-email-event-webhook-timestamp"),
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid signature")
    events: Any = json.loads(body or b"[]")
    for event in events if isinstance(events, list) else []:
        kind, email, tenant = event.get("event"), event.get("email"), event.get("tenant_id")
        if kind in _SUPPRESS_EVENTS and email and tenant:
            try:
                await _suppress_email(services, UUID(str(tenant)), str(email), str(kind))
            except ValueError:
                continue
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/email/resend")
async def resend_events(request: Request, services: Services = Depends(get_services)) -> Response:
    body = await request.body()
    secret = services.settings.resend_webhook_secret
    if secret is None or not verify_resend(
        secret=secret.get_secret_value(), headers=dict(request.headers), body=body
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid signature")
    event: Any = json.loads(body or b"{}")
    if isinstance(event, dict) and event.get("type") in _RESEND_SUPPRESS:
        data = event.get("data") or {}
        tags = {
            t.get("name"): t.get("value") for t in data.get("tags") or [] if isinstance(t, dict)
        }
        recipients = data.get("to") or []
        try:
            deal = await services.deals.get_any_tenant(UUID(str(tags.get("deal_id"))))
        except ValueError:
            deal = None
        if deal is not None:
            reason = "bounce" if event["type"] == "email.bounced" else "spamreport"
            for email in recipients:
                await _suppress_email(services, deal.tenant_id, str(email), reason)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/email/inbound/{token}")
async def inbound_email(
    token: str, request: Request, services: Services = Depends(get_services)
) -> Response:
    expected = services.settings.inbound_email_token
    if expected is None or not hmac.compare_digest(token, expected.get_secret_value()):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    form = await request.form()
    sender_field = str(form.get("from") or "")
    match = _EMAIL_IN_BRACKETS.search(sender_field)
    sender = (match.group(1) if match else sender_field).strip().lower()
    text = str(form.get("text") or "").strip()
    if sender and text:
        for prospect in await services.prospects.find_any_tenant_by_contact(sender):
            await receive_inbound(
                services,
                prospect,
                channel=Channel.EMAIL,
                body=text,
                subject=str(form.get("subject") or "")[:200] or None,
            )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
