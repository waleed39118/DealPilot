"""
Negotiator agent: proposes the next actions after a customer message.

Safety layers:
* Opt-out requests are detected deterministically (Arabic and English) and answered with
  an opt-out stage change without calling the model.
* The customer's text and the conversation are wrapped as untrusted data.
* The model may only propose allowed action kinds; deal id, channel, language, currency
  and author are injected by the server, never taken from model output.
* Every proposal still goes through the guardrails: the model's "authority" is advisory.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from app.agents.icp_analyst import render_brief
from app.ai.llm.base import (
    UNTRUSTED_INSTRUCTIONS,
    ChatMessage,
    LLMRequest,
    ModelTier,
    Role,
    StructuredOutputError,
    untrusted_block,
)
from app.ai.llm.router import LLMRouter
from app.ai.prompts.negotiator import PROMPT_VERSION, SYSTEM_PROMPT
from app.domain.actions import ChangeStage, ProposedAction, parse_proposed_action
from app.domain.deal_state import DealStage
from app.domain.models import Channel, Deal, Language, Project, Prospect
from app.domain.workflow import ConversationMessage, MessageDirection

ALLOWED_KINDS = frozenset(
    {"send_message", "offer_price", "schedule_call", "escalate_to_human", "change_stage"}
)
MAX_ACTIONS = 3
HISTORY_LIMIT = 12

_OPT_OUT_RE = re.compile(
    r"^\s*(stop|unsubscribe|remove me|opt[\s-]?out|الغاء|إلغاء|ايقاف|إيقاف|توقف|"
    r"لا تراسلني|لا تتواصل)\b",
    re.IGNORECASE,
)
_LANGUAGE_NAMES = {Language.AR: "Modern Standard Arabic", Language.EN: "English"}


def is_opt_out(text: str) -> bool:
    return bool(_OPT_OUT_RE.search(text.strip()))


class Negotiator:
    def __init__(self, llm: LLMRouter) -> None:
        self._llm = llm

    async def respond(
        self,
        *,
        project: Project,
        deal: Deal,
        prospect: Prospect,
        inbound: ConversationMessage,
        history: Sequence[ConversationMessage] = (),
    ) -> list[ProposedAction]:
        if inbound.direction is not MessageDirection.INBOUND or inbound.deal_id != deal.id:
            raise ValueError("respond() needs an inbound message of this deal")
        if is_opt_out(inbound.body):
            return [
                ChangeStage(
                    deal_id=deal.id,
                    rationale="customer asked to stop being contacted",
                    to_stage=DealStage.OPTED_OUT,
                )
            ]

        language = (
            prospect.language
            if prospect.language in project.brief.languages
            else sorted(project.brief.languages)[0]
        )
        reply_channel = inbound.channel if inbound.channel is not Channel.VOICE else Channel.EMAIL
        system = (
            SYSTEM_PROMPT.format(
                list_price=project.policy.list_price,
                lowest_price=project.policy.lowest_auto_price,
                currency=project.policy.currency,
                payment_terms=", ".join(
                    sorted(t.value for t in project.policy.allowed_payment_terms)
                ),
                language_name=_LANGUAGE_NAMES[language],
            )
            + "\n"
            + UNTRUSTED_INSTRUCTIONS
        )
        transcript = "\n".join(
            f"[{m.direction.value}] {m.body}" for m in list(history)[-HISTORY_LIMIT:]
        )
        user = "\n\n".join(
            [
                "Product brief:\n" + untrusted_block("project_brief", render_brief(project.brief)),
                f"Deal stage: {deal.stage.value}. Customer: {prospect.full_name}, "
                f"{prospect.job_title or 'unknown title'} at {prospect.company_name}.",
                "Conversation so far:\n" + untrusted_block("conversation", transcript or "(none)"),
                "New customer message:\n" + untrusted_block("customer_message", inbound.body),
            ]
        )
        parse = self._parser(deal, reply_channel, language, project.policy.currency)
        result = await self._llm.complete_structured(
            LLMRequest(
                operation="deal.negotiate",
                system=system,
                messages=(ChatMessage(role=Role.USER, content=user),),
                tier=ModelTier.QUALITY,
                temperature=0.3,
                max_output_tokens=1200,
            ),
            parse,
        )
        return result.value

    @staticmethod
    def _parser(
        deal: Deal, channel: Channel, language: Language, currency: str
    ) -> Callable[[str], list[ProposedAction]]:
        def parse(text: str) -> list[ProposedAction]:
            data: Any = json.loads(text)
            actions = data.get("actions") if isinstance(data, dict) else None
            if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_ACTIONS:
                raise StructuredOutputError(f'"actions" must be a list of 1 to {MAX_ACTIONS} items')
            parsed: list[ProposedAction] = []
            for raw in actions:
                if not isinstance(raw, dict) or raw.get("kind") not in ALLOWED_KINDS:
                    raise StructuredOutputError("an action has a missing or disallowed kind")
                if "deal_id" in raw and str(raw["deal_id"]) != str(deal.id):
                    raise StructuredOutputError("an action targets a different deal")
                item = {**raw, "deal_id": str(deal.id)}
                if item["kind"] == "send_message":
                    item.update(channel=channel.value, language=language.value)
                    if channel is not Channel.EMAIL:
                        item["subject"] = None
                if item["kind"] == "offer_price":
                    item["currency"] = currency
                item["rationale"] = f"{item.get('rationale') or 'negotiation'} ({PROMPT_VERSION})"[
                    :2000
                ]
                parsed.append(parse_proposed_action(item))
            return parsed

        return parse
