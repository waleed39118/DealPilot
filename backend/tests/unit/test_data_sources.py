"""Unit tests for prospect data sources (mock transport, no network)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.core.errors import AuthError, RateLimitedError
from app.data_sources.apollo import ApolloSource
from app.data_sources.base import ProspectQuery, size_band
from app.data_sources.countries import (
    UnsupportedCountryError,
    code_for_name,
    country_name,
    default_timezone,
)
from app.data_sources.hunter import HunterVerifier
from app.data_sources.mock import MockEmailVerifier, MockProspectSource
from app.domain.models import CompanySize

KEY = "apollo-secret-key"
QUERY = ProspectQuery(
    industries=["Retail"],
    company_sizes=frozenset({CompanySize.MEDIUM, CompanySize.ENTERPRISE}),
    regions=["SA", "AE"],
    titles=["COO"],
    limit=5,
)


def client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def person(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "p1",
        "first_name": "Sara",
        "last_name": "Ali",
        "title": "COO",
        "email": "Sara@Retail.example",
        "email_status": "verified",
        "country": "Saudi Arabia",
        "time_zone": "Asia/Riyadh",
        "organization": {
            "name": "Retail Co",
            "primary_domain": "retail.example",
            "industry": "retail",
            "estimated_num_employees": 120,
        },
    }
    data.update(overrides)
    return data


def test_country_helpers() -> None:
    assert country_name("sa") == "Saudi Arabia"
    assert default_timezone("AE") == "Asia/Dubai"
    assert code_for_name(" united arab emirates ") == "AE"
    assert code_for_name(None) is None
    with pytest.raises(UnsupportedCountryError):
        country_name("ZZ")


@pytest.mark.parametrize(
    ("employees", "band"),
    [
        (None, None),
        (0, None),
        (5, CompanySize.MICRO),
        (49, CompanySize.SMALL),
        (5000, CompanySize.ENTERPRISE),
    ],
)
def test_size_band(employees: int | None, band: CompanySize | None) -> None:
    assert size_band(employees) is band


def test_apollo_request_and_mapping() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["x-api-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "people": [
                    person(),
                    person(id="p2", email="email_not_unlocked@domain.com", email_status=None),
                    person(id="p3", country="Atlantis"),
                    person(id=None),
                    "garbage",
                ]
            },
        )

    contacts = asyncio.run(ApolloSource(KEY, client=client(handler)).search(QUERY))
    assert seen["url"].endswith("/mixed_people/search")
    assert seen["key"] == KEY
    body = seen["body"]
    assert body["person_locations"] == ["Saudi Arabia", "United Arab Emirates"]
    assert body["organization_num_employees_ranges"] == ["50,249", "1000,1000000"]
    assert body["per_page"] == 5
    assert [c.source_reference for c in contacts] == ["p1", "p2"]
    first, second = contacts
    assert first.email == "sara@retail.example"
    assert first.email_verified_by_source
    assert first.country == "SA"
    assert second.email is None  # placeholder discarded, never guessed


def test_apollo_errors_redact_key() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": f"invalid key {KEY}"})

    with pytest.raises(AuthError) as exc_info:
        asyncio.run(ApolloSource(KEY, client=client(handler)).search(QUERY))
    assert KEY not in str(exc_info.value)

    def limited(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "30"})

    with pytest.raises(RateLimitedError):
        asyncio.run(ApolloSource(KEY, client=client(limited)).search(QUERY))


def test_hunter_verification_mapping() -> None:
    results = iter(["deliverable", "undeliverable", "risky"])

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "hunter-key"
        assert "hunter-key" not in str(request.url)
        assert request.url.params["email"] == "a@b.example"
        return httpx.Response(200, json={"data": {"result": next(results), "status": "x"}})

    verifier = HunterVerifier("hunter-key", client=client(handler))
    outcomes = [asyncio.run(verifier.verify("a@b.example")).deliverable for _ in range(3)]
    assert outcomes == [True, False, None]


def test_constructors_require_keys_and_https() -> None:
    with pytest.raises(ValueError):
        ApolloSource("")
    with pytest.raises(ValueError):
        HunterVerifier("k", base_url="http://api.hunter.example")


def test_mock_source_is_deterministic_and_safe() -> None:
    source = MockProspectSource()
    first = asyncio.run(source.search(QUERY))
    second = asyncio.run(source.search(QUERY))
    assert first == second
    assert len(first) == 5
    for contact in first:
        assert contact.email and contact.email.endswith(".example.com")
        assert contact.country in QUERY.regions
        assert size_band(contact.employees) in QUERY.company_sizes
    status = asyncio.run(MockEmailVerifier().verify("x.invalid@a.example.com"))
    assert status.deliverable is False
