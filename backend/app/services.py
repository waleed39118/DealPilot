"""
Composition root: builds every component from ``Settings``.

The API process and the worker process both call ``build_services``. External
integrations can be replaced (``overrides``) so tests run the real stores, agents and
orchestrator against a real database with fake model and channel providers.

Sandbox behaviour: without data-provider keys the deterministic sandbox source is used,
and the sandbox gate blocks every recipient that is not on the allow-list.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import asyncpg

from app.agents.closer import Closer
from app.agents.icp_analyst import IcpAnalyst
from app.agents.matcher import Matcher
from app.agents.negotiator import Negotiator
from app.agents.orchestrator import Orchestrator
from app.agents.pitch_writer import PitchWriter
from app.agents.prospector import Prospector
from app.ai.llm.base import LLMProvider
from app.ai.llm.factory import build_providers
from app.ai.llm.router import LLMRouter
from app.channels.base import OutboundChannel
from app.channels.email_resend import ResendEmail
from app.channels.email_sendgrid import SendGridEmail
from app.channels.executor import ChannelExecutor
from app.channels.fax_http import HttpFax
from app.channels.twilio import TwilioVoice, TwilioWhatsApp
from app.closing.invoicing import StripeInvoicing
from app.compliance.disclosure import SenderIdentity
from app.compliance.sandbox import SandboxGate
from app.compliance.unsubscribe import derive_key
from app.core.config import Settings
from app.core.resilience.circuit_breaker import CircuitBreaker
from app.core.resilience.fallback import FallbackChain, ProviderSlot
from app.core.security.crypto import MasterKeyRing
from app.data_sources.apollo import ApolloSource
from app.data_sources.base import EmailVerifier, ProspectSource
from app.data_sources.hunter import HunterVerifier
from app.data_sources.mock import MockEmailVerifier, MockProspectSource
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
)
from app.domain.models import Language
from app.healing.incidents import IncidentManager, circuit_handler, fallback_handler
from app.telemetry.events import EventBus, EventSink
from app.telemetry.push import ExpoPushSink
from app.workers.scheduler import JobScheduler


@dataclass
class Overrides:
    """Replacements for external integrations (tests, local development)."""

    llm_providers: Sequence[LLMProvider] | None = None
    prospect_sources: Sequence[ProspectSource] | None = None
    email_verifier: EmailVerifier | None = None
    email_channels: Sequence[OutboundChannel] | None = None
    whatsapp: OutboundChannel | None = None
    voice: OutboundChannel | None = None
    extra_sinks: Sequence[EventSink] = field(default_factory=tuple)
    disable_push: bool = False
    clock: Callable[[], datetime] | None = None


@dataclass
class Services:
    settings: Settings
    pool: asyncpg.Pool
    cipher: TenantCipher
    projects: ProjectStore
    icps: IcpStore
    prospects: ProspectStore
    consents: ConsentStore
    registry: ContactRegistryStore
    deals: DealStore
    approvals: ApprovalStore
    conversations: ConversationStore
    documents: DocumentStore
    settings_store: SettingsStore
    jobs: JobQueue
    contexts: DealContextLoader
    bus: EventBus
    incidents: IncidentManager
    sandbox: SandboxGate
    llm: LLMRouter | None
    icp_analyst: IcpAnalyst | None
    matcher: Matcher | None
    pitch_writer: PitchWriter | None
    negotiator: Negotiator | None
    prospector: Prospector
    closer: Closer | None
    executor: ChannelExecutor
    unsubscribe_key: bytes
    identity: SenderIdentity | None
    health_checks: list[Any] = field(default_factory=list)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def orchestrator(self, tenant_id: Any) -> Orchestrator:
        """An orchestrator bound to one tenant's kill switch."""

        async def kill_switch() -> bool:
            return await self.settings_store.kill_switch(tenant_id)

        return Orchestrator(
            deals=self.deals,
            approvals=self.approvals,
            executor=self.executor,
            scheduler=JobScheduler(self.jobs, tenant_id),
            bus=self.bus,
            sandbox=self.sandbox,
            kill_switch=kill_switch,
            clock=self.clock,
        )


def _identity(settings: Settings) -> SenderIdentity | None:
    try:
        return SenderIdentity.from_settings(settings)
    except ValueError:
        return None  # allowed in sandbox; live mode validation requires these settings


def _email_chain(
    settings: Settings, incidents: IncidentManager, channels: Sequence[OutboundChannel] | None
) -> FallbackChain[OutboundChannel] | None:
    if channels is None:
        built: list[OutboundChannel] = []
        name = settings.email_from_name or settings.company_legal_name
        if settings.sendgrid_api_key and settings.email_from_address:
            built.append(
                SendGridEmail(
                    settings.sendgrid_api_key.get_secret_value(),
                    from_address=settings.email_from_address,
                    from_name=name,
                )
            )
        if settings.resend_api_key and settings.email_from_address:
            built.append(
                ResendEmail(
                    settings.resend_api_key.get_secret_value(),
                    from_address=settings.email_from_address,
                    from_name=name,
                )
            )
        channels = built
    if not channels:
        return None
    slots = [
        ProviderSlot(
            channel.name,
            channel,
            CircuitBreaker(
                channel.name,
                failure_threshold=3,
                recovery_timeout=120,
                on_state_change=circuit_handler(incidents, operation="email.send"),
            ),
        )
        for channel in channels
    ]
    return FallbackChain("email", slots, on_fallback=fallback_handler(incidents))


