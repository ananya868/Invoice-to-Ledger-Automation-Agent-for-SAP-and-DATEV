"""
Phase 4a: generates the labeled 10,000-invoice benchmark corpus.

Every invoice is written as an XML file (data/benchmark/invoices/) plus one
ground-truth row in data/benchmark/labels.jsonl recording what the pipeline
SHOULD conclude - match_status, exception codes, expected GL account where
determinable. This is what scripts/run_benchmark.py grades the pipeline
against.

No LLM calls happen here - this is pure data generation (Python + Postgres
writes), so it's fast. Scale: 10,000 invoices / 150 general vendors (+ small
dedicated pools for fraud/tax scenarios that need a specific vendor profile),
representing ~5 months at the 2,000 invoices/month business-case volume.

Outcome mix (see conversation record for the reasoning): 75% clean, 5% hold,
20% exception - exception codes weighted toward realistic frequency (matching
problems most common, rare categories like import VAT least common).
"""

import datetime
import json
import random
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session
from tqdm import tqdm

from app.models import GoodsReceipt, GoodsReceiptLine, Invoice, PurchaseOrder, PurchaseOrderLine, Vendor
from data_generator.generator import make_clean_po_and_gr, make_vendor
from data_generator.xml_export import raw_invoice_xml

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "benchmark" / "invoices"
LABELS_PATH = Path(__file__).resolve().parent.parent / "data" / "benchmark" / "labels.jsonl"

N_GENERAL_VENDORS = 150
N_BLOCKED_VENDORS = 6
N_UNDER_REVIEW_VENDORS = 5
N_NEW_VENDORS = 15
N_EU_NON_DE_VENDORS = 20
N_NON_EU_VENDORS = 15

# Exact counts, not probabilities - sums to 10,000, see module docstring.
SCENARIO_COUNTS = {
    "clean_auto_approved": 6200,
    "clean_pending_approval": 1000,
    "clean_date_flag": 300,
    "hold_no_gr": 500,
    "price_variance": 150,
    "quantity_variance": 130,
    "over_billing": 100,
    "amount_recomputation_mismatch": 100,
    "no_matching_po": 120,
    "no_matching_po_line": 120,
    "po_status_invalid": 80,
    "goods_receipt_rejected": 100,
    "duplicate_invoice_number": 100,
    "likely_duplicate": 100,
    "vendor_could_not_be_resolved": 50,
    "vendor_low_confidence_match": 40,
    "iban_changed": 50,
    "tax_id_mismatch": 40,
    "vendor_blocked": 40,
    "vendor_under_review": 30,
    "amount_outlier_vs_history": 30,
    "new_vendor_high_value": 20,
    "invalid_vat_rate": 90,
    "tax_arithmetic_mismatch": 90,
    "reverse_charge_invalid": 60,
    "import_vat_scenario": 60,
    "missing_mandatory_field": 120,
    "currency_mismatch": 90,
    "low_extraction_confidence": 90,
}
assert sum(SCENARIO_COUNTS.values()) == 10_000, f"got {sum(SCENARIO_COUNTS.values())}"


@dataclass
class VendorPools:
    general: list[Vendor] = field(default_factory=list)
    blocked: list[Vendor] = field(default_factory=list)
    under_review: list[Vendor] = field(default_factory=list)
    new: list[Vendor] = field(default_factory=list)
    eu_non_de: list[Vendor] = field(default_factory=list)
    non_eu: list[Vendor] = field(default_factory=list)
    outlier_ready: list[Vendor] = field(default_factory=list)  # general vendors w/ >=3 posted invoices
    typical_amount: dict[str, Decimal] = field(default_factory=dict)  # vendor_id -> this vendor's normal invoice scale
    big_spenders: list[Vendor] = field(default_factory=list)  # general vendors whose typical_amount can clear
    # the auto-approval threshold (>=5000) without looking like a >3x outlier vs their own history


# A vendor whose own typical invoice is already >= this can legitimately send a
# >=5000 invoice within the amount_outlier_multiplier (3.0, see config.py)
# without it looking anomalous relative to their own history.
BIG_SPENDER_THRESHOLD = Decimal("2000")


