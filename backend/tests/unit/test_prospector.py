"""Unit tests for the prospector agent."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest

from app.agents.prospector import Prospector
from app.core.errors import AllProvidersFailedError, AuthError
from app.core.resilience.retry import RetryPolicy
from app.data_sources.base import EmailStatus, ProspectQuery, SourcedContact
from app.domain.models import CompanySize, DecisionMaker, IdealCustomerProfile, Language
from app.healing.incidents import IncidentManager, InMemoryIncidentStore
from app.telemetry.events import EventBus, EventType, InMemorySink
from tests.unit.conftest import TENANT

ICP = IdealCustomerProfile(
    tenant_id=TENANT,
    project_id=uuid4(),
    summary="Retail chains",
    industries=["Retail"],
    company_sizes=frozenset({CompanySize.MEDIUM}),
    regions=["SA", "GB"],
    decision_makers=[DecisionMaker(title="COO", department="Ops", why_they_buy="KPIs")],
    pain_points=["stock-outs"],
    buying_signals=["new stores"],
    confidence=0.8,
    prompt_version="v1",
    source_provider="p",
    source_model="m",
)


def contact(ref: str, **overrides: object) -> SourcedContact:
    data: dict[str, object] = {
        "full_name": f"Person {ref}",
        "company_name": f"Company {ref}",
        "email": f"{ref}@company.example",
        "email_verified_by_source": True,
        "country": "SA",
        "employees": 100,
        "source": "src",
        "source_reference": ref,
    }
    data.update(overrides)
    return SourcedContact(**data)  # type: ignore[arg-type]


@dataclass
class StaticSource:
    name: str
    contacts: list[SourcedContact] = field(default_factory=list)
    error: Exception | None = None

    async def search(self, query: ProspectQuery) -> list[SourcedContact]:
        if self.error:
            raise self.error
        return list(self.contacts)

    async def check(self) -> None:
        return None


@dataclass
class Registry:
    suppressed: set[str] = field(default_factory=set)
    known: set[str] = field(default_factory=set)

    async def is_suppressed(self, tenant_id: UUID, *, email: str | None, phone: str | None) -> bool:
        return email in self.suppressed

    async def is_known(self, tenant_id: UUID, contact: SourcedContact) -> bool:
        return contact.source_reference in self.known


class Verifier:
    name = "verifier"

    async def verify(self, email: str) -> EmailStatus:
        return EmailStatus(deliverable=not email.startswith("bad"), detail="x")

    async def check(self) -> None:
        return None


NO_RETRY = RetryPolicy(max_attempts=1, base_delay=0.0, max_delay=0.0)


def run(prospector: Prospector, limit: int = 25):  # type: ignore[no-untyped-def]
    return asyncio.run(prospector.find(ICP, limit=limit))


def test_full_filtering_pipeline() -> None:
    source = StaticSource(
        "src",
        [
            contact("a"),
            contact("a2", email="A@company.example"),  # duplicate email (case-insensitive)
            contact("b", country="FR"),  # outside regions
            contact("c", employees=5000),  # outside size
            contact("d"),  # suppressed
            contact("e"),  # already known
            contact("f", email="bad@x.example", email_verified_by_source=False),
            contact("g", email=None),  # no contact details
            contact("h", country="GB", timezone="Not/AZone"),
            contact("i", employees=None),  # unknown size is kept
        ],
    )
    registry = Registry(suppressed={"d@company.example"}, known={"e"})
    sink = InMemorySink()
    prospector = Prospector(
        [source], registry, EventBus([sink]), verifier=Verifier(), retry_policy=NO_RETRY
    )
    result = run(prospector)

    assert [p.source_reference for p in result.prospects] == ["a", "h", "i"]
    assert result.skipped == {
        "duplicate": 1,
        "outside_target_regions": 1,
        "outside_company_size": 1,
        "suppressed": 1,
        "already_known": 1,
        "undeliverable_email": 1,
        "no_contact_details": 1,
    }
    saudi, british, _ = result.prospects
    assert result.sources[saudi.id].employees == 100  # firmographics kept for matching
    assert saudi.language is Language.AR
    assert saudi.timezone == "Asia/Riyadh"
    assert british.language is Language.EN
    assert british.timezone == "Europe/London"  # invalid provider zone replaced
    assert saudi.data_source == "src" and saudi.tenant_id == TENANT
    (event,) = sink.of_type(EventType.PROSPECTS_FOUND)
    assert event.params["found"] == 3 and event.params["suppressed"] == 1


def test_limit_and_cross_source_dedupe() -> None:
    one = StaticSource("one", [contact("a"), contact("b")])
    two = StaticSource("two", [contact("x", full_name="Person a", company_name="Company a")])
    result = run(Prospector([one, two], Registry(), EventBus(), retry_policy=NO_RETRY), limit=1)
    assert len(result.prospects) == 1


def test_failing_source_is_reported_and_others_continue() -> None:
    store = InMemoryIncidentStore()
    incidents = IncidentManager(store, EventBus())
    broken = StaticSource("broken", error=AuthError("revoked", provider="broken"))
    working = StaticSource("working", [contact("a")])
    sink = InMemorySink()
    prospector = Prospector(
        [broken, working], Registry(), EventBus([sink]), incidents=incidents, retry_policy=NO_RETRY
    )
    result = run(prospector)
    assert len(result.prospects) == 1
    assert result.failed_sources == ("broken",)
    (incident,) = store.incidents.values()
    assert incident.cause == "invalid_credentials"
    assert "unavailable: broken" in sink.events[0].summary


def test_all_sources_failing_raises() -> None:
    broken = StaticSource("broken", error=AuthError("revoked"))
    with pytest.raises(AllProvidersFailedError):
        run(Prospector([broken], Registry(), EventBus(), retry_policy=NO_RETRY))


def test_no_results_pushes_a_warning() -> None:
    sink = InMemorySink()
    run(Prospector([StaticSource("s")], Registry(), EventBus([sink]), retry_policy=NO_RETRY))
    assert sink.events[0].code == "prospects.none_found"
    assert sink.events[0].should_push


def test_requires_a_source() -> None:
    with pytest.raises(ValueError):
        Prospector([], Registry(), EventBus())
