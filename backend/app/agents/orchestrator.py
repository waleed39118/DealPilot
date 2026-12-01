"""
Deal orchestrator: the single path from a proposed action to the outside world.

    proposal ─► guardrails ─┬─ ALLOW ────────────► execute ─► stage effects ─► feed
                            ├─ DEFER ────────────► schedule (keeps any approval)
                            ├─ REQUIRE_APPROVAL ─► approval request ─► phone push
                            └─ DENY ─────────────► feed (never executed)

Approvals grant exactly the reason codes they were raised for. On approval the action is
evaluated again with current facts; only the approved codes are waived, so a revoked
consent, a kill switch or a closed deal still stops it.

Stage changes follow ``deal_state`` and are persisted with optimistic locking
(``expected_version``), so two workers cannot both act on the same deal state.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from app.compliance.decision import Decision, Reason, Verdict
from app.compliance.guardrails import GuardrailContext, evaluate
from app.compliance.sandbox import SandboxGate
from app.core.errors import PermanentError
from app.domain.actions import (
    ChangeStage,
    EscalateToHuman,
    OfferPrice,
    ProposedAction,
    ScheduleCall,
    SendContract,
    SendInvoice,
    SendMessage,
    offered_amount,
)
from app.domain.deal_state import Actor, DealStage, StageTransition, transition
from app.domain.models import Consent, Deal, Money, Project, Prospect
from app.domain.workflow import ApprovalRequest, ApprovalStatus
from app.healing.diagnostics import diagnose
from app.telemetry.events import ActivityEvent, EventBus, EventType, Severity

S = DealStage

_FIRST_CONTACT_STAGES = frozenset({S.QUALIFIED, S.PENDING_FIRST_APPROVAL})
_AWAITING_REPLY_STAGES = frozenset({S.CONTACTED, S.FOLLOW_UP, S.DORMANT})


# ── Ports (implemented by the database and channel layers) ──────────────────


class DealRepository(Protocol):
    async def save(self, deal: Deal, *, expected_version: int) -> None:
        """Persist; raise ``ConcurrencyError`` if the stored version differs."""
        ...

    async def record_transition(self, record: StageTransition) -> None: ...


class ApprovalRepository(Protocol):
    async def create(self, request: ApprovalRequest) -> None: ...

    async def get(self, approval_id: UUID) -> ApprovalRequest | None: ...

    async def update(self, request: ApprovalRequest) -> None: ...


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    provider_message_id: str | None = None
    detail: str = ""


class ActionExecutor(Protocol):
    async def execute(self, action: ProposedAction, ctx: GuardrailContext) -> ExecutionResult: ...


class ActionScheduler(Protocol):
    async def schedule(
        self, action: ProposedAction, *, not_before: datetime, approval_id: UUID | None
    ) -> None: ...


# ── Inputs / outputs ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DealContext:
    """Facts loaded from storage for one decision."""

    project: Project
    deal: Deal
    prospect: Prospect
    consents: Sequence[Consent] = ()
    is_suppressed: bool = False


@dataclass(frozen=True, slots=True)
class Outcome:
    verdict: Verdict
    deal: Deal
    reasons: tuple[Reason, ...] = ()
    approval_id: UUID | None = None
    not_before: datetime | None = None
    execution: ExecutionResult | None = None
    transitions: tuple[StageTransition, ...] = field(default_factory=tuple)

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(reason.code for reason in self.reasons)


class ApprovalError(PermanentError):
    """The approval does not exist, is already decided, expired, or does not match."""


Clock = Callable[[], datetime]
KillSwitch = Callable[[], Awaitable[bool]]


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _kill_switch_off() -> bool:
    return False


class Orchestrator:
    def __init__(
        self,
        *,
        deals: DealRepository,
        approvals: ApprovalRepository,
        executor: ActionExecutor,
        scheduler: ActionScheduler,
        bus: EventBus,
        sandbox: SandboxGate,
        kill_switch: KillSwitch = _kill_switch_off,
        clock: Clock = _utcnow,
        approval_ttl: timedelta = timedelta(days=3),
    ) -> None:
        self._deals = deals
        self._approvals = approvals
        self._executor = executor
        self._scheduler = scheduler
        self._bus = bus
        self._sandbox = sandbox
        self._kill_switch = kill_switch
        self._clock = clock
        self._approval_ttl = approval_ttl

    # ── Public API ──────────────────────────────────────────────────────────
    async def submit(
        self,
        action: ProposedAction,
        ctx: DealContext,
        *,
        approval: ApprovalRequest | None = None,
    ) -> Outcome:
        """Evaluate and act on one proposal. ``approval`` waives exactly its reason codes."""
        guard_ctx = await self._guard_context(ctx)
        decision = evaluate(action, guard_ctx)
        if approval is not None:
            decision = _waive(decision, approval.reason_codes)

        if decision.verdict is Verdict.DENY:
            await self._emit(
                ctx,
                EventType.ACTION_DENIED,
                Severity.WARNING,
                "action.denied",
                f"{action.kind} blocked: {', '.join(decision.codes)}",
                {"action": action.kind, "reasons": ",".join(decision.codes)[:500]},
            )
            return Outcome(Verdict.DENY, ctx.deal, decision.reasons)

        if decision.verdict is Verdict.REQUIRE_APPROVAL:
            return await self._request_approval(action, ctx, decision)

        if decision.verdict is Verdict.DEFER:
            if decision.not_before is None:  # pragma: no cover - Decision guarantees it
                raise PermanentError("deferral without a time")
            await self._scheduler.schedule(
                action,
                not_before=decision.not_before,
                approval_id=approval.id if approval else None,
            )
            await self._emit(
                ctx,
                EventType.ACTION_DEFERRED,
                Severity.INFO,
                "action.deferred",
                f"{action.kind} scheduled for {decision.not_before.isoformat()}",
                {
                    "action": action.kind,
                    "not_before": decision.not_before.isoformat(),
                    "reasons": ",".join(decision.codes)[:500],
                },
            )
            return Outcome(
                Verdict.DEFER, ctx.deal, decision.reasons, not_before=decision.not_before
            )

        return await self._execute(action, ctx, guard_ctx, approval)

    async def decide(
        self,
        approval_id: UUID,
        ctx: DealContext,
        *,
        approve: bool,
        decided_by: UUID,
        note: str | None = None,
        replacement: ProposedAction | None = None,
    ) -> Outcome:
        """Record a human decision. ``replacement`` is an edited action authored by the human."""
        request = await self._approvals.get(approval_id)
        now = self._clock()
        if (
            request is None
            or request.deal_id != ctx.deal.id
            or request.tenant_id != ctx.deal.tenant_id
        ):
            raise ApprovalError("approval not found for this deal")
        if request.status is not ApprovalStatus.PENDING:
            raise ApprovalError(f"approval already {request.status.value}")
        if request.is_expired(now):
            await self._approvals.update(
                request.model_copy(update={"status": ApprovalStatus.EXPIRED})
            )
            raise ApprovalError("approval expired; ask the agent for a fresh proposal")
        if replacement is not None and (
            replacement.deal_id != ctx.deal.id or replacement.proposed_by is not Actor.HUMAN
        ):
            raise ApprovalError("a replacement must be a human-authored action for the same deal")

        decided = request.model_copy(
            update={
                "status": ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED,
                "decided_at": now,
                "decided_by": decided_by,
                "note": note,
            }
        )
        await self._approvals.update(decided)
        await self._emit(
            ctx,
            EventType.APPROVAL_DECIDED,
            Severity.INFO,
            "approval.approved" if approve else "approval.rejected",
            f"{request.action.kind} {'approved' if approve else 'rejected'}",
            {"approval_id": str(approval_id), "action": request.action.kind},
        )

        if not approve:
            deal, records = await self._step_back_after_rejection(ctx, approval_id)
            return Outcome(Verdict.DENY, deal, transitions=records)
        if replacement is not None:
            # The human's own action: evaluated as a human decision, approval codes waived.
            return await self.submit(replacement, ctx, approval=decided)
        return await self.submit(request.action, ctx, approval=decided)

    async def record_inbound(self, ctx: DealContext) -> Deal:
        """A customer replied: reset the follow-up counter and mark the deal engaged."""
        deal = ctx.deal.model_copy(update={"touches_without_reply": 0})
        if deal.stage in _AWAITING_REPLY_STAGES:
            deal, record = transition(
                deal, S.ENGAGED, actor=Actor.SYSTEM, reason="customer replied", now=self._clock()
            )
            await self._persist(ctx.deal, deal, [record])
        else:
            deal = deal.model_copy(
                update={"version": ctx.deal.version + 1, "updated_at": self._clock()}
            )
            await self._persist(ctx.deal, deal, [])
        await self._emit(
            ctx,
            EventType.MESSAGE_RECEIVED,
            Severity.INFO,
            "message.received",
            f"{ctx.prospect.full_name} replied",
            {"stage": deal.stage.value},
            push=ctx.deal.stage is S.HUMAN_TAKEOVER,
        )
        return deal

    async def take_over(self, ctx: DealContext, *, user_id: UUID) -> Deal:
        deal, record = transition(
            ctx.deal,
            S.HUMAN_TAKEOVER,
            actor=Actor.HUMAN,
            reason=f"taken over by user {user_id}",
            now=self._clock(),
        )
        await self._persist(ctx.deal, deal, [record])
        await self._emit(
            ctx,
            EventType.HUMAN_TAKEOVER,
            Severity.INFO,
            "deal.takeover",
            "You took over the conversation; the agent is paused for this deal",
            {"user_id": str(user_id)},
        )
        return deal

    async def release(self, ctx: DealContext, *, user_id: UUID, to_stage: DealStage) -> Deal:
        deal, record = transition(
            ctx.deal,
            to_stage,
            actor=Actor.HUMAN,
            reason=f"released to the agent by user {user_id}",
            now=self._clock(),
        )
        await self._persist(ctx.deal, deal, [record])
        await self._emit(
            ctx,
            EventType.STAGE_CHANGED,
            Severity.INFO,
            "deal.released",
            f"Conversation handed back to the agent ({to_stage.value})",
            {"stage": to_stage.value},
        )
        return deal

    # ── Internals ───────────────────────────────────────────────────────────
    async def _guard_context(self, ctx: DealContext) -> GuardrailContext:
        return GuardrailContext(
            project=ctx.project,
            deal=ctx.deal,
            prospect=ctx.prospect,
            sandbox=self._sandbox,
            now=self._clock(),
            consents=tuple(ctx.consents),
            is_suppressed=ctx.is_suppressed,
            kill_switch_active=await self._kill_switch(),
        )

    async def _request_approval(
        self, action: ProposedAction, ctx: DealContext, decision: Decision
    ) -> Outcome:
        now = self._clock()
        codes = tuple(r.code for r in decision.reasons if r.verdict is Verdict.REQUIRE_APPROVAL)
        request = ApprovalRequest(
            tenant_id=ctx.deal.tenant_id,
            deal_id=ctx.deal.id,
            action=action,
            reason_codes=codes,
            created_at=now,
            expires_at=now + self._approval_ttl,
        )
        await self._approvals.create(request)

        deal, records = ctx.deal, []
        target = _pending_stage(action, ctx.deal.stage)
        if target is not None:
            deal, record = transition(
                ctx.deal,
                target,
                actor=Actor.SYSTEM,
                reason=f"waiting for approval: {', '.join(codes)}",
                now=now,
            )
            records.append(record)
            await self._persist(ctx.deal, deal, records)

        amount = offered_amount(action)
        params: dict[str, str | int | float | bool] = {
            "approval_id": str(request.id),
            "action": action.kind,
            "reasons": ",".join(codes)[:500],
            "company": ctx.prospect.company_name[:200],
        }
        if amount is not None:
            params["amount"] = float(amount)
        await self._emit(
            ctx,
            EventType.APPROVAL_REQUESTED,
            Severity.WARNING,
            "approval.requested",
            f"Approval needed: {action.kind} for {ctx.prospect.company_name}",
            params,
            push=True,
        )
        return Outcome(
            Verdict.REQUIRE_APPROVAL,
            deal,
            decision.reasons,
            approval_id=request.id,
            transitions=tuple(records),
        )

    async def _execute(
        self,
        action: ProposedAction,
        ctx: DealContext,
        guard_ctx: GuardrailContext,
        approval: ApprovalRequest | None,
    ) -> Outcome:
        result: ExecutionResult | None = None
        if not isinstance(action, (ChangeStage, EscalateToHuman)):
            try:
                result = await self._executor.execute(action, guard_ctx)
            except Exception as exc:
                diagnosis = diagnose(exc)
                await self._emit(
                    ctx,
                    EventType.ACTION_FAILED,
                    Severity.WARNING,
                    f"action.failed.{diagnosis.cause}",
                    f"{action.kind} failed: {diagnosis.summary}",
                    {
                        "action": action.kind,
                        "cause": diagnosis.cause,
                        "remediation": diagnosis.remediation.value,
                    },
                    push=diagnosis.requires_user_action,
                )
                raise

        deal, records = self._effects(action, ctx.deal, approval)
        if deal is not ctx.deal:
            await self._persist(ctx.deal, deal, records)
        await self._announce(action, ctx, deal)
        return Outcome(Verdict.ALLOW, deal, execution=result, transitions=tuple(records))

    def _effects(
        self, action: ProposedAction, deal: Deal, approval: ApprovalRequest | None
    ) -> tuple[Deal, list[StageTransition]]:
        now = self._clock()
        approval_id = approval.id if approval else None
        records: list[StageTransition] = []
        default_actor = Actor.HUMAN if action.proposed_by is Actor.HUMAN else Actor.SYSTEM

        def move(
            current: Deal, target: DealStage, reason: str, actor: Actor = default_actor
        ) -> Deal:
            updated, record = transition(
                current, target, actor=actor, reason=reason, approval_id=approval_id, now=now
            )
            records.append(record)
            return updated

        if isinstance(action, ChangeStage):
            return move(deal, action.to_stage, action.rationale, action.proposed_by), records
        if isinstance(action, EscalateToHuman):
            return deal, records

        updated = deal
        if isinstance(action, SendMessage):
            if deal.stage in _FIRST_CONTACT_STAGES:
                updated = move(updated, S.CONTACTED, "first message sent")
            elif deal.stage is S.CONTACTED:
                updated = move(updated, S.FOLLOW_UP, "follow-up sent")
            updated = updated.model_copy(
                update={
                    "touches_without_reply": updated.touches_without_reply + 1,
                    "last_touch_at": now,
                }
            )
        elif isinstance(action, OfferPrice):
            if deal.stage in (S.ENGAGED, S.AWAITING_APPROVAL):
                updated = move(updated, S.NEGOTIATING, "offer sent")
            updated = updated.model_copy(
                update={
                    "touches_without_reply": updated.touches_without_reply + 1,
                    "last_touch_at": now,
                }
            )
        elif isinstance(action, SendContract):
            if deal.stage is S.NEGOTIATING:
                updated = move(updated, S.AWAITING_APPROVAL, "contract approved")
            if updated.stage is S.AWAITING_APPROVAL:
                updated = move(updated, S.CONTRACT_SENT, "contract sent")
            updated = updated.model_copy(
                update={
                    "agreed_price": Money(amount=action.price, currency=action.currency),
                    "payment_term": action.payment_term,
                    "last_touch_at": now,
                }
            )
        elif isinstance(action, (SendInvoice, ScheduleCall)):
            updated = updated.model_copy(update={"last_touch_at": now})

        if updated is not deal and updated.version == deal.version:
            updated = updated.model_copy(update={"version": deal.version + 1, "updated_at": now})
        return updated, records

    async def _step_back_after_rejection(
        self, ctx: DealContext, approval_id: UUID
    ) -> tuple[Deal, tuple[StageTransition, ...]]:
        back = {S.PENDING_FIRST_APPROVAL: S.QUALIFIED, S.AWAITING_APPROVAL: S.NEGOTIATING}
        target = back.get(ctx.deal.stage)
        if target is None:
            return ctx.deal, ()
        deal, record = transition(
            ctx.deal,
            target,
            actor=Actor.HUMAN,
            reason=f"approval {approval_id} rejected",
            now=self._clock(),
        )
        await self._persist(ctx.deal, deal, [record])
        return deal, (record,)

    async def _persist(self, before: Deal, after: Deal, records: list[StageTransition]) -> None:
        await self._deals.save(after, expected_version=before.version)
        for record in records:
            await self._deals.record_transition(record)

    async def _announce(self, action: ProposedAction, ctx: DealContext, deal: Deal) -> None:
        name = ctx.prospect.company_name[:200]
        if isinstance(action, SendMessage):
            await self._emit(
                ctx,
                EventType.MESSAGE_SENT,
                Severity.SUCCESS,
                "message.sent",
                f"Message sent to {ctx.prospect.full_name} ({name}) via {action.channel.value}",
                {
                    "channel": action.channel.value,
                    "company": name,
                    "first_contact": deal.stage is S.CONTACTED,
                },
            )
        elif isinstance(action, OfferPrice):
            await self._emit(
                ctx,
                EventType.OFFER_SENT,
                Severity.SUCCESS,
                "offer.sent",
                f"Offer of {action.price} {action.currency} sent to {name}",
                {
                    "amount": float(action.price),
                    "currency": action.currency,
                    "binding": action.binding,
                    "company": name,
                },
            )
        elif isinstance(action, SendContract):
            await self._emit(
                ctx,
                EventType.STAGE_CHANGED,
                Severity.SUCCESS,
                "contract.sent",
                f"Contract sent to {name}",
                {"amount": float(action.price), "currency": action.currency},
                push=True,
            )
        elif isinstance(action, ChangeStage):
            if action.to_stage is S.WON:
                await self._emit(
                    ctx,
                    EventType.DEAL_WON,
                    Severity.SUCCESS,
                    "deal.won",
                    f"Deal won with {name}",
                    {"company": name},
                    push=True,
                )
            elif action.to_stage is S.LOST:
                await self._emit(
                    ctx,
                    EventType.DEAL_LOST,
                    Severity.INFO,
                    "deal.lost",
                    f"Deal lost with {name}",
                    {"company": name},
                )
            else:
                await self._emit(
                    ctx,
                    EventType.STAGE_CHANGED,
                    Severity.INFO,
                    "deal.stage_changed",
                    f"{name}: {action.to_stage.value}",
                    {"stage": action.to_stage.value},
                )
        elif isinstance(action, EscalateToHuman):
            await self._emit(
                ctx,
                EventType.APPROVAL_REQUESTED,
                Severity.WARNING,
                "deal.question",
                f"The agent needs your input on {name}: {action.question}",
                {"company": name},
                push=True,
            )

    async def _emit(
        self,
        ctx: DealContext,
        event_type: EventType,
        severity: Severity,
        code: str,
        summary: str,
        params: dict[str, str | int | float | bool],
        *,
        push: bool = False,
    ) -> None:
        await self._bus.publish(
            ActivityEvent(
                tenant_id=ctx.deal.tenant_id,
                project_id=ctx.project.id,
                deal_id=ctx.deal.id,
                type=event_type,
                severity=severity,
                code=code,
                summary=summary[:500],
                params=params,
                push=push,
            )
        )


def _waive(decision: Decision, approved_codes: Sequence[str]) -> Decision:
    remaining = [
        reason
        for reason in decision.reasons
        if not (reason.verdict is Verdict.REQUIRE_APPROVAL and reason.code in approved_codes)
    ]
    return Decision.combine(remaining)


def _pending_stage(action: ProposedAction, stage: DealStage) -> DealStage | None:
    if isinstance(action, SendMessage) and stage is S.QUALIFIED:
        return S.PENDING_FIRST_APPROVAL
    if isinstance(action, (OfferPrice, SendContract)) and stage in (S.ENGAGED, S.NEGOTIATING):
        return S.AWAITING_APPROVAL
    return None
