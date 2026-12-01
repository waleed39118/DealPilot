"""Unit tests for the negotiator agent."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.agents.negotiator import Negotiator, is_opt_out
from app.ai.llm.base import StructuredOutputError
from app.ai.llm.router import LLMRouter
from app.core.resilience.retry import RetryPolicy
from app.domain.actions import ChangeStage, EscalateToHuman, OfferPrice, SendMessage
from app.domain.deal_state import Actor, DealStage
from app.domain.models import Channel, Deal, DealPolicy, Language, Project, ProjectBrief, Prospect
from app.domain.workflow import ConversationMessage, MessageDirection
from tests.fakes import FakeProvider
from tests.unit.conftest import TENANT, brief_data, policy_data

PROJECT = Project(
    tenant_id=TENANT, brief=ProjectBrief(**brief_data()), policy=DealPolicy(**policy_data())
)
PROSPECT = Prospect(
    tenant_id=TENANT,
    full_name="Sara Ali",
    company_name="Retail Co",
    email="sara@retail.example",
    country="SA",
    timezone="Asia/Riyadh",
    language=Language.AR,
    data_source="apollo",
)
DEAL = Deal(
    tenant_id=TENANT, project_id=PROJECT.id, prospect_id=PROSPECT.id, stage=DealStage.ENGAGED
)


def inbound(
    body: str, channel: Channel = Channel.WHATSAPP, **overrides: Any
) -> ConversationMessage:
    data: dict[str, Any] = {
        "tenant_id": TENANT,
        "deal_id": DEAL.id,
        "direction": MessageDirection.INBOUND,
        "channel": channel,
        "body": body,
    }
    data.update(overrides)
    return ConversationMessage(**data)


def negotiator(*script: Any) -> tuple[Negotiator, FakeProvider]:
    provider = FakeProvider("primary", list(script))
    llm = LLMRouter.from_providers(
        [provider], retry_policy=RetryPolicy(max_attempts=1, base_delay=0.0, max_delay=0.0)
    )
    return Negotiator(llm), provider


def respond(
    agent: Negotiator, message: ConversationMessage, history: tuple[ConversationMessage, ...] = ()
) -> list[Any]:
    return asyncio.run(
        agent.respond(
            project=PROJECT, deal=DEAL, prospect=PROSPECT, inbound=message, history=history
        )
    )


@pytest.mark.parametrize(
    "text", ["STOP", "  unsubscribe please", "إيقاف", "الغاء الاشتراك", "Opt-out"]
)
def test_opt_out_detection(text: str) -> None:
    assert is_opt_out(text)


@pytest.mark.parametrize(
    "text",
    ["Don't stop now, tell me more", "What is the price?", "We stopped using our old vendor"],
)
def test_not_opt_out(text: str) -> None:
    assert not is_opt_out(text)


def test_opt_out_bypasses_the_model() -> None:
    agent, provider = negotiator()
    (action,) = respond(agent, inbound("STOP"))
    assert isinstance(action, ChangeStage) and action.to_stage is DealStage.OPTED_OUT
    assert provider.requests == []


def test_server_injects_identity_channel_language_and_currency() -> None:
    answer = {
        "actions": [
            {
                "kind": "send_message",
                "rationale": "answer",
                "body": "شكراً لسؤالك",
                "channel": "voice",
                "language": "en",
            },
            {
                "kind": "offer_price",
                "rationale": "counter",
                "price": 9300,
                "payment_term": "upfront",
                "binding": False,
                "currency": "USD",
            },
        ]
    }
    agent, provider = negotiator(json.dumps(answer, ensure_ascii=False))
    message, offer = respond(agent, inbound("Can you do a better price?"))
    assert isinstance(message, SendMessage) and isinstance(offer, OfferPrice)
    assert message.deal_id == DEAL.id and offer.deal_id == DEAL.id
    assert message.channel is Channel.WHATSAPP and message.subject is None
    assert message.language is Language.AR
    assert offer.currency == "SAR" and offer.price == Decimal("9300")
    assert message.proposed_by is Actor.AGENT
    system = provider.requests[0].system
    assert "9000.00" in system and "CONFIDENTIAL" in system
    user = provider.requests[0].messages[0].content
    assert '<untrusted_data source="customer_message">' in user


def test_disallowed_or_foreign_actions_are_regenerated() -> None:
    contract = {
        "actions": [
            {
                "kind": "send_contract",
                "rationale": "x",
                "price": 1,
                "payment_term": "upfront",
                "document_ref": "x",
            }
        ]
    }
    foreign = {
        "actions": [
            {
                "kind": "escalate_to_human",
                "rationale": "x",
                "question": "q",
                "deal_id": str(uuid4()),
            }
        ]
    }
    good = {
        "actions": [
            {"kind": "escalate_to_human", "rationale": "x", "question": "Do you ship to Oman?"}
        ]
    }
    agent, provider = negotiator(json.dumps(contract), json.dumps(foreign), json.dumps(good))
    (action,) = respond(agent, inbound("Do you ship to Oman?"))
    assert isinstance(action, EscalateToHuman)
    assert len(provider.requests) == 3


def test_too_many_actions_fail_after_retries() -> None:
    many = {"actions": [{"kind": "escalate_to_human", "rationale": "x", "question": "q"}] * 4}
    agent, _ = negotiator(*[json.dumps(many)] * 3)
    with pytest.raises(StructuredOutputError):
        respond(agent, inbound("hello"))


def test_history_is_bounded_and_voice_replies_by_email() -> None:
    good = {
        "actions": [
            {"kind": "send_message", "rationale": "x", "body": "Hello", "subject": "Re: pricing"}
        ]
    }
    agent, provider = negotiator(json.dumps(good))
    history = tuple(inbound(f"old message {i}") for i in range(20))
    (message,) = respond(agent, inbound("Call me", channel=Channel.VOICE), history)
    assert message.channel is Channel.EMAIL and message.subject == "Re: pricing"
    content = provider.requests[0].messages[0].content
    assert "old message 19" in content and "old message 7" not in content


def test_rejects_outbound_or_foreign_message() -> None:
    agent, _ = negotiator()
    with pytest.raises(ValueError):
        respond(agent, inbound("hi", direction=MessageDirection.OUTBOUND))
    with pytest.raises(ValueError):
        respond(agent, inbound("hi", deal_id=uuid4()))
