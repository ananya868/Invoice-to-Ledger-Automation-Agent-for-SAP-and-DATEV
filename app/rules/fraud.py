"""Vendor/fraud red-flag checks. Each one is independent and, per spec, forces
human review regardless of how the three-way match came out - that's why
these are all BLOCKING severity in the taxonomy, not conditional on match
status."""

import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Invoice, Vendor
from app.rules.exceptions import ExceptionRecord


def check_fraud_signals(
    db: Session,
    vendor: Vendor,
    vendor_iban_on_invoice: str | None,
    invoice_date: datetime.date,
    invoice_gross_amount: Decimal,
) -> list[ExceptionRecord]:
    exceptions: list[ExceptionRecord] = []

    if vendor.status == "blocked":
        exceptions.append(ExceptionRecord(code="vendor_blocked"))
    elif vendor.status == "under_review":
        exceptions.append(ExceptionRecord(code="vendor_under_review"))

    if vendor_iban_on_invoice and vendor_iban_on_invoice != vendor.iban:
        exceptions.append(
            ExceptionRecord(
                code="iban_changed",
                message=f"Invoice IBAN {vendor_iban_on_invoice} differs from vendor's IBAN on file {vendor.iban}",
            )
        )

    history = (
        db.execute(
            select(Invoice.total_gross_amount).where(
                Invoice.vendor_id == vendor.vendor_id,
                Invoice.status != "exception",
            )
        )
        .scalars()
        .all()
    )
    if len(history) >= settings.outlier_min_history_count:
        average = sum(history) / len(history)
        multiplier = Decimal(str(settings.amount_outlier_multiplier))
        if average > 0 and invoice_gross_amount > average * multiplier:
            exceptions.append(
                ExceptionRecord(
                    code="amount_outlier_vs_history",
                    message=f"Invoice amount {invoice_gross_amount} exceeds {multiplier}x the vendor's historical average ({average:.2f})",
                )
            )

    days_since_onboarding = (invoice_date - vendor.onboarding_date).days
    high_value_threshold = Decimal(str(settings.new_vendor_high_value_threshold))
    if days_since_onboarding <= settings.new_vendor_days_threshold and invoice_gross_amount > high_value_threshold:
        exceptions.append(
            ExceptionRecord(
                code="new_vendor_high_value",
                message=f"Vendor onboarded {days_since_onboarding} days ago, invoice amount {invoice_gross_amount} exceeds new-vendor threshold {high_value_threshold}",
            )
        )

    return exceptions
