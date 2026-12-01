"""Integration tests: every PostgreSQL store against a real database (see conftest)."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from app.core.errors import AuthError
from app.core.security.crypto import MasterKeyRing
from app.data_sources.base import SourcedContact
from app.db.cipher import TenantCipher
from app.db.repositories import (
    ApprovalStore,
    ConsentStore,
    ContactRegistryStore,
    ConversationStore,
    DealContextLoader,
    DealStore,
    DocumentStore,
    EventStore,
    IcpStore,
    IncidentDbStore,
    JobQueue,
    ProjectStore,
    ProspectStore,
    SettingsStore,
    create_pool,
)
from app.domain.actions import OfferPrice
from app.domain.deal_state import Actor, DealStage, transition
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
from app.healing.diagnostics import diagnose
from app.healing.incidents import IncidentManager
from app.telemetry.events import ActivityEvent, EventBus, EventType
from tests.unit.conftest import brief_data, policy_data

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def with_db(
    database_url: str, body: Callable[[asyncpg.Pool, TenantCipher, Any], Awaitable[None]]
) -> None:
    async def main() -> None:
        pool = await create_pool(database_url)
        try:
            tenant = await pool.fetchval("insert into tenants (name) values ('Test') returning id")
            ring = MasterKeyRing({1: secrets.token_bytes(32)}, 1)
            cipher = TenantCipher(pool, ring, secrets.token_bytes(32))
            await body(pool, cipher, tenant)
        finally:
            await pool.close()

    asyncio.run(main())


def make_project(tenant: Any) -> Project:
    return Project(
        tenant_id=tenant,
        brief=ProjectBrief(**brief_data()),
        policy=DealPolicy(**policy_data()),
        status=ProjectStatus.ACTIVE,
    )


def make_prospect(tenant: Any, **overrides: Any) -> Prospect:
    data: dict[str, Any] = {
        "tenant_id": tenant,
        "full_name": "Sara Ali",
        "company_name": "Retail Co",
        "email": "Sara@Retail.example",
        "phone": "+966500000001",
        "country": "SA",
        "timezone": "Asia/Riyadh",
        "language": Language.AR,
        "data_source": "apollo",
        "source_reference": "p1",
    }
    data.update(overrides)
    return Prospect(**data)


def test_projects_icp_prospects_and_encryption(database_url: str) -> None:
    async def body(pool: asyncpg.Pool, cipher: TenantCipher, tenant: Any) -> None:
        projects, prospects = ProjectStore(pool), ProspectStore(pool, cipher)
        project = make_project(tenant)
        await projects.create(project)
        assert (await projects.get(tenant, project.id)) == project
        assert [p.id for p in await projects.list_all(tenant)] == [project.id]
        assert await projects.set_status(tenant, project.id, ProjectStatus.PAUSED)

        icp = IdealCustomerProfile(
            tenant_id=tenant,
            project_id=project.id,
            summary="s",
            industries=["Retail"],
            company_sizes=frozenset({CompanySize.MEDIUM}),
            regions=["SA"],
            decision_makers=[DecisionMaker(title="COO", department="Ops", why_they_buy="x")],
            pain_points=["p"],
            buying_signals=["b"],
            confidence=0.7,
            prompt_version="v",
            source_provider="p",
            source_model="m",
            generated_at=NOW,
        )
        await IcpStore(pool).save(icp)
        assert (await IcpStore(pool).latest(tenant, project.id)) == icp

        prospect = make_prospect(tenant)
        assert await prospects.create(prospect)
        assert not await prospects.create(
            make_prospect(tenant, source_reference="p2")
        )  # same email
        row = await pool.fetchrow(
            "select email_enc, phone_enc from prospects where id = $1", prospect.id
        )
        assert "retail.example" not in row["email_enc"] and row["email_enc"].startswith("ef1.")
        loaded = await prospects.get(tenant, prospect.id)
        assert loaded == prospect
        assert (await prospects.find_by_contact(tenant, "SARA@retail.EXAMPLE")) == prospect
        assert [p.id for p in await prospects.find_any_tenant_by_contact("+966500000001")] == [
            prospect.id
        ]

        # Ciphertext moved to another row must not decrypt.
        other = make_prospect(tenant, email="x@y.example", phone=None, source_reference="p3")
        await prospects.create(other)
        await pool.execute(
            "update prospects set email_enc = $1 where id = $2", row["email_enc"], other.id
        )
        with pytest.raises(Exception, match="authentication"):
            await prospects.get(tenant, other.id)

    with_db(database_url, body)


def test_registry_consents_and_context(database_url: str) -> None:
    async def body(pool: asyncpg.Pool, cipher: TenantCipher, tenant: Any) -> None:
        projects, prospects, deals = (
            ProjectStore(pool),
            ProspectStore(pool, cipher),
            DealStore(pool),
        )
        registry, consents = ContactRegistryStore(pool, cipher), ConsentStore(pool)
        project, prospect = make_project(tenant), make_prospect(tenant)
        await projects.create(project)
        await prospects.create(prospect)
        contact = SourcedContact(
            full_name="Sara",
            company_name="Retail Co",
            email="sara@retail.example",
            country="SA",
            source="other",
            source_reference="zz",
        )
        assert await registry.is_known(tenant, contact)
        assert not await registry.is_suppressed(tenant, email="sara@retail.example", phone=None)
        await registry.suppress(tenant, "SARA@retail.example", "unsubscribed")
        assert await registry.is_suppressed(tenant, email="sara@retail.example", phone=None)

        consent = Consent(
            tenant_id=tenant,
            prospect_id=prospect.id,
            channel=Channel.WHATSAPP,
            granted_at=NOW,
            evidence="form",
        )
        await consents.add(consent)
        await consents.revoke_all(tenant, prospect.id, NOW + timedelta(hours=1))
        (stored,) = await consents.for_prospect(tenant, prospect.id)
        assert stored.revoked_at == NOW + timedelta(hours=1)

        deal = Deal(
            tenant_id=tenant,
            project_id=project.id,
            prospect_id=prospect.id,
            stage=DealStage.QUALIFIED,
        )
        assert await deals.create(deal, match_score=80)
        assert not await deals.create(deal)
        loader = DealContextLoader(projects, deals, prospects, consents, registry)
        ctx = await loader.load(tenant, deal.id)
        assert ctx is not None and ctx.is_suppressed and ctx.prospect == prospect
        assert await loader.load(tenant, uuid4()) is None

    with_db(database_url, body)


def test_deal_locking_transitions_and_approvals(database_url: str) -> None:
    async def body(pool: asyncpg.Pool, cipher: TenantCipher, tenant: Any) -> None:
        projects, prospects, deals = (
            ProjectStore(pool),
            ProspectStore(pool, cipher),
            DealStore(pool),
        )
        project, prospect = make_project(tenant), make_prospect(tenant)
        await projects.create(project)
        await prospects.create(prospect)
        deal = Deal(
            tenant_id=tenant,
            project_id=project.id,
            prospect_id=prospect.id,
            stage=DealStage.ENGAGED,
        )
        await deals.create(deal)

        moved, record = transition(
            deal, DealStage.NEGOTIATING, actor=Actor.AGENT, reason="offer", now=NOW
        )
        moved = moved.model_copy(
            update={
                "agreed_price": Money(amount=Decimal("9000.50"), currency="SAR"),
                "payment_term": PaymentTerm.UPFRONT,
            }
        )
        await deals.save(moved, expected_version=deal.version)
        await deals.record_transition(record)
        with pytest.raises(ConcurrencyError):
            await deals.save(moved, expected_version=deal.version)  # stale version
        stored = await deals.get(tenant, deal.id)
        assert stored == moved
        assert [t.to_stage for t in await deals.transitions(deal.id)] == [DealStage.NEGOTIATING]
        assert [d.id for d in await deals.open_for_prospect(tenant, prospect.id)] == [deal.id]
        assert [d.id for d in await deals.list_all(tenant, project_id=project.id)] == [deal.id]

        approvals = ApprovalStore(pool)
        action = OfferPrice(
            deal_id=deal.id,
            rationale="x",
            price=Decimal("8500"),
            currency="SAR",
            payment_term=PaymentTerm.UPFRONT,
            binding=True,
        )
        request = ApprovalRequest(
            tenant_id=tenant,
            deal_id=deal.id,
            action=action,
            reason_codes=("discount_above_cap", "binding_offer_requires_approval"),
            created_at=NOW,
            expires_at=NOW + timedelta(days=3),
        )
        await approvals.create(request)
        assert (await approvals.get(request.id)) == request
        assert [a.id for a in await approvals.pending(tenant)] == [request.id]
        decided = request.model_copy(
            update={
                "status": ApprovalStatus.APPROVED,
                "decided_at": NOW,
                "decided_by": uuid4(),
                "note": "ok",
            }
        )
        await approvals.update(decided)
        assert (await approvals.get(request.id)) == decided
        assert await approvals.pending(tenant) == []

    with_db(database_url, body)


def test_conversation_documents_events_incidents_settings(database_url: str) -> None:
    async def body(pool: asyncpg.Pool, cipher: TenantCipher, tenant: Any) -> None:
        projects, prospects, deals = (
            ProjectStore(pool),
            ProspectStore(pool, cipher),
            DealStore(pool),
        )
        project, prospect = make_project(tenant), make_prospect(tenant)
        await projects.create(project)
        await prospects.create(prospect)
        deal = Deal(
            tenant_id=tenant,
            project_id=project.id,
            prospect_id=prospect.id,
            stage=DealStage.ENGAGED,
        )
        await deals.create(deal)

        log = ConversationStore(pool, cipher)
        out = ConversationMessage(
            tenant_id=tenant,
            deal_id=deal.id,
            direction=MessageDirection.OUTBOUND,
            channel=Channel.EMAIL,
            subject="عرض",
            body="مرحباً سارة",
            created_at=NOW,
        )
        inbound = ConversationMessage(
            tenant_id=tenant,
            deal_id=deal.id,
            direction=MessageDirection.INBOUND,
            channel=Channel.WHATSAPP,
            body="كم السعر؟",
            created_at=NOW + timedelta(minutes=5),
        )
        await log.append(out)
        await log.append(inbound)
        assert "سارة" not in (
            await pool.fetchval("select body_enc from messages where id = $1", out.id)
        )
        assert await log.history(tenant, deal.id) == [out, inbound]
        assert await log.last_inbound_at(deal.id, Channel.WHATSAPP) == inbound.created_at
        assert await log.last_inbound_channel(deal.id) is Channel.WHATSAPP
        assert await log.last_inbound_at(deal.id, Channel.EMAIL) is None

        docs = DocumentStore(pool, cipher)
        await docs.put(tenant, deal.id, "contracts/x/abc", "Agreement text", "0" * 64)
        assert await docs.get("contracts/x/abc") == "Agreement text"
        assert await docs.get("missing") is None

        event = ActivityEvent(
            tenant_id=tenant, type=EventType.DEAL_WON, code="deal.won", summary="won"
        )
        await EventStore(pool).publish(event)
        assert (
            await pool.fetchval("select push from activity_events where id = $1", event.id) is True
        )

        manager = IncidentManager(IncidentDbStore(pool), EventBus([EventStore(pool)]))
        incident = await manager.report(
            diagnose(AuthError("401"), provider="sendgrid"),
            operation="email.send",
            action_taken="switched to resend",
        )
        again = await manager.report(
            diagnose(AuthError("401"), provider="sendgrid"),
            operation="email.send",
            action_taken="still failing",
        )
        assert again.id == incident.id and again.occurrences == 2
        assert (
            await manager.resolve_provider("sendgrid", operation="email.send", note="key replaced")
            == 1
        )
        assert await IncidentDbStore(pool).get_active(incident.fingerprint) is None

        settings = SettingsStore(pool)
        user = uuid4()
        await pool.execute("insert into auth.users values ($1)", user)
        await pool.execute("insert into memberships values ($1, $2, 'owner', now())", tenant, user)
        assert await settings.membership(user) == [(tenant, "owner")]
        assert not await settings.kill_switch(tenant)
        await settings.set_kill_switch(tenant, True, user)
        assert await settings.kill_switch(tenant)
        await settings.audit(
            tenant_id=tenant, actor=str(user), action="kill_switch.on", entity="system"
        )
        with pytest.raises(asyncpg.RaiseError):
            await pool.execute("delete from audit_log")

    with_db(database_url, body)


def test_job_queue(database_url: str) -> None:
    async def body(pool: asyncpg.Pool, cipher: TenantCipher, tenant: Any) -> None:
        jobs = JobQueue(pool)
        await pool.execute("delete from jobs")  # the throwaway database is shared by tests
        first = await jobs.enqueue(
            "deal.pitch", {"deal_id": "1"}, tenant_id=tenant, dedupe_key="pitch:1"
        )
        assert first is not None
        assert await jobs.enqueue("deal.pitch", {"deal_id": "1"}, dedupe_key="pitch:1") is None
        await jobs.enqueue("later", {}, run_after=datetime.now(UTC) + timedelta(hours=1))
        assert await jobs.depth() == 1
        (job,) = await jobs.claim("w1", 10)
        assert job.kind == "deal.pitch" and job.attempts == 1 and job.payload == {"deal_id": "1"}
        assert await jobs.claim("w2", 10) == []
        await jobs.fail(job, "temporary", retry_in=timedelta(seconds=0))
        (retried,) = await jobs.claim("w1", 10)
        assert retried.attempts == 2
        await jobs.complete(retried.id)
        assert await pool.fetchval("select status from jobs where id = $1", retried.id) == "done"
        await pool.execute(
            "update jobs set status = 'running', locked_at = now() - interval '2 hours' "
            "where kind = 'later'"
        )
        assert await jobs.requeue_stuck(timedelta(minutes=30)) == 1

    with_db(database_url, body)


def test_master_key_rotation_rewraps_data_keys(database_url: str) -> None:
    from app.tools.rotate_keys import rotate

    async def body(pool: asyncpg.Pool, cipher: TenantCipher, tenant: Any) -> None:
        old_key, new_key = secrets.token_bytes(32), secrets.token_bytes(32)
        old_ring = MasterKeyRing({1: old_key}, 1)
        old_cipher = TenantCipher(pool, old_ring, secrets.token_bytes(32))
        token = await old_cipher.encrypt(tenant, "test.value", "r1", "secret value")

        rotating = MasterKeyRing({1: old_key, 2: new_key}, 2)
        first = await rotate(pool, rotating, tenant_id=tenant)
        assert (first.rewrapped, first.remaining, first.failed) == (1, 0, ())
        again = await rotate(pool, rotating, tenant_id=tenant)
        assert (again.rewrapped, again.remaining) == (0, 0)  # idempotent

        # Keys this ring cannot read (other tenants' tests) are reported, not fatal.
        everyone = await rotate(pool, rotating)
        assert everyone.remaining == len(everyone.failed)

        new_only = TenantCipher(pool, MasterKeyRing({2: new_key}, 2), secrets.token_bytes(32))
        assert await new_only.decrypt(tenant, "test.value", "r1", token) == "secret value"

    with_db(database_url, body)
