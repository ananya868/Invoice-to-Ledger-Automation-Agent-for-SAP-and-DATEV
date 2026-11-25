"""Pipeline nodes: extract -> resolve vendor -> validate (three-way match +
duplicates + fraud + tax + data quality) -> GL code -> approval -> post.

Each node closes over a single SQLAlchemy session shared for the whole
pipeline run; the caller commits once at the end so a run is atomic."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import write_audit_entry
from app.config import settings
from app.extraction.pdf_parser import parse_invoice_pdf
from app.extraction.xml_parser import parse_invoice_xml
from app.graph.state import PipelineState
from app.llm.explanation import explain_exceptions
from app.llm.gl_coding import predict_gl_coding
from app.models import Invoice, InvoiceException, InvoiceLine, Vendor
from app.rules.data_quality import check_data_quality
from app.rules.duplicates import check_duplicates
from app.rules.exceptions import BLOCKING, HOLD, ExceptionRecord
from app.rules.fraud import check_fraud_signals
from app.rules.matching import match_invoice
from app.rules.tax import validate_tax
from app.rules.vendor_resolution import resolve_vendor
from app.services.posting import post_invoice


def _persist_exceptions(db: Session, invoice_id: str, exceptions: list[ExceptionRecord]) -> None:
    for exc in exceptions:
        db.add(
            InvoiceException(
                invoice_id=invoice_id,
                code=exc.code,
                category=exc.category,
                severity=exc.severity,
                message=exc.resolved_message(),
                line_number=exc.line_number,
            )
        )
    if exceptions:
        write_audit_entry(
            db,
            "invoice",
            invoice_id,
            "exceptions_raised",
            {"codes": [exc.code for exc in exceptions]},
        )


def make_extract_node(db: Session):
    def extract(state: PipelineState) -> dict:
        source_path = state["source_path"]
        if source_path.lower().endswith(".pdf"):
            extracted = parse_invoice_pdf(source_path)
        else:
            extracted = parse_invoice_xml(source_path)

        invoice = Invoice(
            invoice_number=extracted.invoice_number,
            invoice_date=extracted.invoice_date,
            vendor_id=None,
            po_id=None,
            currency=extracted.currency or "EUR",
            payment_terms=extracted.payment_terms,
            skonto_percent=extracted.skonto_percent,
            skonto_days=extracted.skonto_days,
            total_net_amount=extracted.total_net_amount or Decimal("0.00"),
            total_tax_amount=extracted.total_tax_amount or Decimal("0.00"),
            total_gross_amount=extracted.total_gross_amount or Decimal("0.00"),
            extraction_confidence=extracted.extraction_confidence,
            status="received",
        )
        db.add(invoice)
        db.flush()

        for line in extracted.lines:
            db.add(
                InvoiceLine(
                    invoice_id=invoice.invoice_id,
                    line_number=line.line_number,
                    description=line.description,
                    quantity=line.quantity,
                    unit_price=line.unit_price,
                    line_net_amount=line.line_net_amount,
                    vat_rate=line.vat_rate,
                    vat_category=line.vat_category,
                    po_line_id=None,  # linked in the validate node if matched
                )
            )
        db.flush()

        write_audit_entry(db, "invoice", invoice.invoice_id, "extracted", {"source_file": source_path})

        return {
            "invoice_id": invoice.invoice_id,
            "extracted": extracted.model_dump(mode="json"),
        }

    return extract


def make_resolve_vendor_node(db: Session):
    def resolve_vendor_node(state: PipelineState) -> dict:
        invoice = db.get(Invoice, state["invoice_id"])
        result = resolve_vendor(db, state["extracted"])

        if result.vendor is None:
            invoice.status = "exception"
            _persist_exceptions(db, invoice.invoice_id, result.exceptions)
            return {
                "vendor_id": None,
                "vendor_tier": None,
                "match_status": "exception",
                "exception_codes": [exc.code for exc in result.exceptions],
                "final_status": "exception",
            }

        invoice.vendor_id = result.vendor.vendor_id
        write_audit_entry(
            db,
            "invoice",
            invoice.invoice_id,
            "vendor_resolved",
            {"vendor_id": result.vendor.vendor_id, "tier": result.tier},
        )

        return {
            "vendor_id": result.vendor.vendor_id,
            "vendor_tier": result.tier,
            # carried forward so the validate node can include them in the final aggregate
            "exception_codes": [exc.code for exc in result.exceptions],
            "_vendor_resolution_exceptions": result.exceptions,
        }

    return resolve_vendor_node


def make_validate_node(db: Session):
    def validate(state: PipelineState) -> dict:
        invoice = db.get(Invoice, state["invoice_id"])
        vendor = db.get(Vendor, state["vendor_id"])
        extracted = state["extracted"]

        exceptions: list[ExceptionRecord] = list(state.get("_vendor_resolution_exceptions", []))
        exceptions += check_data_quality(extracted)

        match_outcome = match_invoice(db, extracted, state["vendor_id"])
        exceptions += match_outcome.exceptions

        exceptions += check_duplicates(
            db,
            vendor_id=state["vendor_id"],
            current_invoice_id=invoice.invoice_id,
            invoice_number=extracted["invoice_number"],
            invoice_date=invoice.invoice_date,
            total_gross_amount=invoice.total_gross_amount,
        )

        exceptions += validate_tax(extracted, vendor)

        exceptions += check_fraud_signals(
            db,
            vendor=vendor,
            vendor_iban_on_invoice=extracted.get("vendor_iban"),
            invoice_date=invoice.invoice_date,
            invoice_gross_amount=invoice.total_gross_amount,
        )

        if match_outcome.po is not None:
            invoice.po_id = match_outcome.po.po_id

        has_blocking = any(exc.severity == BLOCKING for exc in exceptions)
        has_hold = any(exc.severity == HOLD for exc in exceptions)

        if has_blocking:
            match_status = "exception"
            invoice.status = "exception"
        elif has_hold:
            match_status = "hold"
            invoice.status = "hold"
        else:
            match_status = "matched"
            invoice.status = "matched"
            invoice_lines = (
                db.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.invoice_id)).scalars().all()
            )
            for inv_line in invoice_lines:
                po_line_id = match_outcome.line_po_links.get(inv_line.line_number)
                if po_line_id:
                    inv_line.po_line_id = po_line_id

        _persist_exceptions(db, invoice.invoice_id, exceptions)

        result: dict = {
            "match_status": match_status,
            "exception_codes": [exc.code for exc in exceptions],
        }
        if match_outcome.po is not None:
            result["po_id"] = match_outcome.po.po_id
        if match_status in ("exception", "hold"):
            result["final_status"] = match_status
        return result

    return validate


def make_gl_code_node(db: Session):
    def gl_code(state: PipelineState) -> dict:
        gl_account, cost_center, method = predict_gl_coding(
            db,
            vendor_id=state["vendor_id"],
            invoice_id=state["invoice_id"],
            po_id=state.get("po_id"),
        )

        invoice = db.get(Invoice, state["invoice_id"])
        invoice.gl_coding_method = method

        write_audit_entry(
            db,
            "invoice",
            state["invoice_id"],
            "gl_coded",
            {"gl_account": gl_account, "cost_center": cost_center, "method": method},
        )
        return {"gl_account": gl_account, "cost_center": cost_center, "gl_coding_method": method}

    return gl_code


def make_explain_node(db: Session):
    """Runs only for invoices that land in the exception queue (see
    build.py routing) - turns the raw exception codes into a short German
    explanation for the human reviewer. Not run for 'hold' (self-explanatory:
    the delivery hasn't arrived) or 'matched' invoices, to keep this
    low-volume, judgment-heavy LLM call limited to where it earns its cost."""

    def explain(state: PipelineState) -> dict:
        invoice = db.get(Invoice, state["invoice_id"])
        exception_rows = (
            db.execute(select(InvoiceException).where(InvoiceException.invoice_id == invoice.invoice_id))
            .scalars()
            .all()
        )
        if not exception_rows:
            return {}

        exceptions = [
            {
                "code": row.code,
                "category": row.category,
                "severity": row.severity,
                "message": row.message,
                "line_number": row.line_number,
            }
            for row in exception_rows
        ]

        try:
            explanation = explain_exceptions(
                invoice_number=invoice.invoice_number,
                vendor_name=state["extracted"].get("vendor_name") or "unbekannt",
                total_gross_amount=str(invoice.total_gross_amount),
                exceptions=exceptions,
            )
            invoice.exception_summary_de = explanation.summary_de
            invoice.exception_recommended_action_de = explanation.recommended_action_de
        except Exception as exc:
            # Explanation is a convenience for the reviewer, not a gate - if the
            # LLM call fails, the invoice still correctly sits in the exception
            # queue with its raw exception codes; it just lacks the prose summary.
            write_audit_entry(db, "invoice", invoice.invoice_id, "explanation_failed", {"error": str(exc)})

        return {}

    return explain


def make_approval_node(db: Session):
    def approval(state: PipelineState) -> dict:
        invoice = db.get(Invoice, state["invoice_id"])
        threshold = Decimal(str(settings.auto_approval_threshold))

        if invoice.total_gross_amount < threshold:
            approval_status = "auto_approved"
            result = {"approval_status": approval_status}
        else:
            approval_status = "pending_approval"
            invoice.status = "pending_approval"
            result = {"approval_status": approval_status, "final_status": approval_status}

        write_audit_entry(
            db,
            "invoice",
            invoice.invoice_id,
            "approval_routed",
            {"approval_status": approval_status, "amount": str(invoice.total_gross_amount)},
        )
        return result

    return approval


def make_post_node(db: Session):
    def post(state: PipelineState) -> dict:
        invoice = db.get(Invoice, state["invoice_id"])
        posting = post_invoice(
            db,
            invoice=invoice,
            target_system=settings.default_posting_system,
            gl_account=state.get("gl_account"),
            cost_center=state.get("cost_center"),
            amount=invoice.total_gross_amount,
        )
        return {"posting_reference": posting.posting_reference, "final_status": "posted"}

    return post
