"""
Generic HTTPS fax adapter.

Fax providers differ, so this adapter posts a small JSON document to a configured endpoint
(``FAX_API_URL``) with a bearer key: ``{"to", "subject", "text", "reference"}``. Map it to
your provider's API (or put a small gateway in front) before enabling fax. Fax is used
only for documents to parties already in a deal; the guardrails enforce that.
"""

from __future__ import annotations

import httpx

from app.channels.base import DeliveryResult, OutboundMessage
from app.core.http import default_client, send_json, validate_base_url
from app.domain.models import Channel


class HttpFax:
    name = "fax"
    channel = Channel.FAX

    def __init__(
        self, api_url: str, api_key: str, *, client: httpx.AsyncClient | None = None
    ) -> None:
        if not api_key:
            raise ValueError("fax API key is missing")
        self._url = validate_base_url(api_url)
        self._key = api_key
        self._client = client or default_client()

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        body = await send_json(
            self._client,
            "POST",
            self._url,
            provider=self.name,
            redact=(self._key,),
            headers={
                "Authorization": f"Bearer {self._key}",
                "Idempotency-Key": str(message.idempotency_key),
            },
            json={
                "to": message.recipient,
                "subject": message.subject,
                "text": message.body,
                "reference": str(message.deal_id),
            },
        )
        fax_id = body.get("id") if isinstance(body, dict) else None
        return DeliveryResult(
            provider=self.name, provider_message_id=str(fax_id) if fax_id else None
        )

    async def check(self) -> None:
        return None