def build_vendor_pools(db: Session) -> VendorPools:
    pools = VendorPools()
    for _ in tqdm(range(N_GENERAL_VENDORS), desc="vendors: general"):
        # Onboarded well beyond new_vendor_days_threshold (90) relative to
        # ANY invoice date this corpus can generate (all within ~120 days of
        # generation time) - make_vendor's own default ("-120d") floor can
        # otherwise land close enough to an invoice date that a general
        # vendor randomly looks "new" and trips new_vendor_high_value.
        onboarding_date = datetime.date.today() - datetime.timedelta(days=random.randint(300, 5 * 365))
        vendor = make_vendor(db, onboarding_date=onboarding_date)
        pools.general.append(vendor)
        # Continuous per-vendor scale (not a fixed global range) - this is what
        # amount_outlier_vs_history compares against, so "clean" invoices for
        # this vendor must be generated relative to ITS OWN scale, not a
        # scenario-wide constant, or they'll randomly look like fraud.
        typical = Decimal(random.uniform(80, 3000)).quantize(Decimal("0.01"))
        pools.typical_amount[vendor.vendor_id] = typical
        if typical >= BIG_SPENDER_THRESHOLD:
            pools.big_spenders.append(vendor)
    for _ in range(N_BLOCKED_VENDORS):
        pools.blocked.append(make_vendor(db, status="blocked"))
    for _ in range(N_UNDER_REVIEW_VENDORS):
        pools.under_review.append(make_vendor(db, status="under_review"))
    for _ in range(N_NEW_VENDORS):
        pools.new.append(make_vendor(db, onboarding_date=datetime.date.today() - datetime.timedelta(days=random.randint(1, 60))))
    for _ in range(N_EU_NON_DE_VENDORS):
        country = random.choice(["FR", "NL", "AT", "IT", "ES", "BE"])
        pools.eu_non_de.append(make_vendor(db, country_code=country))
    for _ in range(N_NON_EU_VENDORS):
        country = random.choice(["US", "GB", "CH", "CN"])
        pools.non_eu.append(make_vendor(db, country_code=country))
    db.commit()
    return pools


# scripts/test_exception_scenarios.py (Phase 2) draws PO numbers via
# random.randint(1_000_000, 9_999_999) - any offset inside that 9M-wide
# range carries real collision risk since that script gets re-run often.
# Stay clear of the entire range, not just prior offsets used here.
SEQ_OFFSET = 100_000_000


def _seq(counter: list[int]) -> int:
    counter[0] += 1
    return SEQ_OFFSET + counter[0]


def _clean_fields(vendor: Vendor, po: PurchaseOrder, po_lines: list[PurchaseOrderLine], invoice_number: str, invoice_date: datetime.date):
    lines = []
    total_net = Decimal("0.00")
    total_tax = Decimal("0.00")
    for i, po_line in enumerate(po_lines, start=1):
        rate = Decimal("19.00")
        tax = (po_line.line_net_amount * rate / Decimal("100")).quantize(Decimal("0.01"))
        total_net += po_line.line_net_amount
        total_tax += tax
        lines.append(
            {
                "LineNumber": i,
                "Description": po_line.description,
                "Quantity": po_line.ordered_quantity,
                "UnitPrice": po_line.unit_price,
                "LineNetAmount": po_line.line_net_amount,
                "VatRate": rate,
                "VatCategory": "standard",
                "POLineNumber": po_line.line_number,
            }
        )
    header = {
        "InvoiceNumber": invoice_number,
        "InvoiceDate": invoice_date.isoformat(),
        "VendorTaxId": vendor.tax_id,
        "VendorName": vendor.legal_name,
        "VendorIban": vendor.iban,
        "PONumber": po.po_number,
        "Currency": "EUR",
    }
    totals = {"NetAmount": total_net, "TaxAmount": total_tax, "GrossAmount": total_net + total_tax}
    return header, lines, totals


def _write(name_prefix: str, seq_no: int, header: dict, lines: list[dict], totals: dict) -> str:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"BM-{seq_no:06d}-{name_prefix}.xml"
    path = OUTPUT_DIR / filename
    path.write_text(raw_invoice_xml(header, lines, totals), encoding="utf-8")
    return str(path)


