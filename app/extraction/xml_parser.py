"""Parses a structured e-invoice XML file directly into the canonical
ExtractedInvoice schema. No OCR/LLM needed for this path (see CLAUDE.md
extraction approach) since the fields are already machine-readable.

Deliberately tolerant of missing header fields (missing PO reference, missing
tax ID, etc.) rather than raising - a real invoice can genuinely be missing a
mandatory field, and that has to surface as a data-quality exception further
down the pipeline, not a parser crash."""

import datetime
from decimal import Decimal, InvalidOperation
from xml.etree.ElementTree import parse

from app.schemas import ExtractedInvoice, ExtractedInvoiceLine


def _text(el, tag: str) -> str | None:
    if el is None:
        return None
    child = el.find(tag)
    if child is None or child.text is None:
        return None
    text = child.text.strip()
    return text or None


def _decimal(text: str | None) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def parse_invoice_xml(path: str) -> ExtractedInvoice:
    tree = parse(path)
    root = tree.getroot()

    lines = []
    lines_el = root.find("Lines")
    if lines_el is not None:
        for line_el in lines_el:
            po_line_number = _text(line_el, "POLineNumber")
            lines.append(
                ExtractedInvoiceLine(
                    line_number=int(_text(line_el, "LineNumber")),
                    description=_text(line_el, "Description") or "",
                    quantity=_decimal(_text(line_el, "Quantity")) or Decimal("0"),
                    unit_price=_decimal(_text(line_el, "UnitPrice")) or Decimal("0"),
                    line_net_amount=_decimal(_text(line_el, "LineNetAmount")) or Decimal("0"),
                    vat_rate=_decimal(_text(line_el, "VatRate")) or Decimal("0"),
                    vat_category=_text(line_el, "VatCategory") or "standard",
                    po_line_number=int(po_line_number) if po_line_number else None,
                )
            )

    totals_el = root.find("Totals")
    invoice_date_text = _text(root, "InvoiceDate")

    return ExtractedInvoice(
        invoice_number=_text(root, "InvoiceNumber") or "",
        invoice_date=datetime.date.fromisoformat(invoice_date_text) if invoice_date_text else datetime.date.min,
        vendor_tax_id=_text(root, "VendorTaxId"),
        vendor_name=_text(root, "VendorName"),
        vendor_iban=_text(root, "VendorIban"),
        po_number=_text(root, "PONumber"),
        currency=_text(root, "Currency"),
        payment_terms=_text(root, "PaymentTerms"),
        skonto_percent=_decimal(_text(root, "SkontoPercent")),
        skonto_days=int(_text(root, "SkontoDays")) if _text(root, "SkontoDays") else None,
        total_net_amount=_decimal(_text(totals_el, "NetAmount")),
        total_tax_amount=_decimal(_text(totals_el, "TaxAmount")),
        total_gross_amount=_decimal(_text(totals_el, "GrossAmount")),
        legal_reference_text=_text(root, "LegalReferenceText"),
        extraction_confidence=_decimal(_text(root, "ExtractionConfidence")) or Decimal("1.00"),
        lines=lines,
    )
