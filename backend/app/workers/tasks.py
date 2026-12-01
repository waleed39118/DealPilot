"""
Job handlers. Each handler reloads current facts from the database (never trusts the
job payload for anything but ids) and goes through the agents and the orchestrator.

Kinds:
* ``project.analyze``  — brief → ICP, then queues prospecting.
* ``project.prospect`` — ICP → prospects → deals, matched and qualified; queues pitches.
* ``deal.pitch``       — first message for a qualified deal (→ guardrails/approval).
* ``deal.inbound``     — customer replied: engage the deal, negotiate the next actions.
* ``action.run``       — a deferred action whose time has come (keeps its approval).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app.agents.channel_selector import select_channel
from app.core.errors import PermanentError
from app.db.repositories import Job
from app.domain.actions import PROPOSED_ACTION_ADAPTER
from app.domain.deal_state import Actor, DealStage, transition
from app.domain.models import Deal, ProjectStatus
from app.domain.workflow import MessageDirection
from app.services import Services

logger = logging.getLogger(__name__)

Handler = Callable[[Services, Job], Awaitable[None]]


def _uuid(payload: dict[str, Any], key: str) -> UUID:
    try:
        return UUID(str(payload[key]))
    except (KeyError, ValueError) as exc:
        raise PermanentError(f"job payload is missing a valid '{key}'") from exc


def _tenant(job: Job) -> UUID:
    if job.tenant_id is None:
        raise PermanentError("job has no tenant")
    return job.tenant_id


def _require(component: Any, name: str) -> Any:
    if component is None:
        raise PermanentError(f"{name} is not configured (language model or company settings)")
    return component


async def analyze_project(services: Services, job: Job) -> None:
    tenant = _tenant(job)
    project = await services.projects.get(tenant, _uuid(job.payload, "project_id"))
    if project is None or project.status is not ProjectStatus.ACTIVE:
        return
    analyst = _require(services.icp_analyst, "the ICP analyst")
    icp = await analyst.analyze(project, target_regions=job.payload.get("regions") or ())
    await services.icps.save(icp)
    await services.jobs.enqueue(
        "project.prospect",
        {"project_id": str(project.id)},
        tenant_id=tenant,
        dedupe_key=f"prospect:{icp.id}",
    )


async def prospect_project(services: Services, job: Job) -> None:
    tenant = _tenant(job)
    project_id = _uuid(job.payload, "project_id")
    project = await services.projects.get(tenant, project_id)
    icp = await services.icps.latest(tenant, project_id)
    if project is None or icp is None or project.status is not ProjectStatus.ACTIVE:
        return
    matcher = _require(services.matcher, "the matcher")
    result = await services.prospector.find(icp, limit=int(job.payload.get("limit", 25)))
    for prospect in result.prospects:
        if not await services.prospects.create(prospect):
            continue
        deal = Deal(tenant_id=tenant, project_id=project.id, prospect_id=prospect.id)
        researched, first = transition(
            deal,
            DealStage.RESEARCHED,
            actor=Actor.SYSTEM,
            reason=f"found via {prospect.data_source}",
        )
        origin = result.sources.get(prospect.id)
        decision = await matcher.assess(
            icp,
            prospect,
            industry=origin.industry if origin else None,
            employees=origin.employees if origin else None,
        )
        target = DealStage.QUALIFIED if decision.qualified else DealStage.DISQUALIFIED
        final, second = transition(
            researched,
            target,
            actor=Actor.AGENT,
            reason=f"match score {decision.score}: {'; '.join(decision.reasons)[:300]}",
        )
        if not await services.deals.create(final, match_score=decision.score):
            continue
        await services.deals.record_transition(first)
        await services.deals.record_transition(second)
        if decision.qualified:
            await services.jobs.enqueue(
                "deal.pitch",
                {"deal_id": str(final.id)},
                tenant_id=tenant,
                dedupe_key=f"pitch:{final.id}",
            )


async def pitch_deal(services: Services, job: Job) -> None:
    tenant = _tenant(job)
    ctx = await services.contexts.load(tenant, _uuid(job.payload, "deal_id"))
    if ctx is None or ctx.deal.stage is not DealStage.QUALIFIED:
        return
    icp = await services.icps.latest(tenant, ctx.project.id)
    if icp is None:
        raise PermanentError("no ideal customer profile for this project")
    choice = select_channel(
        prospect=ctx.prospect,
        deal=ctx.deal,
        consents=ctx.consents,
        is_suppressed=ctx.is_suppressed,
        sandbox=services.sandbox,
        at=services.clock(),
    )
    if choice.channel is None:
        logger.info("deal %s: %s", ctx.deal.id, choice.reason)
        return
    writer = _require(services.pitch_writer, "the pitch writer")
    action = await writer.write(
        deal_id=ctx.deal.id,
        project=ctx.project,
        icp=icp,
        prospect=ctx.prospect,
        channel=choice.channel,
    )
    await services.orchestrator(tenant).submit(action, ctx)


async def handle_inbound(services: Services, job: Job) -> None:
    tenant = _tenant(job)
    deal_id = _uuid(job.payload, "deal_id")
    ctx = await services.contexts.load(tenant, deal_id)
    if ctx is None:
        return
    orchestrator = services.orchestrator(tenant)
    await orchestrator.record_inbound(ctx)
    ctx = await services.contexts.load(tenant, deal_id)
    if ctx is None or ctx.deal.stage in (DealStage.HUMAN_TAKEOVER, DealStage.OPTED_OUT):
        return  # a person is handling it, or the customer left
    history = await services.conversations.history(tenant, deal_id, limit=20)
    inbound = next((m for m in reversed(history) if m.direction is MessageDirection.INBOUND), None)
    if inbound is None:
        return
    negotiator = _require(services.negotiator, "the negotiator")
    actions = await negotiator.respond(
        project=ctx.project,
        deal=ctx.deal,
        prospect=ctx.prospect,
        inbound=inbound,
        history=[message for message in history if message.id != inbound.id],
    )
    for action in actions:
        current = await services.contexts.load(tenant, deal_id)
        if current is None:
            return
        await orchestrator.submit(action, current)


async def run_action(services: Services, job: Job) -> None:
    tenant = _tenant(job)
    ctx = await services.contexts.load(tenant, _uuid(job.payload, "deal_id"))
    if ctx is None:
        return
    action = PROPOSED_ACTION_ADAPTER.validate_python(job.payload["action"])
    approval = None
    if job.payload.get("approval_id"):
        approval = await services.approvals.get(_uuid(job.payload, "approval_id"))
    await services.orchestrator(tenant).submit(action, ctx, approval=approval)


HANDLERS: dict[str, Handler] = {
    "project.analyze": analyze_project,
    "project.prospect": prospect_project,
    "deal.pitch": pitch_deal,
    "deal.inbound": handle_inbound,
    "action.run": run_action,
}
