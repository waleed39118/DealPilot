-- Row-level security: app users (authenticated) can READ their tenant's data.
-- All writes go through the backend with the service role, which enforces guardrails,
-- approvals and two-factor checks. Personal data stays encrypted in these rows.

create function public.is_member(target uuid) returns boolean
language sql stable security definer set search_path = public as $$
    select exists (
        select 1 from public.memberships m
        where m.tenant_id = target and m.user_id = auth.uid()
    );
$$;

revoke all on all tables in schema public from anon, authenticated;
revoke all on all functions in schema public from anon, authenticated;
grant execute on function public.is_member(uuid) to authenticated;

do $$
declare
    t text;
begin
    foreach t in array array[
        'tenants', 'memberships', 'data_keys', 'projects', 'icp_profiles', 'prospects',
        'consents', 'suppression_list', 'deals', 'deal_transitions', 'messages', 'approvals',
        'documents', 'activity_events', 'incidents', 'system_settings', 'push_tokens', 'jobs',
        'audit_log'
    ] loop
        -- Not forced: the table owner (the backend's direct connection) keeps full access;
        -- every client role goes through the policies below.
        execute format('alter table public.%I enable row level security', t);
    end loop;
end;
$$;

-- Read access for members (no access at all to keys, jobs, suppression, documents, audit).
grant select on public.tenants, public.memberships, public.projects, public.icp_profiles,
    public.deals, public.deal_transitions, public.approvals, public.activity_events,
    public.incidents, public.system_settings to authenticated;

create policy tenants_read on public.tenants for select to authenticated using (public.is_member(id));
create policy memberships_read on public.memberships for select to authenticated using (user_id = auth.uid());
create policy projects_read on public.projects for select to authenticated using (public.is_member(tenant_id));
create policy icp_read on public.icp_profiles for select to authenticated using (public.is_member(tenant_id));
create policy deals_read on public.deals for select to authenticated using (public.is_member(tenant_id));
create policy transitions_read on public.deal_transitions for select to authenticated using (public.is_member(tenant_id));
create policy approvals_read on public.approvals for select to authenticated using (public.is_member(tenant_id));
create policy settings_read on public.system_settings for select to authenticated using (public.is_member(tenant_id));
create policy events_read on public.activity_events for select to authenticated
    using (tenant_id is null or public.is_member(tenant_id));
create policy incidents_read on public.incidents for select to authenticated
    using (tenant_id is null or public.is_member(tenant_id));

-- Users manage only their own device tokens.
grant select, insert, delete on public.push_tokens to authenticated;
create policy push_tokens_own on public.push_tokens for all to authenticated
    using (user_id = auth.uid())
    with check (user_id = auth.uid() and public.is_member(tenant_id));
