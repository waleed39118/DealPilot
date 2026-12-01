"""
Database integration fixtures.

Set ``TEST_DATABASE_URL`` to an administrative PostgreSQL URL (a throwaway server, never
production). Each test session creates a fresh database, applies the Supabase test stub
and every migration, and drops it afterwards. Tests are skipped when the variable is unset.
"""

from __future__ import annotations

import asyncio
import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import asyncpg
import pytest

MIGRATIONS = Path(__file__).resolve().parents[3] / "supabase"
ADMIN_URL = os.environ.get("TEST_DATABASE_URL")


def _replace_db(url: str, name: str) -> str:
    base, _, query = url.partition("?")
    root = base.rsplit("/", 1)[0]
    return f"{root}/{name}" + (f"?{query}" if query else "")


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if not ADMIN_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    name = f"dealpilot_it_{secrets.token_hex(4)}"

    async def setup() -> None:
        admin = await asyncpg.connect(ADMIN_URL)
        await admin.execute(f'create database "{name}"')
        await admin.close()
        conn = await asyncpg.connect(_replace_db(ADMIN_URL, name))
        await conn.execute((MIGRATIONS / "tests" / "local_supabase_stub.sql").read_text())
        for file in sorted((MIGRATIONS / "migrations").glob("*.sql")):
            await conn.execute(file.read_text())
        await conn.close()

    async def teardown() -> None:
        admin = await asyncpg.connect(ADMIN_URL)
        await admin.execute(f'drop database if exists "{name}" with (force)')
        await admin.close()

    asyncio.run(setup())
    yield _replace_db(ADMIN_URL, name)
    asyncio.run(teardown())
