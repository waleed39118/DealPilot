"""
End-to-end: HTTP API + job handlers + real PostgreSQL, with scripted model and channel
fakes. Walks a project from creation to a sent, approved first message, a customer reply
answered by the agent, and an unsubscribe — checking security at every step.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient

from app.ai.llm.base import LLMRequest, LLMResponse, LLMUsage, StopReason
from app.channels.base import DeliveryResult, OutboundMessage
from app.core.config import Settings
from app.core.security.webhook_signatures import twilio_signature
from app.data_sources.base import ProspectQuery, SourcedContact
from app.domain.models import Channel
from app.main import create_app
from app.services import Overrides
from app.workers.main import run_job
from tests.unit.conftest import brief_data, policy_data

JWT_SECRET = "test-jwt-secret-" + "x" * 32
TWILIO_TOKEN = "twilio-test-token"
INBOUND_TOKEN = "inbound-secret-token"
BUYER = "buyer@test.example"
NOON_RIYADH = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)  # outside quiet hours


@dataclass
class ScriptedModel:
    """Answers by operation, so concurrent agents get the right scripted reply."""

    name: str = "primary"
    answers: dict[str, list[str]] = field(default_factory=dict)
    seen: list[str] = field(default_factory=list)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.seen.append(request.operation)
        text = self.answers[request.operation].pop(0)
        return LLMResponse(
            text=text,
            provider=self.name,
            model="scripted",
            stop_reason=StopReason.COMPLETE,
            usage=LLMUsage(input_tokens=1, output_tokens=1),
        )

    async def check(self) -> None:
        return None


@dataclass
class OneContactSource:
    name: str = "licensed_test"

    async def search(self, query: ProspectQuery) -> list[SourcedContact]:
        return [
            SourcedContact(
                full_name="Sara Ali",
                job_title="COO",
                company_name="Retail Co",
                email=BUYER,
                email_verified_by_source=True,
                phone="+966500000001",
                country="SA",
                employees=120,
                source=self.name,
                source_reference="r-1",
            )
        ]

    async def check(self) -> None:
        return None


@dataclass
class CapturingEmail:
    name: str = "test_email"
    channel: Channel = Channel.EMAIL
    sent: list[OutboundMessage] = field(default_factory=list)

    async def send(self, message: OutboundMessage) -> DeliveryResult:
        self.sent.append(message)
        return DeliveryResult(provider=self.name, provider_message_id=f"m-{len(self.sent)}")

    async def check(self) -> None:
        return None


ICP = {
    "summary": "Gulf retail chains",
    "industries": ["Retail"],
    "company_sizes": ["medium"],
    "regions": ["SA"],
    "decision_makers": [
        {"title": "COO", "department": "Operations", "why_they_buy": "inventory KPIs"}
    ],
    "pain_points": ["stock-outs"],
    "buying_signals": ["new stores"],
    "confidence": 0.8,
}


@pytest.fixture
def system(database_url: str) -> Any:
    settings = Settings(
        _env_file=None,
        master_encryption_key=base64.b64encode(secrets.token_bytes(32)).decode(),
        database_url=database_url,
        supabase_jwt_secret=JWT_SECRET,
        public_base_url="https://api.test.example",
        company_legal_name="Example Trading LLC",
        company_postal_address="1 King Fahd Rd, Riyadh",
        privacy_policy_url="https://example.com/privacy",
        sandbox_allowed_emails=BUYER,
        inbound_email_token=INBOUND_TOKEN,
        twilio_account_sid="AC123",
        twilio_auth_token=TWILIO_TOKEN,
    )
    model = ScriptedModel(
        answers={
            "icp.analyze": [json.dumps(ICP)],
            "prospect.match": [
                json.dumps({"score": 82, "reasons": ["COO at a Gulf retailer"], "risks": []})
            ],
            "pitch.write": [
                json.dumps(
                    {
                        "subject": "Fewer stock-outs at Retail Co",
                        "body": "Hello Sara, our suite cuts stock-outs for retailers like yours. "
                        "Would a 20-minute call next week help?",
                    }
                )
            ],
            "deal.negotiate": [
                json.dumps(
                    {
                        "actions": [
                            {
                                "kind": "send_message",
                                "rationale": "answer",
                                "body": "Happy to help, Sara. It works across all stores.",
                                "subject": "Re: question",
                            }
                        ]
                    }
                )
            ],
        }
    )
    email = CapturingEmail()
    app = create_app(
        settings,
        Overrides(
            clock=lambda: NOON_RIYADH,
            llm_providers=[model],
            prospect_sources=[OneContactSource()],
            email_channels=[email],
            disable_push=True,
        ),
    )
    with TestClient(app) as client:
        services = client.app.state.services  # type: ignore[attr-defined]
        tenant, owner, viewer = uuid4(), uuid4(), uuid4()

        async def seed() -> None:
            await services.pool.execute(
                "insert into tenants (id, name) values ($1, 'Acme')", tenant
            )
            for user, role in ((owner, "owner"), (viewer, "viewer")):
                await services.pool.execute("insert into auth.users values ($1)", user)
                await services.pool.execute(
                    "insert into memberships values ($1, $2, $3, now())", tenant, user, role
                )

        client.portal.call(seed)  # type: ignore[union-attr]
        yield client, services, model, email, tenant, owner, viewer


def token(user: UUID, *, mfa: bool = True) -> dict[str, str]:
    claims = {
        "sub": str(user),
        "aud": "authenticated",
        "exp": int(time.time()) + 600,
        "aal": "aal2" if mfa else "aal1",
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, JWT_SECRET, algorithm='HS256')}"}


def run_jobs(client: TestClient, services: Any) -> list[str]:
    async def drain() -> list[str]:
        kinds = []
        while jobs := await services.jobs.claim("test-worker", 10):
            for job in jobs:
                kinds.append(job.kind)
                await run_job(services, job)
        failed = await services.pool.fetch(
            "select kind, last_error from jobs where status = 'failed'"
        )
        assert not failed, [dict(r) for r in failed]
        return kinds

    return client.portal.call(drain)  # type: ignore[union-attr, no-any-return]


def test_full_flow_through_the_api(system: Any) -> None:
    client, services, model, email, _tenant, owner, viewer = system

    # Security basics.
    assert client.get("/health/live").headers["x-frame-options"] == "DENY"
    assert client.get("/v1/projects").status_code == 401
    assert (
        client.get("/v1/projects", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    )

    # Owner creates and activates a project (two-factor required to activate).
    created = client.post(
        "/v1/projects",
        headers=token(owner),
        json={
            "brief": json.loads(json.dumps(brief_data(), default=_json)),
            "policy": json.loads(json.dumps(policy_data(), default=_json)),
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert (
        client.post(
            f"/v1/projects/{project_id}/activate", headers=token(owner, mfa=False), json={}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/activate", headers=token(viewer), json={}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/activate", headers=token(owner), json={}
        ).status_code
        == 200
    )

    # Analysis → prospecting → matching → pitch, all through the job queue.
    kinds = run_jobs(client, services)
    assert kinds == ["project.analyze", "project.prospect", "deal.pitch"]
    assert model.seen == ["icp.analyze", "prospect.match", "pitch.write"]
    assert email.sent == []  # first message waits for approval

    approvals = client.get("/v1/approvals", headers=token(viewer)).json()
    assert len(approvals) == 1 and approvals[0]["reason_codes"] == [
        "first_message_requires_approval"
    ]
    approval_id, deal_id = approvals[0]["id"], approvals[0]["deal_id"]

    # Viewer and one-factor sessions cannot decide; owner with two-factor approves.
    decision = {"approve": True, "note": "looks good"}
    assert (
        client.post(
            f"/v1/approvals/{approval_id}/decision", headers=token(viewer), json=decision
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/approvals/{approval_id}/decision", headers=token(owner, mfa=False), json=decision
        ).status_code
        == 403
    )
    approved = client.post(
        f"/v1/approvals/{approval_id}/decision", headers=token(owner), json=decision
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["verdict"] == "allow" and approved.json()["stage"] == "contacted"

    (first,) = email.sent
    assert first.recipient == BUYER
    assert "مساعد آلي" in first.body and "licensed_test" in first.body  # Saudi buyer → Arabic
    assert first.unsubscribe_url and first.unsubscribe_url.startswith("https://api.test.example/u/")

    # Stored encrypted; readable through the API.
    assert BUYER not in str(
        client.portal.call(
            services.pool.fetchval,  # type: ignore[union-attr]
            "select email_enc from prospects limit 1",
        )
    )
    detail = client.get(f"/v1/deals/{deal_id}", headers=token(viewer)).json()
    assert detail["stage"] == "contacted" and detail["messages"][0]["direction"] == "outbound"
    listed = client.get("/v1/deals", headers=token(viewer)).json()
    assert [(d["id"], d["company_name"], d["stage"]) for d in listed] == [
        (deal_id, "Retail Co", "contacted")
    ]

    # Customer replies by email; the agent answers through the guarded flow.
    assert (
        client.post(
            "/webhooks/email/inbound/wrong-token", data={"from": BUYER, "text": "hi"}
        ).status_code
        == 404
    )
    reply = client.post(
        f"/webhooks/email/inbound/{INBOUND_TOKEN}",
        data={
            "from": f"Sara <{BUYER}>",
            "subject": "Re: stock-outs",
            "text": "Does it work for 40 stores?",
        },
    )
    assert reply.status_code == 204
    assert run_jobs(client, services) == ["deal.inbound"]
    assert len(email.sent) == 2 and "all stores" in email.sent[1].body
    detail = client.get(f"/v1/deals/{deal_id}", headers=token(owner)).json()
    assert detail["stage"] == "engaged"
    assert [m["direction"] for m in detail["messages"]] == ["outbound", "inbound", "outbound"]

    # Twilio webhooks require a valid signature.
    form = {"From": "whatsapp:+966500000001", "Body": "مرحبا", "MessageSid": "SM1"}
    assert (
        client.post(
            "/webhooks/twilio/inbound", data=form, headers={"X-Twilio-Signature": "forged"}
        ).status_code
        == 403
    )
    signature = twilio_signature(
        TWILIO_TOKEN, "https://api.test.example/webhooks/twilio/inbound", form
    )
    signed = client.post(
        "/webhooks/twilio/inbound",
        content=urlencode(form),
        headers={
            "X-Twilio-Signature": signature,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert signed.status_code == 200 and "<Response/>" in signed.text

    # Kill switch: stopping is immediate; resuming needs two-factor.
    assert (
        client.post(
            "/v1/system/kill-switch", headers=token(owner, mfa=False), json={"active": True}
        ).status_code
        == 200
    )
    message = {"channel": "email", "language": "en", "subject": "x", "body": "Following up"}
    blocked = client.post(
        f"/v1/deals/{deal_id}/messages", headers=token(owner), json=message
    ).json()
    assert blocked["verdict"] == "deny" and "kill_switch_active" in blocked["reasons"]
    assert (
        client.post(
            "/v1/system/kill-switch", headers=token(owner, mfa=False), json={"active": False}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/v1/system/kill-switch", headers=token(owner), json={"active": False}
        ).status_code
        == 200
    )

    # One-click unsubscribe closes the deal and suppresses the contact.
    unsubscribe_path = first.unsubscribe_url.removeprefix("https://api.test.example")
    assert "تأكيد" in client.get(unsubscribe_path).text
    assert client.get("/u/forged-token").status_code == 404
    assert client.post(unsubscribe_path).status_code == 200
    assert client.get(f"/v1/deals/{deal_id}", headers=token(owner)).json()["stage"] == "opted_out"
    after = client.post(f"/v1/deals/{deal_id}/messages", headers=token(owner), json=message).json()
    assert after["verdict"] == "deny"
    assert len(email.sent) == 2  # nothing more was sent

    # GDPR erasure: data deleted, contact stays suppressed (hash only), audit kept.
    prospect_id = client.portal.call(services.pool.fetchval, "select id from prospects limit 1")  # type: ignore[union-attr]
    assert (
        client.post(
            f"/v1/prospects/{prospect_id}/erase", headers=token(owner, mfa=False)
        ).status_code
        == 403
    )
    assert (
        client.post(f"/v1/prospects/{prospect_id}/erase", headers=token(owner)).status_code == 200
    )
    remaining = client.portal.call(services.pool.fetchval, "select count(*) from prospects")  # type: ignore[union-attr]
    assert remaining == 0
    assert client.get(f"/v1/deals/{deal_id}", headers=token(owner)).status_code == 404
    suppressed = client.portal.call(  # type: ignore[union-attr]
        partial(services.registry.is_suppressed, _tenant, email=BUYER, phone=None)
    )
    assert suppressed

    status = client.get("/v1/system", headers=token(viewer)).json()
    assert status["mode"] == "sandbox" and status["language_model"] == ["primary"]


def _json(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return sorted(str(v) for v in value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(value)
