"""Shared state threaded through every node of the Phase 1 pipeline:
extract -> resolve vendor -> three-way match -> GL code -> approval -> post."""

from typing import TypedDict

from app.rules.exceptions import ExceptionRecord


class PipelineState(TypedDict, total=False):
    source_path: str  # .xml or .pdf - extract node dispatches on the extension
    extracted: dict  # ExtractedInvoice.model_dump(), populated by the extract node

    invoice_id: str | None
    vendor_id: str | None
    po_id: str | None

    vendor_tier: str | None  # tax_id / iban / fuzzy_name

    match_status: str  # matched / exception / hold
    exception_codes: list[str]  # every ExceptionRecord.code raised, in order
    _vendor_resolution_exceptions: list["ExceptionRecord"]  # carried from resolve_vendor into validate

    gl_account: str | None
    cost_center: str | None
    gl_coding_method: str  # llm_history / po_line_fallback / po_line_fallback_after_llm_error

    approval_status: str  # auto_approved / pending_approval

    posting_reference: str | None

    final_status: str  # posted / exception / hold / pending_approval
