"""suppliers.py - the supplier master: looking suppliers up, and the three kinds of change to it.

  create_supplier               a new supplier (supplier-master-data-policy.pdf §SM-2)
  update_supplier               name, address, contact, payment terms, or blocking (§SM-3, §SM-6)
  change_supplier_bank_account  a new bank account, only after a call-back on the number already
                                held in the supplier master (§SM-4) - the most common invoice fraud
"""

import re
from datetime import datetime, timedelta, timezone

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
from procure_to_pay.seed_data.gstin_numbers import PAN_PATTERN, STATE_NAMES, gstin_problems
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
from procure_to_pay.settings import today

POLICY = "supplier-master-data-policy.pdf"
IFSC_PATTERN = r"^[A-Z]{4}0[A-Z0-9]{6}$"  # bank branch code: 4 letters, a zero, 6 letters or digits
RECENT_BANK_CHANGE_DAYS = 30  # §SM-4.4: flag the supplier's invoices for 30 days after a bank change
UPDATABLE_FIELDS = {"name", "address", "contact_name", "contact_phone", "contact_email", "payment_terms_days",
                    "status", "status_reason", "contract_document"}


def digits(text: str | None) -> str:
    return re.sub(r"\D", "", text or "")


# ------------------------------------------------------------------------------------- look-ups

def bank_changed_recently(supplier: Supplier) -> bool:
    if supplier.bank_details_changed_at is None:
        return False
    return supplier.bank_details_changed_at.date() >= today() - timedelta(days=RECENT_BANK_CHANGE_DAYS)


def supplier_summary(supplier: Supplier) -> dict:
    return {"supplier_id": supplier.id, "name": supplier.name, "gstin": supplier.gstin,
            "state": f"{supplier.state_name} ({supplier.state_code})", "status": supplier.status,
            "status_reason": supplier.status_reason, "payment_terms_days": supplier.payment_terms_days,
            "bank_changed_recently": bank_changed_recently(supplier)}


