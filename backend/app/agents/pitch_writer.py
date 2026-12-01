"""
Pitch writer agent: first, hyper-personalised outreach message for one prospect.

Output is validated beyond the schema: per-channel length limits, a subject for email,
no leftover template placeholders and none of the brief's forbidden claims. A failing
draft is regenerated with feedback. The result is a ``SendMessage`` proposal; it still
passes the guardrails (and, by default, the owner's approval) before anything is sent.
"""

from __future__ import annotations

import json
import re
from uuid import UUID

from pydantic import Field

from app.agents.icp_analyst import render_brief
from app.agents.matcher import icp_text
from app.ai.llm.base import (
    UNTRUSTED_INSTRUCTIONS,
    ChatMessage,
    LLMRequest,
    ModelTier,
    Role,
    StructuredOutputError,
    untrusted_block,
)
from app.ai.llm.router import LLMRouter, pydantic_parser
from app.ai.prompts.pitch_writer import LENGTH_RULES, PROMPT_VERSION, SYSTEM_PROMPT
from app.domain.actions import SendMessage
from app.domain.models import (
    Channel,
    DomainModel,
    IdealCustomerProfile,
    Language,
    Project,
    Prospect,
    ShortText,
)

MAX_BODY_CHARS = {Channel.EMAIL: 1800, Channel.WHATSAPP: 700, Channel.FAX: 2400}
_LANGUAGE_NAMES = {Language.AR: "Modern Standard Arabic", Language.EN: "English"}
_PLACEHOLDER_RE = re.compile(r"\[[A-Za-z _]{2,30}\]|\{\{.*?\}\}|<[A-Z_]{3,}>")


class PitchDraft(DomainModel):
    subject: ShortText | None = None
    body: str = Field(min_length=20, max_length=4000)


def _schema() -> str:
    return json.dumps(
        {
            "type": "object",
            "properties": {"subject": {"type": ["string", "null"]}, "body": {"type": "string"}},
            "required": ["subject", "body"],
        }
    )


class PitchWriter:
    def __init__(self, llm: LLMRouter) -> None:
        self._llm = llm

    async def write(
        self,
        *,
        deal_id: UUID,
        project: Project,
        icp: IdealCustomerProfile,
        prospect: Prospect,
        channel: Channel,
    ) -> SendMessage:
        if channel is Channel.VOICE:
            raise ValueError("voice outreach uses a call script, not a written pitch")
        language = (
            prospect.language
            if prospect.language in project.brief.languages
            else next(iter(sorted(project.brief.languages)))
        )
        system = (
            SYSTEM_PROMPT.format(
                length_rule=LENGTH_RULES[channel.value],
                language_name=_LANGUAGE_NAMES[language],
                schema=_schema(),
            )
            + "\n"
            + UNTRUSTED_INSTRUCTIONS
        )
        user = "\n\n".join(
            [
                "Product brief:\n" + untrusted_block("project_brief", render_brief(project.brief)),
                "Ideal customer profile:\n" + icp_text(icp),
                "Prospect:\n"
                + untrusted_block(
                    "prospect_record",
                    f"Name: {prospect.full_name}\nTitle: {prospect.job_title or 'unknown'}\n"
                    f"Company: {prospect.company_name}\nCountry: {prospect.country}",
                ),
                f"Channel: {channel.value}",
            ]
        )
        parse = self._parser(project, channel)
        result = await self._llm.complete_structured(
            LLMRequest(
                operation="pitch.write",
                system=system,
                messages=(ChatMessage(role=Role.USER, content=user),),
                tier=ModelTier.QUALITY,
                temperature=0.6,
                max_output_tokens=1200,
            ),
            parse,
        )
        draft = result.value
        return SendMessage(
            deal_id=deal_id,
            rationale=f"first outreach ({PROMPT_VERSION})",
            channel=channel,
            language=language,
            subject=draft.subject if channel is not Channel.WHATSAPP else None,
            body=draft.body,
            is_first_contact=True,
        )

    @staticmethod
    def _parser(project: Project, channel: Channel):  # type: ignore[no-untyped-def]
        base = pydantic_parser(PitchDraft)
        forbidden = [claim.lower() for claim in project.brief.forbidden_claims]

        def parse(text: str) -> PitchDraft:
            draft = base(text)
            if len(draft.body) > MAX_BODY_CHARS[channel]:
                raise StructuredOutputError(
                    f"body is too long for {channel.value} ({len(draft.body)} characters)"
                )
            if channel in (Channel.EMAIL, Channel.FAX) and not draft.subject:
                raise StructuredOutputError(f"a subject is required for {channel.value}")
            if _PLACEHOLDER_RE.search(draft.body) or (
                draft.subject and _PLACEHOLDER_RE.search(draft.subject)
            ):
                raise StructuredOutputError("the message contains template placeholders")
            lowered = draft.body.lower()
            if any(claim in lowered for claim in forbidden):
                raise StructuredOutputError("the message uses a forbidden claim")
            return draft

        return parse
