"""Renders an invoice as a native digital PDF (real selectable text layer, not
a scanned image) - synthetic test input for the PDF+LLM extraction path.
Mirrors invoice_to_xml's clean-invoice shape but as a plain, readable layout,
the way a vendor's own invoicing software would typically lay it out."""

import datetime
from decimal import Decimal

from fpdf import FPDF

from app.models import PurchaseOrder, PurchaseOrderLine, Vendor


def _fmt_qty(value: Decimal) -> str:
    """Quantity as a plain, unambiguous number - no trailing '.000' that a
    German-context reader (human or LLM) could misread as a thousands
    separator (e.g. '19.000' -> nineteen thousand, not nineteen)."""
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(int(normalized))
    return format(normalized, "f")


def _fmt_money(value: Decimal) -> str:
    return f"{value:.2f}"


def invoice_to_pdf(
    output_path: str,
    invoice_number: str,
    invoice_date: datetime.date,
    vendor: Vendor,
    po: PurchaseOrder,
    po_lines: list[PurchaseOrderLine],
    currency: str = "EUR",
    payment_terms: str | None = None,
) -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "RECHNUNG / INVOICE", ln=True)
    pdf.set_font("Helvetica", "", 11)

    pdf.ln(4)
    pdf.cell(0, 6, f"Invoice Number: {invoice_number}", ln=True)
    pdf.cell(0, 6, f"Invoice Date: {invoice_date.isoformat()}", ln=True)
    pdf.cell(0, 6, f"PO Reference: {po.po_number}", ln=True)
    pdf.cell(0, 6, f"Currency: {currency}", ln=True)
    if payment_terms:
        pdf.cell(0, 6, f"Payment Terms: {payment_terms}", ln=True)

    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 6, "Vendor:", ln=True)
    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 6, vendor.legal_name, ln=True)
    pdf.cell(0, 6, f"Tax ID: {vendor.tax_id}", ln=True)
    pdf.cell(0, 6, f"IBAN: {vendor.iban}", ln=True)

    pdf.ln(6)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(12, 7, "Line", border=1)
    pdf.cell(63, 7, "Description", border=1)
    pdf.cell(18, 7, "Qty", border=1)
    pdf.cell(23, 7, "Unit Price", border=1)
    pdf.cell(23, 7, "Net Amount", border=1)
    pdf.cell(13, 7, "VAT%", border=1)
    pdf.cell(15, 7, "PO Line", border=1)
    pdf.ln()

    pdf.set_font("Helvetica", "", 10)
    total_net = Decimal("0.00")
    total_tax = Decimal("0.00")
    for line_number, po_line in enumerate(po_lines, start=1):
        vat_rate = Decimal("19.00")
        line_net = po_line.line_net_amount
        line_tax = (line_net * vat_rate / Decimal("100")).quantize(Decimal("0.01"))
        total_net += line_net
        total_tax += line_tax

        pdf.cell(12, 7, str(line_number), border=1)
        pdf.cell(63, 7, po_line.description[:38], border=1)
        pdf.cell(18, 7, _fmt_qty(po_line.ordered_quantity), border=1)
        pdf.cell(23, 7, _fmt_money(po_line.unit_price), border=1)
        pdf.cell(23, 7, _fmt_money(line_net), border=1)
        pdf.cell(13, 7, _fmt_money(vat_rate), border=1)
        pdf.cell(15, 7, str(po_line.line_number), border=1)
        pdf.ln()

    total_gross = total_net + total_tax
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 6, f"Net Total: {_fmt_money(total_net)} {currency}", ln=True)
    pdf.cell(0, 6, f"Tax Total: {_fmt_money(total_tax)} {currency}", ln=True)
    pdf.cell(0, 6, f"Gross Total: {_fmt_money(total_gross)} {currency}", ln=True)

    pdf.output(output_path)
