"""The rules engine (Level 3). Three roles: Procurement asks for supplier, order and goods-receipt
changes; Analysts ask for invoice changes; a Manager on the agent page decides. Seven kinds of request; a Manager's approval of a READY invoice approves it for payment (AC5); the system checks
duplicates and blocked suppliers again at the moment of approval.

Every test works on the demo company and its changes are undone afterwards (see conftest.py).
"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from procure_to_pay.database.tables import (
    AuditEvent,
    ChangeRequestType,
    Channel,
    Invoice,
    PurchaseOrder,
    Role,
    Supplier,
)
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services import change_requests, invoices, purchase_orders
from procure_to_pay.services.access_control import PERMISSIONS
from procure_to_pay.services.change_requests import REQUEST_HANDLERS
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from tests.procure_to_pay.conftest import ANALYST, MANAGER, PROCUREMENT, SECOND_ANALYST, acting


def invoice_called(session, invoice_number: str) -> Invoice:
    return session.scalar(select(Invoice).where(Invoice.invoice_number == invoice_number))


def ask(session, employee_code, request_type, values, reason="test", channel=Channel.MCP, agent_name=None):
    return change_requests.submit_request(session, acting(session, employee_code, channel, agent_name), request_type,
                                          values, reason=reason)


def approve(session, request, employee_code=MANAGER, note=""):
    return change_requests.decide_request(session, acting(session, employee_code), request.id, approve=True, note=note)


def s1_invoice(routing_status="ready_for_approval") -> dict:
    return {"invoice": data.SCENARIOS["S1_clean_match"]["invoice"], "routing_status": routing_status}


# --------------------------------------------------------------------------- the permission table

EXPECTED = {  # the approved Level 3 design, cell by cell
    Role.PROCUREMENT: {"view records and documents", "ask for supplier, purchase order and goods receipt changes",
                       "view the audit log"},
    Role.ANALYST: {"view records and documents", "ask for invoice changes", "view the audit log"},
    Role.MANAGER: {"view records and documents", "approve or reject requests", "view the audit log"},
}


@pytest.mark.parametrize("role", list(Role))
def test_permission_table_is_exactly_the_approved_design(role):
    assert {permission.value for permission in PERMISSIONS[role]} == EXPECTED[role]


def test_there_are_exactly_seven_kinds_of_request():
    assert set(REQUEST_HANDLERS) == set(ChangeRequestType) == {
        "create_supplier", "update_supplier_status", "create_purchase_order", "update_purchase_order_status",
        "record_goods_receipt", "record_invoice", "update_invoice_status"}


@pytest.mark.parametrize("request_type", list(ChangeRequestType))
def test_a_manager_never_asks_for_changes(session, request_type):
    with pytest.raises(NotAllowed, match="Managers approve"):
        ask(session, MANAGER, request_type, {})


INVOICE_TYPES = {"record_invoice", "update_invoice_status"}


@pytest.mark.parametrize("request_type", sorted(set(ChangeRequestType) - INVOICE_TYPES))
def test_an_analyst_cannot_ask_for_supplier_order_or_goods_changes(session, request_type):
    with pytest.raises(NotAllowed, match="Procurement"):
        ask(session, ANALYST, request_type, {})


@pytest.mark.parametrize("request_type", sorted(INVOICE_TYPES))
def test_procurement_cannot_ask_for_invoice_changes(session, request_type):
    """Segregation of duties: whoever orders the goods never books the invoice (ap-policy.pdf §AP-2.3)."""
    with pytest.raises(NotAllowed, match="Analyst"):
        ask(session, PROCUREMENT, request_type, {})


def test_procurement_can_never_approve(session):
    request = ask(session, ANALYST, "record_invoice", s1_invoice())
    with pytest.raises(NotAllowed, match="Only a Manager"):
        approve(session, request, PROCUREMENT)


def test_the_same_rules_apply_through_mcp_and_the_agent(session):
    """Acting as Ravi through an AI agent gives Ravi's rights: no more, no less."""
    with pytest.raises(NotAllowed):
        ask(session, MANAGER, "record_invoice", s1_invoice(), channel=Channel.AGENT, agent_name="supervisor")


