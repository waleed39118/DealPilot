"""
Deterministic sandbox data source.

Generates realistic-looking contacts for a query without any network access. All email
addresses use the reserved ``example.com`` domain (RFC 2606), so nothing generated here
can ever reach a real person, and the sandbox gate would block it anyway.
"""

from __future__ import annotations

import hashlib

from app.data_sources.base import SIZE_RANGES, EmailStatus, ProspectQuery, SourcedContact
from app.data_sources.countries import default_timezone

_FIRST = ("Sara", "Omar", "Lina", "Khalid", "Maya", "Yousef", "Noor", "Faisal", "Hana", "Tariq")
_LAST = ("Haddad", "Rahman", "Saleh", "Nasser", "Aziz", "Mansour", "Karim", "Hamdan")


class MockProspectSource:
    name = "sandbox"

    async def search(self, query: ProspectQuery) -> list[SourcedContact]:
        contacts = []
        sizes = sorted(query.company_sizes)
        for index in range(query.limit):
            digest = hashlib.sha256(f"{query.model_dump_json()}|{index}".encode()).digest()
            first = _FIRST[digest[0] % len(_FIRST)]
            last = _LAST[digest[1] % len(_LAST)]
            region = query.regions[digest[2] % len(query.regions)]
            industry = query.industries[digest[3] % len(query.industries)]
            title = query.titles[digest[4] % len(query.titles)]
            low, high = SIZE_RANGES[sizes[digest[5] % len(sizes)]]
            employees = low + digest[6] % ((high or low * 3) - low + 1)
            company = f"{last} {industry.split()[0]} Co {index + 1}"
            slug = company.lower().replace(" ", "-")
            contacts.append(
                SourcedContact(
                    full_name=f"{first} {last}",
                    job_title=title,
                    company_name=company,
                    company_domain=f"{slug}.example.com",
                    email=f"{first.lower()}.{last.lower()}@{slug}.example.com",
                    email_verified_by_source=True,
                    country=region,
                    timezone=default_timezone(region),
                    industry=industry,
                    employees=employees,
                    source=self.name,
                    source_reference=f"sandbox-{digest.hex()[:12]}",
                )
            )
        return contacts

    async def check(self) -> None:
        return None


class MockEmailVerifier:
    name = "sandbox_verifier"

    async def verify(self, email: str) -> EmailStatus:
        undeliverable = email.split("@")[0].endswith(".invalid")
        return EmailStatus(
            deliverable=not undeliverable, detail="undeliverable" if undeliverable else "valid"
        )

    async def check(self) -> None:
        return None
