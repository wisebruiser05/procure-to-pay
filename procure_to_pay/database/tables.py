"""tables.py - every table of the Procure-to-Pay database, written as Python classes.

Each class below is one table; each attribute is one column. SQLAlchemy (the database library)
turns these classes into SQL, so the rest of the code works with Python objects, not raw SQL.

Money is stored as exact decimals (NUMERIC), never as floating point, so 0.1 + 0.2 is exactly 0.3.
Statuses are stored as short text values; the allowed values are listed in the classes just below.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

EMBEDDING_DIMENSIONS = 384  # the size of one text embedding from BAAI/bge-small-en-v1.5

MONEY = Numeric(14, 2)  # up to 999,999,999,999.99
QUANTITY = Numeric(12, 3)  # quantities may have up to 3 decimals (e.g. 12.500 kg)
PERCENT = Numeric(5, 2)  # e.g. 18.00 for an 18% GST rate


# ----------------------------------------------------------------- allowed values


class Role(StrEnum):
    PROCUREMENT = "Procurement"
    ANALYST = "Analyst"
    MANAGER = "Manager"
    ADMIN = "Admin"


class Channel(StrEnum):
    """How a request reached the system."""

    SCREEN = "screen"  # a person on the system's own web screens
    API = "api"  # a program calling the REST API directly
    MCP = "mcp"  # an MCP client (Claude Code, VS Code, our agents) through the Procure-to-Pay MCP server
    AGENT = "agent"  # the AP agent platform (sub-project B)


class ApiKeyKind(StrEnum):
    """Where a key came from."""

    PERSONAL = "personal"  # made by the Admin on the screens; works until revoked
    AGENT = "agent"  # issued when a person signs in to the agent app; 60 minutes, or until sign-out


# A supplier or purchase order exists as a row only once a Manager has approved it. Until then it is a
# pending change request (see ChangeRequest), so neither needs a "pending" status of its own.
class SupplierStatus(StrEnum):
    ACTIVE = "active"
    BLOCKED = "blocked"


class PurchaseOrderStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class InvoiceStatus(StrEnum):
    READY_FOR_APPROVAL = "ready_for_approval"
    ON_HOLD = "on_hold"
    DUPLICATE = "duplicate"
    EXCEPTION = "exception"
    APPROVED = "approved"
    REJECTED = "rejected"
    PAID = "paid"  # set only by Treasury's payment run, which is outside this system


# The routing statuses an Analyst (or an agent on their behalf) may record an invoice with.
ROUTING_STATUSES = (
    InvoiceStatus.READY_FOR_APPROVAL,
    InvoiceStatus.ON_HOLD,
    InvoiceStatus.DUPLICATE,
    InvoiceStatus.EXCEPTION,
)
# An invoice still to be paid: the "due this week" and "overdue" figures count only these.
UNPAID_STATUSES = (InvoiceStatus.READY_FOR_APPROVAL, InvoiceStatus.ON_HOLD, InvoiceStatus.EXCEPTION, InvoiceStatus.APPROVED)


class ChangeRequestType(StrEnum):
    CREATE_SUPPLIER = "create_supplier"
    UPDATE_SUPPLIER = "update_supplier"
    CHANGE_SUPPLIER_BANK_ACCOUNT = "change_supplier_bank_account"
    CREATE_PURCHASE_ORDER = "create_purchase_order"
    CANCEL_PURCHASE_ORDER = "cancel_purchase_order"
    CLOSE_PURCHASE_ORDER = "close_purchase_order"  # the rest of a part-delivered order will not come
    RECORD_GOODS_RECEIPT = "record_goods_receipt"
    RECORD_INVOICE = "record_invoice"
    UPDATE_INVOICE_STATUS = "update_invoice_status"


class ChangeRequestStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"


class Base(DeclarativeBase):
    pass


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


# ----------------------------------------------------------------- people and access


class User(Base):
    """A person who works at the company. Their role decides what they may do."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_code: Mapped[str] = mapped_column(String(20), unique=True)  # e.g. EMP-104, shown in the audit log
    username: Mapped[str] = mapped_column(String(60), unique=True)
    full_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20))
    job_title: Mapped[str] = mapped_column(String(120), default="")
    email: Mapped[str] = mapped_column(String(160), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # The password, scrambled one way (scrypt with a random salt): it can be checked, never read back.
    password_hash: Mapped[str | None] = mapped_column(String(200))
    last_signed_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class ApiKey(Base):
    """A secret key a program uses to act for one person. Only a hash of the key is stored."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    label: Mapped[str] = mapped_column(String(120))
    key_prefix: Mapped[str] = mapped_column(String(16))  # first characters, so people can recognise the key
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)  # SHA-256 of the full key
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(10), default=ApiKeyKind.PERSONAL,
                                      server_default=ApiKeyKind.PERSONAL.value)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # agent keys only

    user: Mapped[User] = relationship(foreign_keys=[user_id])


# ----------------------------------------------------------------- master data


class Supplier(Base):
    """A company the buyer purchases goods from (the supplier master record)."""

    __tablename__ = "suppliers"

    id: Mapped[str] = mapped_column(String(12), primary_key=True)  # e.g. SUP-001
    name: Mapped[str] = mapped_column(String(160))
    gstin: Mapped[str] = mapped_column(String(15))  # GST identification number, 15 characters
    pan: Mapped[str] = mapped_column(String(10))  # income-tax PAN, embedded inside the GSTIN
    state_code: Mapped[str] = mapped_column(String(2))  # first two digits of the GSTIN
    state_name: Mapped[str] = mapped_column(String(60))
    address: Mapped[str] = mapped_column(Text)
    contact_name: Mapped[str] = mapped_column(String(120))  # personal data
    contact_phone: Mapped[str] = mapped_column(String(30))  # personal data
    contact_email: Mapped[str] = mapped_column(String(160))  # personal data
    bank_name: Mapped[str] = mapped_column(String(120))
    bank_account_number: Mapped[str] = mapped_column(String(30))  # personal data
    bank_ifsc: Mapped[str] = mapped_column(String(11))
    bank_details_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bank_details_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30)
    contract_document: Mapped[str | None] = mapped_column(String(120))  # file in company_documents
    status: Mapped[str] = mapped_column(String(20), default=SupplierStatus.ACTIVE)
    status_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class Item(Base):
    """Something the company buys, with its HSN code (the GST product classification) and GST rate."""

    __tablename__ = "items"

    item_code: Mapped[str] = mapped_column(String(20), primary_key=True)
    description: Mapped[str] = mapped_column(String(200))
    unit_of_measure: Mapped[str] = mapped_column(String(20))  # e.g. ream, box, roll, piece
    hsn_code: Mapped[str] = mapped_column(String(8))
    gst_rate_percent: Mapped[Decimal] = mapped_column(PERCENT)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"))  # the contracted supplier
    agreed_unit_price: Mapped[Decimal | None] = mapped_column(MONEY)  # from the supplier's contract, clause 3.1


# ----------------------------------------------------------------- purchasing


class PurchaseOrder(Base):
    """An order the company places with a supplier: what, how many, at what price."""

    __tablename__ = "purchase_orders"

    po_number: Mapped[str] = mapped_column(String(20), primary_key=True)  # e.g. PO-1001
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"))
    order_date: Mapped[date] = mapped_column(Date)
    expected_delivery_date: Mapped[date | None] = mapped_column(Date)
    delivery_location: Mapped[str] = mapped_column(String(120), default="Stores - Pune")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[str] = mapped_column(String(20), default=PurchaseOrderStatus.OPEN)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _created_at()

    supplier: Mapped[Supplier] = relationship()
    lines: Mapped[list["PurchaseOrderLine"]] = relationship(
        back_populates="purchase_order", order_by="PurchaseOrderLine.line_number", cascade="all, delete-orphan")
    goods_receipts: Mapped[list["GoodsReceipt"]] = relationship(
        back_populates="purchase_order", order_by="GoodsReceipt.grn_number")
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_user_id])
    approved_by: Mapped[User | None] = relationship(foreign_keys=[approved_by_user_id])

    @property
    def total_before_tax(self) -> Decimal:
        return sum((line.line_total for line in self.lines), Decimal("0.00"))


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    __table_args__ = (UniqueConstraint("po_number", "line_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    po_number: Mapped[str] = mapped_column(ForeignKey("purchase_orders.po_number"))
    line_number: Mapped[int] = mapped_column(Integer)
    item_code: Mapped[str] = mapped_column(ForeignKey("items.item_code"))
    description: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    gst_rate_percent: Mapped[Decimal] = mapped_column(PERCENT)

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="lines")

    @property
    def line_total(self) -> Decimal:
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))


# ----------------------------------------------------------------- receiving


class GoodsReceipt(Base):
    """A goods receipt note (GRN): the stores team confirms what actually arrived for a PO."""

    __tablename__ = "goods_receipts"

    grn_number: Mapped[str] = mapped_column(String(20), primary_key=True)  # e.g. GRN-5001
    po_number: Mapped[str] = mapped_column(ForeignKey("purchase_orders.po_number"))
    received_date: Mapped[date] = mapped_column(Date)
    received_at_location: Mapped[str] = mapped_column(String(120), default="Stores - Pune")
    recorded_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _created_at()

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="goods_receipts")
    lines: Mapped[list["GoodsReceiptLine"]] = relationship(
        back_populates="goods_receipt", order_by="GoodsReceiptLine.item_code", cascade="all, delete-orphan")
    recorded_by: Mapped[User | None] = relationship()


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (UniqueConstraint("grn_number", "item_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    grn_number: Mapped[str] = mapped_column(ForeignKey("goods_receipts.grn_number"))
    item_code: Mapped[str] = mapped_column(ForeignKey("items.item_code"))
    quantity_received: Mapped[Decimal] = mapped_column(QUANTITY)

    goods_receipt: Mapped[GoodsReceipt] = relationship(back_populates="lines")


# ----------------------------------------------------------------- accounts payable


class Invoice(Base):
    """A supplier's bill, recorded with the status the AP policy demands."""

    __tablename__ = "invoices"
    __table_args__ = (Index("ix_invoices_supplier_invoice_number", "supplier_id", "invoice_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"))
    invoice_number: Mapped[str] = mapped_column(String(40))
    invoice_date: Mapped[date] = mapped_column(Date)
    po_number: Mapped[str | None] = mapped_column(ForeignKey("purchase_orders.po_number"))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    supplier_gstin: Mapped[str] = mapped_column(String(15), default="")
    place_of_supply_state_code: Mapped[str] = mapped_column(String(2), default="27")
    subtotal: Mapped[Decimal] = mapped_column(MONEY)
    cgst_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0.00"))
    sgst_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0.00"))
    igst_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0.00"))
    total_amount: Mapped[Decimal] = mapped_column(MONEY)
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24))
    status_reason: Mapped[str] = mapped_column(Text, default="")
    policy_citations: Mapped[list] = mapped_column(JSONB, default=list)
    check_results: Mapped[dict] = mapped_column(JSONB, default=dict)  # the checks shown as cards on the screen
    file_sha256: Mapped[str | None] = mapped_column(String(64))  # fingerprint of the uploaded file
    file_name: Mapped[str | None] = mapped_column(String(200))
    page_count: Mapped[int | None] = mapped_column(Integer)
    recorded_via_channel: Mapped[str] = mapped_column(String(10), default=Channel.SCREEN)
    run_id: Mapped[str | None] = mapped_column(String(64))  # the agent run that read this invoice, if any
    recorded_from_request_id: Mapped[int | None] = mapped_column(ForeignKey("change_requests.id"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())

    supplier: Mapped[Supplier] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    lines: Mapped[list["InvoiceLine"]] = relationship(
        back_populates="invoice", order_by="InvoiceLine.line_number", cascade="all, delete-orphan")
    approvals: Mapped[list["InvoiceApproval"]] = relationship(
        back_populates="invoice", order_by="InvoiceApproval.approval_step")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (UniqueConstraint("invoice_id", "line_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"))
    line_number: Mapped[int] = mapped_column(Integer)
    item_code: Mapped[str | None] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(String(200), default="")
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    line_total: Mapped[Decimal] = mapped_column(MONEY)

    invoice: Mapped[Invoice] = relationship(back_populates="lines")


class InvoiceApproval(Base):
    """One Manager's decision on paying an invoice. High-value invoices need two, by different Managers."""

    __tablename__ = "invoice_approvals"
    __table_args__ = (UniqueConstraint("invoice_id", "approver_user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"))
    approver_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approval_step: Mapped[int] = mapped_column(Integer)  # 1, or 2 for the second approval of a high-value invoice
    decision: Mapped[str] = mapped_column(String(10))  # approved | rejected
    note: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime] = _created_at()

    invoice: Mapped[Invoice] = relationship(back_populates="approvals")
    approver: Mapped[User] = relationship()


