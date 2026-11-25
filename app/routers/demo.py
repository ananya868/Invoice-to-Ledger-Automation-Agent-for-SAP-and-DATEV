"""Live pipeline demo: streams the ACTUAL pipeline's progress node-by-node
over Server-Sent Events as it genuinely executes - nothing here is a canned
animation. `graph.stream(..., stream_mode="updates")` yields a
{node_name: state_update} dict the instant each LangGraph node finishes, so
what the frontend animates is real execution, with real timing and real LLM
cost/token numbers, not a simulated replay.

Each node's event is enriched with the specific data that node actually acted
on (the PO-line-vs-invoice-line comparison it made, the vendor history it
few-shot'd from, the threshold it checked the amount against, ...) - not just
"done", so the frontend can show the real mechanism, not a checkbox."""

import base64
import io
import json
import threading
import time
from decimal import Decimal, InvalidOperation

import pdfplumber
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.demo.scenarios import generate_scenario_invoice
from app.graph.build import build_graph
from app.llm.observability import drain_calls
from app.models import GoodsReceiptLine, Invoice, InvoiceLine, Posting, PurchaseOrderLine, Vendor

router = APIRouter(prefix="/demo", tags=["demo"])

# PDFium is not thread-safe, and each demo stream runs on a threadpool thread.
_render_lock = threading.Lock()

# Industry reference figures for the manual baseline (see CLAUDE.md's
# business case) - explicitly NOT measured by this project, shown alongside
# this run's real, measured numbers for comparison.
MANUAL_MINUTES_LOW, MANUAL_MINUTES_HIGH = 8, 12
MANUAL_COST_EUR_LOW, MANUAL_COST_EUR_HIGH = 12, 25

NODE_LABELS = {
    "extract": "Extract invoice data",
    "resolve_vendor": "Resolve vendor",
    "validate": "Three-way match + checks",
    "explain": "Write human-readable explanation",
    "gl_code": "Predict GL account / cost center",
    "approval": "Route for approval",
    "post": "Post to SAP",
}

VENDOR_TIER_LABELS = {
    "tax_id": "Exact tax ID match",
    "iban": "Exact IBAN match",
    "fuzzy_name": "Fuzzy name match (low confidence)",
}

GL_METHOD_LABELS = {
    "llm_history": "Predicted from vendor's posting history",
    "po_line_fallback": "No history yet, used the PO's own pre-assigned account",
    "po_line_fallback_after_llm_error": "AI did not answer, used the PO's own pre-assigned account",
}

MATCHING_CODES = {
    "price_variance", "quantity_variance", "over_billing", "amount_recomputation_mismatch",
    "no_matching_po", "no_matching_po_line", "po_status_invalid", "goods_receipt_rejected",
}
DUPLICATE_CODES = {"duplicate_invoice_number", "likely_duplicate"}
FRAUD_CODES = {"iban_changed", "tax_id_mismatch", "vendor_blocked", "vendor_under_review", "amount_outlier_vs_history", "new_vendor_high_value"}
TAX_CODES = {"invalid_vat_rate", "tax_arithmetic_mismatch", "reverse_charge_invalid", "import_vat_scenario"}
DATA_QUALITY_CODES = {"missing_mandatory_field", "currency_mismatch", "low_extraction_confidence", "invoice_date_precedes_po_date"}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _render_document(pdf_path: str) -> dict:
    """First page as an image plus the position of every text line, for highlighting."""
    with _render_lock, pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[0]
        png = io.BytesIO()
        page.to_image(resolution=144).original.save(png, format="PNG")
        return {
            "image": "data:image/png;base64," + base64.b64encode(png.getvalue()).decode(),
            "width": float(page.width),
            "height": float(page.height),
            "lines": [
                {key: line[key] for key in ("text", "x0", "top", "x1", "bottom")}
                for line in page.extract_text_lines()
            ],
        }


