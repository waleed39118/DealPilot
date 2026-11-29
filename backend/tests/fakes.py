"""Shared test doubles."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.ai.llm.base import LLMRequest, LLMResponse, LLMUsage, StopReason


@dataclass
class FakeProvider:
    """Language-model provider that returns scripted answers or raises scripted errors."""

    name: str
    script: list[Any] = field(default_factory=list)
    requests: list[LLMRequest] = field(default_factory=list)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        item = self.script.pop(0) if self.script else "{}"
        if isinstance(item, BaseException):
            raise item
        text, stop = item if isinstance(item, tuple) else (item, StopReason.COMPLETE)
        return LLMResponse(
            text=text,
            provider=self.name,
            model=f"{self.name}-model",
            stop_reason=stop,
            usage=LLMUsage(input_tokens=10, output_tokens=5),
        )

    async def check(self) -> None:
        return None
