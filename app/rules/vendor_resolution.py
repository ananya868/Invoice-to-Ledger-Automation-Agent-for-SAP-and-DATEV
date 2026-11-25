"""Tiered vendor resolution: exact tax-ID match > exact IBAN match > fuzzy
name match (always low-confidence, forced to human review) > unresolved.

Resolving via a tier other than tax-ID is itself informative: if we matched by
IBAN but the invoice's stated tax ID doesn't match the vendor record, that's a
tax_id_mismatch fraud signal, not a silent pass."""

from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Vendor
from app.rules.exceptions import ExceptionRecord


@dataclass
class VendorResolutionResult:
    vendor: Vendor | None
    tier: str | None  # tax_id / iban / fuzzy_name / none
    exceptions: list[ExceptionRecord]


def _name_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.strip().lower(), b.strip().lower()).ratio()


def resolve_vendor(db: Session, extracted: dict) -> VendorResolutionResult:
    vendor_tax_id = extracted.get("vendor_tax_id")
    vendor_iban = extracted.get("vendor_iban")
    vendor_name = extracted.get("vendor_name")

    if vendor_tax_id:
        vendor = db.execute(select(Vendor).where(Vendor.tax_id == vendor_tax_id)).scalar_one_or_none()
        if vendor is not None:
            return VendorResolutionResult(vendor=vendor, tier="tax_id", exceptions=[])

    if vendor_iban:
        vendor = db.execute(select(Vendor).where(Vendor.iban == vendor_iban)).scalar_one_or_none()
        if vendor is not None:
            exceptions = []
            if vendor_tax_id and vendor_tax_id != vendor.tax_id:
                exceptions.append(
                    ExceptionRecord(
                        code="tax_id_mismatch",
                        message=f"Invoice tax ID {vendor_tax_id} does not match vendor master tax ID {vendor.tax_id}",
                    )
                )
            return VendorResolutionResult(vendor=vendor, tier="iban", exceptions=exceptions)

    if vendor_name:
        candidates = db.execute(select(Vendor)).scalars().all()
        best_vendor = None
        best_ratio = 0.0
        for candidate in candidates:
            ratio = _name_similarity(vendor_name, candidate.legal_name)
            if candidate.trading_name:
                ratio = max(ratio, _name_similarity(vendor_name, candidate.trading_name))
            if ratio > best_ratio:
                best_ratio = ratio
                best_vendor = candidate

        if best_vendor is not None and best_ratio >= settings.fuzzy_name_match_threshold:
            return VendorResolutionResult(
                vendor=best_vendor,
                tier="fuzzy_name",
                exceptions=[
                    ExceptionRecord(
                        code="vendor_low_confidence_match",
                        message=f"Matched '{vendor_name}' to '{best_vendor.legal_name}' by name similarity ({best_ratio:.2f}), not an exact identifier",
                    )
                ],
            )

    return VendorResolutionResult(
        vendor=None,
        tier=None,
        exceptions=[ExceptionRecord(code="vendor_could_not_be_resolved")],
    )
