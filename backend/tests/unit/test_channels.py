"""Unit tests for channel adapters, invoicing and the action executor (no network)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID, uuid4
from xml.etree import ElementTree

import httpx
import pytest

from app.agents.closer import Closer
from app.channels.base import DeliveryResult, OutboundMessage
from app.channels.email_resend import ResendEmail
from app.channels.email_sendgrid import SendGridEmail
from app.channels.executor import ChannelExecutor
from app.channels.fax_http import HttpFax
from app.channels.twilio import TwilioVoice, TwilioWhatsApp, conversation_relay_twiml
from app.closing.invoicing import StripeInvoicing, minor_units
from app.compliance.disclosure import SenderIdentity
from app.compliance.guardrails import GuardrailContext
from app.compliance.sandbox import SandboxGate
from app.core.config import AppMode
from app.core.errors import AuthError, PermanentError, TransientError
from app.core.resilience.circuit_breaker import CircuitBreaker
from app.core.resilience.fallback import FallbackChain, ProviderSlot
from app.core.resilience.retry import RetryPolicy
from app.domain.actions import OfferPrice, ScheduleCall, SendInvoice, SendMessage
from app.domain.deal_state import DealStage
from app.domain.models import (
    Channel,
    Consent,
    Deal,
    DealPolicy,
    Language,
    PaymentTerm,
    Project,
    ProjectBrief,
    ProjectStatus,
    Prospect,
)
from app.domain.workflow import ConversationMessage, MessageDirection
from tests.unit.conftest import TENANT, brief_data, policy_data

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
IDENTITY = SenderIdentity("Example Trading LLC", "1 King Fahd Rd, Riyadh", "https://ex.com/privacy")


def mock_client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def outbound(**overrides: Any) -> OutboundMessage:
    data: dict[str, Any] = {
        "channel": Channel.EMAIL,
        "recipient": "sara@retail.example",
        "language": Language.EN,
        "subject": "Hello",
        "body": "Body text",
        "idempotency_key": uuid4(),
        "tenant_id": TENANT,
        "deal_id": uuid4(),
        "unsubscribe_url": "https://api.ex.com/u/token",
    }
    data.update(overrides)
    return OutboundMessage(**data)


# ── Email ───────────────────────────────────────────────────────────────────


def test_sendgrid_payload_and_message_id() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(202, headers={"X-Message-Id": "sg-123"})

    adapter = SendGridEmail(
        "sg-key", from_address="sales@ex.com", from_name="Ex", client=mock_client(handler)
    )
    message = outbound()
    result = asyncio.run(adapter.send(message))
    assert result.provider_message_id == "sg-123"
    body = seen["body"]
    assert body["personalizations"][0]["to"] == [{"email": "sara@retail.example"}]
    assert body["headers"]["List-Unsubscribe"] == "<https://api.ex.com/u/token>"
    assert body["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert body["custom_args"]["idempotency_key"] == str(message.idempotency_key)
    with pytest.raises(PermanentError, match="unsubscribe"):
        asyncio.run(adapter.send(outbound(unsubscribe_url=None)))


def test_resend_sends_idempotency_key() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["idempotency-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "re-1"})

    message = outbound()
    adapter = ResendEmail(
        "re-key", from_address="sales@ex.com", from_name="Ex", client=mock_client(handler)
    )
    assert asyncio.run(adapter.send(message)).provider_message_id == "re-1"
    assert seen["key"] == str(message.idempotency_key)
    assert seen["body"]["from"] == "Ex <sales@ex.com>"


# ── Twilio ──────────────────────────────────────────────────────────────────


def twilio_handler(seen: dict[str, Any]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["form"] = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(201, json={"sid": "SM1"})

    return handler


def test_whatsapp_template_outside_window_and_text_inside() -> None:
    seen: dict[str, Any] = {}
    adapter = TwilioWhatsApp(
        "AC1",
        "tok",
        sender="+15550001111",
        public_base_url="https://api.ex.com",
        client=mock_client(twilio_handler(seen)),
    )
    with pytest.raises(PermanentError, match="template"):
        asyncio.run(adapter.send(outbound(channel=Channel.WHATSAPP, recipient="+966500000001")))

    asyncio.run(
        adapter.send(
            outbound(
                channel=Channel.WHATSAPP,
                recipient="+966500000001",
                template_id="HX123",
                template_variables={"1": "Sara"},
            )
        )
    )
    assert seen["form"]["ContentSid"] == "HX123"
    assert json.loads(seen["form"]["ContentVariables"]) == {"1": "Sara"}
    assert seen["form"]["From"] == "whatsapp:+15550001111"
    assert seen["form"]["To"] == "whatsapp:+966500000001"
    assert seen["url"].endswith("/Accounts/AC1/Messages.json")
    assert seen["auth"].startswith("Basic ")

    asyncio.run(
        adapter.send(
            outbound(
                channel=Channel.WHATSAPP, recipient="+966500000001", conversation_window_open=True
            )
        )
    )
    assert seen["form"]["Body"] == "Body text" and "ContentSid" not in seen["form"]


def test_voice_call_and_relay_twiml() -> None:
    seen: dict[str, Any] = {}
    adapter = TwilioVoice(
        "AC1",
        "tok",
        caller_id="+15550002222",
        public_base_url="https://api.ex.com",
        client=mock_client(twilio_handler(seen)),
    )
    deal_id = uuid4()
    asyncio.run(
        adapter.send(
            outbound(
                channel=Channel.VOICE,
                recipient="+966500000001",
                deal_id=deal_id,
                language=Language.AR,
            )
        )
    )
    assert seen["url"].endswith("/Calls.json")
    assert f"deal_id={deal_id}" in seen["form"]["Url"] and "lang=ar" in seen["form"]["Url"]
    twiml = conversation_relay_twiml(
        websocket_url="wss://api.ex.com/voice/relay",
        greeting='Hello "friend" & <you>',
        language=Language.AR,
    )
    assert 'language="ar-SA"' in twiml
    relay = ElementTree.fromstring(twiml).find("./Connect/ConversationRelay")  # noqa: S314 (own output)
    assert relay is not None
    assert relay.attrib["welcomeGreeting"] == 'Hello "friend" & <you>'  # escaped, round-trips
    with pytest.raises(ValueError):
        conversation_relay_twiml(websocket_url="ws://insecure", greeting="x", language=Language.EN)


def test_fax_adapter() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer fax-key"
        return httpx.Response(200, json={"id": 77})

    fax = HttpFax("https://fax.example/api/send", "fax-key", client=mock_client(handler))
    assert (
        asyncio.run(
            fax.send(outbound(channel=Channel.FAX, recipient="+966110000000"))
        ).provider_message_id
        == "77"
    )


# ── Invoicing ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        ("9500", "SAR", 950000),
        ("10.005", "usd", 1001),
        ("1200", "JPY", 1200),
        ("12.345", "KWD", 12350),
    ],
)
def test_minor_units(amount: str, currency: str, expected: int) -> None:
    assert minor_units(Decimal(amount), currency) == expected


def test_stripe_invoice_flow_is_idempotent() -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        calls.append((request.url.path, request.headers["idempotency-key"], form))
        return httpx.Response(200, json={"id": f"obj_{len(calls)}"})

    action_id = uuid4()
    invoice = asyncio.run(
        StripeInvoicing("sk_test", client=mock_client(handler)).send_invoice(
            action_id=action_id,
            deal_id=uuid4(),
            customer_email="sara@retail.example",
            customer_name="Sara",
            company="Retail Co",
            description="Suite",
            amount=Decimal("9500"),
            currency="SAR",
            payment_term=PaymentTerm.NET_30,
        )
    )
    assert invoice == "obj_3"
    paths = [c[0] for c in calls]
    assert paths == [
        "/v1/customers",
        "/v1/invoiceitems",
        "/v1/invoices",
        "/v1/invoices/obj_3/finalize",
        "/v1/invoices/obj_3/send",
    ]
    assert len({c[1] for c in calls}) == 5 and all(c[1].startswith(str(action_id)) for c in calls)
    assert calls[1][2]["amount"] == "950000" and calls[1][2]["currency"] == "sar"
    assert calls[2][2]["days_until_due"] == "30"


# ── Executor ────────────────────────────────────────────────────────────────


@dataclass
class Log:
    messages: list[ConversationMessage] = field(default_factory=list)
    inbound: dict[Channel, datetime] = field(default_factory=dict)

    async def append(self, message: ConversationMessage) -> None:
        self.messages.append(message)

    async def last_inbound_at(self, deal_id: UUID, channel: Channel) -> datetime | None:
        return self.inbound.get(channel)

    async def last_inbound_channel(self, deal_id: UUID) -> Channel | None:
        return max(self.inbound, key=lambda c: self.inbound[c]) if self.inbound else None


@dataclass
class Docs:
    items: dict[str, str] = field(default_factory=dict)

    async def get(self, reference: str) -> str | None:
        return self.items.get(reference)


@dataclass
class FakeChannel:
    name: str
    channel: Channel
    sent: list[OutboundMessage] = field(default_factory=list)
    error: Exception | None = None

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        if self.error:
            raise self.error
        self.sent.append(message)
        return DeliveryResult(
            provider=self.name, provider_message_id=f"{self.name}-{len(self.sent)}"
        )

    async def check(self) -> None:
        return None


@dataclass
class FakeInvoicing:
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def send_invoice(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return "in_1"


class ExecRig:
    def __init__(
        self,
        stage: DealStage = DealStage.ENGAGED,
        sandbox: SandboxGate | None = None,
        consents: tuple[Consent, ...] = (),
    ) -> None:
        self.primary = FakeChannel("sendgrid", Channel.EMAIL)
        self.backup = FakeChannel("resend", Channel.EMAIL)
        self.whatsapp = FakeChannel("twilio_whatsapp", Channel.WHATSAPP)
        self.log, self.docs, self.invoicing = Log(), Docs(), FakeInvoicing()
        chain = FallbackChain(
            "email",
            [
                ProviderSlot(
                    c.name,
                    c,
                    CircuitBreaker(c.name),
                    RetryPolicy(max_attempts=1, base_delay=0.0, max_delay=0.0),
                )
                for c in (self.primary, self.backup)
            ],
        )
        self.executor = ChannelExecutor(
            identity=IDENTITY,
            public_base_url="https://api.ex.com",
            unsubscribe_key=b"k" * 32,
            log=self.log,
            documents=self.docs,
            email=chain,
            whatsapp=self.whatsapp,
            invoicing=self.invoicing,  # type: ignore[arg-type]
            whatsapp_templates={Language.EN: "HXEN"},
            clock=lambda: NOW,
        )
        self.project = Project(
            tenant_id=TENANT,
            brief=ProjectBrief(**brief_data()),
            policy=DealPolicy(**policy_data()),
            status=ProjectStatus.ACTIVE,
        )
        self.prospect = Prospect(
            tenant_id=TENANT,
            full_name="Sara Ali",
            company_name="Retail Co",
            email="sara@retail.example",
            phone="+966500000001",
            country="SA",
            timezone="Asia/Riyadh",
            language=Language.EN,
            data_source="Apollo.io",
        )
        self.deal = Deal(
            tenant_id=TENANT, project_id=self.project.id, prospect_id=self.prospect.id, stage=stage
        )
        self.ctx = GuardrailContext(
            project=self.project,
            deal=self.deal,
            prospect=self.prospect,
            sandbox=sandbox or SandboxGate(AppMode.LIVE, frozenset(), frozenset()),
            now=NOW,
            consents=consents,
        )

    def run(self, action: Any) -> Any:
        return asyncio.run(self.executor.execute(action, self.ctx))


def test_first_email_gets_disclosures_and_is_logged() -> None:
    rig = ExecRig(DealStage.QUALIFIED)
    action = SendMessage(
        deal_id=rig.deal.id,
        rationale="x",
        channel=Channel.EMAIL,
        language=Language.EN,
        subject="Hi",
        body="Hello Sara",
    )
    result = rig.run(action)
    (sent,) = rig.primary.sent
    assert "automated assistant" in sent.body and "Apollo.io" in sent.body
    assert sent.unsubscribe_url and sent.unsubscribe_url.startswith("https://api.ex.com/u/")
    assert sent.idempotency_key == action.action_id
    assert result.provider_message_id == "sendgrid-1"
    (logged,) = rig.log.messages
    assert logged.direction is MessageDirection.OUTBOUND and logged.body == sent.body


def test_email_fails_over_to_backup() -> None:
    rig = ExecRig()
    rig.primary.error = AuthError("revoked", provider="sendgrid")
    rig.run(
        SendMessage(
            deal_id=rig.deal.id,
            rationale="x",
            channel=Channel.EMAIL,
            language=Language.EN,
            subject="Hi",
            body="Hello",
        )
    )
    assert len(rig.backup.sent) == 1


def test_ambiguous_email_failure_is_not_resent_elsewhere() -> None:
    rig = ExecRig()
    rig.primary.error = TimeoutError("read timeout")
    with pytest.raises(TransientError):
        rig.run(
            SendMessage(
                deal_id=rig.deal.id,
                rationale="x",
                channel=Channel.EMAIL,
                language=Language.EN,
                subject="Hi",
                body="Hello",
            )
        )
    assert rig.backup.sent == []


def test_sandbox_is_rechecked_before_delivery() -> None:
    rig = ExecRig(sandbox=SandboxGate(AppMode.SANDBOX, frozenset({"me@test.example"}), frozenset()))
    with pytest.raises(PermanentError, match="allow-list"):
        rig.run(
            SendMessage(
                deal_id=rig.deal.id,
                rationale="x",
                channel=Channel.EMAIL,
                language=Language.EN,
                subject="Hi",
                body="Hello",
            )
        )
    assert rig.primary.sent == []


def test_whatsapp_uses_template_or_open_window() -> None:
    opt_in = Consent(
        tenant_id=TENANT,
        prospect_id=uuid4(),
        channel=Channel.WHATSAPP,
        granted_at=NOW - timedelta(days=1),
        evidence="form",
    )
    rig = ExecRig(consents=(opt_in,))
    action = SendMessage(
        deal_id=rig.deal.id,
        rationale="x",
        channel=Channel.WHATSAPP,
        language=Language.EN,
        body="Hello",
    )
    rig.run(action)
    assert rig.whatsapp.sent[0].template_id == "HXEN"
    assert rig.whatsapp.sent[0].template_variables == {"1": "Sara", "2": "Example Trading LLC"}
    rig.log.inbound[Channel.WHATSAPP] = NOW - timedelta(hours=2)
    rig.run(action)
    assert rig.whatsapp.sent[1].conversation_window_open


def test_offer_is_rendered_on_customer_channel() -> None:
    rig = ExecRig()
    rig.run(
        OfferPrice(
            deal_id=rig.deal.id,
            rationale="x",
            price=Decimal("9000"),
            currency="SAR",
            payment_term=PaymentTerm.SPLIT_50_50,
            binding=True,
        )
    )
    (sent,) = rig.primary.sent
    assert "9,000.00 SAR" in sent.body and "firm offer" in sent.body and sent.subject


def test_contract_must_match_approved_hash() -> None:
    rig = ExecRig(DealStage.AWAITING_APPROVAL)
    document, action = Closer("Example Trading LLC").prepare_contract(
        deal=rig.deal,
        project=rig.project,
        prospect=rig.prospect,
        price=Decimal("9000"),
        payment_term=PaymentTerm.UPFRONT,
        now=NOW,
    )
    with pytest.raises(PermanentError, match="missing"):
        rig.run(action)
    rig.docs.items[action.document_ref] = document.text + " (tampered)"
    with pytest.raises(PermanentError, match="does not match"):
        rig.run(action)
    rig.docs.items[action.document_ref] = document.text
    rig.run(action)
    assert hashlib.sha256(document.text.encode()).hexdigest()[:16] in action.document_ref
    assert document.text in rig.primary.sent[0].body


def test_invoice_and_call_confirmation() -> None:
    rig = ExecRig(DealStage.CONTRACT_SENT)
    result = rig.run(
        SendInvoice(
            deal_id=rig.deal.id,
            rationale="x",
            amount=Decimal("9000"),
            currency="SAR",
            payment_term=PaymentTerm.UPFRONT,
        )
    )
    assert result.provider_message_id == "in_1"
    assert rig.invoicing.calls[0]["customer_email"] == "sara@retail.example"
    rig.run(
        ScheduleCall(deal_id=rig.deal.id, rationale="x", at=datetime(2026, 12, 2, 8, 0, tzinfo=UTC))
    )
    assert "2026-12-02 11:00" in rig.primary.sent[-1].body  # Riyadh local time
