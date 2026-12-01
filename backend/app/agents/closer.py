"""
Closer agent: turns agreed terms into a contract draft and an invoice proposal.

Deterministic on purpose: contract wording comes from a fixed bilingual template, not
from a language model, so legal text cannot drift. The document hash goes into the
``document_ref`` so the approved contract is provably the one that is sent. Both actions
still pass the guardrails, which always require the owner's approval for contracts and
invoices proposed by the agent.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from app.domain.actions import SendContract, SendInvoice
from app.domain.models import Deal, PaymentTerm, Project, Prospect

PAYMENT_TERMS_EN = {
    PaymentTerm.UPFRONT: "100% payable before delivery",
    PaymentTerm.NET_15: "payable within 15 days of invoice",
    PaymentTerm.NET_30: "payable within 30 days of invoice",
    PaymentTerm.NET_60: "payable within 60 days of invoice",
    PaymentTerm.SPLIT_50_50: "50% on signature, 50% on delivery",
    PaymentTerm.MILESTONES: "payable per agreed milestones",
}
PAYMENT_TERMS_AR = {
    PaymentTerm.UPFRONT: "يُدفع المبلغ كاملاً قبل التسليم",
    PaymentTerm.NET_15: "يُدفع خلال 15 يوماً من تاريخ الفاتورة",
    PaymentTerm.NET_30: "يُدفع خلال 30 يوماً من تاريخ الفاتورة",
    PaymentTerm.NET_60: "يُدفع خلال 60 يوماً من تاريخ الفاتورة",
    PaymentTerm.SPLIT_50_50: "50% عند التوقيع و50% عند التسليم",
    PaymentTerm.MILESTONES: "يُدفع حسب المراحل المتفق عليها",
}


@dataclass(frozen=True, slots=True)
class ContractDocument:
    text: str
    sha256: str
    reference: str


def render_contract(
    *,
    deal: Deal,
    project: Project,
    prospect: Prospect,
    seller_legal_name: str,
    price: Decimal,
    currency: str,
    payment_term: PaymentTerm,
    issued_on: date,
) -> ContractDocument:
    amount = f"{price:,.2f} {currency}"
    text = "\n".join(
        [
            f"SALES AGREEMENT / اتفاقية بيع — {project.brief.name}",
            f"Reference / المرجع: {deal.id}",
            f"Date / التاريخ: {issued_on.isoformat()}",
            "",
            f"Seller / البائع: {seller_legal_name}",
            f"Buyer / المشتري: {prospect.company_name} (attn: {prospect.full_name})",
            "",
            f"1. Scope / النطاق: {project.brief.name} — {project.brief.summary}",
            f"2. Price / السعر: {amount}",
            f"3. Payment / الدفع: {PAYMENT_TERMS_EN[payment_term]} / "
            f"{PAYMENT_TERMS_AR[payment_term]}",
            "4. This agreement becomes binding only when signed by both parties. / "
            "لا تصبح هذه الاتفاقية ملزمة إلا بعد توقيع الطرفين.",
            "",
            "Signature (Seller) / توقيع البائع: ____________________",
            "Signature (Buyer) / توقيع المشتري: ____________________",
        ]
    )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ContractDocument(
        text=text, sha256=digest, reference=f"contracts/{deal.id}/{digest[:16]}"
    )


class Closer:
    def __init__(self, seller_legal_name: str) -> None:
        if not seller_legal_name.strip():
            raise ValueError("seller legal name is required for contracts")
        self._seller = seller_legal_name

    def prepare_contract(
        self,
        *,
        deal: Deal,
        project: Project,
        prospect: Prospect,
        price: Decimal,
        payment_term: PaymentTerm,
        now: datetime | None = None,
    ) -> tuple[ContractDocument, SendContract]:
        currency = project.policy.currency
        document = render_contract(
            deal=deal,
            project=project,
            prospect=prospect,
            seller_legal_name=self._seller,
            price=price,
            currency=currency,
            payment_term=payment_term,
            issued_on=(now or datetime.now(UTC)).date(),
        )
        action = SendContract(
            deal_id=deal.id,
            rationale="customer accepted the offer; contract prepared from the standard template",
            price=price,
            currency=currency,
            payment_term=payment_term,
            document_ref=document.reference,
        )
        return document, action

    def prepare_invoice(self, *, deal: Deal, project: Project) -> SendInvoice:
        if deal.agreed_price is None or deal.payment_term is None:
            raise ValueError("an invoice needs the agreed price and payment term on the deal")
        return SendInvoice(
            deal_id=deal.id,
            rationale="contract signed; invoice for the agreed amount",
            amount=deal.agreed_price.amount,
            currency=deal.agreed_price.currency,
            payment_term=deal.payment_term,
        )
