"""
ICP analyst agent: product brief → ideal customer profile.

The model returns only ``IcpContent``; identity, tenant, provenance and timestamps are
assigned here, never accepted from model output. The result is published to the live
activity feed; a low-confidence profile is flagged so the owner can enrich the brief
before prospecting starts.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from app.ai.llm.base import (
    UNTRUSTED_INSTRUCTIONS,
    ChatMessage,
    LLMRequest,
    ModelTier,
    Role,
    untrusted_block,
)
from app.ai.llm.router import LLMRouter, pydantic_parser
from app.ai.prompts.icp_analyst import PROMPT_VERSION, SYSTEM_PROMPT, USER_PROMPT
from app.domain.models import IcpContent, IdealCustomerProfile, Project, ProjectBrief
from app.telemetry.events import ActivityEvent, EventBus, EventType, Severity

LOW_CONFIDENCE_THRESHOLD = 0.5

_SYSTEM = (
    SYSTEM_PROMPT.format(schema=json.dumps(IcpContent.model_json_schema(), ensure_ascii=False))
    + "\n"
    + UNTRUSTED_INSTRUCTIONS
)


def render_brief(brief: ProjectBrief) -> str:
    """Plain-text rendering of the brief for the prompt (deterministic order)."""
    lines = [
        f"Product: {brief.name}",
        f"Summary: {brief.summary}",
        f"Unique value proposition: {brief.unique_value_proposition}",
        "Target segments: " + "; ".join(brief.target_segments),
        "Languages: " + ", ".join(sorted(language.value for language in brief.languages)),
    ]
    if brief.proof_points:
        lines.append("Proof points: " + "; ".join(brief.proof_points))
    lines.append("FAQ:")
    lines.extend(f"- Q: {faq.question} A: {faq.answer}" for faq in brief.faqs)
    lines.append("Expected objections:")
    lines.extend(
        f"- {item.objection} -> approved response: {item.approved_response}"
        for item in brief.expected_objections
    )
    if brief.forbidden_claims:
        lines.append("Claims that must never be made: " + "; ".join(brief.forbidden_claims))
    return "\n".join(lines)


class IcpAnalyst:
    def __init__(self, llm: LLMRouter, bus: EventBus) -> None:
        self._llm = llm
        self._bus = bus

    def build_request(self, project: Project, *, target_regions: Sequence[str] = ()) -> LLMRequest:
        hint = (
            "The owner wants to focus on these countries (ISO codes): "
            + ", ".join(code.upper() for code in target_regions)
            if target_regions
            else ""
        )
        user = USER_PROMPT.format(
            regions_hint=hint,
            brief=untrusted_block("project_brief", render_brief(project.brief)),
        )
        return LLMRequest(
            operation="icp.analyze",
            system=_SYSTEM,
            messages=(ChatMessage(role=Role.USER, content=user),),
            tier=ModelTier.QUALITY,
            temperature=0.2,
            max_output_tokens=2500,
            json_output=True,
        )

    async def analyze(
        self, project: Project, *, target_regions: Sequence[str] = ()
    ) -> IdealCustomerProfile:
        result = await self._llm.complete_structured(
            self.build_request(project, target_regions=target_regions),
            pydantic_parser(IcpContent),
        )
        content = result.value
        profile = IdealCustomerProfile(
            **content.model_dump(),
            tenant_id=project.tenant_id,
            project_id=project.id,
            prompt_version=PROMPT_VERSION,
            source_provider=result.response.provider,
            source_model=result.response.model,
        )
        await self._publish(project, profile)
        return profile

    async def _publish(self, project: Project, profile: IdealCustomerProfile) -> None:
        low = profile.confidence < LOW_CONFIDENCE_THRESHOLD
        await self._bus.publish(
            ActivityEvent(
                tenant_id=project.tenant_id,
                project_id=project.id,
                type=EventType.PROJECT_ANALYZED,
                severity=Severity.WARNING if low else Severity.SUCCESS,
                code="project.icp_low_confidence" if low else "project.icp_ready",
                summary=(
                    f"Ideal customer profile ready for '{project.brief.name}'"
                    + (" (low confidence: enrich the project brief)" if low else "")
                )[:500],
                params={
                    "project": project.brief.name[:200],
                    "industries": len(profile.industries),
                    "regions": ",".join(profile.regions)[:500],
                    "decision_makers": len(profile.decision_makers),
                    "confidence": round(profile.confidence, 2),
                    "assumptions": len(profile.assumptions),
                },
                push=low,
            )
        )