def supplier_details(session: Session, supplier: Supplier) -> dict:
    items = session.scalars(select(Item).where(Item.supplier_id == supplier.id).order_by(Item.item_code))
    open_orders = session.scalar(select(func.count()).select_from(PurchaseOrder).where(
        PurchaseOrder.supplier_id == supplier.id, PurchaseOrder.status == PurchaseOrderStatus.OPEN))
    return {
        **supplier_summary(supplier), "pan": supplier.pan, "address": supplier.address,
        "contact": {"name": supplier.contact_name, "phone": supplier.contact_phone, "email": supplier.contact_email},
        "bank": {"bank_name": supplier.bank_name, "account_number": supplier.bank_account_number,
                 "ifsc": supplier.bank_ifsc, "verified_at": supplier.bank_details_verified_at,
                 "changed_at": supplier.bank_details_changed_at},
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
    problems = gstin_problems(gstin)
    if problems:
        raise BusinessRuleError(f"GSTIN {gstin}: {'; '.join(problems)} ({POLICY} §SM-2.2).")
    if not re.fullmatch(PAN_PATTERN, pan):
        raise BusinessRuleError(f"PAN {pan} is not in the right format, e.g. AABCB4721K.")
    if gstin[2:12] != pan:
        raise BusinessRuleError(f"The PAN inside the GSTIN ({gstin[2:12]}) is not the supplier's PAN {pan} "
                                f"({POLICY} §SM-2.2).")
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
    return PreparedRequest(f"New supplier: {name}", supplier_id, {"supplier": proposed},
                           policy_citations=[f"{POLICY} §SM-2.1", f"{POLICY} §SM-2.2", f"{POLICY} §SM-2.3"])


def apply_create_supplier(session: Session, request: ChangeRequest, decider: Actor) -> str:
    proposed = request.proposed_values["supplier"]
    check_gstin_and_pan(proposed["gstin"], proposed["pan"])
    if session.scalar(select(Supplier).where(Supplier.gstin == proposed["gstin"])):
        raise BusinessRuleError(f"A supplier with GSTIN {proposed['gstin']} was added while this request waited.")
    supplier_id = proposed["id"]
    if session.get(Supplier, supplier_id):
        supplier_id = next_reference("SUP-", list(session.scalars(select(Supplier.id))), 3)
    verified = datetime.now(timezone.utc)
    session.add(Supplier(
        id=supplier_id, name=proposed["name"], gstin=proposed["gstin"], pan=proposed["pan"],
        state_code=proposed["state_code"], state_name=proposed["state_name"], address=proposed["address"],
        contact_name=proposed["contact_name"], contact_phone=proposed["contact_phone"],
        contact_email=proposed["contact_email"], bank_name=proposed["bank_name"],
        bank_account_number=proposed["bank_account_number"], bank_ifsc=proposed["bank_ifsc"],
        bank_details_verified_at=verified, payment_terms_days=int(proposed["payment_terms_days"]),
        contract_document=proposed.get("contract_document"), status=SupplierStatus.ACTIVE, status_reason=""))
    session.flush()
    return f"Supplier {supplier_id} ({proposed['name']}) added to the supplier master."


# ------------------------------------------------------------------------------------- update_supplier

def prepare_update_supplier(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    supplier = existing_supplier(session, values.get("supplier_id"))
    changes = dict(values.get("changes") or {})
    unknown = set(changes) - UPDATABLE_FIELDS
    if unknown:
        raise BusinessRuleError(f"These details cannot be changed this way: {', '.join(sorted(unknown))}. "
                                "Bank details need a bank change request; the GSTIN never changes.")
    changes = {key: value for key, value in changes.items() if str(value) != str(getattr(supplier, key))}
    if not changes:
        raise BusinessRuleError("Nothing would change: the new values are the same as the current ones.")
    if "status" in changes:
        if changes["status"] not in set(SupplierStatus):
            raise BusinessRuleError("A supplier's status is either 'active' or 'blocked'.")
        if not str(changes.get("status_reason") or "").strip():
            raise BusinessRuleError(f"Say why the supplier is being {'blocked' if changes['status'] == 'blocked' else 'unblocked'} "
                                    f"({POLICY} §SM-6.1).")
    if "payment_terms_days" in changes:
        changes["payment_terms_days"] = int(to_decimal(changes["payment_terms_days"], "payment terms"))
    previous = {key: getattr(supplier, key) for key in changes}
    what = "Block" if changes.get("status") == SupplierStatus.BLOCKED else \
        "Unblock" if changes.get("status") == SupplierStatus.ACTIVE else "Update"
    citations = [f"{POLICY} §SM-3.1"] + ([f"{POLICY} §SM-6.1", f"{POLICY} §SM-6.3"] if "status" in changes else [])
    return PreparedRequest(f"{what} {supplier.name}: {', '.join(field.replace('_', ' ') for field in changes)}",
                           supplier.id, {"supplier_id": supplier.id, "changes": changes},
                           {"changes": previous}, citations)


def apply_update_supplier(session: Session, request: ChangeRequest, decider: Actor) -> str:
    supplier = existing_supplier(session, request.proposed_values["supplier_id"])
    for key, value in request.proposed_values["changes"].items():
        setattr(supplier, key, value)
    return f"{supplier.id} updated: {', '.join(request.proposed_values['changes'])}."


# ------------------------------------------------------------------------------------- bank account change

def prepare_bank_change(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    supplier = existing_supplier(session, values.get("supplier_id"))
    bank_name = required_text(values, "bank_name", "new bank name")
    account_number = digits(required_text(values, "bank_account_number", "new bank account number"))
    ifsc = required_text(values, "bank_ifsc", "new IFSC").upper()
    check_bank_details(account_number, ifsc)
    if account_number == supplier.bank_account_number and ifsc == supplier.bank_ifsc:
        raise BusinessRuleError("This is already the supplier's bank account.")
    verification = dict(values.get("verification") or {})
    missing = [label for key, label in (("called_by", "who made the call-back"), ("phone_number", "the number called"),
                                        ("called_at", "when the call was made"))
               if not str(verification.get(key) or "").strip()]
    if missing:
        raise BusinessRuleError(f"A bank change needs the call-back details: {', '.join(missing)} "
                                f"({POLICY} §SM-4.2).")
    if digits(verification["phone_number"])[-10:] != digits(supplier.contact_phone)[-10:]:
        raise BusinessRuleError(f"The call-back must be made to the number already held in the supplier master "
                                f"({supplier.contact_phone}), never to a number given in the change letter "
                                f"({POLICY} §SM-4.1).")
    try:
        called_at = datetime.fromisoformat(str(verification["called_at"]))
    except ValueError:
        raise BusinessRuleError("'called_at' must be a date and time like 2026-12-18T16:20:00+05:30.") from None
    if called_at.date() > today():
        raise BusinessRuleError("The call-back cannot be in the future.")
    if any(request.target_reference == supplier.id
           for request in pending_requests(session, ChangeRequestType.CHANGE_SUPPLIER_BANK_ACCOUNT)):
        raise BusinessRuleError(f"A bank change for {supplier.id} is already waiting for approval.")
    proposed = {"supplier_id": supplier.id, "bank_name": bank_name, "bank_account_number": account_number,
                "bank_ifsc": ifsc, "verification": {**verification, "called_at": called_at.isoformat()}}
    previous = {"bank_name": supplier.bank_name, "bank_account_number": supplier.bank_account_number,
                "bank_ifsc": supplier.bank_ifsc}
    return PreparedRequest(f"{supplier.name}: new bank account", supplier.id, proposed, previous,
                           [f"{POLICY} §SM-4.1", f"{POLICY} §SM-4.2", f"{POLICY} §SM-4.3"])


def apply_bank_change(session: Session, request: ChangeRequest, decider: Actor) -> str:
    proposed = request.proposed_values
    supplier = existing_supplier(session, proposed["supplier_id"])
    supplier.bank_name = proposed["bank_name"]
    supplier.bank_account_number = proposed["bank_account_number"]
    supplier.bank_ifsc = proposed["bank_ifsc"]
    supplier.bank_details_verified_at = datetime.fromisoformat(proposed["verification"]["called_at"])
    supplier.bank_details_changed_at = datetime.now(timezone.utc)
    return f"{supplier.id} bank account changed; its invoices are flagged for {RECENT_BANK_CHANGE_DAYS} days (§SM-4.4)."


def user_name(session: Session, user_id: int | None) -> str | None:
    user = session.get(User, user_id) if user_id else None
    return user.full_name if user else None