def _dec(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _within_tolerance(a: Decimal | None, b: Decimal | None, pct: float, abs_floor: float) -> bool | None:
    if a is None or b is None:
        return None
    tolerance = max(b * Decimal(str(pct)), Decimal(str(abs_floor)))
    return abs(a - b) <= tolerance


def _enrich_extract(update: dict) -> dict:
    extracted = update.get("extracted") or {}
    return {
        "invoice_number": extracted.get("invoice_number"),
        "invoice_date": extracted.get("invoice_date"),
        "po_number": extracted.get("po_number"),
        "vendor_name": extracted.get("vendor_name"),
        "currency": extracted.get("currency"),
        "total_net_amount": extracted.get("total_net_amount"),
        "total_tax_amount": extracted.get("total_tax_amount"),
        "total_gross_amount": extracted.get("total_gross_amount"),
        "extraction_confidence": extracted.get("extraction_confidence"),
        "lines": [
            {
                "description": l.get("description"),
                "quantity": l.get("quantity"),
                "unit_price": l.get("unit_price"),
                "line_net_amount": l.get("line_net_amount"),
                "vat_rate": l.get("vat_rate"),
            }
            for l in extracted.get("lines", [])
        ],
    }


def _enrich_resolve_vendor(db: Session, update: dict) -> dict:
    vendor_id = update.get("vendor_id")
    vendor = db.get(Vendor, vendor_id) if vendor_id else None
    tier = update.get("vendor_tier")
    return {
        "vendor_name": vendor.legal_name if vendor else None,
        "resolved": vendor is not None,
        "tier": tier,
        "tier_label": VENDOR_TIER_LABELS.get(tier, "Could not resolve to any vendor"),
    }


def _enrich_validate(db: Session, update: dict, extracted: dict) -> dict:
    po_id = update.get("po_id")
    codes = set(update.get("exception_codes") or [])

    line_comparison = []
    if po_id:
        po_lines = db.execute(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po_id)).scalars().all()
        po_lines_by_number = {l.line_number: l for l in po_lines}
        gr_lines = db.execute(
            select(GoodsReceiptLine).where(GoodsReceiptLine.po_line_id.in_([l.po_line_id for l in po_lines]))
        ).scalars().all() if po_lines else []
        received_by_po_line = {}
        for gr_line in gr_lines:
            received_by_po_line[gr_line.po_line_id] = received_by_po_line.get(gr_line.po_line_id, Decimal("0")) + gr_line.received_quantity

        for ext_line in extracted.get("lines", []):
            po_line = po_lines_by_number.get(ext_line.get("po_line_number"))
            inv_qty, inv_price = _dec(ext_line.get("quantity")), _dec(ext_line.get("unit_price"))
            po_qty = po_line.ordered_quantity if po_line else None
            po_price = po_line.unit_price if po_line else None
            received_qty = received_by_po_line.get(po_line.po_line_id) if po_line else None
            line_comparison.append(
                {
                    "description": ext_line.get("description"),
                    "invoiced_qty": ext_line.get("quantity"),
                    "po_qty": str(po_qty) if po_qty is not None else None,
                    "received_qty": str(received_qty) if received_qty is not None else None,
                    "invoiced_price": ext_line.get("unit_price"),
                    "po_price": str(po_price) if po_price is not None else None,
                    "price_ok": _within_tolerance(inv_price, po_price, settings.price_tolerance_pct, settings.price_tolerance_abs),
                    "qty_ok": _within_tolerance(inv_qty, received_qty, settings.quantity_tolerance_pct, 0.01) if received_qty is not None else None,
                }
            )

    checks = [
        {"label": "Line-item match (price, quantity, PO/GR)", "passed": not (codes & MATCHING_CODES)},
        {"label": "Duplicate check", "passed": not (codes & DUPLICATE_CODES)},
        {"label": "Vendor / fraud signals", "passed": not (codes & FRAUD_CODES)},
        {"label": "German VAT validation", "passed": not (codes & TAX_CODES)},
        {"label": "Data quality", "passed": not (codes & DATA_QUALITY_CODES)},
    ]

    return {
        "match_status": update.get("match_status"),
        "exception_codes": sorted(codes),
        "lines": line_comparison,
        "price_tolerance_pct": settings.price_tolerance_pct,
        "price_tolerance_abs": settings.price_tolerance_abs,
        "quantity_tolerance_pct": settings.quantity_tolerance_pct,
        "checks": checks,
    }


def _enrich_gl_code(db: Session, update: dict, vendor_id: str | None) -> dict:
    method = update.get("gl_coding_method")
    history_examples = []
    if method == "llm_history" and vendor_id:
        rows = db.execute(
            select(InvoiceLine.description, Posting.gl_account)
            .join(Invoice, Invoice.invoice_id == InvoiceLine.invoice_id)
            .join(Posting, Posting.invoice_id == Invoice.invoice_id)
            .where(Invoice.vendor_id == vendor_id, Posting.gl_account.is_not(None))
            .order_by(Posting.posted_at.desc())
            .limit(3)
        ).all()
        history_examples = [{"description": r[0], "gl_account": r[1]} for r in rows]

    return {
        "gl_account": update.get("gl_account"),
        "cost_center": update.get("cost_center"),
        "method": method,
        "method_label": GL_METHOD_LABELS.get(method, "Used the PO's own pre-assigned account"),
        "history_examples": history_examples,
    }


def _enrich_approval(update: dict, total_gross_amount: str | None) -> dict:
    return {
        "approval_status": update.get("approval_status"),
        "amount": total_gross_amount,
        "threshold": settings.auto_approval_threshold,
    }


