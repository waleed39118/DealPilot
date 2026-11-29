"""
Build the language-model router from configuration.

The primary provider is mandatory; the fallback is optional but strongly recommended
(``LLM_FALLBACK_*``), ideally from a different company so one outage cannot stop both.
"""

from __future__ import annotations

from app.ai.llm.base import LLMProvider
from app.ai.llm.chat_completions_provider import ChatCompletionsProvider
from app.ai.llm.router import LLMRouter, UsageCallback
from app.core.config import Settings
from app.core.errors import PermanentError
from app.core.resilience.fallback import FallbackCallback


class LLMNotConfiguredError(PermanentError):
    """The primary language-model provider settings are incomplete."""


def build_providers(settings: Settings) -> list[LLMProvider]:
    if not (
        settings.llm_primary_base_url
        and settings.llm_primary_model
        and settings.llm_primary_api_key is not None
    ):
        raise LLMNotConfiguredError(
            "LLM_PRIMARY_BASE_URL, LLM_PRIMARY_API_KEY and LLM_PRIMARY_MODEL are required"
        )
    providers: list[LLMProvider] = [
        ChatCompletionsProvider(
            name=settings.llm_primary_provider or "primary",
            base_url=settings.llm_primary_base_url,
            api_key=settings.llm_primary_api_key.get_secret_value(),
            model=settings.llm_primary_model,
            fast_model=settings.llm_primary_fast_model or None,
        )
    ]
    if (
        settings.llm_fallback_base_url
        and settings.llm_fallback_model
        and settings.llm_fallback_api_key is not None
    ):
        providers.append(
            ChatCompletionsProvider(
                name=settings.llm_fallback_provider or "fallback",
                base_url=settings.llm_fallback_base_url,
                api_key=settings.llm_fallback_api_key.get_secret_value(),
                model=settings.llm_fallback_model,
                fast_model=settings.llm_fallback_fast_model or None,
            )
        )
    return providers


def build_llm_router(
    settings: Settings,
    *,
    on_fallback: FallbackCallback | None = None,
    on_usage: UsageCallback | None = None,
) -> LLMRouter:
    return LLMRouter.from_providers(
        build_providers(settings), on_fallback=on_fallback, on_usage=on_usage
    )
