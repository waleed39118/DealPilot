"""
Prospector agent: ideal customer profile → new, lawful, de-duplicated prospects.

Pipeline (deterministic, no language model involved):
1. Query every configured licensed source, each behind its own circuit breaker and retry
   policy. A failing source is reported as an incident and skipped; prospecting only
   fails if every source fails.
2. De-duplicate across sources (email first, then name + company).
3. Drop contacts outside the ICP (country, company size), already known contacts and
   suppressed contacts (opt-outs, erasure requests) — before anything is stored.
4. Verify emails not already verified by their source; undeliverable addresses are dropped.
5. Build ``Prospect`` records with data source, source record id and lawful basis.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.errors import AllProvidersFailedError, DealPilotError, to_dealpilot_error
from app.core.resilience.circuit_breaker import CircuitBreaker
from app.core.resilience.retry import RetryPolicy, retry_async
from app.data_sources.base import (
    EmailVerifier,
    ProspectQuery,
    ProspectSource,
    SourcedContact,
    size_band,
)
from app.data_sources.countries import UnsupportedCountryError, default_timezone
from app.domain.models import IdealCustomerProfile, Language, LawfulBasis, Prospect
from app.healing.diagnostics import diagnose
from app.healing.incidents import IncidentManager
from app.telemetry.events import ActivityEvent, EventBus, EventType, Severity

logger = logging.getLogger(__name__)

ARABIC_MARKETS = frozenset(
    {"SA", "AE", "KW", "QA", "BH", "OM", "JO", "LB", "IQ", "EG", "MA", "DZ", "TN", "LY"}
)


class ContactRegistry(Protocol):
    """Lookups against stored data (implemented by the database layer)."""

    async def is_suppressed(
        self, tenant_id: UUID, *, email: str | None, phone: str | None
    ) -> bool: ...

    async def is_known(self, tenant_id: UUID, contact: SourcedContact) -> bool: ...


@dataclass(frozen=True, slots=True)
class ProspectingResult:
    prospects: tuple[Prospect, ...]
    skipped: dict[str, int] = field(default_factory=dict)
    failed_sources: tuple[str, ...] = ()
    # Firmographics from the source, by prospect id (industry, company size) for matching.
    sources: Mapping[UUID, SourcedContact] = field(default_factory=dict)


class Prospector:
    def __init__(
        self,
        sources: Sequence[ProspectSource],
        registry: ContactRegistry,
        bus: EventBus,
        *,
        verifier: EmailVerifier | None = None,
        incidents: IncidentManager | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        if not sources:
            raise ValueError("at least one prospect source is required")
        self._sources = list(sources)
        self._breakers = {s.name: CircuitBreaker(s.name, failure_threshold=3) for s in sources}
        self._registry = registry
        self._bus = bus
        self._verifier = verifier
        self._incidents = incidents
        self._retry = retry_policy or RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=15.0)

    async def find(self, icp: IdealCustomerProfile, *, limit: int = 25) -> ProspectingResult:
        query = ProspectQuery.from_icp(icp, limit=limit)
        contacts, failed = await self._collect(query)
        skipped: Counter[str] = Counter()
        prospects: list[Prospect] = []
        origins: dict[UUID, SourcedContact] = {}
        seen: set[str] = set()

        for contact in contacts:
            reason = await self._rejection_reason(icp, contact, seen)
            if reason is not None:
                skipped[reason] += 1
                continue
            prospect = self._to_prospect(icp.tenant_id, contact)
            if prospect is None:
                skipped["invalid_record"] += 1
                continue
            prospects.append(prospect)
            origins[prospect.id] = contact
            if len(prospects) >= limit:
                break

        result = ProspectingResult(tuple(prospects), dict(skipped), tuple(failed), origins)
        await self._publish(icp, result)
        return result

    # ── Collection ──────────────────────────────────────────────────────────
    async def _collect(self, query: ProspectQuery) -> tuple[list[SourcedContact], list[str]]:
        contacts: list[SourcedContact] = []
        failed: list[str] = []
        errors: list[DealPilotError] = []
        for source in self._sources:
            try:
                found = await self._breakers[source.name].call(
                    partial(
                        retry_async,
                        partial(source.search, query),
                        operation="prospects.search",
                        policy=self._retry,
                        provider=source.name,
                        retry_ambiguous=True,  # searching has no side effect
                    )
                )
            except Exception as exc:
                error = to_dealpilot_error(exc, provider=source.name)
                errors.append(error)
                failed.append(source.name)
                await self._report(error, source.name)
                continue
            contacts.extend(found)
        if len(failed) == len(self._sources):
            raise AllProvidersFailedError("prospects.search", errors)
        return contacts, failed

    async def _report(self, error: DealPilotError, source: str) -> None:
        if self._incidents is None:
            logger.warning("prospect source %s failed: %s", source, error)
            return
        await self._incidents.report(
            diagnose(error, provider=source),
            operation="prospects.search",
            action_taken=f"continued with the remaining sources; {source} skipped",
        )

    # ── Filtering ───────────────────────────────────────────────────────────
    async def _rejection_reason(
        self, icp: IdealCustomerProfile, contact: SourcedContact, seen: set[str]
    ) -> str | None:
        keys = {f"name:{contact.full_name.lower()}|{contact.company_name.lower()}"}
        if contact.email:
            keys.add(f"email:{contact.email.lower()}")
        if keys & seen:
            return "duplicate"
        seen.update(keys)

        if contact.email is None and contact.phone is None:
            return "no_contact_details"
        if contact.country not in icp.regions:
            return "outside_target_regions"
        band = size_band(contact.employees)
        if band is not None and band not in icp.company_sizes:
            return "outside_company_size"
        if await self._registry.is_suppressed(
            icp.tenant_id, email=contact.email, phone=contact.phone
        ):
            return "suppressed"
        if await self._registry.is_known(icp.tenant_id, contact):
            return "already_known"
        if contact.email and not contact.email_verified_by_source and self._verifier is not None:
            try:
                status = await self._verifier.verify(contact.email)
            except Exception as exc:  # verification is best effort; never blocks prospecting
                logger.info("email verification unavailable: %s", type(exc).__name__)
            else:
                if status.deliverable is False:
                    return "undeliverable_email"
        return None

    def _to_prospect(self, tenant_id: UUID, contact: SourcedContact) -> Prospect | None:
        try:
            return Prospect(
                tenant_id=tenant_id,
                full_name=contact.full_name,
                job_title=contact.job_title,
                company_name=contact.company_name,
                email=contact.email,
                phone=contact.phone,
                country=contact.country,
                timezone=_timezone_for(contact),
                language=Language.AR if contact.country in ARABIC_MARKETS else Language.EN,
                data_source=contact.source,
                source_reference=contact.source_reference,
                lawful_basis=LawfulBasis.LEGITIMATE_INTEREST,
            )
        except (ValueError, UnsupportedCountryError):
            return None

    async def _publish(self, icp: IdealCustomerProfile, result: ProspectingResult) -> None:
        found = len(result.prospects)
        await self._bus.publish(
            ActivityEvent(
                tenant_id=icp.tenant_id,
                project_id=icp.project_id,
                type=EventType.PROSPECTS_FOUND,
                severity=Severity.SUCCESS if found else Severity.WARNING,
                code="prospects.found" if found else "prospects.none_found",
                summary=f"{found} new prospects found"
                + (
                    f"; sources unavailable: {', '.join(result.failed_sources)}"
                    if result.failed_sources
                    else ""
                ),
                params={
                    "found": found,
                    "skipped": sum(result.skipped.values()),
                    "suppressed": result.skipped.get("suppressed", 0),
                    "failed_sources": ",".join(result.failed_sources)[:500],
                },
                push=found == 0,
            )
        )


def _timezone_for(contact: SourcedContact) -> str:
    if contact.timezone:
        try:
            ZoneInfo(contact.timezone)
            return contact.timezone
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return default_timezone(contact.country)
