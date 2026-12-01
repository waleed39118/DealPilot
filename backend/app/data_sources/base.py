"""
Prospect data sources: licensed B2B providers only (no scraping).

``ProspectQuery`` is derived from an ideal customer profile. Every ``SourcedContact``
records which provider supplied it and the provider's own record id, so the origin of
each contact can be disclosed (GDPR Art. 14) and the record can be erased on request.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import Field

from app.domain.models import CompanySize, DomainModel, IdealCustomerProfile, ShortText


class EmailStatus(DomainModel):
    deliverable: bool | None = Field(description="None when the provider could not tell.")
    detail: ShortText


class ProspectQuery(DomainModel):
    industries: list[ShortText] = Field(min_length=1)
    company_sizes: frozenset[CompanySize] = Field(min_length=1)
    regions: list[str] = Field(min_length=1)
    titles: list[ShortText] = Field(min_length=1)
    limit: int = Field(default=25, ge=1, le=100)

    @classmethod
    def from_icp(cls, icp: IdealCustomerProfile, *, limit: int = 25) -> ProspectQuery:
        return cls(
            industries=icp.industries,
            company_sizes=icp.company_sizes,
            regions=icp.regions,
            titles=[maker.title for maker in icp.decision_makers],
            limit=limit,
        )


class SourcedContact(DomainModel):
    full_name: ShortText
    job_title: ShortText | None = None
    company_name: ShortText
    company_domain: ShortText | None = None
    email: str | None = None
    email_verified_by_source: bool = False
    phone: str | None = None
    country: str = Field(pattern=r"^[A-Z]{2}$")
    timezone: str | None = None
    industry: ShortText | None = None
    employees: int | None = Field(default=None, ge=0)
    source: ShortText
    source_reference: ShortText


class ProspectSource(Protocol):
    name: str

    async def search(self, query: ProspectQuery) -> list[SourcedContact]:
        """Raise ``DealPilotError`` subclasses on provider failure."""
        ...

    async def check(self) -> None: ...


class EmailVerifier(Protocol):
    name: str

    async def verify(self, email: str) -> EmailStatus: ...

    async def check(self) -> None: ...


SIZE_RANGES: dict[CompanySize, tuple[int, int | None]] = {
    CompanySize.MICRO: (1, 9),
    CompanySize.SMALL: (10, 49),
    CompanySize.MEDIUM: (50, 249),
    CompanySize.LARGE: (250, 999),
    CompanySize.ENTERPRISE: (1000, None),
}


def size_band(employees: int | None) -> CompanySize | None:
    if employees is None or employees <= 0:
        return None
    for band, (low, high) in SIZE_RANGES.items():
        if employees >= low and (high is None or employees <= high):
            return band
    return None
