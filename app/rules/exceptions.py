"""The exception taxonomy from CLAUDE.md, as data: every code the rules engine
can raise, grouped by category, with a severity that decides how it affects
routing:

- "blocking": forces the invoice to status=exception (human review), no matter
  what else happened. Fraud/vendor checks are blocking specifically because
  the spec requires them to force review "regardless of match result".
- "hold": missing goods receipt. A real, expected state (the delivery just
  hasn't arrived yet) - not an error, so it's tracked separately from
  "exception" even though it also stops auto-posting.
- "flag": recorded for visibility but does not block auto-posting on its own
  (e.g. invoice date slightly precedes PO date - a data-quality smell, not
  proof of a real problem).
"""

from dataclasses import dataclass

BLOCKING = "blocking"
HOLD = "hold"
FLAG = "flag"

# code -> (category, severity, default human-readable message template)
TAXONOMY: dict[str, tuple[str, str, str]] = {
    # A. Matching exceptions
    "price_variance": ("matching", BLOCKING, "Unit price differs from the PO beyond tolerance"),
    "quantity_variance": ("matching", BLOCKING, "Invoiced quantity differs from the received quantity beyond tolerance"),
    "over_billing": ("matching", BLOCKING, "Invoiced quantity exceeds the ordered quantity beyond tolerance"),
    "amount_recomputation_mismatch": ("matching", BLOCKING, "Quantity x unit price does not equal the stated line amount"),
    "no_matching_po": ("matching", BLOCKING, "No purchase order found for the PO reference on the invoice"),
    "no_matching_po_line": ("matching", BLOCKING, "No PO line found for this invoice line"),
    "po_status_invalid": ("matching", BLOCKING, "The referenced PO is cancelled"),
    "no_goods_receipt_yet": ("matching", HOLD, "No goods receipt yet for this PO line - holding, not rejecting"),
    "goods_receipt_rejected": ("matching", BLOCKING, "Goods receipt for this line was quality-flagged as rejected"),
    # B. Vendor / fraud exceptions
    "vendor_could_not_be_resolved": ("vendor", BLOCKING, "No vendor master record matches this invoice"),
    "vendor_low_confidence_match": ("vendor", BLOCKING, "Vendor resolved only via fuzzy name match - needs confirmation"),
    "iban_changed": ("vendor", BLOCKING, "Invoice IBAN differs from the vendor's IBAN on file"),
    "tax_id_mismatch": ("vendor", BLOCKING, "Invoice tax ID differs from the resolved vendor's tax ID"),
    "vendor_blocked": ("vendor", BLOCKING, "Vendor status is blocked"),
    "vendor_under_review": ("vendor", BLOCKING, "Vendor status is under review"),
    "amount_outlier_vs_history": ("vendor", BLOCKING, "Invoice amount is a large outlier vs this vendor's history"),
    "new_vendor_high_value": ("vendor", BLOCKING, "New vendor (onboarded recently) submitting a high-value invoice"),
    # C. Duplicate exceptions
    "duplicate_invoice_number": ("duplicate", BLOCKING, "Same invoice number already exists for this vendor"),
    "likely_duplicate": ("duplicate", BLOCKING, "Same amount + date + vendor already exists under a different invoice number"),
    # D. Tax exceptions
    "invalid_vat_rate": ("tax", BLOCKING, "Line VAT rate is not a recognized German rate"),
    "tax_arithmetic_mismatch": ("tax", BLOCKING, "Sum of line taxes does not equal the invoice total tax"),
    "reverse_charge_invalid": ("tax", BLOCKING, "Reverse-charge claimed but conditions/legal text are not met"),
    "import_vat_scenario": ("tax", BLOCKING, "Non-EU vendor import VAT scenario - always routed to human"),
    # E. Data-quality exceptions
    "missing_mandatory_field": ("data_quality", BLOCKING, "A mandatory field is missing from the extracted invoice"),
    "invoice_date_precedes_po_date": ("data_quality", FLAG, "Invoice date precedes the PO date"),
    "currency_mismatch": ("data_quality", BLOCKING, "Invoice currency does not match the PO currency"),
    "low_extraction_confidence": ("data_quality", BLOCKING, "Extraction confidence is below the acceptance threshold"),
}


@dataclass
class ExceptionRecord:
    code: str
    message: str | None = None
    line_number: int | None = None

    @property
    def category(self) -> str:
        return TAXONOMY[self.code][0]

    @property
    def severity(self) -> str:
        return TAXONOMY[self.code][1]

    def resolved_message(self) -> str:
        return self.message or TAXONOMY[self.code][2]
