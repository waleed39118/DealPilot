"""
Worker process: ``python -m app.workers.main``.

Runs the job loop and the watchdog side by side. A failed job is diagnosed: transient
problems are retried with exponential backoff, permanent ones are marked failed and
reported. Jobs whose worker died are re-queued automatically.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
from datetime import timedelta

from app.core.config import get_settings
from app.core.errors import to_dealpilot_error
from app.db.repositories import Job, create_pool
from app.healing.diagnostics import Remediation, diagnose
from app.healing.watchdog import Watchdog
from app.services import Services, build_services
from app.workers.tasks import HANDLERS

logger = logging.getLogger("dealpilot.worker")

JOB_TIMEOUT_SECONDS = 300
STUCK_AFTER = timedelta(minutes=15)


def retry_delay(job: Job, retry_after: float | None) -> timedelta:
    base = min(30 * 2 ** (job.attempts - 1), 3600)
    return timedelta(seconds=max(base, retry_after or 0))


async def run_job(services: Services, job: Job) -> None:
    handler = HANDLERS.get(job.kind)
    if handler is None:
        await services.jobs.fail(job, f"unknown job kind '{job.kind}'", retry_in=None)
        return
    try:
        await asyncio.wait_for(handler(services, job), timeout=JOB_TIMEOUT_SECONDS)
    except Exception as exc:
        error = to_dealpilot_error(exc)
        diagnosis = diagnose(error)
        retry = diagnosis.remediation in (
            Remediation.RETRY,
            Remediation.DEFER_JOB,
            Remediation.FAILOVER,
        )
        await services.jobs.fail(
            job,
            f"{diagnosis.cause}: {diagnosis.summary}",
            retry_in=retry_delay(job, diagnosis.retry_after) if retry else None,
        )
        if not retry or job.attempts >= job.max_attempts:
            await services.incidents.report(
                diagnosis,
                operation=f"job.{job.kind}",
                action_taken="job stopped; needs attention",
                tenant_id=job.tenant_id,
            )
        logger.warning("job %s (%s) failed: %s", job.id, job.kind, diagnosis.cause)
        return
    await services.jobs.complete(job.id)


async def job_loop(services: Services, stop: asyncio.Event, worker: str, batch: int = 5) -> None:
    last_requeue = 0.0
    loop = asyncio.get_running_loop()
    while not stop.is_set():
        if loop.time() - last_requeue > 60:
            await services.jobs.requeue_stuck(STUCK_AFTER)
            last_requeue = loop.time()
        jobs = await services.jobs.claim(worker, batch)
        if not jobs:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=2)
            continue
        await asyncio.gather(*(run_job(services, job) for job in jobs))


class DatabaseCheck:
    name = "database"

    def __init__(self, services: Services) -> None:
        self._services = services

    async def check(self) -> None:
        await self._services.pool.fetchval("select 1")


class QueueCheck:
    name = "job_queue"

    def __init__(self, services: Services) -> None:
        self._services = services

    async def check(self) -> None:
        depth = await self._services.jobs.depth()
        if depth > 1000:
            raise RuntimeError(f"{depth} jobs waiting")

    async def remediate(self) -> str:
        moved = await self._services.jobs.requeue_stuck(STUCK_AFTER)
        return f"re-queued {moved} stuck jobs"


async def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    settings = get_settings()
    if settings.database_url is None:
        raise SystemExit("DATABASE_URL is required for the worker")
    pool = await create_pool(settings.database_url.get_secret_value())
    services = await build_services(settings, pool)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    watchdog = Watchdog(
        [DatabaseCheck(services), QueueCheck(services), *services.health_checks],
        services.incidents,
        interval_seconds=settings.watchdog_interval_seconds,
    )
    worker = f"{socket.gethostname()}-{os.getpid()}"
    logger.info("worker %s started in %s mode", worker, settings.app_mode.value)
    try:
        await asyncio.gather(job_loop(services, stop, worker), watchdog.run_forever(stop))
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
