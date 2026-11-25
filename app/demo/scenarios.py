"""Generates a fresh, realistic invoice on demand for the live pipeline demo.

Every demo run uses the SAME recurring vendor (a small, fixed "cast" is a
better story than a new random company every click: "here's our regular
office-supplies vendor, watch how differently their invoices get handled").
Each run creates a genuinely new invoice number/PO/GR though, so repeated
demo runs never collide with duplicate-invoice detection - that would be a
confusing false "problem" to show a non-technical viewer.

The vendor's posting history is seeded once so GL-coding's LLM few-shot path
has real context from the very first demo run, instead of the cold-start
fallback (which is correct pipeline behavior, but a less interesting demo
moment - "predicted from history" is the more impressive thing to show)."""

import datetime
import random
import uuid
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GoodsReceipt, GoodsReceiptLine, Invoice, InvoiceLine, Posting, PurchaseOrder, PurchaseOrderLine, Vendor
from data_generator.pdf_export import invoice_to_pdf

DEMO_VENDOR_TAX_ID = "DE999900001"
DEMO_ITEMS = [
    ("Buerostuehle, ergonomisch", Decimal("189.00")),
    ("Hoehenverstellbare Schreibtische", Decimal("410.00")),
    ("Aktenschraenke, abschliessbar", Decimal("265.00")),
    ("Monitorhalterungen", Decimal("42.50")),
]
DEMO_GL_ACCOUNT = "6815"
DEMO_COST_CENTER = "CC-410"

OUTPUT_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "demo" / "invoices"


def _seq() -> str:
    # A process-local incrementing counter collides across separate process
    # runs (a manual test script and the live server both start counting
    # from the same base) - use a genuinely unique token instead, since
    # these numbers only need to be unique, never sequential/readable.
    return uuid.uuid4().hex[:12]


def get_or_create_demo_vendor(db: Session) -> Vendor:
    vendor = db.execute(select(Vendor).where(Vendor.tax_id == DEMO_VENDOR_TAX_ID)).scalar_one_or_none()
    if vendor is not None:
        return vendor

    vendor = Vendor(
        legal_name="Muster Bueroausstattung GmbH",
        address="Industriestrasse 14, 40476 Duesseldorf",
        tax_id=DEMO_VENDOR_TAX_ID,
        iban="DE44500105175407324931",
        bic="INGDDEFFXXX",
        country_code="DE",
        status="active",
        onboarding_date=datetime.date.today() - datetime.timedelta(days=730),
        payment_terms_on_file="30 Tage netto, 2% Skonto bei Zahlung innerhalb 10 Tagen",
    )
    db.add(vendor)
    db.flush()

    # Seed a little posting history so GL-coding's LLM few-shot path has real
    # context from the first demo run - each row is a fully-formed, already
    # "posted" past invoice, not run through the pipeline (this is seed data,
    # not something we're claiming the pipeline processed).
    for i in range(3):
        po_date = datetime.date.today() - datetime.timedelta(days=200 - i * 30)
        po = PurchaseOrder(po_number=f"PO-DEMO-HIST-{i}", po_date=po_date, vendor_id=vendor.vendor_id, status="closed")
        db.add(po)
        db.flush()
        desc, price = DEMO_ITEMS[i % len(DEMO_ITEMS)]
        # Large enough that the clean_approval scenario's bulk order later
        # doesn't look like a statistical outlier against this vendor's own
        # history (amount_outlier_vs_history checks the invoice amount vs.
        # up to 3x this average - see the same fix applied to the benchmark
        # corpus generator, data_generator/benchmark_generator.py).
        qty = Decimal(random.randint(8, 15))
        net = (qty * price).quantize(Decimal("0.01"))
        po_line = PurchaseOrderLine(
            po_id=po.po_id, line_number=1, description=desc, ordered_quantity=qty, unit_price=price,
            line_net_amount=net, gl_account=DEMO_GL_ACCOUNT, cost_center=DEMO_COST_CENTER,
            expected_delivery_date=po_date + datetime.timedelta(days=10),
        )
        db.add(po_line)
        db.flush()
        tax = (net * Decimal("0.19")).quantize(Decimal("0.01"))
        hist_invoice = Invoice(
            invoice_number=f"INV-DEMO-HIST-{i}", invoice_date=po_date + datetime.timedelta(days=12),
            vendor_id=vendor.vendor_id, po_id=po.po_id, currency="EUR",
            total_net_amount=net, total_tax_amount=tax, total_gross_amount=net + tax, status="posted",
        )
        db.add(hist_invoice)
        db.flush()
        db.add(
            InvoiceLine(
                invoice_id=hist_invoice.invoice_id, line_number=1, description=desc, quantity=qty,
                unit_price=price, line_net_amount=net, vat_rate=Decimal("19.00"), vat_category="standard",
                po_line_id=po_line.po_line_id,
            )
        )
        db.add(
            Posting(
                invoice_id=hist_invoice.invoice_id, target_system="SAP", posting_reference=f"SAP-DEMO-HIST-{i}",
                gl_account=DEMO_GL_ACCOUNT, cost_center=DEMO_COST_CENTER, amount=net + tax, status="posted",
            )
        )
    db.commit()
    return vendor


