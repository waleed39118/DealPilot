"""
Resend email adapter (``POST /emails``) with the ``Idempotency-Key`` header, so a retried
send after an ambiguous failure is de-duplicated by the provider.
"""

from __future__ import annotations

import httpx

from app.channels.base import DeliveryResult, OutboundMessage
from app.channels.email_sendgrid import unsubscribe_headers
from app.core.http import default_client, send_json, validate_base_url
from app.domain.models import Channel

DEFAULT_BASE_URL = "https://api.resend.com"


class ResendEmail:
    name = "resend"
    channel = Channel.EMAIL

    def __init__(
        self,
        api_key: str,
        *,
        from_address: str,
        from_name: str,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key or not from_address:
            raise ValueError("Resend needs an API key and a from address")
        self._key = api_key
        self._from = f"{from_name} <{from_address}>" if from_name else from_address
        self._base = validate_base_url(base_url)
        self._client = client or default_client()

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        body = await send_json(
            self._client,
            "POST",
            f"{self._base}/emails",
            provider=self.name,
            redact=(self._key,),
            headers=self._headers(str(message.idempotency_key)),
            json={
                "from": self._from,
                "to": [message.recipient],
                "subject": message.subject or "",
                "text": message.body,
                "headers": unsubscribe_headers(message.unsubscribe_url),
                "tags": [{"name": "deal_id", "value": str(message.deal_id)}],
            },
        )
        message_id = body.get("id") if isinstance(body, dict) else None
        return DeliveryResult(provider=self.name, provider_message_id=message_id)

    async def check(self) -> None:
        await send_json(
            self._client,
            "GET",
            f"{self._base}/domains",
            provider=self.name,
            redact=(self._key,),
            headers=self._headers(),
        )
