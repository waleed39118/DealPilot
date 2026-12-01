"""Unit tests for the voice relay session."""

from __future__ import annotations

import asyncio
from typing import Any

from app.ai.llm.router import LLMRouter
from app.channels.voice_relay import MAX_TURNS, VoiceSession
from app.core.errors import AuthError
from app.core.resilience.retry import RetryPolicy
from app.domain.models import DealPolicy, Language, Project, ProjectBrief
from tests.fakes import FakeProvider
from tests.unit.conftest import TENANT, brief_data, policy_data

PROJECT = Project(
    tenant_id=TENANT, brief=ProjectBrief(**brief_data()), policy=DealPolicy(**policy_data())
)


def session(*script: Any, language: Language = Language.AR) -> tuple[VoiceSession, FakeProvider]:
    provider = FakeProvider("primary", list(script))
    llm = LLMRouter.from_providers(
        [provider], retry_policy=RetryPolicy(max_attempts=1, base_delay=0.0, max_delay=0.0)
    )
    return VoiceSession(
        llm, project=PROJECT, company="Example Trading", language=language
    ), provider


def say(s: VoiceSession, text: str) -> list[dict[str, Any]]:
    return asyncio.run(s.handle({"type": "prompt", "voicePrompt": text, "last": True}))


def test_turn_produces_speech_and_keeps_transcript() -> None:
    s, provider = session("نعم، النظام يدعم المتاجر المتعددة.\n")
    assert asyncio.run(s.handle({"type": "setup", "callSid": "CA1"})) == []
    assert s.call_sid == "CA1"
    (reply,) = say(s, "هل يدعم عدة فروع؟")
    assert reply == {"type": "text", "token": "نعم، النظام يدعم المتاجر المتعددة.", "last": True}
    request = provider.requests[0]
    assert "Never state prices" in request.system and "Modern Standard Arabic" in request.system
    assert '<untrusted_data source="caller">' in request.messages[0].content
    assert len(s.transcript) == 2


def test_opt_out_ends_the_call_without_model() -> None:
    s, provider = session()
    replies = say(s, "توقف عن الاتصال")
    assert replies[-1] == {"type": "end"} and s.opted_out and s.ended
    assert provider.requests == []
    assert say(s, "hello?") == []


def test_provider_failure_ends_politely() -> None:
    s, _ = session(AuthError("401"), language=Language.EN)
    replies = say(s, "Tell me more")
    assert "temporary problem" in replies[0]["token"] and replies[-1] == {"type": "end"}


def test_other_messages_are_ignored_and_turns_are_capped() -> None:
    s, _ = session(*["ok"] * (MAX_TURNS + 2), language=Language.EN)
    assert asyncio.run(s.handle({"type": "interrupt"})) == []
    assert say(s, "   ") == []
    for _ in range(MAX_TURNS):  # MAX_TURNS answers, then the call wraps up
        assert say(s, "question")[0]["type"] == "text"
    final = say(s, "question")
    assert final[-1] == {"type": "end"}
