"""
Workflow records: conversation messages and human approval requests.

An ``ApprovalRequest`` freezes the exact action that needs a decision and the reason codes
the guardrails raised. Approving grants exactly those codes, nothing more: the action is
re-evaluated at execution time, so a newly revoked consent or a closed deal still blocks
it, and any new reason needs a new approval.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import Field

from app.core.errors import TransientError
from app.domain.actions import ProposedAction
from app.domain.models import AwareDatetime, Channel, DomainModel, MediumText, ShortText


def _utcnow() -> datetime:
    return datetime.now(UTC)


class MessageDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class ConversationMessage(DomainModel):
    id: UUID = Field(default_factory=uuid4)
    tenant_id: UUID
    deal_id: UUID
    direction: MessageDirection
    channel: Channel
    subject: ShortText | None = None
    body: str = Field(min_length=1, max_length=20_000)
    provider_message_id: ShortText | None = None
    created_at: AwareDatetime = Field(default_factory=_utcnow)


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ApprovalRequest(DomainModel):
    id: UUID = Field(default_factory=uuid4)
    tenant_id: UUID
    deal_id: UUID
    action: ProposedAction
    reason_codes: tuple[str, ...] = Field(min_length=1)
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: AwareDatetime = Field(default_factory=_utcnow)
    expires_at: AwareDatetime
    decided_at: AwareDatetime | None = None
    decided_by: UUID | None = None
    note: MediumText | None = None

    def is_expired(self, at: datetime) -> bool:
        return self.status is ApprovalStatus.PENDING and at >= self.expires_at


class ConcurrencyError(TransientError):
    """The deal changed since it was loaded (optimistic locking); reload and retry."""
