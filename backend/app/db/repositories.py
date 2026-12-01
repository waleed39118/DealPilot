"""
PostgreSQL implementations of every storage port used by the agents and orchestrator.

* Personal data (email, phone, fax, message subject/body, contract text) is encrypted
  with the tenant cipher before it is written and decrypted only when read back here.
* Exact-match lookups use keyed blind indexes (``*_hash``), never plaintext.
* Deals use optimistic locking: an update only succeeds for the version that was read.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg

from app.agents.orchestrator import DealContext
from app.data_sources.base import SourcedContact
from app.db.cipher import TenantCipher
from app.domain.actions import PROPOSED_ACTION_ADAPTER
from app.domain.deal_state import Actor, DealStage, StageTransition
from app.domain.models import (
    Channel,
    Consent,
    Deal,
    DealPolicy,
    IcpContent,
    IdealCustomerProfile,
    Language,
    LawfulBasis,
    Money,
    PaymentTerm,
    Project,
    ProjectBrief,
    ProjectStatus,
    Prospect,
)
from app.domain.workflow import (
    ApprovalRequest,
    ApprovalStatus,
    ConcurrencyError,
    ConversationMessage,
    MessageDirection,
)
from app.healing.incidents import Incident, IncidentStatus
from app.telemetry.events import ActivityEvent, Severity


async def _init_connection(connection: asyncpg.Connection) -> None:
    await connection.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )


async def create_pool(dsn: str, *, min_size: int = 1, max_size: int = 10) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        dsn, min_size=min_size, max_size=max_size, init=_init_connection
    )
    if pool is None:  # pragma: no cover - asyncpg returns a pool or raises
        raise RuntimeError("could not create the database pool")
    return pool


# ── Projects & ICP ──────────────────────────────────────────────────────────


class ProjectStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create(self, project: Project) -> None:
        await self._pool.execute(
            "insert into projects (id, tenant_id, name, brief, policy, status, created_at) "
            "values ($1, $2, $3, $4, $5, $6, $7)",
            project.id,
            project.tenant_id,
            project.brief.name,
            project.brief.model_dump(mode="json"),
            project.policy.model_dump(mode="json"),
            project.status.value,
            project.created_at,
        )

    async def get(self, tenant_id: UUID, project_id: UUID) -> Project | None:
        row = await self._pool.fetchrow(
            "select * from projects where tenant_id = $1 and id = $2", tenant_id, project_id
        )
        return _project(row) if row else None

    async def list_all(self, tenant_id: UUID) -> list[Project]:
        rows = await self._pool.fetch(
            "select * from projects where tenant_id = $1 order by created_at desc", tenant_id
        )
        return [_project(row) for row in rows]

    async def set_status(self, tenant_id: UUID, project_id: UUID, status: ProjectStatus) -> bool:
        result = await self._pool.execute(
            "update projects set status = $3, updated_at = now() where tenant_id = $1 and id = $2",
            tenant_id,
            project_id,
            status.value,
        )
        return result.endswith(" 1")


def _project(row: asyncpg.Record) -> Project:
    return Project(
        id=row["id"],
        tenant_id=row["tenant_id"],
        brief=ProjectBrief.model_validate(row["brief"]),
        policy=DealPolicy.model_validate(row["policy"]),
        status=ProjectStatus(row["status"]),
        created_at=row["created_at"],
    )


class IcpStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def save(self, icp: IdealCustomerProfile) -> None:
        content = IcpContent.model_validate(
            icp.model_dump(include=set(IcpContent.model_fields))
        ).model_dump(mode="json")
        await self._pool.execute(
            "insert into icp_profiles (id, tenant_id, project_id, content, prompt_version, "
            "source_provider, source_model, generated_at) values ($1,$2,$3,$4,$5,$6,$7,$8)",
            icp.id,
            icp.tenant_id,
            icp.project_id,
            content,
            icp.prompt_version,
            icp.source_provider,
            icp.source_model,
            icp.generated_at,
        )

    async def latest(self, tenant_id: UUID, project_id: UUID) -> IdealCustomerProfile | None:
        row = await self._pool.fetchrow(
            "select * from icp_profiles where tenant_id = $1 and project_id = $2 "
            "order by generated_at desc limit 1",
            tenant_id,
            project_id,
        )
        if row is None:
            return None
        return IdealCustomerProfile(
            **row["content"],
            id=row["id"],
            tenant_id=row["tenant_id"],
            project_id=row["project_id"],
            prompt_version=row["prompt_version"],
            source_provider=row["source_provider"],
            source_model=row["source_model"],
            generated_at=row["generated_at"],
        )


# ── Prospects, consent, suppression ─────────────────────────────────────────


class ProspectStore:
    def __init__(self, pool: asyncpg.Pool, cipher: TenantCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    async def create(self, prospect: Prospect) -> bool:
        """Insert; returns False if the contact already exists for the tenant."""
        c, t, pid = self._cipher, prospect.tenant_id, prospect.id
        result = await self._pool.execute(
            "insert into prospects (id, tenant_id, full_name, job_title, company_name, email_enc, "
            "email_hash, phone_enc, phone_hash, fax_enc, country, timezone, language, data_source, "
            "source_reference, lawful_basis, collected_at) "
            "values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17) on conflict do nothing",
            pid,
            t,
            prospect.full_name,
            prospect.job_title,
            prospect.company_name,
            await c.encrypt_optional(t, "prospects.email", pid, prospect.email),
            c.lookup_hash(prospect.email) if prospect.email else None,
            await c.encrypt_optional(t, "prospects.phone", pid, prospect.phone),
            c.lookup_hash(prospect.phone) if prospect.phone else None,
            await c.encrypt_optional(t, "prospects.fax", pid, prospect.fax),
            prospect.country,
            prospect.timezone,
            prospect.language.value,
            prospect.data_source,
            prospect.source_reference,
            prospect.lawful_basis.value,
            prospect.collected_at,
        )
        return result.endswith(" 1")

    async def get(self, tenant_id: UUID, prospect_id: UUID) -> Prospect | None:
        row = await self._pool.fetchrow(
            "select * from prospects where tenant_id = $1 and id = $2", tenant_id, prospect_id
        )
        return await self._prospect(row) if row else None

    async def find_by_contact(self, tenant_id: UUID, value: str) -> Prospect | None:
        digest = self._cipher.lookup_hash(value)
        row = await self._pool.fetchrow(
            "select * from prospects where tenant_id = $1 and (email_hash = $2 or phone_hash = $2) "
            "limit 1",
            tenant_id,
            digest,
        )
        return await self._prospect(row) if row else None

    async def find_any_tenant_by_contact(self, value: str) -> list[Prospect]:
        """Inbound webhooks do not know the tenant: match the sender across tenants."""
        digest = self._cipher.lookup_hash(value)
        rows = await self._pool.fetch(
            "select * from prospects where email_hash = $1 or phone_hash = $1", digest
        )
        return [await self._prospect(row) for row in rows]

    async def _prospect(self, row: asyncpg.Record) -> Prospect:
        c, t, pid = self._cipher, row["tenant_id"], row["id"]
        return Prospect(
            id=pid,
            tenant_id=t,
            full_name=row["full_name"],
            job_title=row["job_title"],
            company_name=row["company_name"],
            email=await c.decrypt_optional(t, "prospects.email", pid, row["email_enc"]),
            phone=await c.decrypt_optional(t, "prospects.phone", pid, row["phone_enc"]),
            fax=await c.decrypt_optional(t, "prospects.fax", pid, row["fax_enc"]),
            country=row["country"],
            timezone=row["timezone"],
            language=Language(row["language"]),
            data_source=row["data_source"],
            source_reference=row["source_reference"],
            lawful_basis=LawfulBasis(row["lawful_basis"]),
            collected_at=row["collected_at"],
        )


class ConsentStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def add(self, consent: Consent) -> None:
        await self._pool.execute(
            "insert into consents (id, tenant_id, prospect_id, channel, granted_at, evidence, "
            "revoked_at) values ($1,$2,$3,$4,$5,$6,$7)",
            consent.id,
            consent.tenant_id,
            consent.prospect_id,
            consent.channel.value,
            consent.granted_at,
            consent.evidence,
            consent.revoked_at,
        )

    async def for_prospect(self, tenant_id: UUID, prospect_id: UUID) -> list[Consent]:
        rows = await self._pool.fetch(
            "select * from consents where tenant_id = $1 and prospect_id = $2",
            tenant_id,
            prospect_id,
        )
        return [
            Consent(
                id=r["id"],
                tenant_id=r["tenant_id"],
                prospect_id=r["prospect_id"],
                channel=Channel(r["channel"]),
                granted_at=r["granted_at"],
                evidence=r["evidence"],
                revoked_at=r["revoked_at"],
            )
            for r in rows
        ]

    async def revoke_all(self, tenant_id: UUID, prospect_id: UUID, at: datetime) -> None:
        await self._pool.execute(
            "update consents set revoked_at = $3 where tenant_id = $1 and prospect_id = $2 "
            "and revoked_at is null",
            tenant_id,
            prospect_id,
            at,
        )


class ContactRegistryStore:
    """``ContactRegistry`` for the prospector, plus suppression management."""

    def __init__(self, pool: asyncpg.Pool, cipher: TenantCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    async def suppress(self, tenant_id: UUID, value: str, reason: str) -> None:
        await self._pool.execute(
            "insert into suppression_list (tenant_id, contact_hash, reason) values ($1,$2,$3) "
            "on conflict do nothing",
            tenant_id,
            self._cipher.lookup_hash(value),
            reason[:200],
        )

    async def is_suppressed(self, tenant_id: UUID, *, email: str | None, phone: str | None) -> bool:
        hashes = [self._cipher.lookup_hash(v) for v in (email, phone) if v]
        if not hashes:
            return False
        found = await self._pool.fetchval(
            "select exists(select 1 from suppression_list where tenant_id = $1 "
            "and contact_hash = any($2::text[]))",
            tenant_id,
            hashes,
        )
        return bool(found)

    async def is_known(self, tenant_id: UUID, contact: SourcedContact) -> bool:
        email_hash = self._cipher.lookup_hash(contact.email) if contact.email else None
        found = await self._pool.fetchval(
            "select exists(select 1 from prospects where tenant_id = $1 and "
            "((email_hash is not null and email_hash = $2) or "
            "(data_source = $3 and source_reference = $4)))",
            tenant_id,
            email_hash,
            contact.source,
            contact.source_reference,
        )
        return bool(found)


# ── Deals ───────────────────────────────────────────────────────────────────


class DealStore:
    """``DealRepository`` for the orchestrator, plus reads for the API and workers."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create(self, deal: Deal, *, match_score: int | None = None) -> bool:
        result = await self._pool.execute(
            "insert into deals (id, tenant_id, project_id, prospect_id, stage, match_score, version, "
            "created_at, updated_at) values ($1,$2,$3,$4,$5,$6,$7,$8,$9) on conflict do nothing",
            deal.id,
            deal.tenant_id,
            deal.project_id,
            deal.prospect_id,
            deal.stage.value,
            match_score,
            deal.version,
            deal.created_at,
            deal.updated_at,
        )
        return result.endswith(" 1")

    async def save(self, deal: Deal, *, expected_version: int) -> None:
        result = await self._pool.execute(
            "update deals set stage = $3, agreed_price = $4, currency = $5, payment_term = $6, "
            "touches_without_reply = $7, last_touch_at = $8, version = $9, updated_at = $10 "
            "where id = $1 and version = $2",
            deal.id,
            expected_version,
            deal.stage.value,
            deal.agreed_price.amount if deal.agreed_price else None,
            deal.agreed_price.currency if deal.agreed_price else None,
            deal.payment_term.value if deal.payment_term else None,
            deal.touches_without_reply,
            deal.last_touch_at,
            deal.version,
            deal.updated_at,
        )
        if not result.endswith(" 1"):
            raise ConcurrencyError(f"deal {deal.id} changed since it was loaded")

    async def record_transition(self, record: StageTransition) -> None:
        await self._pool.execute(
            "insert into deal_transitions (tenant_id, deal_id, from_stage, to_stage, actor, reason, "
            "approval_id, occurred_at) select tenant_id, id, $2, $3, $4, $5, $6, $7 from deals "
            "where id = $1",
            record.deal_id,
            record.from_stage.value,
            record.to_stage.value,
            record.actor.value,
            record.reason[:2000],
            record.approval_id,
            record.occurred_at,
        )

    async def get(self, tenant_id: UUID, deal_id: UUID) -> Deal | None:
        row = await self._pool.fetchrow(
            "select * from deals where tenant_id = $1 and id = $2", tenant_id, deal_id
        )
        return _deal(row) if row else None

    async def get_any_tenant(self, deal_id: UUID) -> Deal | None:
        """For webhooks that carry only a deal id (signature or token already verified)."""
        row = await self._pool.fetchrow("select * from deals where id = $1", deal_id)
        return _deal(row) if row else None

    async def list_all(
        self, tenant_id: UUID, *, project_id: UUID | None = None, limit: int = 100
    ) -> list[Deal]:
        rows = await self._pool.fetch(
            "select * from deals where tenant_id = $1 and ($2::uuid is null or project_id = $2) "
            "order by updated_at desc limit $3",
            tenant_id,
            project_id,
            limit,
        )
        return [_deal(row) for row in rows]

    async def open_for_prospect(self, tenant_id: UUID, prospect_id: UUID) -> list[Deal]:
        rows = await self._pool.fetch(
            "select * from deals where tenant_id = $1 and prospect_id = $2 and stage not in "
            "('won', 'lost', 'opted_out', 'disqualified') order by updated_at desc",
            tenant_id,
            prospect_id,
        )
        return [_deal(row) for row in rows]

    async def transitions(self, deal_id: UUID) -> list[StageTransition]:
        rows = await self._pool.fetch(
            "select * from deal_transitions where deal_id = $1 order by occurred_at, id", deal_id
        )
        return [
            StageTransition(
                deal_id=r["deal_id"],
                from_stage=DealStage(r["from_stage"]),
                to_stage=DealStage(r["to_stage"]),
                actor=Actor(r["actor"]),
                reason=r["reason"],
                approval_id=r["approval_id"],
                occurred_at=r["occurred_at"],
            )
            for r in rows
        ]


