"""
Serializes an invoice into a simplified structured XML file, standing in for a
real e-invoice (XRechnung/ZUGFeRD) arriving over ingestion. Field names mirror
the canonical ExtractedInvoice schema in app/schemas.py so the XML parser can
read it directly. Full XRechnung/UBL compliance is a later refinement; the
pipeline shape does not change when that's added.

`invoice_to_xml` builds a clean, fully-matching invoice from real PO/vendor
DB objects. `raw_invoice_xml` builds an XML file from a plain dict, with no
DB objects required - used by the Phase 2 exception-scenario generator to
craft deliberately broken invoices (wrong tax ID, missing fields, duplicate
numbers, mismatched amounts, etc.) without needing a matching PO to exist.
"""

import datetime
from decimal import Decimal
from xml.dom import minidom
from xml.etree.ElementTree import Element, SubElement, tostring

from app.models import PurchaseOrder, PurchaseOrderLine, Vendor


def raw_invoice_xml(header: dict, lines: list[dict], totals: dict) -> str:
    """header/totals: flat {tag_name: value}. Missing/None keys are simply
    omitted from the XML, which is how we simulate a missing mandatory field."""
    root = Element("Invoice")

    for tag, value in header.items():
        if value is not None:
            SubElement(root, tag).text = str(value)

    lines_el = SubElement(root, "Lines")
    for line in lines:
        line_el = SubElement(lines_el, "Line")
        for tag, value in line.items():
            if value is not None:
                SubElement(line_el, tag).text = str(value)

    totals_el = SubElement(root, "Totals")
    for tag, value in totals.items():
        if value is not None:
            SubElement(totals_el, tag).text = str(value)

    rough = tostring(root, encoding="unicode")
    return minidom.parseString(rough).toprettyxml(indent="  ")


def invoice_to_xml(
    invoice_number: str,
    invoice_date: datetime.date,
    vendor: Vendor,
    po: PurchaseOrder,
    po_lines: list[PurchaseOrderLine],
    currency: str = "EUR",
    payment_terms: str | None = None,
    skonto_percent: Decimal | None = None,
    skonto_days: int | None = None,
    vendor_tax_id_override: str | None = None,
    vendor_iban_override: str | None = None,
) -> str:
    total_net = Decimal("0.00")
    total_tax = Decimal("0.00")

    line_dicts = []
    for line_number, po_line in enumerate(po_lines, start=1):
        vat_rate = Decimal("19.00")
        vat_category = "standard"
        line_net = po_line.line_net_amount
        line_tax = (line_net * vat_rate / Decimal("100")).quantize(Decimal("0.01"))
        total_net += line_net
        total_tax += line_tax

        line_dicts.append(
            {
                "LineNumber": line_number,
                "Description": po_line.description,
                "Quantity": po_line.ordered_quantity,
                "UnitPrice": po_line.unit_price,
                "LineNetAmount": line_net,
                "VatRate": vat_rate,
                "VatCategory": vat_category,
                "POLineNumber": po_line.line_number,
            }
        )

    header = {
        "InvoiceNumber": invoice_number,
        "InvoiceDate": invoice_date.isoformat(),
        "VendorTaxId": vendor_tax_id_override or vendor.tax_id,
        "VendorName": vendor.legal_name,
        "VendorIban": vendor_iban_override or vendor.iban,
        "PONumber": po.po_number,
        "Currency": currency,
        "PaymentTerms": payment_terms,
        "SkontoPercent": skonto_percent,
        "SkontoDays": skonto_days,
    }

    totals = {
        "NetAmount": total_net,
        "TaxAmount": total_tax,
        "GrossAmount": total_net + total_tax,
    }

    return raw_invoice_xml(header, line_dicts, totals)
