"""
Voice conversation session for the Twilio ConversationRelay WebSocket.

ConversationRelay handles speech-to-text and text-to-speech; this session receives the
caller's transcribed words and returns text to speak. Deliberately narrow authority on
the phone: answer questions from the brief, collect interest, offer a follow-up in
writing. No prices, discounts, terms or commitments are given by voice — those go
through the written, guarded flow. A caller asking to stop ends the call immediately.

Messages handled: ``setup``, ``prompt`` (with ``voicePrompt``), ``interrupt``, ``dtmf``,
``error``. Replies: ``{"type": "text", "token": ..., "last": true}`` and ``{"type": "end"}``.
"""

from __future__ import annotations

from typing import Any

from app.agents.icp_analyst import render_brief
from app.agents.negotiator import is_opt_out
from app.ai.llm.base import (
    UNTRUSTED_INSTRUCTIONS,
    ChatMessage,
    LLMRequest,
    ModelTier,
    Role,
    untrusted_block,
)
from app.ai.llm.router import LLMRouter
from app.domain.models import Language, Project

MAX_TURNS = 20
_LANGUAGE_NAMES = {Language.AR: "Modern Standard Arabic", Language.EN: "English"}
_GOODBYE = {
    Language.AR: "تم تسجيل طلبك ولن نتصل بك مجدداً. شكراً لك، مع السلامة.",
    Language.EN: "Understood, we will not call you again. Thank you, goodbye.",
}
_WRAP_UP = {
    Language.AR: "شكراً لوقتك. سنرسل لك التفاصيل كتابياً. مع السلامة.",
    Language.EN: "Thank you for your time. We will send you the details in writing. Goodbye.",
}
_FALLBACK = {
    Language.AR: "عذراً، حدث خلل مؤقت. سنتواصل معك كتابياً. مع السلامة.",
    Language.EN: "Sorry, we hit a temporary problem. We will follow up in writing. Goodbye.",
}

SYSTEM_PROMPT = """\
You are a voice assistant calling on behalf of {company} about {product}.
Speak {language}, in short natural sentences (at most 2 sentences per turn).
You may only: answer questions using the product brief, ask about the caller's needs,
and offer to send details or a proposal in writing. Never state prices, discounts,
payment terms, deadlines or commitments; say a written proposal will follow.
If you do not know an answer, say a colleague will follow up in writing.
Output only the words to speak, with no formatting.
"""


class VoiceSession:
    def __init__(
        self, llm: LLMRouter, *, project: Project, company: str, language: Language
    ) -> None:
        self._llm = llm
        self._language = language if language in project.brief.languages else Language.EN
        self._system = (
            SYSTEM_PROMPT.format(
                company=company,
                product=project.brief.name,
                language=_LANGUAGE_NAMES[self._language],
            )
            + "\n"
            + UNTRUSTED_INSTRUCTIONS
        )
        self._brief = untrusted_block("project_brief", render_brief(project.brief))
        self._turns: list[ChatMessage] = []
        self.call_sid: str | None = None
        self.opted_out = False
        self.ended = False

    @property
    def transcript(self) -> tuple[ChatMessage, ...]:
        return tuple(self._turns)

    async def handle(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        if self.ended:
            return []
        kind = message.get("type")
        if kind == "setup":
            self.call_sid = str(message.get("callSid") or "") or None
            return []
        if kind != "prompt":
            return []  # interrupt / dtmf / error: nothing to say
        words = str(message.get("voicePrompt") or "").strip()
        if not words:
            return []
        if is_opt_out(words):
            self.opted_out = True
            return self._say_and_end(_GOODBYE[self._language])
        self._turns.append(
            ChatMessage(role=Role.USER, content=untrusted_block("caller", words, max_chars=2000))
        )
        if len(self._turns) >= MAX_TURNS * 2:
            return self._say_and_end(_WRAP_UP[self._language])
        try:
            response = await self._llm.complete(
                LLMRequest(
                    operation="voice.turn",
                    system=self._system + "\nProduct brief:\n" + self._brief,
                    messages=tuple(self._turns),
                    tier=ModelTier.FAST,
                    temperature=0.4,
                    max_output_tokens=200,
                )
            )
        except Exception:
            return self._say_and_end(_FALLBACK[self._language])
        reply = " ".join(response.text.split())[:600] or _WRAP_UP[self._language]
        self._turns.append(ChatMessage(role=Role.ASSISTANT, content=reply))
        return [{"type": "text", "token": reply, "last": True}]

    def _say_and_end(self, text: str) -> list[dict[str, Any]]:
        self.ended = True
        return [{"type": "text", "token": text, "last": True}, {"type": "end"}]