def _fresh_terms(
    db: Session, vendor: Vendor, qty: Decimal, base_price: Decimal, invoice_after_days: int, billed_factor: Decimal
) -> tuple[Decimal, datetime.date]:
    """A unit price (up to 2% above base) and PO date whose billed amount + invoice
    date is unused for this vendor. Without this, re-runs trip likely_duplicate."""
    for _ in range(200):
        price = base_price + Decimal(random.randint(0, int(base_price * 2))) / 100
        po_date = datetime.date.today() - datetime.timedelta(days=random.randint(20, 80))
        net = (qty * (price * billed_factor).quantize(Decimal("0.01"))).quantize(Decimal("0.01"))
        gross = net + (net * Decimal("0.19")).quantize(Decimal("0.01"))
        used = db.execute(
            select(Invoice.invoice_id).where(
                Invoice.vendor_id == vendor.vendor_id,
                Invoice.total_gross_amount == gross,
                Invoice.invoice_date == po_date + datetime.timedelta(days=invoice_after_days),
            )
        ).first()
        if not used:
            return price, po_date
    raise RuntimeError("No unused demo amount/date left for this scenario")


def _build_po_and_gr(
    db: Session, vendor: Vendor, qty: Decimal, item: tuple[str, Decimal], with_gr: bool = True,
    billed_factor: Decimal = Decimal(1),
):
    n = _seq()
    desc, base_price = item
    invoice_after_days = 9 if with_gr else 12
    unit_price, po_date = _fresh_terms(db, vendor, qty, base_price, invoice_after_days, billed_factor)
    po = PurchaseOrder(po_number=f"PO-DEMO-{n}", po_date=po_date, vendor_id=vendor.vendor_id, status="open")
    db.add(po)
    db.flush()

    net = (qty * unit_price).quantize(Decimal("0.01"))
    po_line = PurchaseOrderLine(
        po_id=po.po_id, line_number=1, description=desc, ordered_quantity=qty, unit_price=unit_price,
        line_net_amount=net, gl_account=DEMO_GL_ACCOUNT, cost_center=DEMO_COST_CENTER,
        expected_delivery_date=po_date + datetime.timedelta(days=10),
    )
    db.add(po_line)
    db.flush()

    gr = None
    if with_gr:
        gr_date = po_date + datetime.timedelta(days=7)
        gr = GoodsReceipt(gr_number=f"GR-DEMO-{n}", po_id=po.po_id, gr_date=gr_date)
        db.add(gr)
        db.flush()
        db.add(GoodsReceiptLine(gr_id=gr.gr_id, po_line_id=po_line.po_line_id, received_quantity=qty, quality_flag="ok"))
        db.commit()

    return n, po, po_line, gr


