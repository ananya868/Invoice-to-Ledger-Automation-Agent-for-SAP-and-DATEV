"""
Synthetic data generator, Phase 0 scope: clean/simple invoices only.

Every invoice produced here has a PO and a goods receipt that match it exactly
(same quantities, same unit prices, no variances). No exception cases, no
fraud signals, no duplicates yet. Those are added in Phase 2.
"""

import datetime
import random
from decimal import ROUND_HALF_UP, Decimal

from faker import Faker
from sqlalchemy.orm import Session

from app.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    InvoiceLine,
    PurchaseOrder,
    PurchaseOrderLine,
    Vendor,
)

fake = Faker("de_DE")

VAT_RATES = [Decimal("19.00"), Decimal("7.00")]
LINE_ITEM_DESCRIPTIONS = [
    "Buerobedarf",
    "IT-Dienstleistung",
    "Reinigungsservice",
    "Wartungsvertrag",
    "Transportleistung",
    "Beratungsleistung",
    "Ersatzteile",
    "Softwarelizenz",
]


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fake_tax_id() -> str:
    return "DE" + "".join(str(random.randint(0, 9)) for _ in range(9))


def _fake_gl_account() -> str:
    return str(random.choice([4400, 4930, 6200, 6800, 7600]))


def _fake_cost_center() -> str:
    return f"CC-{random.randint(100, 999)}"


def make_vendor(db: Session, **overrides) -> Vendor:
    onboarding_date = overrides.pop("onboarding_date", None) or fake.date_between(start_date="-5y", end_date="-120d")
    defaults = dict(
        legal_name=fake.company(),
        trading_name=None,
        address=fake.address(),
        tax_id=_fake_tax_id(),
        commercial_register_number=f"HRB {random.randint(10000, 99999)}",
        iban=fake.iban(),
        bic=fake.swift(length=8),
        country_code="DE",
        payment_terms_on_file="30 Tage netto, 2% Skonto bei Zahlung innerhalb 10 Tagen",
        status="active",
        onboarding_date=onboarding_date,
    )
    defaults.update(overrides)
    vendor = Vendor(**defaults)
    db.add(vendor)
    db.flush()
    return vendor


def make_clean_po_and_gr(
    db: Session, vendor: Vendor, po_counter: int
) -> tuple[PurchaseOrder, list[PurchaseOrderLine], GoodsReceipt]:
    """Builds one PO (with lines) and a fully matching GR. No invoice yet."""
    po_date = fake.date_between(start_date="-90d", end_date="-30d")
    po = PurchaseOrder(
        po_number=f"PO-{po_counter:06d}",
        po_date=po_date,
        vendor_id=vendor.vendor_id,
        status="closed",
    )
    db.add(po)
    db.flush()

    num_lines = random.randint(1, 3)
    po_lines: list[PurchaseOrderLine] = []
    for line_number in range(1, num_lines + 1):
        quantity = Decimal(random.randint(1, 20))
        unit_price = _money(Decimal(random.uniform(10, 500)))
        line_net = _money(quantity * unit_price)
        po_line = PurchaseOrderLine(
            po_id=po.po_id,
            line_number=line_number,
            description=random.choice(LINE_ITEM_DESCRIPTIONS),
            ordered_quantity=quantity,
            unit_price=unit_price,
            line_net_amount=line_net,
            gl_account=_fake_gl_account(),
            cost_center=_fake_cost_center(),
            expected_delivery_date=po_date + datetime.timedelta(days=random.randint(5, 20)),
        )
        db.add(po_line)
        po_lines.append(po_line)
    db.flush()

    gr_date = po_date + datetime.timedelta(days=random.randint(6, 21))
    gr = GoodsReceipt(
        gr_number=f"GR-{po_counter:06d}",
        po_id=po.po_id,
        gr_date=gr_date,
    )
    db.add(gr)
    db.flush()

    for po_line in po_lines:
        db.add(
            GoodsReceiptLine(
                gr_id=gr.gr_id,
                po_line_id=po_line.po_line_id,
                received_quantity=po_line.ordered_quantity,
                quality_flag="ok",
            )
        )
    db.flush()

    return po, po_lines, gr


def make_clean_po_gr_invoice(db: Session, vendor: Vendor, po_counter: int) -> Invoice:
    """Builds one PO (with lines), a fully matching GR, and a fully matching invoice."""
    po, po_lines, gr = make_clean_po_and_gr(db, vendor, po_counter)
    gr_date = gr.gr_date

    invoice_date = gr_date + datetime.timedelta(days=random.randint(1, 5))
    invoice = Invoice(
        invoice_number=f"INV-{po_counter:06d}",
        invoice_date=invoice_date,
        vendor_id=vendor.vendor_id,
        po_id=po.po_id,
        currency="EUR",
        payment_terms="30 Tage netto, 2% Skonto bei Zahlung innerhalb 10 Tagen",
        skonto_percent=Decimal("2.00"),
        skonto_days=10,
        total_net_amount=Decimal("0.00"),
        total_tax_amount=Decimal("0.00"),
        total_gross_amount=Decimal("0.00"),
        extraction_confidence=Decimal("0.99"),
        status="received",
    )
    db.add(invoice)
    db.flush()

    total_net = Decimal("0.00")
    total_tax = Decimal("0.00")
    for line_number, po_line in enumerate(po_lines, start=1):
        vat_rate = random.choice(VAT_RATES)
        line_tax = _money(po_line.line_net_amount * vat_rate / Decimal("100"))
        db.add(
            InvoiceLine(
                invoice_id=invoice.invoice_id,
                line_number=line_number,
                description=po_line.description,
                quantity=po_line.ordered_quantity,
                unit_price=po_line.unit_price,
                line_net_amount=po_line.line_net_amount,
                vat_rate=vat_rate,
                vat_category="standard" if vat_rate == Decimal("19.00") else "reduced",
                po_line_id=po_line.po_line_id,
            )
        )
        total_net += po_line.line_net_amount
        total_tax += line_tax

    invoice.total_net_amount = _money(total_net)
    invoice.total_tax_amount = _money(total_tax)
    invoice.total_gross_amount = _money(total_net + total_tax)

    return invoice


def generate_clean_dataset(db: Session, n_vendors: int = 10, n_invoices: int = 50) -> list[Invoice]:
    vendors = [make_vendor(db) for _ in range(n_vendors)]
    db.commit()

    invoices = []
    for i in range(1, n_invoices + 1):
        vendor = random.choice(vendors)
        invoice = make_clean_po_gr_invoice(db, vendor, po_counter=i)
        invoices.append(invoice)
    db.commit()

    return invoices
