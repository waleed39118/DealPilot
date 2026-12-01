"""Unit tests for webhook signature verification and unsubscribe tokens."""

from __future__ import annotations

import base64
import secrets
from uuid import uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.compliance.unsubscribe import derive_key, make_token, read_token, unsubscribe_url
from app.core.security.webhook_signatures import (
    svix_signature,
    twilio_signature,
    verify_resend,
    verify_sendgrid,
    verify_twilio,
)

NOW = 1_800_000_000


def test_twilio_known_vector() -> None:
    # Example from Twilio's request-validation documentation.
    token = "12345"
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+12349013030",
        "Digits": "1234",
        "From": "+12349013030",
        "To": "+18005551212",
    }
    assert twilio_signature(token, url, params) == "0/KCTR6DLpKmkAf8muzZqo1nDgQ="
    assert verify_twilio(
        auth_token=token, url=url, params=params, signature="0/KCTR6DLpKmkAf8muzZqo1nDgQ="
    )
    assert not verify_twilio(
        auth_token=token,
        url=url,
        params={**params, "Digits": "9"},
        signature="0/KCTR6DLpKmkAf8muzZqo1nDgQ=",
    )
    assert not verify_twilio(auth_token=token, url=url, params=params, signature=None)


def test_resend_svix_signature() -> None:
    secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
    body = b'{"type":"email.delivered"}'
    sig = svix_signature(secret, "msg_1", str(NOW), body)
    headers = {
        "svix-id": "msg_1",
        "svix-timestamp": str(NOW),
        "svix-signature": f"v1,bogus v1,{sig}",
    }
    assert verify_resend(secret=secret, headers=headers, body=body, now=NOW)
    assert not verify_resend(secret=secret, headers=headers, body=body + b" ", now=NOW)
    assert not verify_resend(secret=secret, headers=headers, body=body, now=NOW + 3600)  # replay
    assert not verify_resend(secret="whsec_!!!", headers=headers, body=body, now=NOW)
    assert not verify_resend(secret=secret, headers={}, body=body, now=NOW)


def test_sendgrid_ecdsa_signature() -> None:
    private = ec.generate_private_key(ec.SECP256R1())
    public_der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    public_b64 = base64.b64encode(public_der).decode()
    body = b'[{"event":"open"}]'
    ts = str(NOW)
    signature = base64.b64encode(
        private.sign(ts.encode() + body, ec.ECDSA(hashes.SHA256()))
    ).decode()
    kwargs = {"public_key": public_b64, "signature": signature, "timestamp": ts, "now": NOW}
    assert verify_sendgrid(body=body, **kwargs)  # type: ignore[arg-type]
    assert not verify_sendgrid(body=body + b"x", **kwargs)  # type: ignore[arg-type]
    assert not verify_sendgrid(body=body, **{**kwargs, "now": NOW + 1000})  # type: ignore[arg-type]
    assert not verify_sendgrid(body=body, **{**kwargs, "public_key": "not-a-key"})  # type: ignore[arg-type]
    assert not verify_sendgrid(body=body, **{**kwargs, "signature": "%%%"})  # type: ignore[arg-type]


def test_unsubscribe_tokens() -> None:
    key = derive_key(secrets.token_bytes(32))
    tenant, prospect = uuid4(), uuid4()
    token = make_token(key, tenant, prospect)
    assert read_token(key, token) == (tenant, prospect)
    assert read_token(derive_key(secrets.token_bytes(32)), token) is None
    tampered = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    assert read_token(key, tampered) is None
    assert read_token(key, "short") is None
    assert read_token(key, token + "==") is None
    assert unsubscribe_url("https://api.example.com/", key, tenant, prospect).startswith(
        "https://api.example.com/u/"
    )
