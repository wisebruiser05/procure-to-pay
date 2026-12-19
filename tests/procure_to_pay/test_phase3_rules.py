"""Phase 3: the rules engine. Who may do what, maker-checker, people-only approvals, the two-Manager
rule, bank-change call-backs, purchase orders, goods receipts, invoices and their re-checks.

Every test works on the demo company and its changes are undone afterwards (see conftest.py).
"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from procure_to_pay.database.tables import (
    Channel,
    Invoice,
    PurchaseOrder,
    Role,
    Supplier,
)
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services import change_requests, invoice_approvals, invoices, purchase_orders, suppliers
from procure_to_pay.services.access_control import PERMISSIONS
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from tests.procure_to_pay.conftest import acting


def invoice_called(session, invoice_number: str) -> Invoice:
    return session.scalar(select(Invoice).where(Invoice.invoice_number == invoice_number))


def ask(session, username, request_type, values, reason="test", channel=Channel.SCREEN, agent_name=None):
    return change_requests.submit_request(session, acting(session, username, channel, agent_name), request_type,
                                          values, reason=reason)


def approve(session, username, request, note=""):
    return change_requests.decide_request(session, acting(session, username), request.id, approve=True, note=note)


# --------------------------------------------------------------------------- the permission table

EXPECTED = {  # the approved design's table, cell by cell
    Role.PROCUREMENT: {"view records and documents", "request supplier changes",
                       "request purchase orders and goods receipts", "view the audit log"},
    Role.ANALYST: {"view records and documents", "request invoice recording and status changes",
                   "approve or reject requests", "view the audit log"},
    Role.MANAGER: {"view records and documents", "approve or reject requests", "approve invoices for payment",
                   "view the audit log"},
    Role.ADMIN: {"manage users and API keys", "view the audit log"},
}


@pytest.mark.parametrize("role", list(Role))
def test_permission_table_is_exactly_the_approved_design(role):
    assert {permission.value for permission in PERMISSIONS[role]} == EXPECTED[role]


def test_admin_manages_accounts_but_cannot_see_business_records(session):
    with pytest.raises(NotAllowed, match="may not view records"):
        suppliers.search_suppliers(session, acting(session, "arjun.nair"))


@pytest.mark.parametrize("username, request_type", [
    ("neha.kulkarni", "record_invoice"), ("asha.rao", "create_purchase_order"), ("ravi.shah", "create_supplier"),
    ("arjun.nair", "record_goods_receipt"), ("ravi.shah", "record_invoice")])
def test_each_role_can_only_ask_for_its_own_kind_of_change(session, username, request_type):
    with pytest.raises(NotAllowed):
        ask(session, username, request_type, {})


def test_the_same_rules_apply_through_mcp(session):
    """A program using Neha's key has Neha's rights: no more, no less."""
    with pytest.raises(NotAllowed):
        ask(session, "neha.kulkarni", "record_invoice", {}, channel=Channel.MCP, agent_name="claude-code")


# --------------------------------------------------------------------------- maker-checker and people-only approvals

def s1_invoice() -> dict:
    return {"invoice": data.SCENARIOS["S1_clean_match"]["invoice"], "routing_status": "ready_for_approval"}


def test_requester_can_never_approve_their_own_request_even_via_their_agent(session):
    request = ask(session, "asha.rao", "record_invoice", s1_invoice(), channel=Channel.AGENT, agent_name="intake")
    assert request.requested_via_channel == Channel.AGENT and request.agent_name == "intake"
    with pytest.raises(NotAllowed, match="maker-checker"):
        approve(session, "asha.rao", request)
    approve(session, "vikram.joshi", request)
    recorded = invoice_called(session, "BOS-INV-2041")
    assert recorded.status == "ready_for_approval" and recorded.recorded_via_channel == Channel.AGENT


def test_no_api_key_can_approve_anything(session):
    request = ask(session, "asha.rao", "record_invoice", s1_invoice())
    manager_via_mcp = acting(session, "ravi.shah", Channel.MCP, "claude-code")
    with pytest.raises(NotAllowed, match="person signed in"):
        change_requests.decide_request(session, manager_via_mcp, request.id, approve=True)
    with pytest.raises(NotAllowed, match="person signed in"):
        invoice_approvals.approve_invoice(session, manager_via_mcp, invoice_called(session, "DSG/26-27/121").id)


def test_supplier_and_order_changes_need_a_manager_not_an_analyst(session):
    request = ask(session, "neha.kulkarni", "create_purchase_order",
                  {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10}]})
    with pytest.raises(NotAllowed, match="Manager"):
        approve(session, "asha.rao", request)


def test_rejecting_needs_a_reason_and_changes_nothing(session):
    request = ask(session, "asha.rao", "record_invoice", s1_invoice())
    with pytest.raises(BusinessRuleError, match="why"):
        change_requests.decide_request(session, acting(session, "vikram.joshi"), request.id, approve=False)
    change_requests.decide_request(session, acting(session, "vikram.joshi"), request.id, approve=False,
                                   note="Wrong PO quoted")
    assert request.status == "rejected" and invoice_called(session, "BOS-INV-2041") is None


def test_waiting_for_me_shows_only_what_i_may_decide(session):
    ravi = change_requests.list_requests(session, acting(session, "ravi.shah"), waiting_for_me=True)
    asha = change_requests.list_requests(session, acting(session, "asha.rao"), waiting_for_me=True)
    assert {item["request_type"] for item in ravi["results"]} >= {"change_supplier_bank_account", "create_supplier",
                                                                   "create_purchase_order"}
    assert {item["target_reference"] for item in asha["results"]} == {"ICP-INV-7740"}  # not her own BOS-INV-2160


# --------------------------------------------------------------------------- invoices: duplicates and re-checks

def test_same_invoice_twice_cannot_be_ready_for_approval(session):
    approve(session, "vikram.joshi", ask(session, "asha.rao", "record_invoice", s1_invoice()))
    with pytest.raises(BusinessRuleError, match="duplicate"):
        ask(session, "asha.rao", "record_invoice", s1_invoice())  # S3: the very same invoice again
    request = ask(session, "asha.rao", "record_invoice", {**s1_invoice(), "routing_status": "duplicate"})
    approve(session, "vikram.joshi", request)
    statuses = [invoice.status for invoice in session.scalars(
        select(Invoice).where(Invoice.invoice_number == "BOS-INV-2041").order_by(Invoice.id))]
    assert statuses == ["ready_for_approval", "duplicate"]


def test_recheck_on_approval_catches_a_supplier_blocked_while_the_request_waited(session):
    request = ask(session, "asha.rao", "record_invoice", s1_invoice())
    session.get(Supplier, "SUP-001").status = "blocked"
    approve(session, "vikram.joshi", request)
    recorded = invoice_called(session, "BOS-INV-2041")
    assert recorded.status == "on_hold" and "Re-checked on approval" in recorded.status_reason


def test_price_difference_is_shown_but_left_to_people(session):
    request = ask(session, "asha.rao", "record_invoice",
                  {"invoice": data.SCENARIOS["S2_price_plus_5pct"]["invoice"], "routing_status": "on_hold"})
    match_card = next(card for card in request.proposed_values["check_results"] if card["key"] == "three_way_match")
    assert not match_card["passed"] and "+5.00%" in match_card["problems"][0]


def test_invoice_status_can_never_be_set_to_approved_by_request(session):
    with pytest.raises(BusinessRuleError, match="Only a Manager"):
        ask(session, "asha.rao", "update_invoice_status",
            {"invoice_id": invoice_called(session, "PPT-0442").id, "new_status": "approved"})


def test_on_hold_invoice_can_be_released_by_a_checked_request(session):
    invoice = invoice_called(session, "ICP-INV-7702")
    request = ask(session, "vikram.joshi", "update_invoice_status",
                  {"invoice_id": invoice.id, "new_status": "ready_for_approval"},
                  reason="Credit note CN-118 received for the price difference.")
    approve(session, "asha.rao", request)
    assert invoice.status == "ready_for_approval" and "CN-118" in invoice.status_reason


# --------------------------------------------------------------------------- paying invoices: Managers, two for high value

def test_high_value_invoice_needs_two_different_managers(session):
    invoice = invoice_called(session, "GFP-INV-3290")  # INR 6,49,826.00, Ravi gave approval 1 of 2
    with pytest.raises(NotAllowed, match="different Manager"):
        invoice_approvals.approve_invoice(session, acting(session, "ravi.shah"), invoice.id)
    result = invoice_approvals.approve_invoice(session, acting(session, "meera.pillai"), invoice.id)
    assert result["approval"] == "2 of 2" and invoice.status == "approved"


def test_normal_invoice_needs_one_manager_and_never_an_analyst(session):
    invoice = invoice_called(session, "DSG/26-27/121")
    with pytest.raises(NotAllowed):
        invoice_approvals.approve_invoice(session, acting(session, "asha.rao"), invoice.id)
    assert invoice_approvals.approve_invoice(session, acting(session, "ravi.shah"), invoice.id)["approval"] == "1 of 1"


def test_only_ready_invoices_can_be_approved(session):
    with pytest.raises(BusinessRuleError, match="only an invoice"):
        invoice_approvals.approve_invoice(session, acting(session, "ravi.shah"), invoice_called(session, "PPT-0442").id)


def test_status_of_a_half_approved_invoice_cannot_be_changed(session):
    with pytest.raises(BusinessRuleError, match="approval 1 of 2"):
        ask(session, "asha.rao", "update_invoice_status",
            {"invoice_id": invoice_called(session, "GFP-INV-3290").id, "new_status": "on_hold"})


# --------------------------------------------------------------------------- bank account changes

def bank_change(phone: str, **changes) -> dict:
    values = {"supplier_id": "SUP-002", "bank_name": "State Bank of India, Thane",
              "bank_account_number": "38012345678", "bank_ifsc": "SBIN0001234",
              "verification": {"called_by": "Neha Kulkarni", "phone_number": phone,
                               "called_at": "2026-12-18T15:00:00+05:30", "notes": "Confirmed with Rohit Bansal"}}
    values.update(changes)
    return values


def test_bank_change_needs_a_call_back_on_the_number_already_held(session):
    with pytest.raises(BusinessRuleError, match="already held"):
        ask(session, "neha.kulkarni", "change_supplier_bank_account", bank_change("+91 90000 00000"))
    with pytest.raises(BusinessRuleError, match="call-back details"):
        ask(session, "neha.kulkarni", "change_supplier_bank_account", bank_change("", verification={}))
    request = ask(session, "neha.kulkarni", "change_supplier_bank_account", bank_change("+91 99001 44556"))
    approve(session, "meera.pillai", request)
    supplier = session.get(Supplier, "SUP-002")
    assert supplier.bank_account_number == "38012345678" and suppliers.bank_changed_recently(supplier)


def test_seeded_voltway_bank_change_can_be_approved_and_blocks_a_second_one(session):
    with pytest.raises(BusinessRuleError, match="already waiting"):
        ask(session, "neha.kulkarni", "change_supplier_bank_account",
            bank_change(data.supplier("SUP-004")["contact_phone"], supplier_id="SUP-004"))
    pending = change_requests.list_requests(session, acting(session, "meera.pillai"), waiting_for_me=True,
                                            request_type="change_supplier_bank_account")["results"][0]
    change_requests.decide_request(session, acting(session, "meera.pillai"), pending["request_id"], approve=True)
    assert session.get(Supplier, "SUP-004").bank_account_number == data.PENDING_BANK_CHANGE["new_bank_account_number"]


# --------------------------------------------------------------------------- suppliers, purchase orders, goods receipts

def test_new_supplier_exists_only_after_approval(session):
    pending = change_requests.list_requests(session, acting(session, "ravi.shah"), request_type="create_supplier",
                                            status="pending")["results"][0]
    assert session.get(Supplier, pending["target_reference"]) is None
    change_requests.decide_request(session, acting(session, "ravi.shah"), pending["request_id"], approve=True)
    assert session.get(Supplier, pending["target_reference"]).status == "active"


def test_new_supplier_with_a_mistyped_gstin_is_refused(session):
    values = {**data.PENDING_NEW_SUPPLIER, "gstin": data.PENDING_NEW_SUPPLIER["gstin"][:-1] + "0"}
    with pytest.raises(BusinessRuleError, match="GSTIN"):
        ask(session, "neha.kulkarni", "create_supplier", {"supplier": values})


def test_purchase_order_only_at_contract_price_and_only_for_active_suppliers(session):
    with pytest.raises(BusinessRuleError, match="contract price"):
        ask(session, "neha.kulkarni", "create_purchase_order",
            {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10, "unit_price": "1300"}]})
    with pytest.raises(BusinessRuleError, match="blocked"):
        ask(session, "neha.kulkarni", "create_purchase_order",
            {"supplier_id": "SUP-007", "lines": [{"item_code": next(iter(data.CATALOGUE["SUP-007"])), "quantity": 1}]})
    request = ask(session, "neha.kulkarni", "create_purchase_order",
                  {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10}]})
    assert request.target_reference == "PO-1012"  # PO-1011 is already waiting
    approve(session, "ravi.shah", request)
    purchase_order = session.get(PurchaseOrder, "PO-1012")
    assert purchase_order.status == "open" and purchase_order.lines[0].unit_price == Decimal("1200.00")
    assert purchase_order.approved_by_user_id == acting(session, "ravi.shah").user_id


def test_received_goods_mean_close_not_cancel(session):
    with pytest.raises(BusinessRuleError, match="close it instead"):
        ask(session, "neha.kulkarni", "cancel_purchase_order", {"po_number": "PO-1006", "reason": "not needed"})
    approve(session, "ravi.shah", ask(session, "neha.kulkarni", "close_purchase_order",
                                      {"po_number": "PO-1006", "reason": "Supplier cannot deliver the last 20 nuts"}))
    assert session.get(PurchaseOrder, "PO-1006").status == "closed"


def test_goods_receipt_can_never_exceed_what_was_ordered(session):
    with pytest.raises(BusinessRuleError, match="only 100 were ordered"):
        ask(session, "neha.kulkarni", "record_goods_receipt",
            {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": 30}]})
    request = ask(session, "neha.kulkarni", "record_goods_receipt",
                  {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": 20}]})
    result = approve(session, "meera.pillai", request).result_summary
    assert result.startswith("GRN-") and "PO-1006" in result
    details = purchase_orders.get_purchase_order(session, acting(session, "asha.rao"), "PO-1006")
    assert next(line for line in details["lines"] if line["item_code"] == "NUT-M8-100")["received"] == "100"


def test_look_ups_return_pages_of_at_most_fifty(session):
    result = invoices.search_invoices(session, acting(session, "asha.rao"), limit=500)
    assert result["limit"] == 50 and result["total"] == len(data.INVOICE_HISTORY)


def test_decided_in_the_last_seven_days_lists_exactly_what_the_tile_counts(session):
    from datetime import datetime, timedelta, timezone

    from procure_to_pay.services import dashboard_figures

    ravi = acting(session, "ravi.shah")
    everything_decided = [item for item in change_requests.list_requests(session, ravi, limit=50)["results"]
                          if item["status"] != "pending"]
    assert any(datetime.fromisoformat(str(item["decided_at"])) < datetime.now(timezone.utc) - timedelta(days=7)
               for item in everything_decided), "the demo data should hold older decisions too"
    recent = change_requests.list_requests(session, ravi, decided_within_days=7, limit=50)
    assert recent["total"] == dashboard_figures.request_figures(session, ravi)["decided_this_week"]
    assert all(item["status"] != "pending" for item in recent["results"])


def gst_check_of(session, scenario: str, **changes):
    from procure_to_pay.services.invoice_checks import run_invoice_checks
    from procure_to_pay.services.invoice_facts import InvoiceFacts

    invoice = {**data.SCENARIOS[scenario]["invoice"], **changes}
    return next(check for check in run_invoice_checks(session, InvoiceFacts.from_values(invoice)) if check.key == "gst")


def test_gst_type_must_match_where_the_supplier_is(session):
    same_state = data.SCENARIOS["S2_price_plus_5pct"]["invoice"]  # Ironclad, Maharashtra: CGST + SGST
    assert gst_check_of(session, "S2_price_plus_5pct").passed
    charged_as_igst = gst_check_of(session, "S2_price_plus_5pct", cgst_amount=Decimal(0), sgst_amount=Decimal(0),
                                   igst_amount=Decimal(same_state["cgst_amount"]) + Decimal(same_state["sgst_amount"]))
    assert not charged_as_igst.passed and any("GST-3.1" in problem for problem in charged_as_igst.problems)

    other_state = data.SCENARIOS["S1_clean_match"]["invoice"]  # supplier in Karnataka: IGST
    assert gst_check_of(session, "S1_clean_match").passed
    half = Decimal(other_state["igst_amount"]) / 2
    charged_as_cgst = gst_check_of(session, "S1_clean_match", igst_amount=Decimal(0), cgst_amount=half, sgst_amount=half)
    assert not charged_as_cgst.passed and any("GST-3.2" in problem for problem in charged_as_cgst.problems)


def test_a_recent_bank_change_is_flagged_for_thirty_days(session):
    from datetime import datetime, time, timedelta

    from procure_to_pay.settings import INDIA, today

    supplier = session.get(Supplier, "SUP-002")
    supplier.bank_details_changed_at = datetime.combine(today() - timedelta(days=30), time(12), INDIA)
    assert suppliers.bank_changed_recently(supplier)
    supplier.bank_details_changed_at = datetime.combine(today() - timedelta(days=31), time(12), INDIA)
    assert not suppliers.bank_changed_recently(supplier)
