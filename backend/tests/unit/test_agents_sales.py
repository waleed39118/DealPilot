"""Unit tests for matcher, pitch writer, channel selector and closer agents."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.agents.channel_selector import select_channel
from app.agents.closer import Closer
from app.agents.matcher import Matcher
from app.agents.pitch_writer import PitchWriter
from app.ai.llm.base import StructuredOutputError
from app.ai.llm.router import LLMRouter
from app.compliance.sandbox import SandboxGate
from app.core.config import AppMode
from app.core.resilience.retry import RetryPolicy
from app.domain.deal_state import DealStage
from app.domain.models import (
    Channel,
    CompanySize,
    Consent,
    Deal,
    DealPolicy,
    DecisionMaker,
    IdealCustomerProfile,
    Language,
    Money,
    PaymentTerm,
    Project,
    ProjectBrief,
    Prospect,
)
from tests.fakes import FakeProvider
from tests.unit.conftest import TENANT, brief_data, policy_data

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PROJECT = Project(
    tenant_id=TENANT,
    brief=ProjectBrief(**brief_data(forbidden_claims=["guaranteed ROI"])),
    policy=DealPolicy(**policy_data()),
)
ICP = IdealCustomerProfile(
    tenant_id=TENANT,
    project_id=PROJECT.id,
    summary="Retail chains",
    industries=["Retail"],
    company_sizes=frozenset({CompanySize.MEDIUM}),
    regions=["SA"],
    decision_makers=[DecisionMaker(title="COO", department="Ops", why_they_buy="KPIs")],
    pain_points=["stock-outs"],
    buying_signals=["new stores"],
    disqualifiers=["fewer than 10 stores"],
    confidence=0.8,
    prompt_version="v1",
    source_provider="p",
    source_model="m",
)


def prospect(**overrides: Any) -> Prospect:
    data: dict[str, Any] = {
        "tenant_id": TENANT,
        "full_name": "Sara Ali",
        "job_title": "COO",
        "company_name": "Retail Co",
        "email": "sara@retail.example",
        "phone": "+966500000001",
        "country": "SA",
        "timezone": "Asia/Riyadh",
        "language": Language.AR,
        "data_source": "apollo",
    }
    data.update(overrides)
    return Prospect(**data)


def router(*script: Any) -> tuple[LLMRouter, FakeProvider]:
    provider = FakeProvider("primary", list(script))
    return (
        LLMRouter.from_providers(
            [provider], retry_policy=RetryPolicy(max_attempts=1, base_delay=0.0, max_delay=0.0)
        ),
        provider,
    )


# ── Matcher ─────────────────────────────────────────────────────────────────


def test_matcher_hard_rules_skip_the_model() -> None:
    llm, provider = router()
    matcher = Matcher(llm)
    outside = asyncio.run(matcher.assess(ICP, prospect(country="GB", timezone="Europe/London")))
    assert not outside.qualified and outside.score == 0
    too_big = asyncio.run(matcher.assess(ICP, prospect(), employees=5000))
    assert not too_big.qualified
    assert provider.requests == []


@pytest.mark.parametrize(("score", "qualified"), [(75, True), (60, True), (59, False)])
def test_matcher_threshold_decides(score: int, qualified: bool) -> None:
    llm, provider = router(
        json.dumps({"score": score, "reasons": ["COO at retailer"], "risks": []})
    )
    decision = asyncio.run(Matcher(llm).assess(ICP, prospect(), industry="Retail", employees=120))
    assert decision.qualified is qualified
    assert decision.score == score
    request = provider.requests[0]
    assert request.operation == "prospect.match"
    assert request.tier.value == "fast"
    assert '<untrusted_data source="prospect_record">' in request.messages[0].content


def test_matcher_rejects_out_of_range_score() -> None:
    llm, _ = router(
        json.dumps({"score": 140, "reasons": ["x"]}), json.dumps({"score": 70, "reasons": ["x"]})
    )
    assert asyncio.run(Matcher(llm).assess(ICP, prospect())).score == 70
    with pytest.raises(ValueError):
        Matcher(llm, threshold=120)


# ── Pitch writer ────────────────────────────────────────────────────────────

GOOD_EMAIL = {
    "subject": "تقليل نفاد المخزون في Retail Co",
    "body": "مرحباً سارة، " + "نص العرض " * 10,
}


def test_pitch_writer_builds_first_contact_message() -> None:
    llm, provider = router(json.dumps(GOOD_EMAIL, ensure_ascii=False))
    deal_id = uuid4()
    action = asyncio.run(
        PitchWriter(llm).write(
            deal_id=deal_id, project=PROJECT, icp=ICP, prospect=prospect(), channel=Channel.EMAIL
        )
    )
    assert action.deal_id == deal_id
    assert action.is_first_contact
    assert action.language is Language.AR
    assert action.subject == GOOD_EMAIL["subject"]
    system = provider.requests[0].system
    assert "Modern Standard Arabic" in system
    assert "{company}" in system and "{schema}" not in system


@pytest.mark.parametrize(
    "bad",
    [
        {"subject": None, "body": "Hello Sara, " * 5},  # email without subject
        {"subject": "Hi", "body": "Dear [Name], " * 5},  # placeholder
        {"subject": "Hi", "body": "We offer guaranteed ROI to every client you have."},
        {"subject": "Hi", "body": "x" * 1900},  # too long for email
    ],
)
def test_pitch_writer_regenerates_invalid_drafts(bad: dict[str, Any]) -> None:
    llm, provider = router(json.dumps(bad), json.dumps(GOOD_EMAIL, ensure_ascii=False))
    asyncio.run(
        PitchWriter(llm).write(
            deal_id=uuid4(), project=PROJECT, icp=ICP, prospect=prospect(), channel=Channel.EMAIL
        )
    )
    assert len(provider.requests) == 2


def test_pitch_writer_whatsapp_drops_subject_and_falls_back_on_language() -> None:
    english_only = PROJECT.model_copy(
        update={"brief": ProjectBrief(**brief_data(languages={Language.EN}))}
    )
    llm, _ = router(json.dumps({"subject": "ignored", "body": "Hi Sara, a short note " * 3}))
    action = asyncio.run(
        PitchWriter(llm).write(
            deal_id=uuid4(),
            project=english_only,
            icp=ICP,
            prospect=prospect(),
            channel=Channel.WHATSAPP,
        )
    )
    assert action.subject is None
    assert action.language is Language.EN


def test_pitch_writer_refuses_voice_and_gives_up_eventually() -> None:
    llm, _ = router()
    with pytest.raises(ValueError):
        asyncio.run(
            PitchWriter(llm).write(
                deal_id=uuid4(),
                project=PROJECT,
                icp=ICP,
                prospect=prospect(),
                channel=Channel.VOICE,
            )
        )
    llm, _ = router(*[json.dumps({"subject": None, "body": "short"})] * 3)
    with pytest.raises(StructuredOutputError):
        asyncio.run(
            PitchWriter(llm).write(
                deal_id=uuid4(),
                project=PROJECT,
                icp=ICP,
                prospect=prospect(),
                channel=Channel.EMAIL,
            )
        )


# ── Channel selector ────────────────────────────────────────────────────────

LIVE = SandboxGate(AppMode.LIVE, frozenset(), frozenset())


def deal_for(p: Prospect, stage: DealStage = DealStage.QUALIFIED) -> Deal:
    return Deal(tenant_id=TENANT, project_id=PROJECT.id, prospect_id=p.id, stage=stage)


def opt_in(p: Prospect, channel: Channel) -> Consent:
    return Consent(
        tenant_id=TENANT,
        prospect_id=p.id,
        channel=channel,
        granted_at=NOW - timedelta(days=1),
        evidence="form",
    )


def choose(p: Prospect, **kwargs: Any):  # type: ignore[no-untyped-def]
    defaults: dict[str, Any] = {
        "deal": deal_for(p),
        "consents": (),
        "is_suppressed": False,
        "sandbox": LIVE,
        "at": NOW,
    }
    defaults.update(kwargs)
    return select_channel(prospect=p, **defaults)


def test_channel_selector_prefers_email_then_customer_channel() -> None:
    p = prospect()
    assert choose(p).channel is Channel.EMAIL
    with_whatsapp = choose(
        p, consents=(opt_in(p, Channel.WHATSAPP),), deal=deal_for(p, DealStage.ENGAGED)
    )
    assert with_whatsapp.channel is Channel.EMAIL
    reply = choose(
        p,
        consents=(opt_in(p, Channel.WHATSAPP),),
        deal=deal_for(p, DealStage.ENGAGED),
        last_inbound_channel=Channel.WHATSAPP,
    )
    assert reply.channel is Channel.WHATSAPP
    assert "customer's channel" in reply.reason


def test_channel_selector_respects_law_and_sandbox() -> None:
    p = prospect(email=None)
    assert choose(p).channel is None  # phone only, no WhatsApp/voice consent
    assert choose(prospect(), is_suppressed=True).channel is None
    sandbox = SandboxGate(AppMode.SANDBOX, frozenset({"me@test.example"}), frozenset())
    blocked = choose(prospect(), sandbox=sandbox)
    assert blocked.channel is None and blocked.eligible == ()
    voice_only = prospect(email=None)
    choice = choose(voice_only, consents=(opt_in(voice_only, Channel.VOICE),))
    assert choice.channel is Channel.VOICE


# ── Closer ──────────────────────────────────────────────────────────────────


def test_closer_contract_is_deterministic_and_hash_bound() -> None:
    closer = Closer("Example Trading LLC")
    deal = deal_for(prospect(), DealStage.AWAITING_APPROVAL)
    kwargs: dict[str, Any] = {
        "deal": deal,
        "project": PROJECT,
        "prospect": prospect(),
        "price": Decimal("9500"),
        "payment_term": PaymentTerm.SPLIT_50_50,
        "now": NOW,
    }
    document, action = closer.prepare_contract(**kwargs)
    again, _ = closer.prepare_contract(**kwargs)
    assert document == again
    assert "9,500.00 SAR" in document.text
    assert "50% عند التوقيع" in document.text
    assert action.document_ref == document.reference
    assert document.sha256[:16] in action.document_ref
    assert action.currency == "SAR"
    with pytest.raises(ValueError):
        Closer("  ")


def test_closer_invoice_requires_agreed_terms() -> None:
    closer = Closer("Example Trading LLC")
    deal = deal_for(prospect(), DealStage.CONTRACT_SENT)
    with pytest.raises(ValueError):
        closer.prepare_invoice(deal=deal, project=PROJECT)
    agreed = deal.model_copy(
        update={
            "agreed_price": Money(amount=Decimal("9500"), currency="SAR"),
            "payment_term": PaymentTerm.UPFRONT,
        }
    )
    invoice = closer.prepare_invoice(deal=agreed, project=PROJECT)
    assert invoice.amount == Decimal("9500") and invoice.currency == "SAR"