# --------------------------------------------------------------------------- deciding: a Manager on the agent page

def test_an_analyst_can_never_approve(session):
    request = ask(session, ANALYST, "record_invoice", s1_invoice())
    with pytest.raises(NotAllowed, match="Only a Manager"):
        approve(session, request, SECOND_ANALYST)
    assert invoice_called(session, "BOS-INV-2041") is None


@pytest.mark.parametrize("channel", [Channel.MCP, Channel.AGENT])
def test_no_program_can_approve_even_acting_as_the_manager(session, channel):
    request = ask(session, ANALYST, "record_invoice", s1_invoice())
    manager_via_program = acting(session, MANAGER, channel, "claude-code")
    with pytest.raises(NotAllowed, match="person on the agent page"):
        change_requests.decide_request(session, manager_via_program, request.id, approve=True)


def test_the_person_who_asked_can_never_decide(session):
    request = ask(session, ANALYST, "record_invoice", s1_invoice())
    request.requested_by_user_id = acting(session, MANAGER).user_id  # as if the Manager had asked
    with pytest.raises(NotAllowed, match="maker-checker"):
        approve(session, request)


def test_rejecting_needs_a_reason_and_changes_nothing(session):
    request = ask(session, ANALYST, "record_invoice", s1_invoice())
    with pytest.raises(BusinessRuleError, match="why"):
        change_requests.decide_request(session, acting(session, MANAGER), request.id, approve=False)
    change_requests.decide_request(session, acting(session, MANAGER), request.id, approve=False,
                                   note="Wrong PO quoted")
    assert request.status == "rejected" and invoice_called(session, "BOS-INV-2041") is None


def test_waiting_for_me_is_the_managers_queue_only(session):
    ravi = change_requests.list_requests(session, acting(session, MANAGER), waiting_for_me=True)
    asha = change_requests.list_requests(session, acting(session, ANALYST), waiting_for_me=True)
    assert {"create_supplier", "create_purchase_order", "record_invoice"} <= \
        {item["request_type"] for item in ravi["results"]}
    assert asha["total"] == 0
    assert change_requests.list_requests(session, acting(session, PROCUREMENT), waiting_for_me=True)["total"] == 0


# --------------------------------------------------------------------------- AC5: approving an invoice

def test_manager_approval_of_a_ready_invoice_approves_it_with_an_audit_line(session):
    request = ask(session, ANALYST, "record_invoice", s1_invoice(), channel=Channel.AGENT, agent_name="supervisor")
    approve(session, request)
    recorded = invoice_called(session, "BOS-INV-2041")
    assert recorded.status == "approved" and recorded.recorded_via_channel == Channel.AGENT
    assert "ap-policy.pdf §AP-2.2" in recorded.policy_citations
    line = session.scalars(select(AuditEvent).where(AuditEvent.event_type == "invoice_approved")
                           .order_by(AuditEvent.id.desc())).first()
    assert (line.actor_employee_code, line.actor_role, line.channel, line.target_reference) == \
        ("EMP-104", "Manager", "page", "BOS-INV-2041")
    assert "APPROVED" in request.result_summary


def test_an_invoice_on_hold_is_recorded_on_hold_not_approved(session):
    approve(session, ask(session, ANALYST, "record_invoice",
                         {"invoice": data.SCENARIOS["S2_price_plus_5pct"]["invoice"], "routing_status": "on_hold"}))
    assert invoice_called(session, data.SCENARIOS["S2_price_plus_5pct"]["invoice"]["invoice_number"]).status == "on_hold"


@pytest.mark.parametrize("status", ["approved", "rejected", "paid"])
def test_nobody_can_propose_an_invoice_as_already_approved(session, status):
    with pytest.raises(BusinessRuleError, match="routing status"):
        ask(session, ANALYST, "record_invoice", s1_invoice(status))


