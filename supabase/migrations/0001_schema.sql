-- DealPilot core schema.
-- Personal data (email, phone, fax, message bodies, contract text) is stored encrypted by
-- the backend (AES-256-GCM, per-tenant data keys). *_hash columns hold keyed blind
-- indexes (HMAC-SHA256) used for exact-match lookups without exposing the value.

create extension if not exists pgcrypto;

create table public.tenants (
    id uuid primary key default gen_random_uuid(),
    name text not null check (length(name) between 1 and 200),
    created_at timestamptz not null default now()
);

create table public.memberships (
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    user_id uuid not null references auth.users(id) on delete cascade,
    role text not null check (role in ('owner', 'approver', 'viewer')),
    created_at timestamptz not null default now(),
    primary key (tenant_id, user_id)
);
create index memberships_user_idx on public.memberships (user_id);

create table public.data_keys (
    id text primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    wrapped text not null,
    active boolean not null default true,
    created_at timestamptz not null default now()
);
create unique index data_keys_one_active on public.data_keys (tenant_id) where active;

create table public.projects (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    name text not null,
    brief jsonb not null,
    policy jsonb not null,
    status text not null check (status in ('draft', 'active', 'paused', 'archived')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index projects_tenant_idx on public.projects (tenant_id);

create table public.icp_profiles (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    project_id uuid not null references public.projects(id) on delete cascade,
    content jsonb not null,
    prompt_version text not null,
    source_provider text not null,
    source_model text not null,
    generated_at timestamptz not null
);
create index icp_project_idx on public.icp_profiles (project_id, generated_at desc);

create table public.prospects (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    full_name text not null,
    job_title text,
    company_name text not null,
    email_enc text,
    email_hash text,
    phone_enc text,
    phone_hash text,
    fax_enc text,
    country char(2) not null,
    timezone text not null,
    language text not null check (language in ('ar', 'en')),
    data_source text not null,
    source_reference text,
    lawful_basis text not null check (lawful_basis in ('legitimate_interest', 'consent', 'contract')),
    collected_at timestamptz not null
);
create index prospects_tenant_idx on public.prospects (tenant_id);
create unique index prospects_email_uniq on public.prospects (tenant_id, email_hash) where email_hash is not null;
create index prospects_phone_idx on public.prospects (tenant_id, phone_hash) where phone_hash is not null;
create unique index prospects_source_uniq on public.prospects (tenant_id, data_source, source_reference)
    where source_reference is not null;

create table public.consents (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    prospect_id uuid not null references public.prospects(id) on delete cascade,
    channel text not null check (channel in ('email', 'whatsapp', 'voice', 'fax')),
    granted_at timestamptz not null,
    evidence text not null,
    revoked_at timestamptz,
    check (revoked_at is null or revoked_at >= granted_at)
);
create index consents_prospect_idx on public.consents (prospect_id);

create table public.suppression_list (
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    contact_hash text not null,
    reason text not null,
    created_at timestamptz not null default now(),
    primary key (tenant_id, contact_hash)
);

create table public.deals (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    project_id uuid not null references public.projects(id) on delete cascade,
    prospect_id uuid not null references public.prospects(id) on delete cascade,
    stage text not null,
    match_score smallint check (match_score between 0 and 100),
    agreed_price numeric(16, 2),
    currency char(3),
    payment_term text,
    touches_without_reply integer not null default 0 check (touches_without_reply >= 0),
    last_touch_at timestamptz,
    version integer not null default 1 check (version >= 1),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (project_id, prospect_id)
);
create index deals_tenant_stage_idx on public.deals (tenant_id, stage);

create table public.deal_transitions (
    id bigserial primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    deal_id uuid not null references public.deals(id) on delete cascade,
    from_stage text not null,
    to_stage text not null,
    actor text not null check (actor in ('agent', 'human', 'system')),
    reason text not null,
    approval_id uuid,
    occurred_at timestamptz not null
);
create index deal_transitions_deal_idx on public.deal_transitions (deal_id, occurred_at);

create table public.messages (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    deal_id uuid not null references public.deals(id) on delete cascade,
    direction text not null check (direction in ('inbound', 'outbound')),
    channel text not null check (channel in ('email', 'whatsapp', 'voice', 'fax')),
    subject_enc text,
    body_enc text not null,
    provider_message_id text,
    created_at timestamptz not null
);
create index messages_deal_idx on public.messages (deal_id, created_at);

create table public.approvals (
    id uuid primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    deal_id uuid not null references public.deals(id) on delete cascade,
    action jsonb not null,
    action_kind text not null,
    reason_codes text[] not null check (cardinality(reason_codes) > 0),
    status text not null check (status in ('pending', 'approved', 'rejected', 'expired')),
    created_at timestamptz not null,
    expires_at timestamptz not null,
    decided_at timestamptz,
    decided_by uuid,
    note text
);
create index approvals_pending_idx on public.approvals (tenant_id, created_at desc) where status = 'pending';

create table public.documents (
    reference text primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    deal_id uuid not null references public.deals(id) on delete cascade,
    content_enc text not null,
    sha256 char(64) not null,
    created_at timestamptz not null default now()
);

create table public.activity_events (
    id uuid primary key,
    tenant_id uuid references public.tenants(id) on delete cascade,
    project_id uuid,
    deal_id uuid,
    type text not null,
    severity text not null check (severity in ('info', 'success', 'warning', 'critical')),
    code text not null,
    summary text not null,
    params jsonb not null default '{}'::jsonb,
    push boolean not null default false,
    occurred_at timestamptz not null
);
create index activity_events_tenant_idx on public.activity_events (tenant_id, occurred_at desc);

create table public.incidents (
    id uuid primary key,
    tenant_id uuid references public.tenants(id) on delete cascade,
    fingerprint text not null,
    cause text not null,
    summary text not null,
    severity text not null,
    requires_user_action boolean not null,
    provider text,
    operation text not null,
    status text not null check (status in ('open', 'mitigated', 'resolved')),
    first_seen timestamptz not null,
    last_seen timestamptz not null,
    occurrences integer not null,
    actions_taken text[] not null default '{}',
    resolution text
);
create unique index incidents_active_fingerprint on public.incidents (fingerprint) where status <> 'resolved';

create table public.system_settings (
    tenant_id uuid primary key references public.tenants(id) on delete cascade,
    kill_switch boolean not null default false,
    updated_at timestamptz not null default now(),
    updated_by uuid
);

create table public.push_tokens (
    token text primary key,
    tenant_id uuid not null references public.tenants(id) on delete cascade,
    user_id uuid not null references auth.users(id) on delete cascade,
    platform text not null check (platform in ('ios', 'android')),
    created_at timestamptz not null default now()
);

create table public.jobs (
    id uuid primary key default gen_random_uuid(),
    tenant_id uuid references public.tenants(id) on delete cascade,
    kind text not null,
    payload jsonb not null default '{}'::jsonb,
    dedupe_key text unique,
    run_after timestamptz not null default now(),
    status text not null default 'queued' check (status in ('queued', 'running', 'done', 'failed')),
    attempts integer not null default 0,
    max_attempts integer not null default 5,
    locked_by text,
    locked_at timestamptz,
    last_error text,
    created_at timestamptz not null default now()
);
create index jobs_ready_idx on public.jobs (run_after) where status = 'queued';

-- Append-only audit trail: updates and deletes are rejected for every role.
create table public.audit_log (
    id bigserial primary key,
    tenant_id uuid,
    actor text not null,
    action text not null,
    entity text not null,
    entity_id text,
    details jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);

create function public.reject_audit_change() returns trigger
language plpgsql as $$
begin
    raise exception 'audit_log is append-only';
end;
$$;

create trigger audit_log_append_only
    before update or delete on public.audit_log
    for each row execute function public.reject_audit_change();
