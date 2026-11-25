"""Duplicate detection: (a) same invoice number seen before for this vendor,
or (b) same amount+date+vendor under a different invoice number (a resend
with a changed invoice number).

The check-then-act pattern here (SELECT for an existing duplicate, then decide
whether to flag) is a race under real concurrency: two submissions for the
same (vendor, invoice_number) processed on separate DB sessions at the same
time can both run their SELECT before either has committed, so both see "no
duplicate" and both proceed clean - a real duplicate the system was supposed
to catch, missed only because of timing. This must NOT be fixed with a unique
DB constraint on (vendor_id, invoice_number): the system's design is to store
every duplicate and flag it via app/rules, not reject the second insert, and
the synthetic corpus deliberately creates such pairs to exercise that path.
Instead, take a transaction-scoped Postgres advisory lock keyed by
(vendor_id, invoice_number) before checking - this serializes the
check-then-act sequence for that exact key only (unrelated invoices are
unaffected) and auto-releases when the invoice's transaction commits or rolls
back, so the second submission's SELECT only runs after the first has
committed and is guaranteed to see it."""

import datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Invoice
from app.rules.exceptions import ExceptionRecord


def _acquire_duplicate_check_lock(db: Session, vendor_id: str, invoice_number: str) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"), {"lock_key": f"{vendor_id}:{invoice_number}"})


def check_duplicates(
    db: Session,
    vendor_id: str | None,
    current_invoice_id: str,
    invoice_number: str,
    invoice_date: datetime.date | None,
    total_gross_amount: Decimal | None,
) -> list[ExceptionRecord]:
    if vendor_id is None:
        return []  # can't check duplicates without a resolved vendor

    exceptions: list[ExceptionRecord] = []

    _acquire_duplicate_check_lock(db, vendor_id, invoice_number)

    dup_number = db.execute(
        select(Invoice.invoice_id).where(
            Invoice.vendor_id == vendor_id,
            Invoice.invoice_number == invoice_number,
            Invoice.invoice_id != current_invoice_id,
        )
    ).first()
    if dup_number:
        exceptions.append(ExceptionRecord(code="duplicate_invoice_number"))

    if invoice_date is not None and total_gross_amount is not None:
        dup_resend = db.execute(
            select(Invoice.invoice_id).where(
                Invoice.vendor_id == vendor_id,
                Invoice.total_gross_amount == total_gross_amount,
                Invoice.invoice_date == invoice_date,
                Invoice.invoice_number != invoice_number,
                Invoice.invoice_id != current_invoice_id,
            )
        ).first()
        if dup_resend:
            exceptions.append(ExceptionRecord(code="likely_duplicate"))

    return exceptions