# ----------------------------------------------------------------- change control


class ChangeRequest(Base):
    """Every change to the system waits here until a second person approves or rejects it."""

    __tablename__ = "change_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_type: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(10), default=ChangeRequestStatus.PENDING)
    summary: Mapped[str] = mapped_column(Text)  # one readable line for the approvals queue
    target_reference: Mapped[str] = mapped_column(String(60), default="")  # e.g. SUP-004, PO-1026
    proposed_values: Mapped[dict] = mapped_column(JSONB)  # the full change
    previous_values: Mapped[dict] = mapped_column(JSONB, default=dict)  # what it replaces, for before/after
    reason: Mapped[str] = mapped_column(Text, default="")
    policy_citations: Mapped[list] = mapped_column(JSONB, default=list)
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    requested_via_channel: Mapped[str] = mapped_column(String(10), default=Channel.SCREEN)
    agent_name: Mapped[str | None] = mapped_column(String(60))  # which AI agent made the request, if any
    run_id: Mapped[str | None] = mapped_column(String(64))
    requested_at: Mapped[datetime] = _created_at()
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str] = mapped_column(Text, default="")
    result_summary: Mapped[str] = mapped_column(Text, default="")

    requested_by: Mapped[User] = relationship(foreign_keys=[requested_by_user_id])
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_user_id])


