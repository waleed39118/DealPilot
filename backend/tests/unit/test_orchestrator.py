"""End-to-end tests of the orchestrator with in-memory ports (no network)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.agents.closer import Closer
from app.agents.orchestrator import (
    ApprovalError,
    DealContext,
    ExecutionResult,
    Orchestrator,
    Outcome,
)
from app.compliance.decision import Verdict
from app.compliance.guardrails import GuardrailContext
from app.compliance.sandbox import SandboxGate
from app.core.config import AppMode
from app.core.errors import AuthError
from app.domain.actions import ChangeStage, EscalateToHuman, OfferPrice, ProposedAction, SendMessage
from app.domain.deal_state import Actor, DealStage, StageTransition
from app.domain.models import (
    Channel,
    Consent,
    Deal,
    DealPolicy,
    Language,
    PaymentTerm,
    Project,
    ProjectBrief,
    ProjectStatus,
    Prospect,
)
from app.domain.workflow import ApprovalRequest, ApprovalStatus, ConcurrencyError
from app.telemetry.events import EventBus, EventType, InMemorySink
from tests.unit.conftest import TENANT, brief_data, policy_data

S = DealStage
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)  # 12:00 in Riyadh
USER = uuid4()


@dataclass
class Deals:
    stored: dict[UUID, Deal] = field(default_factory=dict)
    transitions: list[StageTransition] = field(default_factory=list)

    async def save(self, deal: Deal, *, expected_version: int) -> None:
        current = self.stored.get(deal.id)
        if current is not None and current.version != expected_version:
            raise ConcurrencyError("deal changed")
        self.stored[deal.id] = deal

    async def record_transition(self, record: StageTransition) -> None:
        self.transitions.append(record)


@dataclass
class Approvals:
    items: dict[UUID, ApprovalRequest] = field(default_factory=dict)

    async def create(self, request: ApprovalRequest) -> None:
        self.items[request.id] = request

    async def get(self, approval_id: UUID) -> ApprovalRequest | None:
        return self.items.get(approval_id)

    async def update(self, request: ApprovalRequest) -> None:
        self.items[request.id] = request


@dataclass
class Executor:
    executed: list[ProposedAction] = field(default_factory=list)
    error: Exception | None = None

    async def execute(self, action: ProposedAction, ctx: GuardrailContext) -> ExecutionResult:
        if self.error:
            raise self.error
        self.executed.append(action)
        return ExecutionResult(provider_message_id=f"msg-{len(self.executed)}")


@dataclass
class Scheduler:
    scheduled: list[tuple[ProposedAction, datetime, UUID | None]] = field(default_factory=list)

    async def schedule(
        self, action: ProposedAction, *, not_before: datetime, approval_id: UUID | None
    ) -> None:
        self.scheduled.append((action, not_before, approval_id))


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Rig:
    def __init__(self, stage: DealStage = S.QUALIFIED, **ctx_overrides: Any) -> None:
        self.deals, self.approvals = Deals(), Approvals()
        self.executor, self.scheduler = Executor(), Scheduler()
        self.feed = InMemorySink()
        self.clock = Clock()
        self.kill = False

        async def kill_switch() -> bool:
            return self.kill

        self.orchestrator = Orchestrator(
            deals=self.deals,
            approvals=self.approvals,
            executor=self.executor,
            scheduler=self.scheduler,
            bus=EventBus([self.feed]),
            sandbox=SandboxGate(AppMode.LIVE, frozenset(), frozenset()),
            kill_switch=kill_switch,
            clock=self.clock,
        )
        self.project = Project(
            tenant_id=TENANT,
            brief=ProjectBrief(**brief_data()),
            policy=DealPolicy(**policy_data()),
            status=ProjectStatus.ACTIVE,
        )
        self.prospect = Prospect(
            tenant_id=TENANT,
            full_name="Sara Ali",
            company_name="Retail Co",
            email="sara@retail.example",
            country="SA",
            timezone="Asia/Riyadh",
            language=Language.EN,
            data_source="apollo",
        )
        deal = Deal(
            tenant_id=TENANT, project_id=self.project.id, prospect_id=self.prospect.id, stage=stage
        )
        self.deals.stored[deal.id] = deal
        self.ctx_overrides = ctx_overrides

    @property
    def deal(self) -> Deal:
        return next(iter(self.deals.stored.values()))

    def ctx(self) -> DealContext:
        return DealContext(
            project=self.project, deal=self.deal, prospect=self.prospect, **self.ctx_overrides
        )

    def submit(self, action: ProposedAction) -> Outcome:
        return asyncio.run(self.orchestrator.submit(action, self.ctx()))

    def decide(self, approval_id: UUID, approve: bool = True, **kwargs: Any) -> Outcome:
        return asyncio.run(
            self.orchestrator.decide(
                approval_id, self.ctx(), approve=approve, decided_by=USER, **kwargs
            )
        )

    def message(self, **overrides: Any) -> SendMessage:
        data: dict[str, Any] = {
            "deal_id": self.deal.id,
            "rationale": "x",
            "channel": Channel.EMAIL,
            "language": Language.EN,
            "body": "Hello Sara",
        }
        data.update(overrides)
        return SendMessage(**data)

    def offer(self, price: str, **overrides: Any) -> OfferPrice:
        data: dict[str, Any] = {
            "deal_id": self.deal.id,
            "rationale": "x",
            "price": Decimal(price),
            "currency": "SAR",
            "payment_term": PaymentTerm.UPFRONT,
        }
        data.update(overrides)
        return OfferPrice(**data)


def test_full_deal_lifecycle_to_won() -> None:
    rig = Rig()

    # 1. First message needs approval; the deal waits and the owner is notified.
    pending = rig.submit(rig.message(is_first_contact=True))
    assert pending.verdict is Verdict.REQUIRE_APPROVAL
    assert rig.deal.stage is S.PENDING_FIRST_APPROVAL
    assert rig.executor.executed == []
    push = rig.feed.of_type(EventType.APPROVAL_REQUESTED)[0]
    assert push.should_push

    # 2. Approved: sent, deal contacted.
    sent = rig.decide(pending.approval_id)  # type: ignore[arg-type]
    assert sent.verdict is Verdict.ALLOW
    assert rig.deal.stage is S.CONTACTED
    assert rig.deal.touches_without_reply == 1
    assert rig.approvals.items[pending.approval_id].status is ApprovalStatus.APPROVED  # type: ignore[index]

    # 3. Customer replies.
    asyncio.run(rig.orchestrator.record_inbound(rig.ctx()))
    assert rig.deal.stage is S.ENGAGED and rig.deal.touches_without_reply == 0

    # 4. Reply + offer within authority, executed immediately in the same turn.
    assert rig.submit(rig.message(body="Thanks for your reply")).verdict is Verdict.ALLOW
    assert rig.submit(rig.offer("9200")).verdict is Verdict.ALLOW
    assert rig.deal.stage is S.NEGOTIATING

    # 5. Customer replies; a deeper discount is rejected by the owner: the deal steps back.
    asyncio.run(rig.orchestrator.record_inbound(rig.ctx()))
    deep = rig.submit(rig.offer("8500"))
    assert deep.verdict is Verdict.REQUIRE_APPROVAL and rig.deal.stage is S.AWAITING_APPROVAL
    rejected = rig.decide(deep.approval_id, approve=False, note="too low")  # type: ignore[arg-type]
    assert rejected.verdict is Verdict.DENY and rig.deal.stage is S.NEGOTIATING

    # 6. Binding offer at 9000 approved and sent.
    binding = rig.submit(rig.offer("9000", binding=True))
    assert binding.codes == ("binding_offer_requires_approval",)
    assert rig.decide(binding.approval_id).verdict is Verdict.ALLOW  # type: ignore[arg-type]
    assert rig.deal.stage is S.NEGOTIATING

    # 7. Contract prepared by the closer, approved, sent.
    _, contract = Closer("Example Trading LLC").prepare_contract(
        deal=rig.deal,
        project=rig.project,
        prospect=rig.prospect,
        price=Decimal("9000"),
        payment_term=PaymentTerm.UPFRONT,
        now=NOW,
    )
    asyncio.run(rig.orchestrator.record_inbound(rig.ctx()))
    waiting = rig.submit(contract)
    assert waiting.verdict is Verdict.REQUIRE_APPROVAL and rig.deal.stage is S.AWAITING_APPROVAL
    rig.decide(waiting.approval_id)  # type: ignore[arg-type]
    assert rig.deal.stage is S.CONTRACT_SENT
    assert rig.deal.agreed_price is not None and rig.deal.agreed_price.amount == Decimal("9000")

    # 8. Signature webhook marks the deal won.
    won = rig.submit(
        ChangeStage(
            deal_id=rig.deal.id, rationale="signed", to_stage=S.WON, proposed_by=Actor.SYSTEM
        )
    )
    assert won.verdict is Verdict.ALLOW and rig.deal.stage is S.WON
    assert rig.feed.of_type(EventType.DEAL_WON)[0].should_push

    kinds = [type(a).__name__ for a in rig.executor.executed]
    assert kinds == ["SendMessage", "SendMessage", "OfferPrice", "OfferPrice", "SendContract"]
    stages = [t.to_stage for t in rig.deals.transitions]
    assert stages[0] is S.PENDING_FIRST_APPROVAL and stages[-1] is S.WON
    assert all(t.approval_id for t in rig.deals.transitions if t.to_stage is S.CONTRACT_SENT)


def test_approval_does_not_bypass_new_legal_blocks() -> None:
    rig = Rig()
    pending = rig.submit(rig.message(is_first_contact=True))
    rig.kill = True
    blocked = rig.decide(pending.approval_id)  # type: ignore[arg-type]
    assert blocked.verdict is Verdict.DENY
    assert "kill_switch_active" in blocked.codes
    assert rig.executor.executed == []


def test_new_reason_after_approval_needs_new_approval() -> None:
    rig = Rig(S.NEGOTIATING)
    pending = rig.submit(rig.offer("9100", binding=True))
    rig.project = rig.project.model_copy(
        update={"policy": DealPolicy(**policy_data(approval_deal_value_above=Decimal("5000")))}
    )
    again = rig.decide(pending.approval_id)  # type: ignore[arg-type]
    assert again.verdict is Verdict.REQUIRE_APPROVAL
    assert again.codes == ("deal_value_above_threshold",)
    assert again.approval_id != pending.approval_id


def test_deferral_keeps_approval() -> None:
    rig = Rig()
    pending = rig.submit(rig.message(is_first_contact=True))
    rig.clock.now = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)  # 22:00 in Riyadh
    deferred = rig.decide(pending.approval_id)  # type: ignore[arg-type]
    assert deferred.verdict is Verdict.DEFER
    _action, not_before, approval_id = rig.scheduler.scheduled[0]
    assert approval_id == pending.approval_id
    assert not_before == datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
    assert rig.feed.of_type(EventType.ACTION_DEFERRED)


def test_expired_wrong_and_double_decisions() -> None:
    rig = Rig()
    pending = rig.submit(rig.message(is_first_contact=True))
    with pytest.raises(ApprovalError, match="not found"):
        rig.decide(uuid4())
    rig.clock.now = NOW + timedelta(days=4)
    with pytest.raises(ApprovalError, match="expired"):
        rig.decide(pending.approval_id)  # type: ignore[arg-type]
    assert rig.approvals.items[pending.approval_id].status is ApprovalStatus.EXPIRED  # type: ignore[index]
    with pytest.raises(ApprovalError, match="already"):
        rig.decide(pending.approval_id)  # type: ignore[arg-type]


def test_human_edit_replaces_the_draft() -> None:
    rig = Rig()
    pending = rig.submit(rig.message(is_first_contact=True, body="Agent draft"))
    edited = rig.message(is_first_contact=True, body="Owner's edited text", proposed_by=Actor.HUMAN)
    outcome = rig.decide(pending.approval_id, replacement=edited)  # type: ignore[arg-type]
    assert outcome.verdict is Verdict.ALLOW
    assert rig.executor.executed[0].body == "Owner's edited text"  # type: ignore[union-attr]


def test_replacement_must_be_human_authored() -> None:
    rig = Rig()
    pending = rig.submit(rig.message(is_first_contact=True))
    with pytest.raises(ApprovalError, match="human-authored"):
        rig.decide(pending.approval_id, replacement=rig.message(body="agent text"))  # type: ignore[arg-type]
    assert rig.approvals.items[pending.approval_id].status is ApprovalStatus.PENDING  # type: ignore[index]


def test_denied_actions_are_reported_not_executed() -> None:
    revoked = Consent(
        tenant_id=TENANT,
        prospect_id=uuid4(),
        channel=Channel.WHATSAPP,
        granted_at=NOW - timedelta(days=3),
        evidence="form",
    )
    rig = Rig(S.ENGAGED, consents=(revoked,))
    outcome = rig.submit(rig.message(channel=Channel.WHATSAPP))
    assert outcome.verdict is Verdict.DENY
    assert rig.executor.executed == []
    assert rig.feed.of_type(EventType.ACTION_DENIED)


def test_execution_failure_is_reported_and_state_unchanged() -> None:
    rig = Rig(S.ENGAGED)
    rig.executor.error = AuthError("revoked key", provider="sendgrid")
    before = rig.deal
    with pytest.raises(AuthError):
        rig.submit(rig.message())
    assert rig.deal == before
    failed = rig.feed.of_type(EventType.ACTION_FAILED)[0]
    assert failed.code == "action.failed.invalid_credentials"
    assert failed.should_push


def test_takeover_blocks_agent_and_release_restores() -> None:
    rig = Rig(S.NEGOTIATING)
    asyncio.run(rig.orchestrator.take_over(rig.ctx(), user_id=USER))
    assert rig.deal.stage is S.HUMAN_TAKEOVER
    assert rig.submit(rig.message()).codes == ("human_takeover",)
    assert rig.submit(rig.message(proposed_by=Actor.HUMAN)).verdict is Verdict.ALLOW
    asyncio.run(rig.orchestrator.release(rig.ctx(), user_id=USER, to_stage=S.NEGOTIATING))
    assert rig.deal.stage is S.NEGOTIATING


def test_escalation_notifies_owner_without_executing() -> None:
    rig = Rig(S.ENGAGED)
    outcome = rig.submit(
        EscalateToHuman(deal_id=rig.deal.id, rationale="x", question="Do you ship to Oman?")
    )
    assert outcome.verdict is Verdict.ALLOW
    assert rig.executor.executed == []
    event = rig.feed.of_type(EventType.APPROVAL_REQUESTED)[0]
    assert "Oman" in event.summary and event.should_push


def test_concurrent_change_is_detected() -> None:
    rig = Rig(S.ENGAGED)
    stale_ctx = rig.ctx()
    rig.deals.stored[rig.deal.id] = replace_version(rig.deal)
    with pytest.raises(ConcurrencyError):
        asyncio.run(rig.orchestrator.submit(rig.offer("9500"), stale_ctx))


def replace_version(deal: Deal) -> Deal:
    return deal.model_copy(update={"version": deal.version + 1})