def _label(
    scenario: str,
    invoice_number: str,
    file_path: str,
    expect_match_status: str,
    expect_codes: list[str] | None = None,
    notes: str = "",
) -> dict:
    return {
        "scenario": scenario,
        "invoice_number": invoice_number,
        "file_path": file_path,
        "expect_match_status": expect_match_status,
        "expect_codes": expect_codes or [],
        "notes": notes,
    }


def _scale_lines_to_target(po_lines: list[PurchaseOrderLine], target_total: Decimal) -> None:
    """Proportionally rescales every line's unit price (and recomputed net
    amount) so the PO's total net lands at target_total, keeping the relative
    weight between lines intact. Quantities are untouched, so this stays
    consistent with the goods receipt (which was built off the original
    quantities)."""
    current_total = sum((l.line_net_amount for l in po_lines), Decimal("0.00"))
    if current_total <= 0:
        return
    factor = target_total / current_total
    for line in po_lines:
        line.unit_price = (line.unit_price * factor).quantize(Decimal("0.01"))
        line.line_net_amount = (line.unit_price * line.ordered_quantity).quantize(Decimal("0.01"))


def _low_value_target(typical_amount: Decimal) -> Decimal:
    """A clean invoice amount proportional to THIS vendor's own scale, capped
    comfortably under the auto-approval threshold. Range is deliberately
    tight (not e.g. 0.5x-1.3x) - amount_outlier_vs_history judges "typical"
    off as few as outlier_min_history_count=3 prior invoices, so a wide
    per-invoice spread can make an early vendor average land low purely by
    small-sample luck and flag a later, still-legitimate invoice."""
    target = typical_amount * Decimal(random.uniform(0.8, 1.15))
    return min(target, Decimal("4800.00"))


def _pending_approval_target(typical_amount: Decimal) -> Decimal:
    """A clean invoice amount that clears the auto-approval threshold (>=5000)
    while staying within amount_outlier_multiplier (3.0x, see config.py) of
    this vendor's own typical amount - callers must only use this for vendors
    already selected from pools.big_spenders, or the two constraints can be
    unsatisfiable (see BIG_SPENDER_THRESHOLD)."""
    ceiling = typical_amount * Decimal("2.7")  # margin under the 3.0x outlier multiplier
    floor = Decimal("5000.00")
    if ceiling <= floor:
        ceiling = floor * Decimal("1.05")
    return Decimal(random.uniform(float(floor), float(ceiling))).quantize(Decimal("0.01"))


