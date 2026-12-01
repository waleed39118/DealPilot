-- Realtime: stream the live feed, approvals, deal changes and incidents to the apps.
alter publication supabase_realtime add table public.activity_events, public.approvals,
    public.deals, public.incidents;

-- Job queue on Postgres: workers claim ready jobs with SKIP LOCKED so each job runs once.
create function public.claim_jobs(worker text, max_jobs integer)
returns setof public.jobs
language sql as $$
    update public.jobs j
    set status = 'running', locked_by = worker, locked_at = now(), attempts = j.attempts + 1
    where j.id in (
        select id from public.jobs
        where status = 'queued' and run_after <= now()
        order by run_after
        limit max_jobs
        for update skip locked
    )
    returning j.*;
$$;

-- Jobs whose worker died (locked too long) go back to the queue.
create function public.requeue_stuck_jobs(stuck_after interval)
returns integer
language sql as $$
    with moved as (
        update public.jobs set status = 'queued', locked_by = null, locked_at = null
        where status = 'running' and locked_at < now() - stuck_after
        returning 1
    )
    select count(*)::integer from moved;
$$;

revoke all on function public.claim_jobs(text, integer) from public, anon, authenticated;
revoke all on function public.requeue_stuck_jobs(interval) from public, anon, authenticated;
