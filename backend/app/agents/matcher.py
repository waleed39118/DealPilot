"""
Matcher agent: scores a prospect against the ICP and decides qualification.

Hard rules run first and need no model call: a prospect outside the target regions or
outside the target company sizes is disqualified deterministically. Otherwise the fast
model scores the fit; the score threshold, not the model, decides qualification.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from pydantic import Field

from app.ai.llm.base import (
    UNTRUSTED_INSTRUCTIONS,
    ChatMessage,
    LLMRequest,
    ModelTier,
    Role,
    untrusted_block,
)
from app.ai.llm.router import LLMRouter, pydantic_parser
from app.ai.prompts.matcher import PROMPT_VERSION, SYSTEM_PROMPT
from app.data_sources.base import size_band
from app.domain.models import DomainModel, IdealCustomerProfile, MediumText, Prospect

DEFAULT_THRESHOLD = 60

_SYSTEM = (
    SYSTEM_PROMPT.format(
        schema=json.dumps(
            {
                "type": "object",
                "properties": {
                    "score": {"type": "integer", "minimum": 0, "maximum": 100},
                    "reasons": {"type": "array", "items": {"type": "string"}},
                    "risks": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["score", "reasons", "risks"],
            }
        )
    )
    + "\n"
    + UNTRUSTED_INSTRUCTIONS
)


class MatchAssessment(DomainModel):
    score: int = Field(ge=0, le=100)
    reasons: list[MediumText] = Field(min_length=1, max_length=5)
    risks: list[MediumText] = Field(default_factory=list, max_length=5)


@dataclass(frozen=True, slots=True)
class MatchDecision:
    qualified: bool
    score: int
    reasons: tuple[str, ...]
    risks: tuple[str, ...]
    prompt_version: str | None


def icp_text(icp: IdealCustomerProfile) -> str:
    makers = "; ".join(f"{m.title} ({m.department})" for m in icp.decision_makers)
    return "\n".join(
        [
            f"Summary: {icp.summary}",
            "Industries: " + ", ".join(icp.industries),
            "Company sizes: " + ", ".join(sorted(size.value for size in icp.company_sizes)),
            "Regions: " + ", ".join(icp.regions),
            f"Decision makers: {makers}",
            "Pain points: " + "; ".join(icp.pain_points),
            "Buying signals: " + "; ".join(icp.buying_signals),
            "Disqualifiers: " + ("; ".join(icp.disqualifiers) or "none"),
        ]
    )


def prospect_text(prospect: Prospect, *, industry: str | None, employees: int | None) -> str:
    return "\n".join(
        [
            f"Name: {prospect.full_name}",
            f"Title: {prospect.job_title or 'unknown'}",
            f"Company: {prospect.company_name}",
            f"Industry: {industry or 'unknown'}",
            f"Employees: {employees if employees is not None else 'unknown'}",
            f"Country: {prospect.country}",
        ]
    )


class Matcher:
    def __init__(self, llm: LLMRouter, *, threshold: int = DEFAULT_THRESHOLD) -> None:
        if not 0 <= threshold <= 100:
            raise ValueError("threshold must be between 0 and 100")
        self._llm = llm
        self._threshold = threshold

    async def assess(
        self,
        icp: IdealCustomerProfile,
        prospect: Prospect,
        *,
        industry: str | None = None,
        employees: int | None = None,
    ) -> MatchDecision:
        if prospect.country not in icp.regions:
            return MatchDecision(False, 0, ("outside target regions",), (), None)
        band = size_band(employees)
        if band is not None and band not in icp.company_sizes:
            return MatchDecision(False, 0, ("outside target company sizes",), (), None)

        user = (
            "Ideal customer profile:\n"
            + icp_text(icp)
            + "\n\nProspect record:\n"
            + untrusted_block(
                "prospect_record", prospect_text(prospect, industry=industry, employees=employees)
            )
        )
        result = await self._llm.complete_structured(
            LLMRequest(
                operation="prospect.match",
                system=_SYSTEM,
                messages=(ChatMessage(role=Role.USER, content=user),),
                tier=ModelTier.FAST,
                temperature=0.0,
                max_output_tokens=600,
            ),
            pydantic_parser(MatchAssessment),
        )
        assessment = result.value
        return MatchDecision(
            qualified=assessment.score >= self._threshold,
            score=assessment.score,
            reasons=tuple(assessment.reasons),
            risks=tuple(assessment.risks),
            prompt_version=PROMPT_VERSION,
        )
