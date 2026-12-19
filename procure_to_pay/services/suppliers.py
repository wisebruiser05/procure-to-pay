"""suppliers.py - the supplier master: looking suppliers up, and the two kinds of change to it.

  create_supplier         a new supplier, with its GSTIN, PAN, contact and bank details
  update_supplier_status  active <-> blocked, always with a reason; a blocked supplier's invoices are
                          never ready for approval (ap-policy.pdf §AP-7.8)
"""

import re

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    ChangeRequest,
    ChangeRequestType,
    Item,
    PurchaseOrder,
    PurchaseOrderStatus,
    Supplier,
    SupplierStatus,
    User,
)
from procure_to_pay.seed_data.gstin_numbers import PAN_PATTERN, STATE_NAMES
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.services.invoice_facts import to_decimal
from procure_to_pay.services.request_handling import (
    PreparedRequest,
    money_text,
    next_reference,
    paged_results,
    pending_requests,
    required_text,
)

BLOCKED_RULE = "ap-policy.pdf §AP-7.8"
IFSC_PATTERN = r"^[A-Z]{4}0[A-Z0-9]{6}$"  # bank branch code: 4 letters, a zero, 6 letters or digits


def digits(text: str | None) -> str:
    return re.sub(r"\D", "", text or "")


# ------------------------------------------------------------------------------------- look-ups

def supplier_summary(supplier: Supplier) -> dict:
    return {"supplier_id": supplier.id, "name": supplier.name, "gstin": supplier.gstin,
            "state": f"{supplier.state_name} ({supplier.state_code})", "status": supplier.status,
            "status_reason": supplier.status_reason, "payment_terms_days": supplier.payment_terms_days}


def supplier_details(session: Session, supplier: Supplier) -> dict:
    items = session.scalars(select(Item).where(Item.supplier_id == supplier.id).order_by(Item.item_code))
    open_orders = session.scalar(select(func.count()).select_from(PurchaseOrder).where(
        PurchaseOrder.supplier_id == supplier.id, PurchaseOrder.status == PurchaseOrderStatus.OPEN))
    return {
        **supplier_summary(supplier), "pan": supplier.pan, "address": supplier.address,
        "contact": {"name": supplier.contact_name, "phone": supplier.contact_phone, "email": supplier.contact_email},
        "bank": {"bank_name": supplier.bank_name, "account_number": supplier.bank_account_number,
                 "ifsc": supplier.bank_ifsc},
        "contract_document": supplier.contract_document, "open_purchase_orders": open_orders,
        "items": [{"item_code": item.item_code, "description": item.description, "unit": item.unit_of_measure,
                   "hsn_code": item.hsn_code, "gst_rate_percent": str(item.gst_rate_percent),
                   "agreed_unit_price": money_text(item.agreed_unit_price)} for item in items],
    }


def search_suppliers(session: Session, actor: Actor, text: str | None = None, status: str | None = None,
                     limit: int | None = None, offset: int | None = None) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    query = select(Supplier)
    if text and text.strip():
        pattern = f"%{text.strip()}%"
        query = query.where(or_(Supplier.name.ilike(pattern), Supplier.id.ilike(pattern), Supplier.gstin.ilike(pattern)))
    if status:
        query = query.where(Supplier.status == status)
    return paged_results(session, query.order_by(Supplier.id), supplier_summary, limit, offset)


def get_supplier(session: Session, actor: Actor, supplier_id: str) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    return supplier_details(session, existing_supplier(session, supplier_id))


def existing_supplier(session: Session, supplier_id) -> Supplier:
    supplier = session.get(Supplier, str(supplier_id or "").strip().upper())
    if supplier is None:
        raise NotFound(f"There is no supplier '{supplier_id}'.")
    return supplier


# ------------------------------------------------------------------------------------- shared checks

def check_gstin_and_pan(gstin: str, pan: str) -> None:
    """The shape only: 15 characters, the PAN inside it, a known state. (GST registration itself is
    checked by the Tax team, outside this system.)"""
    if len(gstin) != 15:
        raise BusinessRuleError(f"GSTIN {gstin} must be 15 characters, e.g. 29AABCB4721K1Z5.")
    if not re.fullmatch(PAN_PATTERN, pan):
        raise BusinessRuleError(f"PAN {pan} is not in the right format, e.g. AABCB4721K.")
    if gstin[2:12] != pan:
        raise BusinessRuleError(f"The PAN inside the GSTIN ({gstin[2:12]}) is not the supplier's PAN {pan}.")
    if gstin[:2] not in STATE_NAMES:
        raise BusinessRuleError(f"GSTIN state code {gstin[:2]} is not a state this company buys from.")


def check_bank_details(account_number: str, ifsc: str) -> None:
    if not re.fullmatch(r"\d{9,18}", account_number):
        raise BusinessRuleError("A bank account number is 9 to 18 digits.")
    if not re.fullmatch(IFSC_PATTERN, ifsc):
        raise BusinessRuleError(f"IFSC {ifsc} is not valid: 4 letters, a zero, then 6 letters or digits "
                                "(e.g. HDFC0000523).")


