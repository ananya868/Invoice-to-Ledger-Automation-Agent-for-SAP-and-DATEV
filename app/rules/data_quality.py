"""Data-quality checks that don't depend on a resolved PO (missing fields,
low extraction confidence). PO-dependent checks (currency vs PO, invoice date
vs PO date) live in matching.py since they need the PO in hand."""

from decimal import Decimal

from app.config import settings
from app.rules.exceptions import ExceptionRecord

MANDATORY_HEADER_FIELDS = (
    "invoice_number",
    "invoice_date",
    "vendor_tax_id",
    "po_number",
    "total_net_amount",
    "total_tax_amount",
    "total_gross_amount",
)


def check_data_quality(extracted: dict) -> list[ExceptionRecord]:
    exceptions: list[ExceptionRecord] = []

    for field in MANDATORY_HEADER_FIELDS:
        value = extracted.get(field)
        if value is None or value == "":
            exceptions.append(
                ExceptionRecord(code="missing_mandatory_field", message=f"Missing mandatory field: {field}")
            )

    if not extracted.get("lines"):
        exceptions.append(
            ExceptionRecord(code="missing_mandatory_field", message="Invoice has no line items")
        )

    confidence = extracted.get("extraction_confidence")
    if confidence is not None:
        threshold = Decimal(str(settings.low_extraction_confidence_threshold))
        if Decimal(str(confidence)) < threshold:
            exceptions.append(
                ExceptionRecord(
                    code="low_extraction_confidence",
                    message=f"Extraction confidence {confidence} is below the {threshold} threshold",
                )
            )

    return exceptions
