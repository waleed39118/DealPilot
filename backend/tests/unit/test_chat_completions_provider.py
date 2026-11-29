"""Unit tests for the chat-completions adapter and the router factory (no network)."""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.ai.llm.base import ChatMessage, LLMRequest, ModelTier, Role, StopReason
from app.ai.llm.chat_completions_provider import ChatCompletionsProvider, validate_base_url
from app.ai.llm.factory import LLMNotConfiguredError, build_llm_router, build_providers
from app.core.config import Settings
from app.core.errors import (
    AuthError,
    NetworkError,
    PermanentError,
    RateLimitedError,
    TimeoutExceededError,
    TransientError,
)

API_KEY = "sk-test-0123456789"


def request(**overrides: Any) -> LLMRequest:
    data: dict[str, Any] = {
        "operation": "pitch.write",
        "system": "You write pitches.",
        "messages": (ChatMessage(role=Role.USER, content="Hello"),),
    }
    data.update(overrides)
    return LLMRequest(**data)


def provider(
    handler: Callable[[httpx.Request], httpx.Response], **kwargs: Any
) -> ChatCompletionsProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    options: dict[str, Any] = {
        "name": "primary",
        "base_url": "https://llm.example.com/v1/",
        "api_key": API_KEY,
        "model": "quality-model",
        "fast_model": "fast-model",
        "client": client,
    }
    options.update(kwargs)
    return ChatCompletionsProvider(**options)


def completion(content: str | None = "Hi", finish: str = "stop", **message: Any) -> dict[str, Any]:
    return {
        "model": "quality-model-2026",
        "choices": [{"message": {"content": content, **message}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
    }


def run(p: ChatCompletionsProvider, req: LLMRequest | None = None) -> Any:
    return asyncio.run(p.complete(req or request()))


# ── Request shape ───────────────────────────────────────────────────────────


def test_request_payload_and_headers() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=completion())

    response = run(provider(handler), request(json_output=True, tier=ModelTier.FAST))
    assert seen["url"] == "https://llm.example.com/v1/chat/completions"
    assert seen["auth"] == f"Bearer {API_KEY}"
    body = seen["body"]
    assert body["model"] == "fast-model"
    assert body["messages"][0] == {"role": "system", "content": "You write pitches."}
    assert body["messages"][1] == {"role": "user", "content": "Hello"}
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 2048
    assert response.text == "Hi"
    assert response.model == "quality-model-2026"
    assert response.usage.input_tokens == 12
    assert response.stop_reason is StopReason.COMPLETE


def test_json_mode_and_token_param_are_configurable() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(200, json=completion())

    p = provider(handler, supports_json_mode=False, max_tokens_param="max_completion_tokens")
    run(p, request(json_output=True))
    assert "response_format" not in seen
    assert seen["max_completion_tokens"] == 2048
    assert seen["model"] == "quality-model"


# ── Response mapping ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "stop", "text"),
    [
        (completion("cut", "length"), StopReason.MAX_TOKENS, "cut"),
        (completion(None, "content_filter"), StopReason.REFUSED, ""),
        (completion(None, "stop", refusal="I can't help"), StopReason.REFUSED, "I can't help"),
        (completion("x", "tool_calls"), StopReason.OTHER, "x"),
    ],
)
def test_finish_reasons(body: dict[str, Any], stop: StopReason, text: str) -> None:
    response = run(provider(lambda _: httpx.Response(200, json=body)))
    assert response.stop_reason is stop
    assert response.text == text


@pytest.mark.parametrize("body", [{}, {"choices": []}, {"choices": [None]}, [1, 2]])
def test_malformed_response(body: Any) -> None:
    with pytest.raises(TransientError, match="unexpected response shape"):
        run(provider(lambda _: httpx.Response(200, json=body)))


def test_non_json_response() -> None:
    with pytest.raises(TransientError, match="non-JSON"):
        run(provider(lambda _: httpx.Response(200, text="<html>gateway</html>")))


# ── Error mapping ───────────────────────────────────────────────────────────


def test_http_errors_are_classified_and_never_leak_the_key() -> None:
    def unauthorized(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": f"Invalid key {API_KEY}"}})

    with pytest.raises(AuthError) as exc_info:
        run(provider(unauthorized))
    assert API_KEY not in str(exc_info.value)
    assert "[redacted]" in str(exc_info.value)

    def throttled(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "7"}, json={"error": "slow down"})

    with pytest.raises(RateLimitedError) as limited:
        run(provider(throttled))
    assert limited.value.retry_after == 7

    with pytest.raises(TransientError):
        run(provider(lambda _: httpx.Response(503, text="unavailable")))
    with pytest.raises(PermanentError):
        run(provider(lambda _: httpx.Response(400, json={"error": {"type": "invalid_request"}})))


@pytest.mark.parametrize(
    ("exc", "expected", "ambiguous"),
    [
        (httpx.ConnectError("refused"), NetworkError, False),
        (httpx.ConnectTimeout("slow connect"), TimeoutExceededError, False),
        (httpx.ReadTimeout("slow read"), TimeoutExceededError, True),
        (httpx.RemoteProtocolError("dropped"), NetworkError, True),
    ],
)
def test_transport_errors(exc: Exception, expected: type, ambiguous: bool) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise exc

    with pytest.raises(expected) as exc_info:
        run(provider(handler))
    assert exc_info.value.may_have_succeeded is ambiguous
    assert exc_info.value.provider == "primary"


def test_health_check() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url).endswith("/models")
        return httpx.Response(200, json={"data": []})

    asyncio.run(provider(handler).check())


# ── Construction & safety ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://api.example.com/v1", True),
        ("http://localhost:11434/v1", True),
        ("http://127.0.0.1:8000/v1", True),
        ("http://api.example.com/v1", False),
        ("ftp://api.example.com", False),
        ("api.example.com", False),
    ],
)
def test_base_url_validation(url: str, ok: bool) -> None:
    if ok:
        assert validate_base_url(url) == url
    else:
        with pytest.raises(ValueError):
            validate_base_url(url)


def test_constructor_requires_key_and_hides_it() -> None:
    with pytest.raises(ValueError, match="API key"):
        provider(lambda _: httpx.Response(200), api_key="")
    p = provider(lambda _: httpx.Response(200))
    assert API_KEY not in repr(p)


# ── Factory ─────────────────────────────────────────────────────────────────


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "master_encryption_key": base64.b64encode(secrets.token_bytes(32)).decode(),
        "llm_primary_provider": "main",
        "llm_primary_base_url": "https://main.example.com/v1",
        "llm_primary_api_key": "main-key",
        "llm_primary_model": "main-model",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_factory_builds_primary_and_optional_fallback() -> None:
    assert [p.name for p in build_providers(settings())] == ["main"]
    both = settings(
        llm_fallback_provider="backup",
        llm_fallback_base_url="https://backup.example.com/v1",
        llm_fallback_api_key="backup-key",
        llm_fallback_model="backup-model",
    )
    assert build_llm_router(both).provider_names == ("main", "backup")


def test_factory_requires_primary() -> None:
    with pytest.raises(LLMNotConfiguredError):
        build_providers(settings(llm_primary_api_key=""))
