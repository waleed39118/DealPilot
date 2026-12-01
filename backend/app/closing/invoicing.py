"""
Stripe invoicing adapter: customer → invoice item → invoice → finalize → send.

Every request carries an ``Idempotency-Key`` derived from the action id and step, so a
retried job never creates a second invoice. Amounts are converted to the currency's minor
unit; zero-decimal currencies are handled. Payment terms map to ``days_until_due``.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

import httpx

from app.core.errors import TransientError
from app.core.http import default_client, send_json, validate_base_url
from app.domain.models import PaymentTerm

DEFAULT_BASE_URL = "https://api.stripe.com/v1"
ZERO_DECIMAL = frozenset(
    {
        "BIF",
        "CLP",
        "DJF",
        "GNF",
        "JPY",
        "KMF",
        "KRW",
        "MGA",
        "PYG",
        "RWF",
        "UGX",
        "VND",
        "VUV",
        "XAF",
        "XOF",
        "XPF",
    }
)
THREE_DECIMAL = frozenset({"BHD", "JOD", "KWD", "OMR", "TND"})
DAYS_DUE = {
    PaymentTerm.UPFRONT: 7,
    PaymentTerm.NET_15: 15,
    PaymentTerm.NET_30: 30,
    PaymentTerm.NET_60: 60,
    PaymentTerm.SPLIT_50_50: 7,
    PaymentTerm.MILESTONES: 30,
}


def minor_units(amount: Decimal, currency: str) -> int:
    code = currency.upper()
    exponent = 0 if code in ZERO_DECIMAL else 3 if code in THREE_DECIMAL else 2
    value = (amount * (Decimal(10) ** exponent)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    if code in THREE_DECIMAL:
        # Stripe requires three-decimal currencies to be divisible by 10.
        value = (value / 10).quantize(Decimal(1), rounding=ROUND_HALF_UP) * 10
    return int(value)


class StripeInvoicing:
    name = "stripe"

    def __init__(
        self,
        secret_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not secret_key:
            raise ValueError("Stripe secret key is missing")
        self._key = secret_key
        self._base = validate_base_url(base_url)
        self._client = client or default_client()

    async def _post(self, path: str, form: dict[str, str], idempotency_key: str) -> dict[str, Any]:
        body = await send_json(
            self._client,
            "POST",
            f"{self._base}/{path}",
            provider=self.name,
            redact=(self._key,),
            auth=(self._key, ""),
            headers={"Idempotency-Key": idempotency_key},
            data=form,
        )
        if not isinstance(body, dict) or "id" not in body:
            raise TransientError("unexpected Stripe response", provider=self.name)
        return body

    async def send_invoice(
        self,
        *,
        action_id: UUID,
        deal_id: UUID,
        customer_email: str,
        customer_name: str,
        company: str,
        description: str,
        amount: Decimal,
        currency: str,
        payment_term: PaymentTerm,
    ) -> str:
        key = str(action_id)
        customer = await self._post(
            "customers",
            {
                "email": customer_email,
                "name": company,
                "description": customer_name,
                "metadata[deal_id]": str(deal_id),
            },
            f"{key}-customer",
        )
        await self._post(
            "invoiceitems",
            {
                "customer": customer["id"],
                "currency": currency.lower(),
                "amount": str(minor_units(amount, currency)),
                "description": description[:500],
            },
            f"{key}-item",
        )
        invoice = await self._post(
            "invoices",
            {
                "customer": customer["id"],
                "collection_method": "send_invoice",
                "days_until_due": str(DAYS_DUE[payment_term]),
                "pending_invoice_items_behavior": "include",
                "metadata[deal_id]": str(deal_id),
            },
            f"{key}-invoice",
        )
        await self._post(f"invoices/{invoice['id']}/finalize", {}, f"{key}-finalize")
        await self._post(f"invoices/{invoice['id']}/send", {}, f"{key}-send")
        return str(invoice["id"])

    async def check(self) -> None:
        await send_json(
            self._client,
            "GET",
            f"{self._base}/balance",
            provider=self.name,
            redact=(self._key,),
            auth=(self._key, ""),
        )
