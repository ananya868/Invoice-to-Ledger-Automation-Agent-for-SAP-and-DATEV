"""LLM few-shot GL-account / cost-center coding, replacing the Phase 1
majority-vote lookup. The model is shown this vendor's own posting history
(description -> GL account/cost center it was actually coded to) and asked
to code the current invoice the same way - the real signal CLAUDE.md calls
for ("predict based on vendor history").

If the vendor has no posting history yet (first invoice, or all prior
invoices are still unposted), there is nothing to few-shot from - asking the
model to invent a GL code ungrounded would be worse than just using the PO
line's own pre-assigned code, so that cold-start case skips the LLM
entirely and falls back to the PO line, same as Phase 1 did."""

from pydantic import BaseModel

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm.client import complete_structured
from app.models import Invoice, InvoiceLine, Posting, PurchaseOrderLine

MAX_HISTORY_EXAMPLES = 15

SYSTEM_PROMPT = (
    "You are an accounts payable clerk coding a supplier invoice to the correct "
    "general ledger (GL) account and cost center, for a German company's books. "
    "You are shown this vendor's past invoice line descriptions and the GL "
    "account/cost center each was actually posted to. Use that history to code "
    "the new invoice's line items the same way a consistent human clerk would: "
    "match similar descriptions to the same GL account, and only diverge if the "
    "new lines are clearly a different kind of purchase. Reuse GL account and "
    "cost center codes exactly as they appear in the history - never invent a "
    "new code."
)


class GLCodingPrediction(BaseModel):
    gl_account: str
    cost_center: str | None = None
    confidence: float
    reasoning: str


def _vendor_history_examples(db: Session, vendor_id: str) -> list[dict]:
    rows = (
        db.execute(
            select(InvoiceLine.description, Posting.gl_account, Posting.cost_center)
            .join(Invoice, Invoice.invoice_id == InvoiceLine.invoice_id)
            .join(Posting, Posting.invoice_id == Invoice.invoice_id)
            .where(Invoice.vendor_id == vendor_id, Posting.gl_account.is_not(None))
            .order_by(Posting.posted_at.desc())
            .limit(MAX_HISTORY_EXAMPLES)
        )
        .all()
    )
    return [{"description": r[0], "gl_account": r[1], "cost_center": r[2]} for r in rows]


def _po_line_fallback(db: Session, po_id: str) -> tuple[str | None, str | None]:
    from sqlalchemy import func

    gl_row = db.execute(
        select(PurchaseOrderLine.gl_account, func.count().label("n"))
        .where(PurchaseOrderLine.po_id == po_id, PurchaseOrderLine.gl_account.is_not(None))
        .group_by(PurchaseOrderLine.gl_account)
        .order_by(func.count().desc())
    ).first()
    cc_row = db.execute(
        select(PurchaseOrderLine.cost_center, func.count().label("n"))
        .where(PurchaseOrderLine.po_id == po_id, PurchaseOrderLine.cost_center.is_not(None))
        .group_by(PurchaseOrderLine.cost_center)
        .order_by(func.count().desc())
    ).first()
    return (gl_row[0] if gl_row else None), (cc_row[0] if cc_row else None)


def predict_gl_coding(
    db: Session, vendor_id: str, invoice_id: str, po_id: str | None
) -> tuple[str | None, str | None, str]:
    """Returns (gl_account, cost_center, method) where method is 'llm_history'
    or 'po_line_fallback' - useful for audit/debugging which path was taken."""
    history = _vendor_history_examples(db, vendor_id)

    if not history:
        gl_account, cost_center = _po_line_fallback(db, po_id) if po_id else (None, None)
        return gl_account, cost_center, "po_line_fallback"

    invoice_lines = db.execute(select(InvoiceLine.description).where(InvoiceLine.invoice_id == invoice_id)).scalars().all()

    history_text = "\n".join(
        f"- \"{h['description']}\" -> GL account {h['gl_account']}, cost center {h['cost_center'] or 'none'}"
        for h in history
    )
    current_lines_text = "\n".join(f"- \"{d}\"" for d in invoice_lines)

    user_prompt = (
        f"Vendor's posting history (most recent {len(history)} examples):\n{history_text}\n\n"
        f"Current invoice's line item descriptions:\n{current_lines_text}\n\n"
        "Predict the single GL account and cost center this invoice should be posted to."
    )

    try:
        prediction = complete_structured(
            tier="cheap",
            stage="gl_coding",
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=GLCodingPrediction,
        )
        return prediction.gl_account, prediction.cost_center, "llm_history"
    except Exception:
        gl_account, cost_center = _po_line_fallback(db, po_id) if po_id else (None, None)
        return gl_account, cost_center, "po_line_fallback_after_llm_error"
