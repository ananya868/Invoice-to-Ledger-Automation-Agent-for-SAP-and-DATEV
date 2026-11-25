"""Shared posting logic used by both the mock SAP/DATEV API routes and the
LangGraph pipeline's post node, so there is exactly one code path that writes
a Posting row and audit entry."""

import uuid

from sqlalchemy.orm import Session

from app.audit import write_audit_entry
from app.models import Invoice, Posting


def post_invoice(
    db: Session,
    invoice: Invoice,
    target_system: str,
    gl_account: str | None,
    cost_center: str | None,
    amount: float,
) -> Posting:
    prefix = "SAP" if target_system == "SAP" else "DATEV"
    posting_reference = f"{prefix}-{uuid.uuid4().hex[:10].upper()}"

    posting = Posting(
        invoice_id=invoice.invoice_id,
        target_system=target_system,
        posting_reference=posting_reference,
        gl_account=gl_account,
        cost_center=cost_center,
        amount=amount,
        status="posted",
    )
    db.add(posting)
    invoice.status = "posted"

    write_audit_entry(
        db,
        entity_type="posting",
        entity_id=posting_reference,
        action=f"{target_system.lower()}_post",
        payload={
            "invoice_id": invoice.invoice_id,
            "gl_account": gl_account,
            "cost_center": cost_center,
            "amount": str(amount),
        },
    )

    return posting
