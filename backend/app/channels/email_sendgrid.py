"""
SendGrid email adapter (``POST /v3/mail/send``).

Plain-text body (disclosures included), RFC 8058 one-click ``List-Unsubscribe`` headers,
and the deal and idempotency key as custom args so delivery webhooks can be correlated.
SendGrid has no request idempotency: an ambiguous timeout is never retried or failed over
(see the fallback rules), which prevents duplicate emails.
"""

from __future__ import annotations

import httpx

from app.channels.base import DeliveryResult, OutboundMessage
from app.core.errors import PermanentError
from app.core.http import default_client, send, validate_base_url
from app.domain.models import Channel

DEFAULT_BASE_URL = "https://api.sendgrid.com/v3"


def unsubscribe_headers(url: str | None) -> dict[str, str]:
    if not url:
        raise PermanentError("an unsubscribe URL is required for every email")
    return {"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


class SendGridEmail:
    name = "sendgrid"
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
            raise ValueError("SendGrid needs an API key and a from address")
        self._key = api_key
        self._from = {"email": from_address, "name": from_name or from_address}
        self._base = validate_base_url(base_url)
        self._client = client or default_client()

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        payload = {
            "personalizations": [{"to": [{"email": message.recipient}]}],
            "from": self._from,
            "subject": message.subject or "",
            "content": [{"type": "text/plain", "value": message.body}],
            "headers": unsubscribe_headers(message.unsubscribe_url),
            "custom_args": {
                "deal_id": str(message.deal_id),
                "tenant_id": str(message.tenant_id),
                "idempotency_key": str(message.idempotency_key),
            },
        }
        response = await send(
            self._client,
            "POST",
            f"{self._base}/mail/send",
            provider=self.name,
            redact=(self._key,),
            headers={"Authorization": f"Bearer {self._key}"},
            json=payload,
        )
        return DeliveryResult(
            provider=self.name, provider_message_id=response.headers.get("x-message-id")
        )

    async def check(self) -> None:
        await send(
            self._client,
            "GET",
            f"{self._base}/scopes",
            provider=self.name,
            redact=(self._key,),
            headers={"Authorization": f"Bearer {self._key}"},
        )