# ------------------------------------------------------------------------------------- create_supplier

def prepare_create_supplier(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    proposed = dict(values.get("supplier") or values)
    name = required_text(proposed, "name", "supplier's legal name")
    gstin = required_text(proposed, "gstin", "GSTIN").upper()
    pan = required_text(proposed, "pan", "PAN").upper()
    check_gstin_and_pan(gstin, pan)
    if session.scalar(select(Supplier).where(Supplier.gstin == gstin)):
        raise BusinessRuleError(f"A supplier with GSTIN {gstin} already exists.")
    for field_name, label in (("address", "registered address"), ("contact_name", "contact person"),
                              ("contact_phone", "contact phone"), ("contact_email", "contact email"),
                              ("bank_name", "bank name"), ("bank_account_number", "bank account number"),
                              ("bank_ifsc", "IFSC")):
        proposed[field_name] = required_text(proposed, field_name, label)
    proposed["bank_ifsc"] = proposed["bank_ifsc"].upper()
    check_bank_details(digits(proposed["bank_account_number"]), proposed["bank_ifsc"])
    terms = int(to_decimal(proposed.get("payment_terms_days") or 30, "payment terms"))
    if not 0 < terms <= 120:
        raise BusinessRuleError("Payment terms must be between 1 and 120 days.")
    taken = list(session.scalars(select(Supplier.id)))
    taken += [request.target_reference for request in pending_requests(session, ChangeRequestType.CREATE_SUPPLIER)]
    supplier_id = next_reference("SUP-", taken, 3)
    proposed.update({"id": supplier_id, "name": name, "gstin": gstin, "pan": pan, "state_code": gstin[:2],
                     "state_name": STATE_NAMES[gstin[:2]], "payment_terms_days": terms,
                     "bank_account_number": digits(proposed["bank_account_number"])})
    return PreparedRequest(f"New supplier: {name}", supplier_id, {"supplier": proposed})


def apply_create_supplier(session: Session, request: ChangeRequest, decider: Actor) -> str:
    proposed = request.proposed_values["supplier"]
    check_gstin_and_pan(proposed["gstin"], proposed["pan"])
    if session.scalar(select(Supplier).where(Supplier.gstin == proposed["gstin"])):
        raise BusinessRuleError(f"A supplier with GSTIN {proposed['gstin']} was added while this request waited.")
    supplier_id = proposed["id"]
    if session.get(Supplier, supplier_id):
        supplier_id = next_reference("SUP-", list(session.scalars(select(Supplier.id))), 3)
    session.add(Supplier(
        id=supplier_id, name=proposed["name"], gstin=proposed["gstin"], pan=proposed["pan"],
        state_code=proposed["state_code"], state_name=proposed["state_name"], address=proposed["address"],
        contact_name=proposed["contact_name"], contact_phone=proposed["contact_phone"],
        contact_email=proposed["contact_email"], bank_name=proposed["bank_name"],
        bank_account_number=proposed["bank_account_number"], bank_ifsc=proposed["bank_ifsc"],
        payment_terms_days=int(proposed["payment_terms_days"]),
        contract_document=proposed.get("contract_document"), status=SupplierStatus.ACTIVE, status_reason=""))
    session.flush()
    return f"Supplier {supplier_id} ({proposed['name']}) added to the supplier master."


# ------------------------------------------------------------------------------------- update_supplier_status

def prepare_update_supplier_status(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    supplier = existing_supplier(session, values.get("supplier_id"))
    new_status = str(values.get("new_status") or "").strip().lower()
    if new_status not in set(SupplierStatus):
        raise BusinessRuleError("A supplier's status is either 'active' or 'blocked'.")
    if new_status == supplier.status:
        raise BusinessRuleError(f"{supplier.id} is already {new_status}.")
    status_reason = str(values.get("status_reason") or "").strip()
    if not status_reason:
        raise BusinessRuleError(f"Say why the supplier is being {'blocked' if new_status == 'blocked' else 'unblocked'}.")
    what = "Block" if new_status == SupplierStatus.BLOCKED else "Unblock"
    return PreparedRequest(f"{what} {supplier.name}", supplier.id,
                           {"supplier_id": supplier.id, "new_status": new_status, "status_reason": status_reason},
                           {"status": supplier.status}, [BLOCKED_RULE])


def apply_update_supplier_status(session: Session, request: ChangeRequest, decider: Actor) -> str:
    supplier = existing_supplier(session, request.proposed_values["supplier_id"])
    supplier.status = request.proposed_values["new_status"]
    supplier.status_reason = request.proposed_values["status_reason"]
    return f"{supplier.id} is now {supplier.status}."


def user_name(session: Session, user_id: int | None) -> str | None:
    user = session.get(User, user_id) if user_id else None
    return user.full_name if user else None
