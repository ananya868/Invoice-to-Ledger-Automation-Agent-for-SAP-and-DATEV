"""
Integration test harness for Phase 2: builds one deliberately-broken invoice
per exception category (plus a couple of legitimately-clean controls), runs
each through the real pipeline against the real dev Postgres DB, and reports
PASS/FAIL against the expected outcome. Not pytest - this exercises real DB
state end to end, which is exactly what needs checking here.

Run: PYTHONPATH=. ia_env/Scripts/python.exe scripts/test_exception_scenarios.py
"""

import datetime
import random
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.graph.build import build_graph
from app.models import GoodsReceipt, GoodsReceiptLine, Invoice, PurchaseOrder, PurchaseOrderLine, Vendor
from data_generator.generator import make_clean_po_and_gr, make_vendor
from data_generator.xml_export import raw_invoice_xml

SCRATCH_DIR = Path(__file__).resolve().parent.parent / "data" / "incoming" / "_scenarios"


@dataclass
class Scenario:
    name: str
    xml_path: Path
    expect_match_status: str  # matched / exception / hold
    expect_codes: set[str] = field(default_factory=set)  # must all appear
    expect_codes_absent: set[str] = field(default_factory=set)  # must NOT appear


def _seq() -> int:
    return random.randint(1_000_000, 9_999_999)


def _write_xml(name: str, header: dict, lines: list[dict], totals: dict) -> Path:
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    path = SCRATCH_DIR / f"{name}.xml"
    path.write_text(raw_invoice_xml(header, lines, totals), encoding="utf-8")
    return path


def _clean_header_lines_totals(vendor: Vendor, po: PurchaseOrder, po_lines: list[PurchaseOrderLine], invoice_number: str, invoice_date: datetime.date):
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


