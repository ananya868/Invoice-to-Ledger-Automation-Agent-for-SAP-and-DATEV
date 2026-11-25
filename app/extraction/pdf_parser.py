"""Native digital PDF extraction: pdfplumber pulls the text layer, then the
cheap-tier LLM structures it into the same canonical ExtractedInvoice schema
the XML path produces. No OCR/vision model involved - scanned/photographed
invoices are explicitly out of scope (see CLAUDE.md); this only handles
PDFs with a real, selectable text layer. If pdfplumber pulls no text at all
(a scanned image masquerading as a PDF), that's surfaced as a low-confidence
extraction rather than silently failing, so it still lands in human review."""

import pdfplumber

from app.llm.client import LLMStructuredOutputError, complete_structured
from app.schemas import ExtractedInvoice

SYSTEM_PROMPT = (
    "You extract structured data from a supplier invoice's raw text (pulled from "
    "a PDF's text layer). The invoice may be in German or English. Extract every "
    "field you can find; leave a field null if it is genuinely not present rather "
    "than guessing. For each line item, extract quantity, unit price, line net "
    "amount, VAT rate, and VAT category (standard/reduced/reverse_charge/exempt). "
    "If a line item column identifies which purchase-order line it corresponds to "
    "(commonly labeled 'PO Line', 'Order Line', or similar), extract that as "
    "po_line_number - it is what lets the invoice line be matched to the correct "
    "PO line downstream, and should not be left null when the column is present. "
    "\n\n"
    "Watch for number-format ambiguity: German documents conventionally use '.' as "
    "a thousands separator and ',' as the decimal point (e.g. '1.234,56' = one "
    "thousand two hundred thirty-four point five six), while English documents use "
    "the opposite. Decide the convention from context - a value with a comma "
    "before exactly two trailing digits is almost always a decimal comma, not a "
    "thousands marker, and a plain-integer quantity column should not be inflated "
    "into the thousands just because a trailing '.00'-style suffix is present. If "
    "you are genuinely unsure which convention applies to a number, prefer the "
    "smaller, more plausible reading for a line-item quantity and lower "
    "extraction_confidence rather than guessing large. "
    "\n\n"
    "If the text layer looks garbled, truncated, or clearly incomplete, set "
    "extraction_confidence low (below 0.5) to flag it for human review instead "
    "of guessing at missing values."
)


def _extract_text(pdf_path: str) -> str:
    with pdfplumber.open(pdf_path) as pdf:
        return "\n\n".join(page.extract_text() or "" for page in pdf.pages)


def parse_invoice_pdf(pdf_path: str) -> ExtractedInvoice:
    raw_text = _extract_text(pdf_path)

    if not raw_text.strip():
        # No text layer at all - most likely a scanned image PDF, out of scope.
        # Return a minimal, deliberately low-confidence result rather than
        # calling the LLM on nothing; the pipeline's data-quality check will
        # route this to human review.
        return ExtractedInvoice(
            invoice_number="",
            invoice_date="0001-01-01",
            extraction_confidence=0.0,
            lines=[],
        )

    user_prompt = f"Invoice text:\n\n{raw_text}"

    try:
        return complete_structured(
            tier="cheap",
            stage="pdf_extraction",
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=ExtractedInvoice,
        )
    except LLMStructuredOutputError:
        return ExtractedInvoice(
            invoice_number="",
            invoice_date="0001-01-01",
            extraction_confidence=0.0,
            lines=[],
        )
