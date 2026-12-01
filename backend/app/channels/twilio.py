"""
Twilio adapters: WhatsApp messages and outbound voice calls (REST API, basic auth).

WhatsApp: a business-initiated message outside the customer's 24-hour window must use a
pre-approved template (``ContentSid``); free text is only sent while the window is open.
Voice: the call fetches TwiML from our webhook, which speaks the mandatory identification
statement and connects the call to the conversation relay.
"""

from __future__ import annotations

import json
from urllib.parse import urlencode
from xml.sax.saxutils import quoteattr

import httpx

from app.channels.base import DeliveryResult, OutboundMessage
from app.core.errors import PermanentError
from app.core.http import default_client, send_json, validate_base_url
from app.domain.models import Channel, Language

DEFAULT_BASE_URL = "https://api.twilio.com/2010-04-01"
_VOICE_LANGUAGES = {Language.AR: "ar-SA", Language.EN: "en-US"}


class _TwilioBase:
    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        *,
        public_base_url: str,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not account_sid or not auth_token:
            raise ValueError("Twilio needs an account SID and an auth token")
        self._sid = account_sid
        self._token = auth_token
        self._public = validate_base_url(public_base_url)
        self._base = validate_base_url(base_url)
        self._client = client or default_client()

    async def _post(self, resource: str, form: dict[str, str]) -> DeliveryResult:
        body = await send_json(
            self._client,
            "POST",
            f"{self._base}/Accounts/{self._sid}/{resource}.json",
            provider="twilio",
            redact=(self._token,),
            auth=(self._sid, self._token),
            data=form,
        )
        sid = body.get("sid") if isinstance(body, dict) else None
        return DeliveryResult(provider="twilio", provider_message_id=sid)

    async def check(self) -> None:
        await send_json(
            self._client,
            "GET",
            f"{self._base}/Accounts/{self._sid}.json",
            provider="twilio",
            redact=(self._token,),
            auth=(self._sid, self._token),
        )


class TwilioWhatsApp(_TwilioBase):
    name = "twilio_whatsapp"
    channel = Channel.WHATSAPP

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        *,
        sender: str,
        public_base_url: str,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            account_sid,
            auth_token,
            public_base_url=public_base_url,
            base_url=base_url,
            client=client,
        )
        if not sender:
            raise ValueError("a WhatsApp sender number is required")
        self._sender = sender if sender.startswith("whatsapp:") else f"whatsapp:{sender}"

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        form = {
            "From": self._sender,
            "To": f"whatsapp:{message.recipient}",
            "StatusCallback": f"{self._public}/webhooks/twilio/status",
        }
        if message.conversation_window_open:
            form["Body"] = message.body
        elif message.template_id:
            form["ContentSid"] = message.template_id
            form["ContentVariables"] = json.dumps(message.template_variables, ensure_ascii=False)
        else:
            raise PermanentError(
                "WhatsApp messages outside the 24-hour window need an approved template",
                provider=self.name,
            )
        return await self._post("Messages", form)


class TwilioVoice(_TwilioBase):
    name = "twilio_voice"
    channel = Channel.VOICE

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        *,
        caller_id: str,
        public_base_url: str,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            account_sid,
            auth_token,
            public_base_url=public_base_url,
            base_url=base_url,
            client=client,
        )
        if not caller_id:
            raise ValueError("a voice caller number is required")
        self._caller = caller_id

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        query = urlencode({"deal_id": str(message.deal_id), "lang": message.language.value})
        return await self._post(
            "Calls",
            {
                "From": self._caller,
                "To": message.recipient,
                "Url": f"{self._public}/webhooks/twilio/voice?{query}",
                "StatusCallback": f"{self._public}/webhooks/twilio/status",
            },
        )


def conversation_relay_twiml(*, websocket_url: str, greeting: str, language: Language) -> str:
    """TwiML that speaks the identification statement and connects the relay socket."""
    if not websocket_url.startswith("wss://"):
        raise ValueError("the conversation relay requires a wss:// URL")
    return (
        '<?xml version="1.0" encoding="UTF-8"?><Response><Connect>'
        f"<ConversationRelay url={quoteattr(websocket_url)} "
        f"welcomeGreeting={quoteattr(greeting)} language={quoteattr(_VOICE_LANGUAGES[language])} />"
        "</Connect></Response>"
    )
