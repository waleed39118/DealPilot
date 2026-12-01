"""
Hunter.io email verification adapter.

Endpoint: ``GET {base_url}/email-verifier?email=...`` with the ``X-API-KEY`` header (the
key is never put in the URL, so it cannot leak through access logs). ``result`` values
``deliverable`` / ``undeliverable`` / ``risky`` map to True / False / None.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.core.http import default_client, send_json, validate_base_url
from app.data_sources.base import EmailStatus

DEFAULT_BASE_URL = "https://api.hunter.io/v2"
_RESULTS = {"deliverable": True, "undeliverable": False}


class HunterVerifier:
    name = "hunter"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("Hunter API key is missing")
        self._api_key = api_key
        self._base_url = validate_base_url(base_url)
        self._client = client or default_client()

    async def verify(self, email: str) -> EmailStatus:
        body: Any = await send_json(
            self._client,
            "GET",
            f"{self._base_url}/email-verifier",
            provider=self.name,
            redact=(self._api_key,),
            headers={"X-API-KEY": self._api_key},
            params={"email": email},
        )
        data = body.get("data") if isinstance(body, dict) else None
        result = str((data or {}).get("result") or "unknown")
        status = str((data or {}).get("status") or result)
        return EmailStatus(deliverable=_RESULTS.get(result), detail=status[:200])

    async def check(self) -> None:
        await send_json(
            self._client,
            "GET",
            f"{self._base_url}/account",
            provider=self.name,
            redact=(self._api_key,),
            headers={"X-API-KEY": self._api_key},
        )
