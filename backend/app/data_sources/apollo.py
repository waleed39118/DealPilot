"""
Apollo.io people search adapter (licensed B2B contact database).

Endpoint: ``POST {base_url}/mixed_people/search`` with the ``x-api-key`` header.
Apollo hides unrevealed emails behind placeholder addresses; those are discarded rather
than guessed. The response mapping is defensive: missing or unexpected fields drop the
individual record, never the whole batch.

Verify field names against the current Apollo API reference with a sandbox key before
going live; the adapter is covered by mocked tests only.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.http import default_client, send_json, validate_base_url
from app.data_sources.base import SIZE_RANGES, ProspectQuery, SourcedContact
from app.data_sources.countries import code_for_name, country_name

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.apollo.io/api/v1"
_PLACEHOLDER_MARKERS = ("email_not_unlocked", "domain.com")
_VERIFIED_STATUSES = frozenset({"verified"})


class ApolloSource:
    name = "apollo"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("Apollo API key is missing")
        self._api_key = api_key
        self._base_url = validate_base_url(base_url)
        self._client = client or default_client()

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key, "Content-Type": "application/json"}

    async def search(self, query: ProspectQuery) -> list[SourcedContact]:
        ranges = []
        for size in sorted(query.company_sizes, key=lambda band: SIZE_RANGES[band][0]):
            low, high = SIZE_RANGES[size]
            ranges.append(f"{low},{high if high is not None else 1000000}")
        payload: dict[str, Any] = {
            "person_titles": query.titles,
            "person_locations": [country_name(code) for code in query.regions],
            "organization_num_employees_ranges": ranges,
            "q_organization_keyword_tags": query.industries,
            "page": 1,
            "per_page": query.limit,
        }
        body = await send_json(
            self._client,
            "POST",
            f"{self._base_url}/mixed_people/search",
            provider=self.name,
            redact=(self._api_key,),
            headers=self._headers(),
            json=payload,
        )
        people = body.get("people") if isinstance(body, dict) else None
        contacts = []
        for person in people or []:
            contact = self._to_contact(person)
            if contact is not None:
                contacts.append(contact)
        return contacts

    async def check(self) -> None:
        await send_json(
            self._client,
            "GET",
            f"{self._base_url}/auth/health",
            provider=self.name,
            redact=(self._api_key,),
            headers=self._headers(),
        )

    def _to_contact(self, person: Any) -> SourcedContact | None:
        if not isinstance(person, dict):
            return None
        organization = person.get("organization") or {}
        country = code_for_name(person.get("country"))
        name = person.get("name") or " ".join(
            part for part in (person.get("first_name"), person.get("last_name")) if part
        )
        company = organization.get("name") if isinstance(organization, dict) else None
        if not (person.get("id") and name and company and country):
            return None
        email = person.get("email")
        if not isinstance(email, str) or any(m in email for m in _PLACEHOLDER_MARKERS):
            email = None
        try:
            return SourcedContact(
                full_name=str(name)[:200],
                job_title=(str(person["title"])[:200] if person.get("title") else None),
                company_name=str(company)[:200],
                company_domain=organization.get("primary_domain"),
                email=email.lower() if email else None,
                email_verified_by_source=person.get("email_status") in _VERIFIED_STATUSES,
                phone=None,
                country=country,
                timezone=person.get("time_zone"),
                industry=organization.get("industry"),
                employees=organization.get("estimated_num_employees"),
                source=self.name,
                source_reference=str(person["id"])[:200],
            )
        except ValueError:
            logger.info("apollo record %s skipped: invalid fields", person.get("id"))
            return None
