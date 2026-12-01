"""
Authenticated application endpoints (desktop and mobile apps).

Reads that the apps need in real time (live feed, deals, approvals) are also available
directly from Supabase with row-level security; these endpoints add everything that needs
the backend: decryption, guardrails, approvals with two-factor, and job queuing.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from app.agents.orchestrator import ApprovalError, DealContext, Outcome
from app.api.auth import Principal, Role
from app.api.deps import get_services, require
from app.api.ops import opt_out
from app.api.schemas import (
    ApprovalDecision,
    ApprovalOut,
    ContractRequest,
    DealDetail,
    HumanMessage,
    KillSwitch,
    MessageOut,
    OutcomeOut,
    ProjectActivate,
    ProjectCreate,
    PushToken,
    ReleaseRequest,
)
from app.domain.actions import (
    ChangeStage,
    InvalidActionError,
    SendMessage,
    parse_proposed_action,
)
from app.domain.deal_state import Actor, DealStage
from app.domain.models import Project, ProjectStatus
from app.services import Services

router = APIRouter(prefix="/v1")

ANY = (Role.OWNER, Role.APPROVER, Role.VIEWER)
DECIDERS = (Role.OWNER, Role.APPROVER)


def _outcome(outcome: Outcome) -> OutcomeOut:
    return OutcomeOut(
        verdict=outcome.verdict.value,
        stage=outcome.deal.stage,
        reasons=list(outcome.codes),
        approval_id=outcome.approval_id,
        not_before=outcome.not_before,
    )


async def _context(services: Services, principal: Principal, deal_id: UUID) -> DealContext:
    ctx = await services.contexts.load(principal.tenant_id, deal_id)
    if ctx is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "deal not found")
    return ctx


async def _audit(
    services: Services,
    principal: Principal,
    action: str,
    entity: str,
    entity_id: str,
    details: dict[str, Any] | None = None,
) -> None:
    await services.settings_store.audit(
        tenant_id=principal.tenant_id,
        actor=str(principal.user_id),
        action=action,
        entity=entity,
        entity_id=entity_id,
        details=details,
    )


# ── Projects ────────────────────────────────────────────────────────────────


@router.post("/projects", status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreate,
    principal: Principal = Depends(require(Role.OWNER)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    project = Project(tenant_id=principal.tenant_id, brief=body.brief, policy=body.policy)
    await services.projects.create(project)
    await _audit(services, principal, "project.create", "project", str(project.id))
    return {"id": str(project.id), "status": project.status.value}


@router.get("/projects")
async def list_projects(
    principal: Principal = Depends(require(*ANY)),
    services: Services = Depends(get_services),
) -> list[dict[str, Any]]:
    return [
        {
            "id": str(p.id),
            "name": p.brief.name,
            "status": p.status.value,
            "created_at": p.created_at.isoformat(),
        }
        for p in await services.projects.list_all(principal.tenant_id)
    ]


@router.post("/projects/{project_id}/activate")
async def activate_project(
    project_id: UUID,
    body: ProjectActivate,
    principal: Principal = Depends(require(Role.OWNER, mfa=True)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    if not await services.projects.set_status(
        principal.tenant_id, project_id, ProjectStatus.ACTIVE
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    await services.jobs.enqueue(
        "project.analyze",
        {"project_id": str(project_id), "regions": body.regions},
        tenant_id=principal.tenant_id,
    )
    await _audit(services, principal, "project.activate", "project", str(project_id))
    return {"id": str(project_id), "status": "active", "queued": "project.analyze"}


@router.post("/projects/{project_id}/pause")
async def pause_project(
    project_id: UUID,
    principal: Principal = Depends(require(Role.OWNER)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    if not await services.projects.set_status(
        principal.tenant_id, project_id, ProjectStatus.PAUSED
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    await _audit(services, principal, "project.pause", "project", str(project_id))
    return {"id": str(project_id), "status": "paused"}


# ── Deals ───────────────────────────────────────────────────────────────────


@router.get("/deals")
async def list_deals(
    project_id: UUID | None = None,
    principal: Principal = Depends(require(*ANY)),
    services: Services = Depends(get_services),
) -> list[dict[str, Any]]:
    rows = await services.pool.fetch(
        "select d.id, d.project_id, d.stage, d.match_score, d.agreed_price, d.currency, "
        "d.updated_at, p.full_name, p.company_name, p.country from deals d "
        "join prospects p on p.id = d.prospect_id "
        "where d.tenant_id = $1 and ($2::uuid is null or d.project_id = $2) "
        "order by d.updated_at desc limit 200",
        principal.tenant_id,
        project_id,
    )
    return [
        {
            "id": str(r["id"]),
            "project_id": str(r["project_id"]),
            "stage": r["stage"],
            "match_score": r["match_score"],
            "agreed_price": str(r["agreed_price"]) if r["agreed_price"] is not None else None,
            "currency": r["currency"],
            "updated_at": r["updated_at"].isoformat(),
            "prospect_name": r["full_name"],
            "company_name": r["company_name"],
            "country": r["country"],
        }
        for r in rows
    ]


@router.get("/deals/{deal_id}")
async def get_deal(
    deal_id: UUID,
    principal: Principal = Depends(require(*ANY)),
    services: Services = Depends(get_services),
) -> DealDetail:
    ctx = await _context(services, principal, deal_id)
    messages = await services.conversations.history(principal.tenant_id, deal_id, limit=100)
    transitions = await services.deals.transitions(deal_id)
    deal = ctx.deal
    return DealDetail(
        id=deal.id,
        stage=deal.stage,
        project_id=deal.project_id,
        prospect_name=ctx.prospect.full_name,
        company_name=ctx.prospect.company_name,
        country=ctx.prospect.country,
        language=ctx.prospect.language,
        agreed_price=deal.agreed_price.amount if deal.agreed_price else None,
        currency=deal.agreed_price.currency if deal.agreed_price else None,
        version=deal.version,
        messages=[
            MessageOut(
                id=m.id,
                direction=m.direction.value,
                channel=m.channel,
                subject=m.subject,
                body=m.body,
                created_at=m.created_at,
            )
            for m in messages
        ],
        transitions=[
            {
                "from": t.from_stage.value,
                "to": t.to_stage.value,
                "actor": t.actor.value,
                "reason": t.reason,
                "at": t.occurred_at.isoformat(),
            }
            for t in transitions
        ],
    )


@router.post("/deals/{deal_id}/takeover")
async def take_over(
    deal_id: UUID,
    principal: Principal = Depends(require(*DECIDERS)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    ctx = await _context(services, principal, deal_id)
    deal = await services.orchestrator(principal.tenant_id).take_over(
        ctx, user_id=principal.user_id
    )
    await _audit(services, principal, "deal.takeover", "deal", str(deal_id))
    return {"id": str(deal.id), "stage": deal.stage.value}


@router.post("/deals/{deal_id}/release")
async def release(
    deal_id: UUID,
    body: ReleaseRequest,
    principal: Principal = Depends(require(*DECIDERS)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    ctx = await _context(services, principal, deal_id)
    deal = await services.orchestrator(principal.tenant_id).release(
        ctx, user_id=principal.user_id, to_stage=body.to_stage
    )
    await _audit(
        services, principal, "deal.release", "deal", str(deal_id), {"to": body.to_stage.value}
    )
    return {"id": str(deal.id), "stage": deal.stage.value}


@router.post("/deals/{deal_id}/messages")
async def send_human_message(
    deal_id: UUID,
    body: HumanMessage,
    principal: Principal = Depends(require(*DECIDERS)),
    services: Services = Depends(get_services),
) -> OutcomeOut:
    ctx = await _context(services, principal, deal_id)
    action = SendMessage(
        deal_id=deal_id,
        rationale=f"written by user {principal.user_id}",
        channel=body.channel,
        language=body.language,
        subject=body.subject,
        body=body.body,
        proposed_by=Actor.HUMAN,
    )
    outcome = await services.orchestrator(principal.tenant_id).submit(action, ctx)
    await _audit(
        services,
        principal,
        "deal.message",
        "deal",
        str(deal_id),
        {"verdict": outcome.verdict.value},
    )
    return _outcome(outcome)


@router.post("/deals/{deal_id}/contract")
async def propose_contract(
    deal_id: UUID,
    body: ContractRequest,
    principal: Principal = Depends(require(Role.OWNER, mfa=True)),
    services: Services = Depends(get_services),
) -> OutcomeOut:
    if services.closer is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "COMPANY_LEGAL_NAME is required for contracts"
        )
    ctx = await _context(services, principal, deal_id)
    document, action = services.closer.prepare_contract(
        deal=ctx.deal,
        project=ctx.project,
        prospect=ctx.prospect,
        price=body.price,
        payment_term=body.payment_term,
    )
    await services.documents.put(
        principal.tenant_id, deal_id, action.document_ref, document.text, document.sha256
    )
    # The owner's own request (with two-factor) is the decision; guardrails still apply.
    outcome = await services.orchestrator(principal.tenant_id).submit(action, ctx)
    await _audit(
        services,
        principal,
        "deal.contract_prepared",
        "deal",
        str(deal_id),
        {"reference": action.document_ref},
    )
    return _outcome(outcome)


@router.post("/deals/{deal_id}/invoice")
async def propose_invoice(
    deal_id: UUID,
    principal: Principal = Depends(require(Role.OWNER, mfa=True)),
    services: Services = Depends(get_services),
) -> OutcomeOut:
    if services.closer is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "COMPANY_LEGAL_NAME is required for invoices")
    ctx = await _context(services, principal, deal_id)
    try:
        action = services.closer.prepare_invoice(deal=ctx.deal, project=ctx.project)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    outcome = await services.orchestrator(principal.tenant_id).submit(action, ctx)
    return _outcome(outcome)


@router.post("/deals/{deal_id}/won")
async def mark_won(
    deal_id: UUID,
    principal: Principal = Depends(require(Role.OWNER, mfa=True)),
    services: Services = Depends(get_services),
) -> OutcomeOut:
    ctx = await _context(services, principal, deal_id)
    action = ChangeStage(
        deal_id=deal_id,
        rationale="signed contract confirmed by the owner",
        to_stage=DealStage.WON,
        proposed_by=Actor.HUMAN,
    )
    outcome = await services.orchestrator(principal.tenant_id).submit(action, ctx)
    await _audit(services, principal, "deal.won", "deal", str(deal_id))
    return _outcome(outcome)


@router.post("/prospects/{prospect_id}/erase")
async def erase_prospect(
    prospect_id: UUID,
    principal: Principal = Depends(require(Role.OWNER, mfa=True)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    """GDPR erasure: stop all contact, then delete the person's data (deals and messages
    cascade). Only the keyed lookup hashes stay on the suppression list, so the person is
    never contacted again; they cannot be reversed into an address."""
    prospect = await services.prospects.get(principal.tenant_id, prospect_id)
    if prospect is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "prospect not found")
    await opt_out(services, prospect, reason="erasure request")
    await services.pool.execute(
        "delete from prospects where tenant_id = $1 and id = $2", principal.tenant_id, prospect_id
    )
    await _audit(services, principal, "prospect.erase", "prospect", str(prospect_id))
    return {"id": str(prospect_id), "status": "erased"}


# ── Approvals ───────────────────────────────────────────────────────────────


@router.get("/approvals")
async def pending_approvals(
    principal: Principal = Depends(require(*ANY)),
    services: Services = Depends(get_services),
) -> list[ApprovalOut]:
    return [
        ApprovalOut(
            id=a.id,
            deal_id=a.deal_id,
            action=a.action,
            reason_codes=list(a.reason_codes),
            created_at=a.created_at,
            expires_at=a.expires_at,
        )
        for a in await services.approvals.pending(principal.tenant_id)
    ]


@router.post("/approvals/{approval_id}/decision")
async def decide(
    approval_id: UUID,
    body: ApprovalDecision,
    principal: Principal = Depends(require(*DECIDERS, mfa=True)),
    services: Services = Depends(get_services),
) -> OutcomeOut:
    request = await services.approvals.get(approval_id)
    if request is None or request.tenant_id != principal.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "approval not found")
    ctx = await _context(services, principal, request.deal_id)
    replacement = None
    if body.replacement is not None:
        try:
            replacement = parse_proposed_action(
                {**body.replacement, "deal_id": str(request.deal_id)}, actor=Actor.HUMAN
            )
        except InvalidActionError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.message) from exc
    try:
        outcome = await services.orchestrator(principal.tenant_id).decide(
            approval_id,
            ctx,
            approve=body.approve,
            decided_by=principal.user_id,
            note=body.note,
            replacement=replacement,
        )
    except ApprovalError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from exc
    await _audit(
        services,
        principal,
        "approval.decide",
        "approval",
        str(approval_id),
        {"approve": body.approve, "edited": replacement is not None},
    )
    return _outcome(outcome)


# ── System ──────────────────────────────────────────────────────────────────


@router.get("/system")
async def system_status(
    principal: Principal = Depends(require(*ANY)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    return {
        "mode": services.settings.app_mode.value,
        "kill_switch": await services.settings_store.kill_switch(principal.tenant_id),
        "language_model": services.llm.provider_names if services.llm else [],
        "role": principal.role.value,
        "mfa": principal.mfa,
    }


@router.post("/system/kill-switch")
async def set_kill_switch(
    body: KillSwitch,
    principal: Principal = Depends(require(Role.OWNER)),
    services: Services = Depends(get_services),
) -> dict[str, Any]:
    # Stopping everything is always allowed; resuming outreach needs two-factor.
    if (
        not body.active
        and services.settings.require_mfa_for_sensitive_actions
        and not principal.mfa
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "two-factor verification is required to resume"
        )
    await services.settings_store.set_kill_switch(
        principal.tenant_id, body.active, principal.user_id
    )
    await _audit(
        services,
        principal,
        "kill_switch.on" if body.active else "kill_switch.off",
        "system",
        str(principal.tenant_id),
    )
    return {"kill_switch": body.active}


@router.post("/push-tokens", status_code=status.HTTP_201_CREATED)
async def register_push_token(
    body: PushToken,
    principal: Principal = Depends(require(*ANY)),
    services: Services = Depends(get_services),
) -> dict[str, str]:
    await services.pool.execute(
        "insert into push_tokens (token, tenant_id, user_id, platform) values ($1, $2, $3, $4) "
        "on conflict (token) do update set tenant_id = excluded.tenant_id, "
        "user_id = excluded.user_id",
        body.token,
        principal.tenant_id,
        principal.user_id,
        body.platform,
    )
    return {"status": "registered"}
