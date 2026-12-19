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
    PROCUREMENT = "Procurement"  # asks for supplier, purchase order and goods receipt changes
    ANALYST = "Analyst"  # asks for invoice changes (often through the agent)
    MANAGER = "Manager"  # approves or rejects changes, on the agent page only


class Channel(StrEnum):
    """How a request reached the system."""

    MCP = "mcp"  # through the Procure-to-Pay MCP server (our agents, Claude Code, VS Code)
    AGENT = "agent"  # an agent recording its own steps
    PAGE = "page"  # a person on the agent page: the only way to approve or reject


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
    APPROVED = "approved"  # a Manager approved it on the agent page (paying it is outside this system)


# The routing statuses an Analyst (or an agent on their behalf) may record an invoice with.
ROUTING_STATUSES = (
    InvoiceStatus.READY_FOR_APPROVAL,
    InvoiceStatus.ON_HOLD,
    InvoiceStatus.DUPLICATE,
    InvoiceStatus.EXCEPTION,
)


class ChangeRequestType(StrEnum):
    """The seven changes the capstone asks for: create and status-update for suppliers, purchase orders
    and invoices, and recording goods receipts."""

    CREATE_SUPPLIER = "create_supplier"
    UPDATE_SUPPLIER_STATUS = "update_supplier_status"  # active <-> blocked
    CREATE_PURCHASE_ORDER = "create_purchase_order"
    UPDATE_PURCHASE_ORDER_STATUS = "update_purchase_order_status"  # open -> closed or cancelled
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
    full_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20))
    job_title: Mapped[str] = mapped_column(String(120), default="")
    email: Mapped[str] = mapped_column(String(160), default="")
    username: Mapped[str | None] = mapped_column(String(60), unique=True)  # e.g. asha.rao, for signing in
    password_hash: Mapped[str | None] = mapped_column(String(200))  # scrypt hash; never the password itself
    created_at: Mapped[datetime] = _created_at()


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
    status: Mapped[str] = mapped_column(String(24))
    status_reason: Mapped[str] = mapped_column(Text, default="")
    policy_citations: Mapped[list] = mapped_column(JSONB, default=list)
    check_results: Mapped[dict] = mapped_column(JSONB, default=dict)  # the checks the agent made, shown on the agent page
    file_sha256: Mapped[str | None] = mapped_column(String(64))  # fingerprint of the uploaded file
    file_name: Mapped[str | None] = mapped_column(String(200))
    page_count: Mapped[int | None] = mapped_column(Integer)
    recorded_via_channel: Mapped[str] = mapped_column(String(10), default=Channel.MCP)
    run_id: Mapped[str | None] = mapped_column(String(64))  # the agent run that read this invoice, if any
    recorded_from_request_id: Mapped[int | None] = mapped_column(ForeignKey("change_requests.id"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())

    supplier: Mapped[Supplier] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    lines: Mapped[list["InvoiceLine"]] = relationship(
        back_populates="invoice", order_by="InvoiceLine.line_number", cascade="all, delete-orphan")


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



class ChangeRequest(Base):
    """Every change to the system waits here until the Manager approves or rejects it."""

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
    requested_via_channel: Mapped[str] = mapped_column(String(10), default=Channel.MCP)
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
    action: Mapped[str] = mapped_column(String(120))  # e.g. the API call, tool or decision
    outcome: Mapped[str] = mapped_column(String(10), default="success")  # success | refused | error
    channel: Mapped[str] = mapped_column(String(10))
    actor_employee_code: Mapped[str | None] = mapped_column(String(20))
    actor_role: Mapped[str | None] = mapped_column(String(20))
    agent_name: Mapped[str | None] = mapped_column(String(60))
    run_id: Mapped[str | None] = mapped_column(String(64))
    target_reference: Mapped[str] = mapped_column(String(60), default="")
    details: Mapped[dict] = mapped_column(JSONB, default=dict)  # already masked


# ----------------------------------------------------------------- chats on the agent page


class Chat(Base):
    """One person's conversation with the question agent on the Ask page. Only that person sees it."""

    __tablename__ = "chats"
    __table_args__ = (Index("ix_chats_user_id_updated_at", "user_id", "updated_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()  # the latest message, so the newest chats come first
    messages: Mapped[list["ChatMessage"]] = relationship(order_by="ChatMessage.id", cascade="all, delete-orphan",
                                                         passive_deletes=True)


class ChatMessage(Base):
    """One message in a chat: the person's question, or the agent's answer (or why there is none)."""

    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    sender: Mapped[str] = mapped_column(String(10))  # person | agent
    text: Mapped[str] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(String(64))  # the agent run that answered, for the audit trail
    problem: Mapped[bool] = mapped_column(Boolean, default=False)  # the agent could not answer: this says why
    created_at: Mapped[datetime] = _created_at()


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
