"""
Shared outbound HTTP helper for every third-party adapter.

One place maps transport failures and HTTP status codes to the unified error model, so
retries, circuit breakers, fallback and incident diagnosis behave identically for the
language model, data providers, email, messaging and payment adapters.

Secrets passed in ``redact`` are removed from any provider error text before it can reach
logs, incidents or the live activity feed.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.errors import (
    NetworkError,
    TimeoutExceededError,
    TransientError,
    error_from_http_status,
)

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ERROR_TEXT_LIMIT = 200


def validate_base_url(url: str) -> str:
    """HTTPS only, except a local development server on localhost."""
    parts = urlsplit(url)
    if not parts.netloc:
        raise ValueError("base URL must be absolute, e.g. https://api.example.com/v1")
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS):
        return url.rstrip("/")
    raise ValueError("base URL must use https:// (http:// is allowed only for localhost)")


def default_client(timeout_seconds: float = 30.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds, connect=10.0))


async def send(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    provider: str,
    redact: Iterable[str] = (),
    **kwargs: Any,
) -> httpx.Response:
    """Send a request; return the response for 2xx/3xx, raise a ``DealPilotError`` otherwise."""
    try:
        response = await client.request(method, url, **kwargs)
    except httpx.ConnectTimeout as exc:
        raise TimeoutExceededError(
            "connection timed out", provider=provider, may_have_succeeded=False
        ) from exc
    except httpx.TimeoutException as exc:
        raise TimeoutExceededError(
            "no response in time", provider=provider, may_have_succeeded=True
        ) from exc
    except httpx.ConnectError as exc:
        raise NetworkError(
            "could not connect", provider=provider, may_have_succeeded=False
        ) from exc
    except httpx.TransportError as exc:
        raise NetworkError(
            f"transport error ({type(exc).__name__})", provider=provider, may_have_succeeded=True
        ) from exc

    if response.status_code >= 400:
        raise error_from_http_status(
            response.status_code,
            provider=provider,
            message=_error_message(response, provider, redact),
            retry_after_header=response.headers.get("retry-after"),
        )
    return response


async def send_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    provider: str,
    redact: Iterable[str] = (),
    **kwargs: Any,
) -> Any:
    """Like ``send`` but decodes a JSON body (non-JSON success bodies are transient errors)."""
    response = await send(client, method, url, provider=provider, redact=redact, **kwargs)
    try:
        return response.json()
    except ValueError as exc:
        raise TransientError(f"{provider} returned a non-JSON response", provider=provider) from exc


def _error_message(response: httpx.Response, provider: str, redact: Iterable[str]) -> str:
    detail = ""
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        error = data.get("error") or data.get("errors") or data.get("message")
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("type") or "")
        elif isinstance(error, list) and error:
            first = error[0]
            detail = str(first.get("message", first) if isinstance(first, dict) else first)
        elif isinstance(error, str):
            detail = error
    for secret in redact:
        if secret:
            detail = detail.replace(secret, "[redacted]")
    detail = detail[:_ERROR_TEXT_LIMIT]
    base = f"{provider} returned HTTP {response.status_code}"
    return f"{base}: {detail}" if detail else base