def build_scenarios(db) -> list[Scenario]:
    scenarios: list[Scenario] = []

    # ---- control: clean, low value -> should post ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("clean_control", header, lines, totals)
    scenarios.append(Scenario("clean_control (should post or pending_approval)", path, "matched"))

    # ---- price_variance ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    bad_price = (po_lines[0].unit_price * Decimal("1.50")).quantize(Decimal("0.01"))
    lines[0]["UnitPrice"] = bad_price
    lines[0]["LineNetAmount"] = (bad_price * po_lines[0].ordered_quantity).quantize(Decimal("0.01"))
    totals["NetAmount"] = sum(Decimal(str(l["LineNetAmount"])) for l in lines)
    totals["TaxAmount"] = sum((Decimal(str(l["LineNetAmount"])) * Decimal(str(l["VatRate"])) / 100).quantize(Decimal("0.01")) for l in lines)
    totals["GrossAmount"] = totals["NetAmount"] + totals["TaxAmount"]
    path = _write_xml("price_variance", header, lines, totals)
    scenarios.append(Scenario("price_variance", path, "exception", {"price_variance"}))

    # ---- quantity_variance (invoice qty vs GR qty, within PO ordered qty) ----
    vendor = make_vendor(db)
    db.commit()
    po = PurchaseOrder(po_number=f"PO-{_seq()}", po_date=datetime.date.today() - datetime.timedelta(days=30), vendor_id=vendor.vendor_id, status="open")
    db.add(po)
    db.flush()
    po_line = PurchaseOrderLine(
        po_id=po.po_id, line_number=1, description="Testartikel", ordered_quantity=Decimal("100"),
        unit_price=Decimal("10.00"), line_net_amount=Decimal("1000.00"), gl_account="4400", cost_center="CC-100",
        expected_delivery_date=po.po_date + datetime.timedelta(days=10),
    )
    db.add(po_line)
    db.flush()
    gr = GoodsReceipt(gr_number=f"GR-{_seq()}", po_id=po.po_id, gr_date=po.po_date + datetime.timedelta(days=12))
    db.add(gr)
    db.flush()
    db.add(GoodsReceiptLine(gr_id=gr.gr_id, po_line_id=po_line.po_line_id, received_quantity=Decimal("90"), quality_flag="ok"))
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, [po_line], f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    lines[0]["Quantity"] = Decimal("100")  # invoice says 100, GR only received 90 -> >5% variance, but within PO ordered qty (100)
    path = _write_xml("quantity_variance", header, lines, totals)
    scenarios.append(Scenario("quantity_variance", path, "exception", {"quantity_variance"}, {"over_billing"}))

    # ---- over_billing (invoice qty exceeds PO ordered qty beyond tolerance) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    over_qty = (po_lines[0].ordered_quantity * Decimal("2"))
    lines[0]["Quantity"] = over_qty
    lines[0]["LineNetAmount"] = (over_qty * po_lines[0].unit_price).quantize(Decimal("0.01"))
    path = _write_xml("over_billing", header, lines, totals)
    scenarios.append(Scenario("over_billing", path, "exception", {"over_billing"}))

    # ---- amount_recomputation_mismatch ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    lines[0]["LineNetAmount"] = (Decimal(str(lines[0]["LineNetAmount"])) + Decimal("50.00"))  # doesn't match qty*price anymore
    path = _write_xml("amount_recomputation_mismatch", header, lines, totals)
    scenarios.append(Scenario("amount_recomputation_mismatch", path, "exception", {"amount_recomputation_mismatch"}))

    # ---- no_matching_po ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["PONumber"] = "PO-DOES-NOT-EXIST-999999"
    path = _write_xml("no_matching_po", header, lines, totals)
    scenarios.append(Scenario("no_matching_po", path, "exception", {"no_matching_po"}))

    # ---- no_matching_po_line ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    lines[0]["POLineNumber"] = 999
    path = _write_xml("no_matching_po_line", header, lines, totals)
    scenarios.append(Scenario("no_matching_po_line", path, "exception", {"no_matching_po_line"}))

    # ---- po_status_invalid (cancelled) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    po.status = "cancelled"
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("po_status_invalid", header, lines, totals)
    scenarios.append(Scenario("po_status_invalid", path, "exception", {"po_status_invalid"}))

    # ---- no_goods_receipt_yet (hold) ----
    vendor = make_vendor(db)
    db.commit()
    po = PurchaseOrder(po_number=f"PO-{_seq()}", po_date=datetime.date.today() - datetime.timedelta(days=10), vendor_id=vendor.vendor_id, status="open")
    db.add(po)
    db.flush()
    po_line = PurchaseOrderLine(
        po_id=po.po_id, line_number=1, description="Testartikel", ordered_quantity=Decimal("5"),
        unit_price=Decimal("100.00"), line_net_amount=Decimal("500.00"), gl_account="4400", cost_center="CC-100",
        expected_delivery_date=po.po_date + datetime.timedelta(days=10),
    )
    db.add(po_line)
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, [po_line], f"INV-{_seq()}", po.po_date + datetime.timedelta(days=15))
    path = _write_xml("no_goods_receipt_yet", header, lines, totals)
    scenarios.append(Scenario("no_goods_receipt_yet", path, "hold", {"no_goods_receipt_yet"}))

    # ---- goods_receipt_rejected ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    gr.lines[0].quality_flag = "rejected"
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("goods_receipt_rejected", header, lines, totals)
    scenarios.append(Scenario("goods_receipt_rejected", path, "exception", {"goods_receipt_rejected"}))

    # ---- vendor_could_not_be_resolved ----
    header = {
        "InvoiceNumber": f"INV-{_seq()}", "InvoiceDate": datetime.date.today().isoformat(),
        "VendorTaxId": "DE000000000", "VendorName": "Nonexistent Vendor GmbH", "VendorIban": "DE00000000000000000000",
        "PONumber": "PO-000000", "Currency": "EUR",
    }
    path = _write_xml("vendor_could_not_be_resolved", header, [], {"NetAmount": "0.00", "TaxAmount": "0.00", "GrossAmount": "0.00"})
    scenarios.append(Scenario("vendor_could_not_be_resolved", path, "exception", {"vendor_could_not_be_resolved"}))

    # ---- vendor_low_confidence_match (fuzzy name, no tax_id/iban) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["VendorTaxId"] = None
    header["VendorIban"] = None
    header["VendorName"] = vendor.legal_name + " "  # near-identical, should fuzzy-match
    path = _write_xml("vendor_low_confidence_match", header, lines, totals)
    scenarios.append(Scenario("vendor_low_confidence_match", path, "exception", {"vendor_low_confidence_match"}))

    # ---- iban_changed ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["VendorIban"] = "DE89370400440532013000"  # different from vendor.iban
    path = _write_xml("iban_changed", header, lines, totals)
    scenarios.append(Scenario("iban_changed", path, "exception", {"iban_changed"}))

    # ---- tax_id_mismatch (resolved via IBAN, tax id differs) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["VendorTaxId"] = "DE111111111"  # wrong tax id, but IBAN still matches -> resolves via IBAN tier
    path = _write_xml("tax_id_mismatch", header, lines, totals)
    scenarios.append(Scenario("tax_id_mismatch", path, "exception", {"tax_id_mismatch"}))

    # ---- vendor_blocked ----
    vendor = make_vendor(db)
    vendor.status = "blocked"
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("vendor_blocked", header, lines, totals)
    scenarios.append(Scenario("vendor_blocked", path, "exception", {"vendor_blocked"}))

    # ---- vendor_under_review ----
    vendor = make_vendor(db)
    vendor.status = "under_review"
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("vendor_under_review", header, lines, totals)
    scenarios.append(Scenario("vendor_under_review", path, "exception", {"vendor_under_review"}))

    # ---- amount_outlier_vs_history ----
    vendor = make_vendor(db)
    db.commit()
    for _ in range(4):
        po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
        db.commit()
        inv = Invoice(
            invoice_number=f"INV-{_seq()}", invoice_date=gr.gr_date, vendor_id=vendor.vendor_id, po_id=po.po_id,
            currency="EUR", total_net_amount=Decimal("500.00"), total_tax_amount=Decimal("95.00"),
            total_gross_amount=Decimal("595.00"), status="matched",
        )
        db.add(inv)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    huge = Decimal("5000.00")
    lines[0]["UnitPrice"] = huge
    lines[0]["LineNetAmount"] = huge * po_lines[0].ordered_quantity
    totals["NetAmount"] = sum(Decimal(str(l["LineNetAmount"])) for l in lines)
    totals["TaxAmount"] = (totals["NetAmount"] * Decimal("0.19")).quantize(Decimal("0.01"))
    totals["GrossAmount"] = totals["NetAmount"] + totals["TaxAmount"]
    path = _write_xml("amount_outlier_vs_history", header, lines, totals)
    scenarios.append(Scenario("amount_outlier_vs_history", path, "exception", {"amount_outlier_vs_history"}))

    # ---- new_vendor_high_value ----
    vendor = Vendor(
        legal_name=f"Neuer Lieferant {_seq()} GmbH", address="Teststr. 1, 10115 Berlin", tax_id=f"DE{random.randint(100000000,999999999)}",
        iban=f"DE{random.randint(10,99)}{random.randint(10**18,10**19-1)}", country_code="DE", status="active",
        onboarding_date=datetime.date.today() - datetime.timedelta(days=10),
    )
    db.add(vendor)
    db.flush()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    big = Decimal("3000.00")
    lines[0]["UnitPrice"] = big
    lines[0]["LineNetAmount"] = big * po_lines[0].ordered_quantity
    totals["NetAmount"] = sum(Decimal(str(l["LineNetAmount"])) for l in lines)
    totals["TaxAmount"] = (totals["NetAmount"] * Decimal("0.19")).quantize(Decimal("0.01"))
    totals["GrossAmount"] = totals["NetAmount"] + totals["TaxAmount"]
    path = _write_xml("new_vendor_high_value", header, lines, totals)
    scenarios.append(Scenario("new_vendor_high_value", path, "exception", {"new_vendor_high_value"}))

    # ---- duplicate_invoice_number ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    dup_number = f"INV-{_seq()}"
    existing = Invoice(
        invoice_number=dup_number, invoice_date=gr.gr_date, vendor_id=vendor.vendor_id, po_id=po.po_id,
        currency="EUR", total_net_amount=Decimal("100.00"), total_tax_amount=Decimal("19.00"),
        total_gross_amount=Decimal("119.00"), status="posted",
    )
    db.add(existing)
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, dup_number, gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("duplicate_invoice_number", header, lines, totals)
    scenarios.append(Scenario("duplicate_invoice_number", path, "exception", {"duplicate_invoice_number"}))

    # ---- likely_duplicate (same amount+date+vendor, different number) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    same_date = gr.gr_date + datetime.timedelta(days=2)
    same_amount = Decimal("777.70")
    existing = Invoice(
        invoice_number=f"INV-{_seq()}", invoice_date=same_date, vendor_id=vendor.vendor_id, po_id=po.po_id,
        currency="EUR", total_net_amount=Decimal("653.53"), total_tax_amount=Decimal("124.17"),
        total_gross_amount=same_amount, status="posted",
    )
    db.add(existing)
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", same_date)
    totals["GrossAmount"] = same_amount
    path = _write_xml("likely_duplicate", header, lines, totals)
    scenarios.append(Scenario("likely_duplicate", path, "exception", {"likely_duplicate"}))

    # ---- invalid_vat_rate ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    lines[0]["VatRate"] = Decimal("21.00")
    path = _write_xml("invalid_vat_rate", header, lines, totals)
    scenarios.append(Scenario("invalid_vat_rate", path, "exception", {"invalid_vat_rate"}))

    # ---- tax_arithmetic_mismatch ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    totals["TaxAmount"] = Decimal(str(totals["TaxAmount"])) + Decimal("50.00")
    path = _write_xml("tax_arithmetic_mismatch", header, lines, totals)
    scenarios.append(Scenario("tax_arithmetic_mismatch", path, "exception", {"tax_arithmetic_mismatch"}))

    # ---- reverse_charge_invalid (domestic vendor claiming reverse charge) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    lines[0]["VatRate"] = Decimal("0.00")
    lines[0]["VatCategory"] = "reverse_charge"
    totals["TaxAmount"] = sum((Decimal(str(l["LineNetAmount"])) * Decimal(str(l["VatRate"])) / 100).quantize(Decimal("0.01")) for l in lines)
    totals["GrossAmount"] = Decimal(str(totals["NetAmount"])) + totals["TaxAmount"]
    path = _write_xml("reverse_charge_invalid", header, lines, totals)
    scenarios.append(Scenario("reverse_charge_invalid", path, "exception", {"reverse_charge_invalid"}))

    # ---- import_vat_scenario (non-EU vendor) ----
    vendor = Vendor(
        legal_name=f"US Supplier {_seq()} Inc", address="123 Main St, New York", tax_id=f"US{random.randint(100000000,999999999)}",
        iban=f"US{random.randint(10,99)}0000000000", country_code="US", status="active",
        onboarding_date=datetime.date.today() - datetime.timedelta(days=400),
    )
    db.add(vendor)
    db.flush()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    path = _write_xml("import_vat_scenario", header, lines, totals)
    scenarios.append(Scenario("import_vat_scenario", path, "exception", {"import_vat_scenario"}))

    # ---- missing_mandatory_field ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["PONumber"] = None
    path = _write_xml("missing_mandatory_field", header, lines, totals)
    scenarios.append(Scenario("missing_mandatory_field", path, "exception", {"missing_mandatory_field", "no_matching_po"}))

    # ---- invoice_date_precedes_po_date (FLAG - should still end up matched) ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", po.po_date - datetime.timedelta(days=5))
    path = _write_xml("invoice_date_precedes_po_date", header, lines, totals)
    scenarios.append(Scenario("invoice_date_precedes_po_date (flag only)", path, "matched", {"invoice_date_precedes_po_date"}, {"exception"}))

    # ---- currency_mismatch ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["Currency"] = "USD"
    path = _write_xml("currency_mismatch", header, lines, totals)
    scenarios.append(Scenario("currency_mismatch", path, "exception", {"currency_mismatch"}))

    # ---- low_extraction_confidence ----
    vendor = make_vendor(db)
    db.commit()
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, _seq())
    db.commit()
    header, lines, totals = _clean_header_lines_totals(vendor, po, po_lines, f"INV-{_seq()}", gr.gr_date + datetime.timedelta(days=2))
    header["ExtractionConfidence"] = "0.55"
    path = _write_xml("low_extraction_confidence", header, lines, totals)
    scenarios.append(Scenario("low_extraction_confidence", path, "exception", {"low_extraction_confidence"}))

    return scenarios


def main() -> None:
    db = SessionLocal()
    scenarios = build_scenarios(db)

    results = []
    for scenario in scenarios:
        run_db = db
        try:
            graph = build_graph(run_db)
            final_state = graph.invoke({"source_path": str(scenario.xml_path)})
            run_db.commit()
        except Exception as exc:
            run_db.rollback()
            results.append((scenario, None, f"CRASHED: {exc}"))
            continue

        actual_status = final_state.get("match_status") or final_state.get("final_status")
        actual_codes = set(final_state.get("exception_codes", []))

        ok = actual_status == scenario.expect_match_status
        ok = ok and scenario.expect_codes.issubset(actual_codes)
        ok = ok and not (scenario.expect_codes_absent & actual_codes)

        detail = f"status={actual_status} codes={sorted(actual_codes)}"
        results.append((scenario, ok, detail))

    db.close()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} scenarios passed\n")
    for scenario, ok, detail in results:
        marker = "PASS" if ok else "FAIL"
        print(f"[{marker}] {scenario.name}")
        print(f"       expected status={scenario.expect_match_status} codes>={sorted(scenario.expect_codes)}")
        print(f"       actual   {detail}")

    if passed != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
