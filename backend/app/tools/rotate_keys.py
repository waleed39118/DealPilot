"""
Master key rotation: re-wrap every tenant data key under the active master key.

Procedure (see docs/SECURITY.md):
1. Generate a new key; set it as MASTER_ENCRYPTION_KEY with MASTER_ENCRYPTION_KEY_VERSION
   incremented, and move the old key into MASTER_ENCRYPTION_PREVIOUS_KEYS.
2. Run ``python -m app.tools.rotate_keys``. Only the small wrapped data keys change; the
   encrypted data itself is untouched, so this is fast and safe to re-run.
3. When it reports 0 keys remaining on old versions, remove the old key from
   MASTER_ENCRYPTION_PREVIOUS_KEYS.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID

import asyncpg

from app.core.config import get_settings
from app.core.security.crypto import CryptoError, MasterKeyRing
from app.db.repositories import create_pool


@dataclass(frozen=True, slots=True)
class RotationReport:
    rewrapped: int
    remaining: int
    failed: tuple[str, ...]


async def rotate(
    pool: asyncpg.Pool, ring: MasterKeyRing, *, tenant_id: UUID | None = None
) -> RotationReport:
    """Re-wrap data keys still on an old master key version. One unreadable key is reported,
    never allowed to stop the rotation of every other tenant."""
    rows = await pool.fetch(
        "select id, tenant_id, wrapped from data_keys where $1::uuid is null or tenant_id = $1",
        tenant_id,
    )
    rewrapped, remaining, failed = 0, 0, []
    for row in rows:
        try:
            if not ring.needs_rewrap(row["wrapped"]):
                continue
            new_wrapped = ring.rewrap(
                row["wrapped"], tenant_id=str(row["tenant_id"]), key_id=row["id"]
            )
        except CryptoError:
            failed.append(row["id"])
            remaining += 1
            continue
        result = await pool.execute(
            "update data_keys set wrapped = $3 where id = $1 and wrapped = $2",
            row["id"],
            row["wrapped"],
            new_wrapped,
        )
        if result.endswith(" 1"):
            rewrapped += 1
        else:
            remaining += 1  # changed concurrently; a re-run picks it up
    return RotationReport(rewrapped, remaining, tuple(failed))


async def main() -> None:
    settings = get_settings()
    if settings.database_url is None:
        raise SystemExit("DATABASE_URL is required")
    pool = await create_pool(settings.database_url.get_secret_value())
    try:
        report = await rotate(pool, MasterKeyRing.from_settings(settings))
    finally:
        await pool.close()
    print(f"re-wrapped {report.rewrapped} data keys; {report.remaining} still on an old version")
    if report.failed:
        print(
            f"could not read {len(report.failed)} keys (check their master key): "
            + ", ".join(report.failed)
        )
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
