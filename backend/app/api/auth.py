"""
Request authentication with Supabase Auth tokens.

* Signature: the project's JWKS (asymmetric keys) or, for legacy projects, the HS256
  secret. Audience ``authenticated`` and expiry are always enforced.
* Two-factor: Supabase sets ``aal`` = ``aal2`` once the user completed MFA in the session.
* Tenant & role come from the ``memberships`` table, never from the token or the client.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Any
from uuid import UUID

import jwt

from app.core.config import Settings


class Role(StrEnum):
    OWNER = "owner"
    APPROVER = "approver"
    VIEWER = "viewer"


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: UUID
    tenant_id: UUID
    role: Role
    mfa: bool


class AuthenticationError(Exception):
    """The token is missing, invalid or expired (HTTP 401)."""


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=3600)


async def verify_token(settings: Settings, token: str) -> dict[str, Any]:
    try:
        if settings.supabase_jwt_secret is not None:
            return jwt.decode(
                token,
                settings.supabase_jwt_secret.get_secret_value(),
                algorithms=["HS256"],
                audience="authenticated",
                options={"require": ["exp", "sub"]},
            )
        if not settings.supabase_url:
            raise AuthenticationError("authentication is not configured")
        client = _jwks_client(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json")
        signing_key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256", "RS256"],
            audience="authenticated",
            issuer=f"{settings.supabase_url}/auth/v1",
            options={"require": ["exp", "sub"]},
        )
    except (jwt.PyJWTError, ValueError) as exc:
        raise AuthenticationError("invalid or expired token") from exc


def subject(claims: dict[str, Any]) -> UUID:
    try:
        return UUID(str(claims["sub"]))
    except (KeyError, ValueError) as exc:
        raise AuthenticationError("token has no valid subject") from exc


def has_mfa(claims: dict[str, Any]) -> bool:
    return claims.get("aal") == "aal2"