def _enrich_post(update: dict, total_gross_amount: str | None) -> dict:
    return {
        "posting_reference": update.get("posting_reference"),
        "target_system": settings.default_posting_system,
        "amount": total_gross_amount,
    }


def _run_demo_stream(scenario: str):
    db: Session = SessionLocal()
    run_start = time.monotonic()
    try:
        info = generate_scenario_invoice(db, scenario)
        yield _sse("invoice_generated", {**info, "document": _render_document(info["pdf_path"])})

        graph = build_graph(db)
        drain_calls()  # clear any calls from scenario generation itself (there are none, but stay defensive)
        node_start = time.monotonic()
        total_tokens = 0
        total_cost = 0.0

        # Carried forward across nodes for enrichment queries below - not
        # part of what's sent to the browser until the relevant node needs it.
        ctx: dict = {"invoice_id": None, "vendor_id": None, "extracted": {}, "total_gross_amount": None}

        for step in graph.stream({"source_path": info["pdf_path"]}, stream_mode="updates"):
            node_name = next(iter(step))
            node_elapsed = time.monotonic() - node_start
            calls = drain_calls()
            node_tokens = sum(c.get("total_tokens") or 0 for c in calls)
            node_cost = sum(c.get("cost_usd") or 0 for c in calls)
            total_tokens += node_tokens
            total_cost += node_cost

            update = step[node_name] or {}

            if node_name == "extract":
                ctx["invoice_id"] = update.get("invoice_id")
                ctx["extracted"] = update.get("extracted") or {}
                ctx["total_gross_amount"] = ctx["extracted"].get("total_gross_amount")
                enriched = _enrich_extract(update)
            elif node_name == "resolve_vendor":
                ctx["vendor_id"] = update.get("vendor_id")
                enriched = _enrich_resolve_vendor(db, update)
            elif node_name == "validate":
                enriched = _enrich_validate(db, update, ctx["extracted"])
            elif node_name == "gl_code":
                enriched = _enrich_gl_code(db, update, ctx["vendor_id"])
            elif node_name == "approval":
                enriched = _enrich_approval(update, ctx["total_gross_amount"])
            elif node_name == "post":
                enriched = _enrich_post(update, ctx["total_gross_amount"])
            elif node_name == "explain":
                # Same session as the node, so its uncommitted text is visible here.
                # Expiring or refreshing would discard that text before commit.
                invoice = db.get(Invoice, ctx["invoice_id"]) if ctx["invoice_id"] else None
                enriched = {
                    "exception_summary_de": invoice.exception_summary_de if invoice else None,
                    "exception_recommended_action_de": invoice.exception_recommended_action_de if invoice else None,
                }
            else:
                enriched = {}

            yield _sse(
                "node_complete",
                {
                    "node": node_name,
                    "label": NODE_LABELS.get(node_name, node_name),
                    "data": enriched,
                    "node_seconds": round(node_elapsed, 3),
                    "llm_calls": len(calls),
                    "llm_tokens": node_tokens,
                    "llm_cost_usd": round(node_cost, 6),
                },
            )
            node_start = time.monotonic()

        db.commit()

        total_seconds = time.monotonic() - run_start

        yield _sse(
            "done",
            {
                "automated_seconds": round(total_seconds, 2),
                "automated_cost_usd": round(total_cost, 6),
                "automated_tokens": total_tokens,
                "manual_minutes_low": MANUAL_MINUTES_LOW,
                "manual_minutes_high": MANUAL_MINUTES_HIGH,
                "manual_cost_eur_low": MANUAL_COST_EUR_LOW,
                "manual_cost_eur_high": MANUAL_COST_EUR_HIGH,
            },
        )
    except Exception as exc:
        db.rollback()
        # Named "pipeline_failed", not "error" - the browser's EventSource
        # reserves the "error" event name for connection failures, and a
        # same-named server event would be indistinguishable from those.
        yield _sse("pipeline_failed", {"message": f"{type(exc).__name__}: {exc}"})
    finally:
        db.close()


@router.get("/run")
def run_demo(scenario: str = "clean_auto"):
    return StreamingResponse(
        _run_demo_stream(scenario),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/scenarios")
def list_scenarios() -> dict:
    return {
        "scenarios": [
            {"key": "clean_auto", "label": "Clean invoice", "outcome": "Auto-posts instantly"},
            {"key": "clean_approval", "label": "Large clean invoice", "outcome": "Needs approval (over EUR 5,000)"},
            {"key": "price_issue", "label": "Price mismatch", "outcome": "Flagged for review"},
            {"key": "awaiting_delivery", "label": "Delivery not yet received", "outcome": "Held, not rejected"},
        ]
    }