def generate_corpus(db: Session) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LABELS_PATH.parent.mkdir(parents=True, exist_ok=True)

    pools = build_vendor_pools(db)
    counter = [0]
    labels: list[dict] = []

    total = sum(SCENARIO_COUNTS.values())
    pbar = tqdm(total=total, desc="generating corpus")

    def commit_maybe(i: int):
        if i % 200 == 0:
            db.commit()

    # ---- clean_auto_approved ----
    for i in range(SCENARIO_COUNTS["clean_auto_approved"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        _scale_lines_to_target(po_lines, _low_value_target(pools.typical_amount[vendor.vendor_id]))
        for pl in po_lines:
            db.add(pl)
        inv_date = gr.gr_date + datetime.timedelta(days=random.randint(1, 5))
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, inv_date)
        path = _write("clean_auto", n, header, lines, totals)
        labels.append(_label("clean_auto_approved", invoice_number, path, "matched", [], "clean, low value"))
        # track outlier-ready vendors: needs >=3 posted-equivalent clean invoices
        if random.random() < 0.15:
            pools.outlier_ready.append(vendor)
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- clean_pending_approval ----
    for i in range(SCENARIO_COUNTS["clean_pending_approval"]):
        # Only vendors whose OWN typical amount can support a >=5000 invoice
        # without it looking like a >3x outlier vs their own history - see
        # BIG_SPENDER_THRESHOLD / _pending_approval_target.
        vendor = random.choice(pools.big_spenders) if pools.big_spenders else random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        _scale_lines_to_target(po_lines, _pending_approval_target(pools.typical_amount[vendor.vendor_id]))
        for pl in po_lines:
            db.add(pl)
        inv_date = gr.gr_date + datetime.timedelta(days=random.randint(1, 5))
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, inv_date)
        path = _write("clean_pending", n, header, lines, totals)
        labels.append(_label("clean_pending_approval", invoice_number, path, "matched", [], "clean, high value >= EUR 5000"))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- clean_date_flag (still matched, non-blocking flag) ----
    for i in range(SCENARIO_COUNTS["clean_date_flag"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        _scale_lines_to_target(po_lines, _low_value_target(pools.typical_amount[vendor.vendor_id]))
        for pl in po_lines:
            db.add(pl)
        inv_date = po.po_date - datetime.timedelta(days=random.randint(1, 5))
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, inv_date)
        path = _write("date_flag", n, header, lines, totals)
        labels.append(_label("clean_date_flag", invoice_number, path, "matched", ["invoice_date_precedes_po_date"], "flag only, must not block"))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- hold_no_gr ----
    for i in range(SCENARIO_COUNTS["hold_no_gr"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po_date = datetime.date.today() - datetime.timedelta(days=random.randint(5, 20))
        po = PurchaseOrder(po_number=f"PO-{n:06d}", po_date=po_date, vendor_id=vendor.vendor_id, status="open")
        db.add(po)
        db.flush()
        qty = Decimal(random.randint(1, 20))
        target = _low_value_target(pools.typical_amount[vendor.vendor_id])
        price = (target / qty).quantize(Decimal("0.01"))
        po_line = PurchaseOrderLine(
            po_id=po.po_id, line_number=1, description="Buerobedarf", ordered_quantity=qty,
            unit_price=price, line_net_amount=(qty * price).quantize(Decimal("0.01")),
            gl_account="4400", cost_center="CC-100", expected_delivery_date=po_date + datetime.timedelta(days=10),
        )
        db.add(po_line)
        db.flush()
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, [po_line], invoice_number, po_date + datetime.timedelta(days=12))
        path = _write("hold", n, header, lines, totals)
        labels.append(_label("hold_no_gr", invoice_number, path, "hold", ["no_goods_receipt_yet"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- matching-category exceptions ----
    for i in range(SCENARIO_COUNTS["price_variance"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        inv_date = gr.gr_date + datetime.timedelta(days=2)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, inv_date)
        factor = Decimal(str(random.choice([1.3, 1.5, 0.6, 0.7])))
        bad_price = (po_lines[0].unit_price * factor).quantize(Decimal("0.01"))
        lines[0]["UnitPrice"] = bad_price
        lines[0]["LineNetAmount"] = (bad_price * po_lines[0].ordered_quantity).quantize(Decimal("0.01"))
        totals["NetAmount"] = sum(Decimal(str(l["LineNetAmount"])) for l in lines)
        totals["TaxAmount"] = sum((Decimal(str(l["LineNetAmount"])) * Decimal(str(l["VatRate"])) / 100).quantize(Decimal("0.01")) for l in lines)
        totals["GrossAmount"] = totals["NetAmount"] + totals["TaxAmount"]
        path = _write("price_var", n, header, lines, totals)
        labels.append(_label("price_variance", invoice_number, path, "exception", ["price_variance"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["quantity_variance"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po_date = datetime.date.today() - datetime.timedelta(days=30)
        po = PurchaseOrder(po_number=f"PO-{n:06d}", po_date=po_date, vendor_id=vendor.vendor_id, status="open")
        db.add(po)
        db.flush()
        ordered_qty = Decimal(random.randint(50, 150))
        price = Decimal(random.uniform(5, 50)).quantize(Decimal("0.01"))
        po_line = PurchaseOrderLine(
            po_id=po.po_id, line_number=1, description="Testartikel", ordered_quantity=ordered_qty,
            unit_price=price, line_net_amount=(ordered_qty * price).quantize(Decimal("0.01")),
            gl_account="4400", cost_center="CC-100", expected_delivery_date=po_date + datetime.timedelta(days=10),
        )
        db.add(po_line)
        db.flush()
        gr_date = po_date + datetime.timedelta(days=12)
        gr = GoodsReceipt(gr_number=f"GR-{n:06d}", po_id=po.po_id, gr_date=gr_date)
        db.add(gr)
        db.flush()
        received_qty = (ordered_qty * Decimal("0.85")).quantize(Decimal("1"))  # short delivery
        db.add(GoodsReceiptLine(gr_id=gr.gr_id, po_line_id=po_line.po_line_id, received_quantity=received_qty, quality_flag="ok"))
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, [po_line], invoice_number, gr_date + datetime.timedelta(days=2))
        lines[0]["Quantity"] = ordered_qty  # invoice claims full ordered qty, but GR only received 85%
        path = _write("qty_var", n, header, lines, totals)
        labels.append(_label("quantity_variance", invoice_number, path, "exception", ["quantity_variance"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["over_billing"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        over_qty = po_lines[0].ordered_quantity * Decimal("2")
        lines[0]["Quantity"] = over_qty
        lines[0]["LineNetAmount"] = (over_qty * po_lines[0].unit_price).quantize(Decimal("0.01"))
        path = _write("overbill", n, header, lines, totals)
        labels.append(_label("over_billing", invoice_number, path, "exception", ["over_billing"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["amount_recomputation_mismatch"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        lines[0]["LineNetAmount"] = Decimal(str(lines[0]["LineNetAmount"])) + Decimal(str(random.choice([25, 50, 100])))
        path = _write("recompute", n, header, lines, totals)
        labels.append(_label("amount_recomputation_mismatch", invoice_number, path, "exception", ["amount_recomputation_mismatch"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["no_matching_po"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        header["PONumber"] = f"PO-DOES-NOT-EXIST-{n:06d}"
        path = _write("no_po", n, header, lines, totals)
        labels.append(_label("no_matching_po", invoice_number, path, "exception", ["no_matching_po"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["no_matching_po_line"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        lines[0]["POLineNumber"] = 999
        path = _write("no_po_line", n, header, lines, totals)
        labels.append(_label("no_matching_po_line", invoice_number, path, "exception", ["no_matching_po_line"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["po_status_invalid"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        po.status = "cancelled"
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("po_invalid", n, header, lines, totals)
        labels.append(_label("po_status_invalid", invoice_number, path, "exception", ["po_status_invalid"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["goods_receipt_rejected"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        gr.lines[0].quality_flag = "rejected"
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("gr_rejected", n, header, lines, totals)
        labels.append(_label("goods_receipt_rejected", invoice_number, path, "exception", ["goods_receipt_rejected"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- duplicates ----
    for i in range(SCENARIO_COUNTS["duplicate_invoice_number"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        dup_number = f"BM-INV-{n:06d}"
        # Scaled to this vendor's own typical amount, not a fixed constant -
        # a "posted" fixture invoice at the wrong scale would itself corrupt
        # this vendor's amount_outlier_vs_history baseline for any other
        # scenario that reuses this vendor later (see BIG_SPENDER_THRESHOLD).
        dup_net = (pools.typical_amount[vendor.vendor_id] / Decimal("1.19")).quantize(Decimal("0.01"))
        dup_tax = (dup_net * Decimal("0.19")).quantize(Decimal("0.01"))
        existing = Invoice(
            invoice_number=dup_number, invoice_date=gr.gr_date, vendor_id=vendor.vendor_id, po_id=po.po_id,
            currency="EUR", total_net_amount=dup_net, total_tax_amount=dup_tax,
            total_gross_amount=dup_net + dup_tax, status="posted",
        )
        db.add(existing)
        db.flush()
        header, lines, totals = _clean_fields(vendor, po, po_lines, dup_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("dup_number", n, header, lines, totals)
        labels.append(_label("duplicate_invoice_number", dup_number, path, "exception", ["duplicate_invoice_number"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["likely_duplicate"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        same_date = gr.gr_date + datetime.timedelta(days=2)
        # Scaled to this vendor's own typical amount - see the same note on
        # duplicate_invoice_number above.
        same_amount = _low_value_target(pools.typical_amount[vendor.vendor_id])
        existing = Invoice(
            invoice_number=f"BM-INV-{n:06d}-DUPSRC", invoice_date=same_date, vendor_id=vendor.vendor_id, po_id=po.po_id,
            currency="EUR", total_net_amount=(same_amount / Decimal("1.19")).quantize(Decimal("0.01")),
            total_tax_amount=(same_amount - (same_amount / Decimal("1.19")).quantize(Decimal("0.01"))),
            total_gross_amount=same_amount, status="posted",
        )
        db.add(existing)
        db.flush()
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, same_date)
        totals["GrossAmount"] = same_amount
        path = _write("likely_dup", n, header, lines, totals)
        labels.append(_label("likely_duplicate", invoice_number, path, "exception", ["likely_duplicate"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- vendor / fraud ----
    for i in range(SCENARIO_COUNTS["vendor_could_not_be_resolved"]):
        n = _seq(counter)
        invoice_number = f"BM-INV-{n:06d}"
        header = {
            "InvoiceNumber": invoice_number, "InvoiceDate": datetime.date.today().isoformat(),
            "VendorTaxId": f"DE{random.randint(100000000, 999999999)}", "VendorName": "Unbekannter Lieferant GmbH",
            "VendorIban": "DE00000000000000000000", "PONumber": "PO-000000", "Currency": "EUR",
        }
        path = _write("vendor_unresolved", n, header, [], {"NetAmount": "0.00", "TaxAmount": "0.00", "GrossAmount": "0.00"})
        labels.append(_label("vendor_could_not_be_resolved", invoice_number, path, "exception", ["vendor_could_not_be_resolved"]))
        pbar.update(1)

    for i in range(SCENARIO_COUNTS["vendor_low_confidence_match"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        header["VendorTaxId"] = None
        header["VendorIban"] = None
        header["VendorName"] = vendor.legal_name + " "  # near-identical -> fuzzy match
        path = _write("fuzzy_vendor", n, header, lines, totals)
        labels.append(_label("vendor_low_confidence_match", invoice_number, path, "exception", ["vendor_low_confidence_match"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["iban_changed"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        header["VendorIban"] = f"DE{random.randint(10,99)}{random.randint(10**16,10**17-1)}"
        path = _write("iban_changed", n, header, lines, totals)
        labels.append(_label("iban_changed", invoice_number, path, "exception", ["iban_changed"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["tax_id_mismatch"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        header["VendorTaxId"] = f"DE{random.randint(100000000, 999999999)}"  # IBAN still matches -> resolves via IBAN tier
        path = _write("tax_mismatch", n, header, lines, totals)
        labels.append(_label("tax_id_mismatch", invoice_number, path, "exception", ["tax_id_mismatch"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["vendor_blocked"]):
        vendor = random.choice(pools.blocked)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("vendor_blocked", n, header, lines, totals)
        labels.append(_label("vendor_blocked", invoice_number, path, "exception", ["vendor_blocked"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["vendor_under_review"]):
        vendor = random.choice(pools.under_review)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("vendor_review", n, header, lines, totals)
        labels.append(_label("vendor_under_review", invoice_number, path, "exception", ["vendor_under_review"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["amount_outlier_vs_history"]):
        if pools.outlier_ready:
            vendor = random.choice(pools.outlier_ready)
        else:
            vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        # Inflate the PO line itself (not just the invoice) so the invoice still
        # matches its own PO cleanly - the only anomaly is the amount being
        # statistically large vs. this vendor's history, not a price mismatch.
        huge = Decimal(random.uniform(4000, 9000)).quantize(Decimal("0.01"))
        po_lines[0].unit_price = huge
        po_lines[0].line_net_amount = (huge * po_lines[0].ordered_quantity).quantize(Decimal("0.01"))
        db.add(po_lines[0])
        db.flush()
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("outlier", n, header, lines, totals)
        labels.append(_label("amount_outlier_vs_history", invoice_number, path, "exception", ["amount_outlier_vs_history"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["new_vendor_high_value"]):
        vendor = random.choice(pools.new)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        big = Decimal(random.uniform(2500, 6000)).quantize(Decimal("0.01"))
        lines[0]["UnitPrice"] = big
        lines[0]["LineNetAmount"] = big * po_lines[0].ordered_quantity
        totals["NetAmount"] = sum(Decimal(str(l["LineNetAmount"])) for l in lines)
        totals["TaxAmount"] = (totals["NetAmount"] * Decimal("0.19")).quantize(Decimal("0.01"))
        totals["GrossAmount"] = totals["NetAmount"] + totals["TaxAmount"]
        path = _write("new_vendor", n, header, lines, totals)
        labels.append(_label("new_vendor_high_value", invoice_number, path, "exception", ["new_vendor_high_value"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- tax ----
    for i in range(SCENARIO_COUNTS["invalid_vat_rate"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        lines[0]["VatRate"] = Decimal(str(random.choice([21.00, 15.00, 5.00])))
        path = _write("bad_vat", n, header, lines, totals)
        labels.append(_label("invalid_vat_rate", invoice_number, path, "exception", ["invalid_vat_rate"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["tax_arithmetic_mismatch"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        totals["TaxAmount"] = Decimal(str(totals["TaxAmount"])) + Decimal(str(random.choice([30, 60, 90])))
        path = _write("tax_mismatch", n, header, lines, totals)
        labels.append(_label("tax_arithmetic_mismatch", invoice_number, path, "exception", ["tax_arithmetic_mismatch"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["reverse_charge_invalid"]):
        vendor = random.choice(pools.general)  # domestic vendor claiming reverse charge -> invalid
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        lines[0]["VatRate"] = Decimal("0.00")
        lines[0]["VatCategory"] = "reverse_charge"
        totals["TaxAmount"] = sum((Decimal(str(l["LineNetAmount"])) * Decimal(str(l["VatRate"])) / 100).quantize(Decimal("0.01")) for l in lines)
        totals["GrossAmount"] = Decimal(str(totals["NetAmount"])) + totals["TaxAmount"]
        path = _write("reverse_charge", n, header, lines, totals)
        labels.append(_label("reverse_charge_invalid", invoice_number, path, "exception", ["reverse_charge_invalid"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["import_vat_scenario"]):
        vendor = random.choice(pools.non_eu)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        path = _write("import_vat", n, header, lines, totals)
        labels.append(_label("import_vat_scenario", invoice_number, path, "exception", ["import_vat_scenario"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    # ---- data quality ----
    for i in range(SCENARIO_COUNTS["missing_mandatory_field"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        field_to_drop = random.choice(["PONumber", "VendorTaxId"])
        header[field_to_drop] = None
        expect = ["missing_mandatory_field"] + (["no_matching_po"] if field_to_drop == "PONumber" else [])
        path = _write("missing_field", n, header, lines, totals)
        labels.append(_label("missing_mandatory_field", invoice_number, path, "exception", expect))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["currency_mismatch"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        header["Currency"] = random.choice(["USD", "GBP", "CHF"])
        path = _write("currency", n, header, lines, totals)
        labels.append(_label("currency_mismatch", invoice_number, path, "exception", ["currency_mismatch"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    for i in range(SCENARIO_COUNTS["low_extraction_confidence"]):
        vendor = random.choice(pools.general)
        n = _seq(counter)
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, n)
        invoice_number = f"BM-INV-{n:06d}"
        header, lines, totals = _clean_fields(vendor, po, po_lines, invoice_number, gr.gr_date + datetime.timedelta(days=2))
        header["ExtractionConfidence"] = str(round(random.uniform(0.3, 0.6), 2))
        path = _write("low_conf", n, header, lines, totals)
        labels.append(_label("low_extraction_confidence", invoice_number, path, "exception", ["low_extraction_confidence"]))
        commit_maybe(i)
        pbar.update(1)
    db.commit()

    pbar.close()

    with open(LABELS_PATH, "w", encoding="utf-8") as f:
        for row in labels:
            f.write(json.dumps(row) + "\n")

    print(f"\nWrote {len(labels)} labeled invoices to {OUTPUT_DIR}")
    print(f"Ground truth: {LABELS_PATH}")