# --------------------------------------------------------------------------- re-checks: duplicates and blocked suppliers

def test_same_invoice_twice_cannot_be_ready_for_approval(session):
    approve(session, ask(session, ANALYST, "record_invoice", s1_invoice()))
    with pytest.raises(BusinessRuleError, match="DUPLICATE"):
        ask(session, ANALYST, "record_invoice", s1_invoice())  # S3: the very same invoice again
    approve(session, ask(session, ANALYST, "record_invoice", s1_invoice("duplicate")))
    statuses = [invoice.status for invoice in session.scalars(
        select(Invoice).where(Invoice.invoice_number == "BOS-INV-2041").order_by(Invoice.id))]
    assert statuses == ["approved", "duplicate"]


def test_the_same_invoice_waiting_twice_is_caught_before_anyone_approves(session):
    ask(session, ANALYST, "record_invoice", s1_invoice())
    with pytest.raises(BusinessRuleError, match="DUPLICATE"):
        ask(session, SECOND_ANALYST, "record_invoice", s1_invoice())


def test_recheck_on_approval_catches_a_supplier_blocked_while_the_request_waited(session):
    request = ask(session, ANALYST, "record_invoice", s1_invoice())
    session.get(Supplier, "SUP-001").status = "blocked"
    approve(session, request)
    recorded = invoice_called(session, "BOS-INV-2041")
    assert recorded.status == "on_hold" and "Re-checked on approval" in recorded.status_reason
    assert "ap-policy.pdf §AP-7.8" in recorded.policy_citations
    assert not session.scalars(select(AuditEvent).where(AuditEvent.event_type == "invoice_approved",
                                                        AuditEvent.target_reference == "BOS-INV-2041")).first()


def test_an_invoice_from_a_blocked_supplier_cannot_be_proposed_ready(session):
    session.get(Supplier, "SUP-001").status = "blocked"
    with pytest.raises(BusinessRuleError, match="blocked"):
        ask(session, ANALYST, "record_invoice", s1_invoice())


# --------------------------------------------------------------------------- update_invoice_status

def test_releasing_an_on_hold_invoice_approves_it(session):
    invoice = invoice_called(session, "ICP-INV-7702")
    assert invoice.status == "on_hold"
    request = ask(session, SECOND_ANALYST, "update_invoice_status",
                  {"invoice_id": invoice.id, "new_status": "ready_for_approval"},
                  reason="Credit note CN-118 received for the price difference.")
    approve(session, request)
    assert invoice.status == "approved" and "CN-118" in invoice.status_reason


def test_a_status_change_needs_a_reason_and_a_routing_status(session):
    invoice_id = invoice_called(session, "ICP-INV-7702").id
    with pytest.raises(BusinessRuleError, match="why"):
        ask(session, ANALYST, "update_invoice_status", {"invoice_id": invoice_id, "new_status": "exception"}, reason="")
    with pytest.raises(BusinessRuleError, match="must be one of"):
        ask(session, ANALYST, "update_invoice_status", {"invoice_id": invoice_id, "new_status": "approved"})


def test_an_approved_invoice_can_no_longer_change(session):
    approved = session.scalars(select(Invoice).where(Invoice.status == "approved")).first()
    with pytest.raises(BusinessRuleError, match="no longer"):
        ask(session, ANALYST, "update_invoice_status", {"invoice_id": approved.id, "new_status": "on_hold"})


# --------------------------------------------------------------------------- suppliers

def test_new_supplier_exists_only_after_approval(session):
    pending = change_requests.list_requests(session, acting(session, MANAGER), request_type="create_supplier",
                                            status="pending")["results"][0]
    assert session.get(Supplier, pending["target_reference"]) is None
    change_requests.decide_request(session, acting(session, MANAGER), pending["request_id"], approve=True)
    assert session.get(Supplier, pending["target_reference"]).status == "active"


