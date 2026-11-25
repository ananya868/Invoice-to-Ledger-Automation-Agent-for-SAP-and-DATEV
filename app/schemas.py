"""Canonical extracted-invoice schema. This is what every extraction path
(XML parser now, PDF/OCR later) must normalize into before the pipeline runs."""

import datetime
from decimal import Decimal

from pydantic import BaseModel


class ExtractedInvoiceLine(BaseModel):
    line_number: int
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_net_amount: Decimal
    vat_rate: Decimal
    vat_category: str
    po_line_number: int | None = None


class ExtractedInvoice(BaseModel):
    invoice_number: str
    invoice_date: datetime.date
    vendor_tax_id: str | None = None
    vendor_name: str | None = None
    vendor_iban: str | None = None
    po_number: str | None = None
    currency: str | None = None
    payment_terms: str | None = None
    skonto_percent: Decimal | None = None
    skonto_days: int | None = None
    total_net_amount: Decimal | None = None
    total_tax_amount: Decimal | None = None
    total_gross_amount: Decimal | None = None
    legal_reference_text: str | None = None  # e.g. reverse-charge notice (Sec. 13b UStG)
    extraction_confidence: Decimal = Decimal("1.00")
    lines: list[ExtractedInvoiceLine] = []