async def build_services(
    settings: Settings, pool: asyncpg.Pool, overrides: Overrides | None = None
) -> Services:
    o = overrides or Overrides()
    clock: Callable[[], datetime] = o.clock or (lambda: datetime.now(UTC))
    ring = MasterKeyRing.from_settings(settings)
    cipher = TenantCipher(pool, ring, settings.blind_index_key_bytes())
    projects, icps = ProjectStore(pool), IcpStore(pool)
    prospects, consents = ProspectStore(pool, cipher), ConsentStore(pool)
    registry, deals = ContactRegistryStore(pool, cipher), DealStore(pool)
    settings_store = SettingsStore(pool)

    sinks: list[EventSink] = [EventStore(pool), *o.extra_sinks]
    if not o.disable_push:
        sinks.append(
            ExpoPushSink(
                settings_store.push_tokens,
                access_token=settings.expo_access_token.get_secret_value()
                if settings.expo_access_token
                else None,
            )
        )
    bus = EventBus(sinks)
    incidents = IncidentManager(IncidentDbStore(pool), bus)
    sandbox = SandboxGate.from_settings(settings)

    providers = (
        list(o.llm_providers)
        if o.llm_providers is not None
        else (
            build_providers(settings)
            if settings.llm_primary_api_key and settings.llm_primary_base_url
            else []
        )
    )
    llm = (
        LLMRouter.from_providers(providers, on_fallback=fallback_handler(incidents))
        if providers
        else None
    )

    if o.prospect_sources is not None:
        sources = list(o.prospect_sources)
    elif settings.apollo_api_key:
        sources = [ApolloSource(settings.apollo_api_key.get_secret_value())]
    else:
        sources = [MockProspectSource()]
    verifier = o.email_verifier or (
        HunterVerifier(settings.hunter_api_key.get_secret_value())
        if settings.hunter_api_key
        else MockEmailVerifier()
        if not settings.is_live
        else None
    )

    identity = _identity(settings)
    unsubscribe_key = derive_key(settings.master_key_bytes())
    twilio_token = (
        settings.twilio_auth_token.get_secret_value() if settings.twilio_auth_token else ""
    )
    twilio_ready = bool(settings.twilio_account_sid and twilio_token and settings.public_base_url)
    whatsapp = o.whatsapp or (
        TwilioWhatsApp(
            settings.twilio_account_sid,
            twilio_token,
            sender=settings.twilio_whatsapp_sender,
            public_base_url=settings.public_base_url,
        )
        if twilio_ready and settings.twilio_whatsapp_sender
        else None
    )
    voice = o.voice or (
        TwilioVoice(
            settings.twilio_account_sid,
            twilio_token,
            caller_id=settings.twilio_voice_number,
            public_base_url=settings.public_base_url,
        )
        if twilio_ready and settings.twilio_voice_number
        else None
    )
    fax = (
        HttpFax(settings.fax_api_url, settings.fax_api_key.get_secret_value())
        if settings.fax_api_url and settings.fax_api_key
        else None
    )
    invoicing = (
        StripeInvoicing(settings.stripe_secret_key.get_secret_value())
        if settings.stripe_secret_key
        else None
    )
    templates = {
        lang: value
        for lang, value in (
            (Language.AR, settings.twilio_whatsapp_template_ar),
            (Language.EN, settings.twilio_whatsapp_template_en),
        )
        if value
    }

    conversations, documents = ConversationStore(pool, cipher), DocumentStore(pool, cipher)
    executor = ChannelExecutor(
        identity=identity
        or SenderIdentity("DealPilot (sandbox)", "not configured", "https://example.com/privacy"),
        public_base_url=settings.public_base_url or "https://localhost",
        unsubscribe_key=unsubscribe_key,
        log=conversations,
        documents=documents,
        email=_email_chain(settings, incidents, o.email_channels),
        whatsapp=whatsapp,
        voice=voice,
        fax=fax,
        invoicing=invoicing,
        whatsapp_templates=templates,
        clock=clock,
    )
    health: list[Any] = [*providers, *sources]
    return Services(
        settings=settings,
        pool=pool,
        cipher=cipher,
        projects=projects,
        icps=icps,
        prospects=prospects,
        consents=consents,
        registry=registry,
        deals=deals,
        approvals=ApprovalStore(pool),
        conversations=conversations,
        documents=documents,
        settings_store=settings_store,
        jobs=JobQueue(pool),
        contexts=DealContextLoader(projects, deals, prospects, consents, registry),
        bus=bus,
        incidents=incidents,
        sandbox=sandbox,
        llm=llm,
        icp_analyst=IcpAnalyst(llm, bus) if llm else None,
        matcher=Matcher(llm) if llm else None,
        pitch_writer=PitchWriter(llm) if llm else None,
        negotiator=Negotiator(llm) if llm else None,
        prospector=Prospector(sources, registry, bus, verifier=verifier, incidents=incidents),
        closer=Closer(settings.company_legal_name) if settings.company_legal_name else None,
        executor=executor,
        unsubscribe_key=unsubscribe_key,
        identity=identity,
        health_checks=health,
        clock=clock,
    )
