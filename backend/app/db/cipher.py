"""
Tenant field encryption backed by the database.

Each tenant has one active data key (DEK) stored wrapped in ``data_keys``. Unwrapped keys
are cached in memory per process (bounded), so encryption does not hit the database on
every call. ``lookup_hash`` produces the keyed blind index used for exact-match queries.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections import OrderedDict
from uuid import UUID

import asyncpg

from app.core.security.crypto import (
    CryptoError,
    DataKey,
    EncryptionContext,
    MasterKeyRing,
    decrypt_field_text,
    encrypt_field,
    field_key_id,
)

_CACHE_SIZE = 256


def normalize_contact(value: str) -> str:
    """Emails are case-insensitive; phone numbers are already E.164."""
    return value.strip().lower()


class TenantCipher:
    def __init__(self, pool: asyncpg.Pool, ring: MasterKeyRing, blind_index_key: bytes) -> None:
        self._pool = pool
        self._ring = ring
        self._index_key = blind_index_key
        self._cache: OrderedDict[tuple[UUID, str], DataKey] = OrderedDict()

    def lookup_hash(self, value: str) -> str:
        return hmac.new(
            self._index_key, normalize_contact(value).encode(), hashlib.sha256
        ).hexdigest()

    async def encrypt(
        self, tenant_id: UUID, purpose: str, record_id: UUID | str, value: str
    ) -> str:
        key = await self._active_key(tenant_id)
        return encrypt_field(value, key, EncryptionContext(str(tenant_id), purpose, str(record_id)))

    async def encrypt_optional(
        self, tenant_id: UUID, purpose: str, record_id: UUID | str, value: str | None
    ) -> str | None:
        return None if value is None else await self.encrypt(tenant_id, purpose, record_id, value)

    async def decrypt(
        self, tenant_id: UUID, purpose: str, record_id: UUID | str, token: str
    ) -> str:
        key = await self._key(tenant_id, field_key_id(token))
        return decrypt_field_text(
            token, key, EncryptionContext(str(tenant_id), purpose, str(record_id))
        )

    async def decrypt_optional(
        self, tenant_id: UUID, purpose: str, record_id: UUID | str, token: str | None
    ) -> str | None:
        return None if token is None else await self.decrypt(tenant_id, purpose, record_id, token)

    async def _active_key(self, tenant_id: UUID) -> DataKey:
        row = await self._pool.fetchrow(
            "select id, wrapped from data_keys where tenant_id = $1 and active", tenant_id
        )
        if row is None:
            key_id = f"dek_{secrets.token_hex(8)}"
            data_key = self._ring.generate_data_key(tenant_id=str(tenant_id), key_id=key_id)
            inserted = await self._pool.fetchrow(
                "insert into data_keys (id, tenant_id, wrapped) values ($1, $2, $3) "
                "on conflict do nothing returning id",
                key_id,
                tenant_id,
                data_key.wrapped,
            )
            if inserted is None:  # another worker created it first
                return await self._active_key(tenant_id)
            self._remember(tenant_id, data_key)
            return data_key
        return await self._key(tenant_id, row["id"], row["wrapped"])

    async def _key(self, tenant_id: UUID, key_id: str, wrapped: str | None = None) -> DataKey:
        cached = self._cache.get((tenant_id, key_id))
        if cached is not None:
            self._cache.move_to_end((tenant_id, key_id))
            return cached
        if wrapped is None:
            wrapped = await self._pool.fetchval(
                "select wrapped from data_keys where tenant_id = $1 and id = $2", tenant_id, key_id
            )
            if wrapped is None:
                raise CryptoError("data key not found for this tenant")
        data_key = self._ring.unwrap(wrapped, tenant_id=str(tenant_id), key_id=key_id)
        self._remember(tenant_id, data_key)
        return data_key

    def _remember(self, tenant_id: UUID, key: DataKey) -> None:
        self._cache[(tenant_id, key.key_id)] = key
        while len(self._cache) > _CACHE_SIZE:
            self._cache.popitem(last=False)
