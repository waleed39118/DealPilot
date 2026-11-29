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
from urllib.parse import urlsplit

import httpx

from app.ai.llm.base import LLMRequest, LLMResponse, LLMUsage, ModelTier, StopReason
from app.core.errors import (
    DealPilotError,
    NetworkError,
    TimeoutExceededError,
    TransientError,
    error_from_http_status,
)

_FINISH_REASONS = {
    "stop": StopReason.COMPLETE,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSED,
}
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ERROR_MESSAGE_LIMIT = 200


def validate_base_url(url: str) -> str:
    parts = urlsplit(url)
    if not parts.netloc:
        raise ValueError("base URL must be absolute, e.g. https://api.example.com/v1")
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS):
        return url.rstrip("/")
    raise ValueError("base URL must use https:// (http:// is allowed only for localhost)")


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
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=10.0)
        )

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
        try:
            response = await self._client.request(
                method,
                f"{self._base_url}{path}",
                headers={"Authorization": f"Bearer {self._api_key}"},
                **kwargs,
            )
        except httpx.ConnectTimeout as exc:
            raise TimeoutExceededError(
                "connection timed out", provider=self.name, may_have_succeeded=False
            ) from exc
        except httpx.TimeoutException as exc:
            raise TimeoutExceededError(
                "no response in time", provider=self.name, may_have_succeeded=True
            ) from exc
        except httpx.ConnectError as exc:
            raise NetworkError(
                "could not connect", provider=self.name, may_have_succeeded=False
            ) from exc
        except httpx.TransportError as exc:
            raise NetworkError(
                f"transport error ({type(exc).__name__})",
                provider=self.name,
                may_have_succeeded=True,
            ) from exc

        if response.status_code >= 400:
            raise error_from_http_status(
                response.status_code,
                provider=self.name,
                message=self._error_message(response),
                retry_after_header=response.headers.get("retry-after"),
            )
        try:
            return response.json()
        except ValueError as exc:
            raise TransientError(
                "provider returned a non-JSON response", provider=self.name
            ) from exc

    def _error_message(self, response: httpx.Response) -> str:
        detail = ""
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("type") or "")
            elif isinstance(error, str):
                detail = error
        detail = detail.replace(self._api_key, "[redacted]")[:_ERROR_MESSAGE_LIMIT]
        base = f"{self.name} returned HTTP {response.status_code}"
        return f"{base}: {detail}" if detail else base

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
