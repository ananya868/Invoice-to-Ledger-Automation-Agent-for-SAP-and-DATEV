"""Line-item-level three-way matching: invoice line vs PO line vs goods
receipt line. A PO-level problem (not found, wrong vendor, cancelled) short-
circuits before any line is checked, since there's nothing meaningful to
match lines against. Everything else runs per line and accumulates - a single
invoice can carry several different line-level exceptions at once."""

import datetime
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine
from app.rules.exceptions import ExceptionRecord


@dataclass
class MatchOutcome:
    po: PurchaseOrder | None
    exceptions: list[ExceptionRecord] = field(default_factory=list)
    line_po_links: dict[int, str] = field(default_factory=dict)  # invoice line_number -> po_line_id


def match_invoice(db: Session, extracted: dict, vendor_id: str | None) -> MatchOutcome:
    po_number = extracted.get("po_number")
    if not po_number:
        return MatchOutcome(po=None, exceptions=[ExceptionRecord(code="no_matching_po", message="Invoice has no PO reference")])

    po = db.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number)).scalar_one_or_none()
    if po is None:
        return MatchOutcome(po=None, exceptions=[ExceptionRecord(code="no_matching_po", message=f"No PO found for reference {po_number}")])

    if po.status == "cancelled":
        return MatchOutcome(po=po, exceptions=[ExceptionRecord(code="po_status_invalid", message="Referenced PO is cancelled")])

    if vendor_id is not None and po.vendor_id != vendor_id:
        return MatchOutcome(
            po=po,
            exceptions=[ExceptionRecord(code="no_matching_po", message="PO belongs to a different vendor than the one resolved on this invoice")],
        )

    exceptions: list[ExceptionRecord] = []

    if extracted.get("currency") and extracted["currency"] != "EUR":
        exceptions.append(
            ExceptionRecord(code="currency_mismatch", message=f"Invoice currency {extracted['currency']} does not match PO currency EUR")
        )

    invoice_date_str = extracted.get("invoice_date")
    if invoice_date_str:
        invoice_date = datetime.date.fromisoformat(invoice_date_str)
        if invoice_date < po.po_date:
            exceptions.append(
                ExceptionRecord(
                    code="invoice_date_precedes_po_date",
                    message=f"Invoice date {invoice_date} precedes PO date {po.po_date}",
                )
            )

    po_lines = db.execute(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.po_id)).scalars().all()
    po_lines_by_number = {line.line_number: line for line in po_lines}

    gr_lines = (
        db.execute(select(GoodsReceiptLine).join(GoodsReceipt).where(GoodsReceipt.po_id == po.po_id))
        .scalars()
        .all()
    )
    received_qty_by_po_line: dict[str, Decimal] = {}
    rejected_po_lines: set[str] = set()
    for gr_line in gr_lines:
        received_qty_by_po_line[gr_line.po_line_id] = (
            received_qty_by_po_line.get(gr_line.po_line_id, Decimal("0")) + gr_line.received_quantity
        )
        if gr_line.quality_flag == "rejected":
            rejected_po_lines.add(gr_line.po_line_id)

    price_tol_pct = Decimal(str(settings.price_tolerance_pct))
    price_tol_abs = Decimal(str(settings.price_tolerance_abs))
    qty_tol_pct = Decimal(str(settings.quantity_tolerance_pct))
    rounding_tol = Decimal(str(settings.rounding_tolerance_abs))

    line_po_links: dict[int, str] = {}

    for ext_line in extracted.get("lines", []):
        line_number = ext_line["line_number"]
        po_line_number = ext_line.get("po_line_number")
        po_line = po_lines_by_number.get(po_line_number) if po_line_number is not None else None

        if po_line is None:
            exceptions.append(ExceptionRecord(code="no_matching_po_line", line_number=line_number))
            continue

        line_po_links[line_number] = po_line.po_line_id

        qty = Decimal(str(ext_line["quantity"]))
        unit_price = Decimal(str(ext_line["unit_price"]))
        line_net = Decimal(str(ext_line["line_net_amount"]))

        recomputed = (qty * unit_price).quantize(Decimal("0.01"))
        if abs(recomputed - line_net) > rounding_tol:
            exceptions.append(
                ExceptionRecord(
                    code="amount_recomputation_mismatch",
                    line_number=line_number,
                    message=f"{qty} x {unit_price} = {recomputed}, but line states {line_net}",
                )
            )

        price_tolerance = max(po_line.unit_price * price_tol_pct, price_tol_abs)
        if abs(unit_price - po_line.unit_price) > price_tolerance:
            exceptions.append(
                ExceptionRecord(
                    code="price_variance",
                    line_number=line_number,
                    message=f"Invoice unit price {unit_price} vs PO unit price {po_line.unit_price}",
                )
            )

        over_billing_ceiling = po_line.ordered_quantity * (Decimal("1") + qty_tol_pct)
        if qty > over_billing_ceiling:
            exceptions.append(
                ExceptionRecord(
                    code="over_billing",
                    line_number=line_number,
                    message=f"Invoiced quantity {qty} exceeds ordered quantity {po_line.ordered_quantity} beyond tolerance",
                )
            )

        if po_line.po_line_id in rejected_po_lines:
            exceptions.append(ExceptionRecord(code="goods_receipt_rejected", line_number=line_number))

        received_qty = received_qty_by_po_line.get(po_line.po_line_id)
        if received_qty is None:
            exceptions.append(ExceptionRecord(code="no_goods_receipt_yet", line_number=line_number))
        else:
            qty_tolerance = received_qty * qty_tol_pct
            if abs(qty - received_qty) > qty_tolerance:
                exceptions.append(
                    ExceptionRecord(
                        code="quantity_variance",
                        line_number=line_number,
                        message=f"Invoiced quantity {qty} vs received quantity {received_qty}",
                    )
                )

    return MatchOutcome(po=po, exceptions=exceptions, line_po_links=line_po_links)