def test_new_supplier_whose_gstin_does_not_hold_its_pan_is_refused(session):
    values = {**data.PENDING_NEW_SUPPLIER, "pan": "AAAAA0000A"}
    with pytest.raises(BusinessRuleError, match="PAN inside the GSTIN"):
        ask(session, PROCUREMENT, "create_supplier", {"supplier": values})


def test_blocking_a_supplier_needs_a_reason_and_takes_effect_on_approval(session):
    with pytest.raises(BusinessRuleError, match="why"):
        ask(session, PROCUREMENT, "update_supplier_status", {"supplier_id": "SUP-002", "new_status": "blocked"})
    request = ask(session, PROCUREMENT, "update_supplier_status",
                  {"supplier_id": "SUP-002", "new_status": "blocked", "status_reason": "Quality failure, NCR-77"})
    assert session.get(Supplier, "SUP-002").status == "active"
    approve(session, request)
    assert session.get(Supplier, "SUP-002").status == "blocked"
    with pytest.raises(BusinessRuleError, match="already blocked"):
        ask(session, PROCUREMENT, "update_supplier_status",
            {"supplier_id": "SUP-002", "new_status": "blocked", "status_reason": "again"})


# --------------------------------------------------------------------------- purchase orders and goods receipts

def test_purchase_order_only_at_contract_price_and_only_for_active_suppliers(session):
    with pytest.raises(BusinessRuleError, match="contract price"):
        ask(session, PROCUREMENT, "create_purchase_order",
            {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10, "unit_price": "1300"}]})
    with pytest.raises(BusinessRuleError, match="blocked"):
        ask(session, PROCUREMENT, "create_purchase_order",
            {"supplier_id": "SUP-007", "lines": [{"item_code": next(iter(data.CATALOGUE["SUP-007"])), "quantity": 1}]})
    request = ask(session, PROCUREMENT, "create_purchase_order",
                  {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10}]})
    assert request.target_reference == "PO-1012"  # PO-1011 is already waiting
    approve(session, request)
    purchase_order = session.get(PurchaseOrder, "PO-1012")
    assert purchase_order.status == "open" and purchase_order.lines[0].unit_price == Decimal("1200.00")
    assert purchase_order.approved_by_user_id == acting(session, MANAGER).user_id


def test_received_goods_mean_close_not_cancel(session):
    with pytest.raises(BusinessRuleError, match="close it instead"):
        ask(session, PROCUREMENT, "update_purchase_order_status", {"po_number": "PO-1006", "new_status": "cancelled"},
            reason="not needed")
    with pytest.raises(BusinessRuleError, match="'closed' or 'cancelled'"):
        ask(session, PROCUREMENT, "update_purchase_order_status", {"po_number": "PO-1006", "new_status": "open"})
    approve(session, ask(session, PROCUREMENT, "update_purchase_order_status",
                         {"po_number": "PO-1006", "new_status": "closed"},
                         reason="Supplier cannot deliver the last 20 nuts"))
    purchase_order = session.get(PurchaseOrder, "PO-1006")
    assert purchase_order.status == "closed" and "last 20 nuts" in purchase_order.notes


def test_goods_receipt_can_never_exceed_what_was_ordered(session):
    with pytest.raises(BusinessRuleError, match="only 100 were ordered"):
        ask(session, PROCUREMENT, "record_goods_receipt",
            {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": 30}]})
    request = ask(session, PROCUREMENT, "record_goods_receipt",
                  {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": 20}]})
    result = approve(session, request).result_summary
    assert result.startswith("GRN-") and "PO-1006" in result
    details = purchase_orders.get_purchase_order(session, acting(session, ANALYST), "PO-1006")
    assert next(line for line in details["lines"] if line["item_code"] == "NUT-M8-100")["received"] == "100"


def test_look_ups_return_pages_of_at_most_fifty(session):
    result = invoices.search_invoices(session, acting(session, ANALYST), limit=500)
    assert result["limit"] == 50 and result["total"] == len(data.INVOICE_HISTORY)
