"""Short-lived signed tokens that authorise one voice relay WebSocket for one deal."""

from __future__ import annotations

import hashlib
import hmac
import time
from uuid import UUID

TTL_SECONDS = 300


def make(key: bytes, deal_id: UUID, *, now: float | None = None) -> str:
    expires = int((now if now is not None else time.time()) + TTL_SECONDS)
    message = f"{deal_id}.{expires}"
    signature = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{expires}.{signature}"


def verify(key: bytes, deal_id: UUID, token: str, *, now: float | None = None) -> bool:
    expires_text, _, signature = token.partition(".")
    if not expires_text.isdigit() or not signature:
        return False
    if int(expires_text) < (now if now is not None else time.time()):
        return False
    expected = hmac.new(key, f"{deal_id}.{expires_text}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, signature)
