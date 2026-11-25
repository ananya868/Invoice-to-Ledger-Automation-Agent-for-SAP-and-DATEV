import datetime
import uuid

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Vendor master
# ---------------------------------------------------------------------------


class Vendor(Base):
    __tablename__ = "vendors"

    vendor_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    trading_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    tax_id: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)  # DE + 9 digits
    commercial_register_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    iban: Mapped[str] = mapped_column(String(34), nullable=False)
    bic: Mapped[str | None] = mapped_column(String(11), nullable=True)
    country_code: Mapped[str] = mapped_column(String(2), nullable=False, default="DE")
    payment_terms_on_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    average_invoice_amount: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")  # active/blocked/under_review
    onboarding_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)

    iban_history: Mapped[list["VendorIbanHistory"]] = relationship(back_populates="vendor", cascade="all, delete-orphan")
    purchase_orders: Mapped[list["PurchaseOrder"]] = relationship(back_populates="vendor")
    invoices: Mapped[list["Invoice"]] = relationship(back_populates="vendor")


class VendorIbanHistory(Base):
    __tablename__ = "vendor_iban_history"

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.vendor_id"), nullable=False)
    iban: Mapped[str] = mapped_column(String(34), nullable=False)
    changed_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)

    vendor: Mapped["Vendor"] = relationship(back_populates="iban_history")


# ---------------------------------------------------------------------------
# Purchase order
# ---------------------------------------------------------------------------


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    po_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    po_number: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    po_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.vendor_id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")  # open/partially_received/closed/cancelled

    vendor: Mapped["Vendor"] = relationship(back_populates="purchase_orders")
    lines: Mapped[list["PurchaseOrderLine"]] = relationship(back_populates="purchase_order", cascade="all, delete-orphan")
    goods_receipts: Mapped[list["GoodsReceipt"]] = relationship(back_populates="purchase_order")


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"

    po_line_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.po_id"), nullable=False)
    line_number: Mapped[int] = mapped_column(nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    ordered_quantity: Mapped[float] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price: Mapped[float] = mapped_column(Numeric(14, 4), nullable=False)
    line_net_amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    gl_account: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cost_center: Mapped[str | None] = mapped_column(String(20), nullable=True)
    expected_delivery_date: Mapped[datetime.date | None] = mapped_column(Date, nullable=True)

    purchase_order: Mapped["PurchaseOrder"] = relationship(back_populates="lines")
    goods_receipt_lines: Mapped[list["GoodsReceiptLine"]] = relationship(back_populates="po_line")


# ---------------------------------------------------------------------------
# Goods receipt
# ---------------------------------------------------------------------------


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"

    gr_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    gr_number: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.po_id"), nullable=False)
    gr_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)

    purchase_order: Mapped["PurchaseOrder"] = relationship(back_populates="goods_receipts")
    lines: Mapped[list["GoodsReceiptLine"]] = relationship(back_populates="goods_receipt", cascade="all, delete-orphan")


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"

    gr_line_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    gr_id: Mapped[str] = mapped_column(ForeignKey("goods_receipts.gr_id"), nullable=False)
    po_line_id: Mapped[str] = mapped_column(ForeignKey("purchase_order_lines.po_line_id"), nullable=False)
    received_quantity: Mapped[float] = mapped_column(Numeric(14, 3), nullable=False)
    quality_flag: Mapped[str] = mapped_column(String(20), nullable=False, default="ok")  # ok/rejected

    goods_receipt: Mapped["GoodsReceipt"] = relationship(back_populates="lines")
    po_line: Mapped["PurchaseOrderLine"] = relationship(back_populates="goods_receipt_lines")


# ---------------------------------------------------------------------------
# Invoice
# ---------------------------------------------------------------------------


class Invoice(Base):
    __tablename__ = "invoices"

    invoice_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    invoice_number: Mapped[str] = mapped_column(String(50), nullable=False)
    invoice_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    vendor_id: Mapped[str | None] = mapped_column(ForeignKey("vendors.vendor_id"), nullable=True)
    po_id: Mapped[str | None] = mapped_column(ForeignKey("purchase_orders.po_id"), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    payment_terms: Mapped[str | None] = mapped_column(String(255), nullable=True)
    skonto_percent: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    skonto_days: Mapped[int | None] = mapped_column(nullable=True)
    total_net_amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    total_tax_amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    total_gross_amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    leitweg_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    extraction_confidence: Mapped[float | None] = mapped_column(Numeric(5, 4), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="received")
    # received / matched / exception / pending_approval / posted
    gl_coding_method: Mapped[str | None] = mapped_column(String(50), nullable=True)  # llm_history / po_line_fallback / ...
    exception_summary_de: Mapped[str | None] = mapped_column(Text, nullable=True)
    exception_recommended_action_de: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False, default=datetime.datetime.utcnow)

    vendor: Mapped["Vendor | None"] = relationship(back_populates="invoices")
    purchase_order: Mapped["PurchaseOrder | None"] = relationship()
    lines: Mapped[list["InvoiceLine"]] = relationship(back_populates="invoice", cascade="all, delete-orphan")
    postings: Mapped[list["Posting"]] = relationship(back_populates="invoice")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"

    invoice_line_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.invoice_id"), nullable=False)
    line_number: Mapped[int] = mapped_column(nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price: Mapped[float] = mapped_column(Numeric(14, 4), nullable=False)
    line_net_amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    vat_rate: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    vat_category: Mapped[str] = mapped_column(String(20), nullable=False, default="standard")
    # standard / reduced / reverse_charge / exempt
    po_line_id: Mapped[str | None] = mapped_column(ForeignKey("purchase_order_lines.po_line_id"), nullable=True)

    invoice: Mapped["Invoice"] = relationship(back_populates="lines")
    po_line: Mapped["PurchaseOrderLine | None"] = relationship()


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class InvoiceException(Base):
    """One flagged issue on an invoice. An invoice can have multiple rows here
    (e.g. a price variance AND a duplicate flag at the same time) - that's the
    point of a separate table instead of a single status/reason field."""

    __tablename__ = "invoice_exceptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.invoice_id"), nullable=False)
    code: Mapped[str] = mapped_column(String(50), nullable=False)  # e.g. price_variance, duplicate_invoice_number
    category: Mapped[str] = mapped_column(String(20), nullable=False)  # matching/vendor/duplicate/tax/data_quality
    severity: Mapped[str] = mapped_column(String(10), nullable=False)  # blocking/hold/flag
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    line_number: Mapped[int | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False, default=datetime.datetime.utcnow)


# ---------------------------------------------------------------------------
# Posting + audit log
# ---------------------------------------------------------------------------


class Posting(Base):
    __tablename__ = "postings"

    posting_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.invoice_id"), nullable=False)
    target_system: Mapped[str] = mapped_column(String(10), nullable=False)  # SAP / DATEV
    posting_reference: Mapped[str] = mapped_column(String(50), nullable=False)
    gl_account: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cost_center: Mapped[str | None] = mapped_column(String(20), nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="posted")
    posted_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False, default=datetime.datetime.utcnow)

    invoice: Mapped["Invoice"] = relationship(back_populates="postings")


class AuditLog(Base):
    """Append-only, hash-chained audit trail (GoBD-style tamper evidence)."""

    __tablename__ = "audit_log"

    audit_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)  # JSON-serialized snapshot
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False, default=datetime.datetime.utcnow)
