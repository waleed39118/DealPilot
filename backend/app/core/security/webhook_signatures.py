"""
Webhook signature verification. Every inbound webhook is rejected unless its signature
proves it came from the provider, and (where the scheme has a timestamp) that it is fresh.

* Twilio: ``X-Twilio-Signature`` = base64(HMAC-SHA1(auth_token, url + sorted form params)).
* Resend (Svix scheme): ``svix-signature`` = "v1,<base64(HMAC-SHA256(secret, id.ts.body))>",
  secret given as ``whsec_<base64>``; timestamp tolerance protects against replay.
* SendGrid Event Webhook: ECDSA P-256 / SHA-256 over ``timestamp + body``, verified with
  the account's public key; timestamp tolerance protects against replay.

All comparisons are constant-time. Functions return ``bool`` and never raise on bad
input, so a malformed header cannot crash a request handler.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time
from collections.abc import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

DEFAULT_TOLERANCE_SECONDS = 300


def twilio_signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def verify_twilio(
    *, auth_token: str, url: str, params: Mapping[str, str], signature: str | None
) -> bool:
    if not signature or not auth_token:
        return False
    expected = twilio_signature(auth_token, url, params)
    return hmac.compare_digest(expected, signature)


def _fresh(timestamp: str, tolerance: int, now: float | None) -> bool:
    try:
        sent = int(timestamp)
    except (TypeError, ValueError):
        return False
    return abs((now if now is not None else time.time()) - sent) <= tolerance


def svix_signature(secret: str, msg_id: str, timestamp: str, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{msg_id}.{timestamp}.".encode() + body
    return base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()


def verify_resend(
    *,
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    tolerance: int = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> bool:
    msg_id = headers.get("svix-id")
    timestamp = headers.get("svix-timestamp")
    signatures = headers.get("svix-signature")
    if not (secret and msg_id and timestamp and signatures) or not _fresh(
        timestamp, tolerance, now
    ):
        return False
    try:
        expected = svix_signature(secret, msg_id, timestamp, body)
    except (binascii.Error, ValueError):
        return False
    for candidate in signatures.split():
        version, _, value = candidate.partition(",")
        if version == "v1" and hmac.compare_digest(expected, value):
            return True
    return False


def _load_sendgrid_key(public_key: str) -> ec.EllipticCurvePublicKey | None:
    try:
        if "BEGIN PUBLIC KEY" in public_key:
            key = serialization.load_pem_public_key(public_key.encode())
        else:
            key = serialization.load_der_public_key(base64.b64decode(public_key))
    except (ValueError, binascii.Error):
        return None
    return key if isinstance(key, ec.EllipticCurvePublicKey) else None


def verify_sendgrid(
    *,
    public_key: str,
    signature: str | None,
    timestamp: str | None,
    body: bytes,
    tolerance: int = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> bool:
    if not (public_key and signature and timestamp) or not _fresh(timestamp, tolerance, now):
        return False
    key = _load_sendgrid_key(public_key)
    if key is None:
        return False
    try:
        key.verify(
            base64.b64decode(signature), timestamp.encode() + body, ec.ECDSA(hashes.SHA256())
        )
    except (InvalidSignature, binascii.Error, ValueError):
        return False
    return True
