"""
Outbound channel interface.

Every adapter receives a fully prepared ``OutboundMessage`` (disclosures already applied,
recipient already checked by the guardrails) and returns the provider's message id.
``idempotency_key`` is the proposed action's id: adapters whose provider supports
idempotency send it, so a retried request can never deliver twice.
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from pydantic import Field

from app.domain.models import Channel, DomainModel, Language, ShortText


class OutboundMessage(DomainModel):
    channel: Channel
    recipient: ShortText
    language: Language
    subject: ShortText | None = None
    body: str = Field(min_length=1, max_length=20_000)
    idempotency_key: UUID
    tenant_id: UUID
    deal_id: UUID
    unsubscribe_url: str | None = None
    template_id: ShortText | None = Field(
        default=None, description="Pre-approved template (required for WhatsApp first contact)."
    )
    template_variables: dict[str, str] = Field(default_factory=dict)
    conversation_window_open: bool = Field(
        default=False, description="WhatsApp: customer wrote within the last 24 hours."
    )


class DeliveryResult(DomainModel):
    provider: ShortText
    provider_message_id: ShortText | None = None


class OutboundChannel(Protocol):
    name: str
    channel: Channel

    async def send(self, message: OutboundMessage) -> DeliveryResult: ...

    async def check(self) -> None: ...