def _deal(row: asyncpg.Record) -> Deal:
    price = (
        Money(amount=row["agreed_price"], currency=row["currency"])
        if row["agreed_price"] is not None
        else None
    )
    return Deal(
        id=row["id"],
        tenant_id=row["tenant_id"],
        project_id=row["project_id"],
        prospect_id=row["prospect_id"],
        stage=DealStage(row["stage"]),
        agreed_price=price,
        payment_term=PaymentTerm(row["payment_term"]) if row["payment_term"] else None,
        touches_without_reply=row["touches_without_reply"],
        last_touch_at=row["last_touch_at"],
        version=row["version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


# ── Approvals ───────────────────────────────────────────────────────────────


class ApprovalStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create(self, request: ApprovalRequest) -> None:
        await self._pool.execute(
            "insert into approvals (id, tenant_id, deal_id, action, action_kind, reason_codes, status, "
            "created_at, expires_at) values ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
            request.id,
            request.tenant_id,
            request.deal_id,
            request.action.model_dump(mode="json"),
            request.action.kind,
            list(request.reason_codes),
            request.status.value,
            request.created_at,
            request.expires_at,
        )

    async def get(self, approval_id: UUID) -> ApprovalRequest | None:
        row = await self._pool.fetchrow("select * from approvals where id = $1", approval_id)
        return _approval(row) if row else None

    async def update(self, request: ApprovalRequest) -> None:
        await self._pool.execute(
            "update approvals set status = $2, decided_at = $3, decided_by = $4, note = $5 "
            "where id = $1",
            request.id,
            request.status.value,
            request.decided_at,
            request.decided_by,
            request.note,
        )

    async def pending(self, tenant_id: UUID, limit: int = 100) -> list[ApprovalRequest]:
        rows = await self._pool.fetch(
            "select * from approvals where tenant_id = $1 and status = 'pending' "
            "order by created_at desc limit $2",
            tenant_id,
            limit,
        )
        return [_approval(row) for row in rows]


def _approval(row: asyncpg.Record) -> ApprovalRequest:
    return ApprovalRequest(
        id=row["id"],
        tenant_id=row["tenant_id"],
        deal_id=row["deal_id"],
        action=PROPOSED_ACTION_ADAPTER.validate_python(row["action"]),
        reason_codes=tuple(row["reason_codes"]),
        status=ApprovalStatus(row["status"]),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        decided_at=row["decided_at"],
        decided_by=row["decided_by"],
        note=row["note"],
    )


# ── Conversation & documents ────────────────────────────────────────────────


class ConversationStore:
    """``ConversationLog`` for the executor, plus decrypted history for agents and the API."""

    def __init__(self, pool: asyncpg.Pool, cipher: TenantCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    async def append(self, message: ConversationMessage) -> None:
        c, t, mid = self._cipher, message.tenant_id, message.id
        await self._pool.execute(
            "insert into messages (id, tenant_id, deal_id, direction, channel, subject_enc, body_enc, "
            "provider_message_id, created_at) values ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
            mid,
            t,
            message.deal_id,
            message.direction.value,
            message.channel.value,
            await c.encrypt_optional(t, "messages.subject", mid, message.subject),
            await c.encrypt(t, "messages.body", mid, message.body),
            message.provider_message_id,
            message.created_at,
        )

    async def last_inbound_at(self, deal_id: UUID, channel: Channel) -> datetime | None:
        value = await self._pool.fetchval(
            "select max(created_at) from messages where deal_id = $1 and direction = 'inbound' "
            "and channel = $2",
            deal_id,
            channel.value,
        )
        return value  # type: ignore[no-any-return]

    async def last_inbound_channel(self, deal_id: UUID) -> Channel | None:
        value = await self._pool.fetchval(
            "select channel from messages where deal_id = $1 and direction = 'inbound' "
            "order by created_at desc limit 1",
            deal_id,
        )
        return Channel(value) if value else None

    async def history(
        self, tenant_id: UUID, deal_id: UUID, limit: int = 50
    ) -> list[ConversationMessage]:
        rows = await self._pool.fetch(
            "select * from (select * from messages where tenant_id = $1 and deal_id = $2 "
            "order by created_at desc limit $3) recent order by created_at",
            tenant_id,
            deal_id,
            limit,
        )
        c = self._cipher
        return [
            ConversationMessage(
                id=r["id"],
                tenant_id=r["tenant_id"],
                deal_id=r["deal_id"],
                direction=MessageDirection(r["direction"]),
                channel=Channel(r["channel"]),
                subject=await c.decrypt_optional(
                    r["tenant_id"], "messages.subject", r["id"], r["subject_enc"]
                ),
                body=await c.decrypt(r["tenant_id"], "messages.body", r["id"], r["body_enc"]),
                provider_message_id=r["provider_message_id"],
                created_at=r["created_at"],
            )
            for r in rows
        ]


class DocumentStore:
    def __init__(self, pool: asyncpg.Pool, cipher: TenantCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    async def put(
        self, tenant_id: UUID, deal_id: UUID, reference: str, text: str, sha256: str
    ) -> None:
        await self._pool.execute(
            "insert into documents (reference, tenant_id, deal_id, content_enc, sha256) "
            "values ($1,$2,$3,$4,$5) on conflict (reference) do nothing",
            reference,
            tenant_id,
            deal_id,
            await self._cipher.encrypt(tenant_id, "documents.content", reference, text),
            sha256,
        )

    async def get(self, reference: str) -> str | None:
        row = await self._pool.fetchrow(
            "select tenant_id, content_enc from documents where reference = $1", reference
        )
        if row is None:
            return None
        return await self._cipher.decrypt(
            row["tenant_id"], "documents.content", reference, row["content_enc"]
        )


# ── Context loading ─────────────────────────────────────────────────────────


class DealContextLoader:
    def __init__(
        self,
        projects: ProjectStore,
        deals: DealStore,
        prospects: ProspectStore,
        consents: ConsentStore,
        registry: ContactRegistryStore,
    ) -> None:
        self._projects, self._deals, self._prospects = projects, deals, prospects
        self._consents, self._registry = consents, registry

    async def load(self, tenant_id: UUID, deal_id: UUID) -> DealContext | None:
        deal = await self._deals.get(tenant_id, deal_id)
        if deal is None:
            return None
        project = await self._projects.get(tenant_id, deal.project_id)
        prospect = await self._prospects.get(tenant_id, deal.prospect_id)
        if project is None or prospect is None:
            return None
        return DealContext(
            project=project,
            deal=deal,
            prospect=prospect,
            consents=tuple(await self._consents.for_prospect(tenant_id, prospect.id)),
            is_suppressed=await self._registry.is_suppressed(
                tenant_id, email=prospect.email, phone=prospect.phone
            ),
        )


# ── Telemetry & incidents ───────────────────────────────────────────────────


class EventStore:
    """``EventSink`` writing the live feed (streamed to the apps by Supabase Realtime)."""

    name = "database"

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def publish(self, event: ActivityEvent) -> None:
        await self._pool.execute(
            "insert into activity_events (id, tenant_id, project_id, deal_id, type, severity, code, "
            "summary, params, push, occurred_at) values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
            event.id,
            event.tenant_id,
            event.project_id,
            event.deal_id,
            event.type.value,
            event.severity.value,
            event.code,
            event.summary,
            event.params,
            event.should_push,
            event.occurred_at,
        )


class IncidentDbStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def get_active(self, fingerprint: str) -> Incident | None:
        row = await self._pool.fetchrow(
            "select * from incidents where fingerprint = $1 and status <> 'resolved'", fingerprint
        )
        return _incident(row) if row else None

    async def list_active(self, *, provider: str, operation: str) -> list[Incident]:
        rows = await self._pool.fetch(
            "select * from incidents where provider = $1 and operation = $2 and status <> 'resolved'",
            provider,
            operation,
        )
        return [_incident(row) for row in rows]

    async def save(self, incident: Incident) -> None:
        await self._pool.execute(
            "insert into incidents (id, tenant_id, fingerprint, cause, summary, severity, "
            "requires_user_action, provider, operation, status, first_seen, last_seen, occurrences, "
            "actions_taken, resolution) values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15) "
            "on conflict (id) do update set severity = excluded.severity, "
            "requires_user_action = excluded.requires_user_action, status = excluded.status, "
            "last_seen = excluded.last_seen, occurrences = excluded.occurrences, "
            "actions_taken = excluded.actions_taken, resolution = excluded.resolution",
            incident.id,
            incident.tenant_id,
            incident.fingerprint,
            incident.cause,
            incident.summary,
            incident.severity.value,
            incident.requires_user_action,
            incident.provider,
            incident.operation,
            incident.status.value,
            incident.first_seen,
            incident.last_seen,
            incident.occurrences,
            list(incident.actions_taken),
            incident.resolution,
        )


def _incident(row: asyncpg.Record) -> Incident:
    return Incident(
        id=row["id"],
        tenant_id=row["tenant_id"],
        fingerprint=row["fingerprint"],
        cause=row["cause"],
        summary=row["summary"],
        severity=Severity(row["severity"]),
        requires_user_action=row["requires_user_action"],
        provider=row["provider"],
        operation=row["operation"],
        status=IncidentStatus(row["status"]),
        first_seen=row["first_seen"],
        last_seen=row["last_seen"],
        occurrences=row["occurrences"],
        actions_taken=tuple(row["actions_taken"]),
        resolution=row["resolution"],
    )


# ── Settings, push tokens, audit ────────────────────────────────────────────


class SettingsStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def kill_switch(self, tenant_id: UUID) -> bool:
        value = await self._pool.fetchval(
            "select kill_switch from system_settings where tenant_id = $1", tenant_id
        )
        return bool(value)

    async def set_kill_switch(self, tenant_id: UUID, active: bool, user_id: UUID) -> None:
        await self._pool.execute(
            "insert into system_settings (tenant_id, kill_switch, updated_at, updated_by) "
            "values ($1, $2, now(), $3) on conflict (tenant_id) do update set "
            "kill_switch = excluded.kill_switch, updated_at = now(), updated_by = excluded.updated_by",
            tenant_id,
            active,
            user_id,
        )

    async def push_tokens(self, tenant_id: UUID) -> list[str]:
        rows = await self._pool.fetch(
            "select token from push_tokens where tenant_id = $1", tenant_id
        )
        return [row["token"] for row in rows]

    async def membership(self, user_id: UUID) -> list[tuple[UUID, str]]:
        rows = await self._pool.fetch(
            "select tenant_id, role from memberships where user_id = $1", user_id
        )
        return [(row["tenant_id"], row["role"]) for row in rows]

    async def audit(
        self,
        *,
        tenant_id: UUID | None,
        actor: str,
        action: str,
        entity: str,
        entity_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        await self._pool.execute(
            "insert into audit_log (tenant_id, actor, action, entity, entity_id, details) "
            "values ($1,$2,$3,$4,$5,$6)",
            tenant_id,
            actor[:200],
            action[:200],
            entity[:100],
            entity_id,
            details or {},
        )


# ── Job queue ───────────────────────────────────────────────────────────────


class Job:
    __slots__ = ("attempts", "id", "kind", "max_attempts", "payload", "tenant_id")

    def __init__(self, row: asyncpg.Record) -> None:
        self.id: UUID = row["id"]
        self.tenant_id: UUID | None = row["tenant_id"]
        self.kind: str = row["kind"]
        self.payload: dict[str, Any] = row["payload"]
        self.attempts: int = row["attempts"]
        self.max_attempts: int = row["max_attempts"]


class JobQueue:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def enqueue(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        tenant_id: UUID | None = None,
        run_after: datetime | None = None,
        dedupe_key: str | None = None,
        max_attempts: int = 5,
    ) -> UUID | None:
        """Returns the job id, or None when a job with the same dedupe key already exists."""
        value = await self._pool.fetchval(
            "insert into jobs (tenant_id, kind, payload, run_after, dedupe_key, max_attempts) "
            "values ($1, $2, $3, coalesce($4, now()), $5, $6) on conflict (dedupe_key) do nothing "
            "returning id",
            tenant_id,
            kind,
            payload,
            run_after,
            dedupe_key,
            max_attempts,
        )
        return value  # type: ignore[no-any-return]

    async def claim(self, worker: str, limit: int) -> list[Job]:
        rows = await self._pool.fetch("select * from claim_jobs($1, $2)", worker, limit)
        return [Job(row) for row in rows]

    async def complete(self, job_id: UUID) -> None:
        await self._pool.execute(
            "update jobs set status = 'done', locked_by = null, last_error = null where id = $1",
            job_id,
        )

    async def fail(self, job: Job, error: str, *, retry_in: timedelta | None) -> None:
        if retry_in is not None and job.attempts < job.max_attempts:
            await self._pool.execute(
                "update jobs set status = 'queued', locked_by = null, locked_at = null, "
                "run_after = now() + $2::interval, last_error = $3 where id = $1",
                job.id,
                retry_in,
                error[:500],
            )
        else:
            await self._pool.execute(
                "update jobs set status = 'failed', locked_by = null, last_error = $2 where id = $1",
                job.id,
                error[:500],
            )

    async def requeue_stuck(self, stuck_after: timedelta) -> int:
        value = await self._pool.fetchval("select requeue_stuck_jobs($1::interval)", stuck_after)
        return int(value or 0)

    async def depth(self) -> int:
        value = await self._pool.fetchval(
            "select count(*) from jobs where status = 'queued' and run_after <= now()"
        )
        return int(value or 0)
