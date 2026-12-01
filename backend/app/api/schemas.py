"""Request and response bodies of the HTTP API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import Field

from app.domain.actions import ProposedAction
from app.domain.deal_state import DealStage
from app.domain.models import (
    Amount,
    Channel,
    DealPolicy,
    DomainModel,
    Language,
    PaymentTerm,
    ProjectBrief,
    ShortText,
)


class ProjectCreate(DomainModel):
    brief: ProjectBrief
    policy: DealPolicy


class ProjectActivate(DomainModel):
    regions: list[str] = Field(default_factory=list, max_length=30)


class ApprovalDecision(DomainModel):
    approve: bool
    note: str | None = Field(default=None, max_length=2000)
    replacement: dict[str, Any] | None = Field(
        default=None, description="Edited action (same shape as the proposal, without ids)."
    )


class HumanMessage(DomainModel):
    channel: Channel
    language: Language
    subject: ShortText | None = None
    body: str = Field(min_length=1, max_length=10_000)


class ContractRequest(DomainModel):
    price: Amount
    payment_term: PaymentTerm


class ReleaseRequest(DomainModel):
    to_stage: DealStage


class KillSwitch(DomainModel):
    active: bool


class PushToken(DomainModel):
    token: str = Field(min_length=10, max_length=300, pattern=r"^ExponentPushToken\[.+\]$")
    platform: str = Field(pattern=r"^(ios|android)$")


class OutcomeOut(DomainModel):
    verdict: str
    stage: DealStage
    reasons: list[str]
    approval_id: UUID | None = None
    not_before: datetime | None = None


class MessageOut(DomainModel):
    id: UUID
    direction: str
    channel: Channel
    subject: str | None
    body: str
    created_at: datetime


class DealDetail(DomainModel):
    id: UUID
    stage: DealStage
    project_id: UUID
    prospect_name: str
    company_name: str
    country: str
    language: Language
    agreed_price: Decimal | None
    currency: str | None
    version: int
    messages: list[MessageOut]
    transitions: list[dict[str, Any]]


class ApprovalOut(DomainModel):
    id: UUID
    deal_id: UUID
    action: ProposedAction
    reason_codes: list[str]
    created_at: datetime
    expires_at: datetime
