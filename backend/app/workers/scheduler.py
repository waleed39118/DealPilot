"""``ActionScheduler`` backed by the job queue: deferred actions run as ``action.run`` jobs."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from app.db.repositories import JobQueue
from app.domain.actions import ProposedAction


class JobScheduler:
    def __init__(self, jobs: JobQueue, tenant_id: UUID) -> None:
        self._jobs = jobs
        self._tenant_id = tenant_id

    async def schedule(
        self, action: ProposedAction, *, not_before: datetime, approval_id: UUID | None
    ) -> None:
        await self._jobs.enqueue(
            "action.run",
            {
                "deal_id": str(action.deal_id),
                "action": action.model_dump(mode="json"),
                "approval_id": str(approval_id) if approval_id else None,
            },
            tenant_id=self._tenant_id,
            run_after=not_before,
            dedupe_key=f"action:{action.action_id}:{not_before.isoformat()}",
        )
