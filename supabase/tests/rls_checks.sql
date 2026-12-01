-- Verifies tenant isolation, write protection and the append-only audit log.
\set ON_ERROR_STOP on
insert into auth.users values ('00000000-0000-0000-0000-0000000000a1'), ('00000000-0000-0000-0000-0000000000b1');
insert into public.tenants (id, name) values
    ('00000000-0000-0000-0000-00000000000a', 'Tenant A'), ('00000000-0000-0000-0000-00000000000b', 'Tenant B');
insert into public.memberships values
    ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-0000000000a1', 'owner', now()),
    ('00000000-0000-0000-0000-00000000000b', '00000000-0000-0000-0000-0000000000b1', 'owner', now());
insert into public.activity_events (id, tenant_id, type, severity, code, summary, occurred_at) values
    (gen_random_uuid(), '00000000-0000-0000-0000-00000000000a', 'message_sent', 'info', 'a', 'A event', now()),
    (gen_random_uuid(), '00000000-0000-0000-0000-00000000000b', 'message_sent', 'info', 'b', 'B event', now()),
    (gen_random_uuid(), null, 'incident_opened', 'warning', 'p', 'platform event', now());

set role authenticated;
set request.jwt.claim.sub = '00000000-0000-0000-0000-0000000000a1';
do $$ begin
    if (select count(*) from public.activity_events) <> 2 then raise exception 'tenant A should see 2 events'; end if;
    if exists (select 1 from public.activity_events where summary = 'B event') then raise exception 'cross-tenant read'; end if;
    if (select count(*) from public.tenants) <> 1 then raise exception 'tenant A should see only its tenant'; end if;
end $$;
do $$ begin
    begin
        insert into public.activity_events (id, tenant_id, type, severity, code, summary, occurred_at)
        values (gen_random_uuid(), '00000000-0000-0000-0000-00000000000a', 'x', 'info', 'x', 'x', now());
        raise exception 'client insert should be denied';
    exception when insufficient_privilege then null;
    end;
    begin
        perform 1 from public.data_keys;
        raise exception 'data_keys must not be readable';
    exception when insufficient_privilege then null;
    end;
    begin
        perform public.claim_jobs('x', 1);
        raise exception 'claim_jobs must not be callable by clients';
    exception when insufficient_privilege then null;
    end;
end $$;
insert into public.push_tokens values ('tok-a', '00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-0000000000a1', 'ios', now());
do $$ begin
    begin
        insert into public.push_tokens values ('tok-x', '00000000-0000-0000-0000-00000000000b', '00000000-0000-0000-0000-0000000000a1', 'ios', now());
        raise exception 'token for a foreign tenant should be rejected';
    exception when insufficient_privilege then null;
    end;
end $$;
reset role;

insert into public.audit_log (actor, action, entity) values ('system', 'test', 'audit');
do $$ begin
    begin
        update public.audit_log set action = 'changed';
        raise exception 'audit update should fail';
    exception when raise_exception then
        if sqlerrm <> 'audit_log is append-only' then raise; end if;
    end;
end $$;

insert into public.jobs (kind, payload) values ('demo', '{}'), ('demo', '{}');
do $$ declare n integer; begin
    select count(*) into n from public.claim_jobs('w1', 5);
    if n <> 2 then raise exception 'expected 2 claimed jobs, got %', n; end if;
    select count(*) into n from public.claim_jobs('w2', 5);
    if n <> 0 then raise exception 'jobs must not be claimed twice'; end if;
end $$;
select 'RLS, audit and job-queue checks passed' as result;