# ----------------------------------------------------------------- audit


class AuditEvent(Base):
    """One line of the audit log. Personal data is masked before it is written, and the database
    refuses to change or delete a row once written (see the migration's trigger)."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_run_id", "run_id"), Index("ix_audit_events_occurred_at", "occurred_at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    occurred_at: Mapped[datetime] = _created_at()
    event_type: Mapped[str] = mapped_column(String(30))  # e.g. tool_call, change_requested, invoice_approved
    action: Mapped[str] = mapped_column(String(120))  # e.g. the tool or screen action name
    outcome: Mapped[str] = mapped_column(String(10), default="success")  # success | refused | error
    channel: Mapped[str] = mapped_column(String(10))
    actor_employee_code: Mapped[str | None] = mapped_column(String(20))
    actor_role: Mapped[str | None] = mapped_column(String(20))
    agent_name: Mapped[str | None] = mapped_column(String(60))
    run_id: Mapped[str | None] = mapped_column(String(64))
    target_reference: Mapped[str] = mapped_column(String(60), default="")
    details: Mapped[dict] = mapped_column(JSONB, default=dict)  # already masked


# ----------------------------------------------------------------- company documents


class CompanyDocument(Base):
    """A policy or contract the agents and people can search and cite."""

    __tablename__ = "company_documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_name: Mapped[str] = mapped_column(String(120), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    document_type: Mapped[str] = mapped_column(String(20))  # policy | contract
    content_hash: Mapped[str] = mapped_column(String(64))  # changes when the file changes
    full_text: Mapped[str] = mapped_column(Text)
    ingested_at: Mapped[datetime] = _created_at()

    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="DocumentChunk.position")


class DocumentChunk(Base):
    """One section of a document with its embedding: a list of numbers that captures its meaning,
    so a question can find the sections that mean the same thing even with different words."""

    __tablename__ = "document_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("company_documents.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)  # order inside the document
    section_id: Mapped[str] = mapped_column(String(40))  # e.g. AP-4.1 or 3.1
    heading_path: Mapped[str] = mapped_column(Text)  # e.g. "AP-4 Three-way match > AP-4.1 Price tolerance"
    chunk_text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)  # same text is never stored twice
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))

    document: Mapped[CompanyDocument] = relationship(back_populates="chunks")
