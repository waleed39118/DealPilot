"""
Signed one-click unsubscribe links.

Each email carries ``{PUBLIC_BASE_URL}/u/{token}``. The token encodes the tenant and
prospect ids plus an HMAC-SHA256 signature with a key derived from the master key, so it
cannot be forged or altered, needs no database lookup to validate, and reveals nothing
personal (ids only). Unsubscribe links do not expire (CAN-SPAM requires them to keep
working for at least 30 days).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from uuid import UUID

_LABEL = b"dealpilot/unsubscribe/v1"


def derive_key(master_key: bytes) -> bytes:
    return hmac.new(master_key, _LABEL, hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_token(key: bytes, tenant_id: UUID, prospect_id: UUID) -> str:
    payload = tenant_id.bytes + prospect_id.bytes
    signature = hmac.new(key, payload, hashlib.sha256).digest()[:16]
    return _b64(payload + signature)


def read_token(key: bytes, token: str) -> tuple[UUID, UUID] | None:
    """Return (tenant_id, prospect_id) for a valid token, otherwise ``None``."""
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except (ValueError, TypeError):
        return None
    if len(raw) != 48 or _b64(raw) != token:
        return None
    payload, signature = raw[:32], raw[32:]
    expected = hmac.new(key, payload, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(expected, signature):
        return None
    return UUID(bytes=payload[:16]), UUID(bytes=payload[16:])


def unsubscribe_url(public_base_url: str, key: bytes, tenant_id: UUID, prospect_id: UUID) -> str:
    return f"{public_base_url.rstrip('/')}/u/{make_token(key, tenant_id, prospect_id)}"
