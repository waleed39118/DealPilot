"""
Adapter for the widely supported "chat completions" HTTP interface.

Many language-model vendors (and self-hosted servers) expose this same interface, so one
adapter serves both the primary and the fallback provider: each is configured with its
own base URL, API key and model names. No vendor SDK is used; requests are plain HTTPS.

Mapping
-------
* ``POST {base_url}/chat/completions`` with the system prompt as the first message.
* ``finish_reason``: ``stop`` → COMPLETE, ``length`` → MAX_TOKENS,
  ``content_filter`` (or a ``refusal`` field) → REFUSED, anything else → OTHER.
* Transport and HTTP failures become unified errors (``app.core.errors``), so the router's
  retries, circuit breakers, fallback and incident reporting apply unchanged.

Security: the API key is sent only in the ``Authorization`` header, never logged, and
never included in error messages. Base URLs must use HTTPS, except a local server on
``localhost`` / ``127.0.0.1`` for development.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.ai.llm.base import LLMRequest, LLMResponse, LLMUsage, ModelTier, StopReason
from app.core.errors import DealPilotError, TransientError
from app.core.http import default_client, send_json, validate_base_url

__all__ = ["ChatCompletionsProvider", "validate_base_url"]

_FINISH_REASONS = {
    "stop": StopReason.COMPLETE,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSED,
}


class ChatCompletionsProvider:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        fast_model: str | None = None,
        supports_json_mode: bool = True,
        max_tokens_param: str = "max_tokens",
        timeout_seconds: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not name or not model:
            raise ValueError("provider name and model are required")
        if not api_key:
            raise ValueError(f"API key for provider '{name}' is missing")
        self.name = name
        self._base_url = validate_base_url(base_url)
        self._api_key = api_key
        self._models = {ModelTier.QUALITY: model, ModelTier.FAST: fast_model or model}
        self._supports_json_mode = supports_json_mode
        self._max_tokens_param = max_tokens_param
        self._owns_client = client is None
        self._client = client or default_client(timeout_seconds)

    def __repr__(self) -> str:
        return f"ChatCompletionsProvider(name={self.name!r}, base_url={self._base_url!r})"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ── LLMProvider protocol ────────────────────────────────────────────────
    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = self._models[request.tier]
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": request.system},
                *({"role": m.role.value, "content": m.content} for m in request.messages),
            ],
            "temperature": request.temperature,
            self._max_tokens_param: request.max_output_tokens,
        }
        if request.json_output and self._supports_json_mode:
            payload["response_format"] = {"type": "json_object"}

        body = await self._send("POST", "/chat/completions", json=payload)
        return self._parse(body, model)

    async def check(self) -> None:
        await self._send("GET", "/models")

    # ── Internals ───────────────────────────────────────────────────────────
    async def _send(self, method: str, path: str, **kwargs: Any) -> Any:
        return await send_json(
            self._client,
            method,
            f"{self._base_url}{path}",
            provider=self.name,
            redact=(self._api_key,),
            headers={"Authorization": f"Bearer {self._api_key}"},
            **kwargs,
        )

    def _parse(self, body: Any, model: str) -> LLMResponse:
        try:
            choice = body["choices"][0]
            message = choice.get("message") or {}
            text = message.get("content") or ""
            finish = choice.get("finish_reason")
            usage = body.get("usage") or {}
            stop = _FINISH_REASONS.get(str(finish), StopReason.OTHER)
            if message.get("refusal"):
                stop, text = StopReason.REFUSED, str(message["refusal"])
            return LLMResponse(
                text=str(text),
                provider=self.name,
                model=str(body.get("model") or model),
                stop_reason=stop,
                usage=LLMUsage(
                    input_tokens=int(usage.get("prompt_tokens") or 0),
                    output_tokens=int(usage.get("completion_tokens") or 0),
                ),
            )
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise _malformed(self.name) from exc


def _malformed(provider: str) -> DealPilotError:
    return TransientError("provider returned an unexpected response shape", provider=provider)