def _write_pdf(n: str, vendor: Vendor, po, po_line, invoice_date: datetime.date, unit_price_override: Decimal | None = None):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    invoice_number = f"INV-DEMO-{n}"
    pdf_path = OUTPUT_DIR / f"{invoice_number}.pdf"

    lines = [po_line]
    if unit_price_override is not None:
        # Build a shallow copy-like object for rendering only - do not mutate
        # the real PO line's price, that would corrupt the matching baseline.
        class _LineView:
            def __init__(self, base, price):
                self.line_number = base.line_number
                self.description = base.description
                self.ordered_quantity = base.ordered_quantity
                self.unit_price = price
                self.line_net_amount = (base.ordered_quantity * price).quantize(Decimal("0.01"))

        lines = [_LineView(po_line, unit_price_override)]

    invoice_to_pdf(
        str(pdf_path), invoice_number, invoice_date, vendor, po, lines,
        payment_terms="30 Tage netto, 2% Skonto bei Zahlung innerhalb 10 Tagen",
    )
    return invoice_number, str(pdf_path)


def generate_scenario_invoice(db: Session, scenario: str) -> dict:
    """Returns {invoice_number, pdf_path, vendor_name, description} for the
    chosen demo scenario. Each call creates fresh PO/GR/invoice-number data -
    safe to call repeatedly without ever colliding with duplicate detection."""
    vendor = get_or_create_demo_vendor(db)
    chairs, desks, cabinets, monitor_arms = DEMO_ITEMS
    # Every non-exception scenario is above EUR 2,000 on purpose: small invoices would drag the
    # vendor's average down until clean_approval trips amount_outlier_vs_history.

    if scenario == "clean_auto":
        n, po, po_line, gr = _build_po_and_gr(db, vendor, qty=Decimal(12), item=chairs)
        invoice_date = gr.gr_date + datetime.timedelta(days=2)
        invoice_number, pdf_path = _write_pdf(n, vendor, po, po_line, invoice_date)
        return {"invoice_number": invoice_number, "pdf_path": pdf_path, "vendor_name": vendor.legal_name,
                "description": "Clean invoice, low value - should auto-post with zero human involvement"}

    if scenario == "clean_approval":
        n, po, po_line, gr = _build_po_and_gr(db, vendor, qty=Decimal(12), item=desks)
        invoice_date = gr.gr_date + datetime.timedelta(days=2)
        invoice_number, pdf_path = _write_pdf(n, vendor, po, po_line, invoice_date)
        return {"invoice_number": invoice_number, "pdf_path": pdf_path, "vendor_name": vendor.legal_name,
                "description": "Clean invoice, but over EUR 5,000 - needs a human's approval before posting"}

    if scenario == "price_issue":
        n, po, po_line, gr = _build_po_and_gr(db, vendor, qty=Decimal(5), item=cabinets, billed_factor=Decimal("1.35"))
        invoice_date = gr.gr_date + datetime.timedelta(days=2)
        bad_price = (po_line.unit_price * Decimal("1.35")).quantize(Decimal("0.01"))
        invoice_number, pdf_path = _write_pdf(n, vendor, po, po_line, invoice_date, unit_price_override=bad_price)
        return {"invoice_number": invoice_number, "pdf_path": pdf_path, "vendor_name": vendor.legal_name,
                "description": "Invoice charges more per unit than the purchase order agreed - should be flagged"}

    if scenario == "awaiting_delivery":
        n, po, po_line, gr = _build_po_and_gr(db, vendor, qty=Decimal(48), item=monitor_arms, with_gr=False)
        invoice_date = po.po_date + datetime.timedelta(days=12)
        invoice_number, pdf_path = _write_pdf(n, vendor, po, po_line, invoice_date)
        return {"invoice_number": invoice_number, "pdf_path": pdf_path, "vendor_name": vendor.legal_name,
                "description": "Invoice arrived before the goods receipt - held, not rejected, until delivery is confirmed"}

    raise ValueError(f"Unknown demo scenario: {scenario}")
