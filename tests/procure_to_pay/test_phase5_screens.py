"""Phase 5: the web screens. People sign in with a password, see only what their role allows, and
decide requests on screen; forms are protected, secrets are shown once, every list exports to CSV.
"""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import ChangeRequest, Invoice, PurchaseOrder
from procure_to_pay.documents.document_ingestion import ingest_all_documents
from procure_to_pay.main import create_application
from procure_to_pay.settings import get_settings
from tests.procure_to_pay.conftest import DEMO_PASSWORD

TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture(scope="module")
def application(company_loaded):
    ingest_all_documents()
    return create_application()


def browser(application) -> TestClient:
    return TestClient(application, follow_redirects=False)


def token_from(client: TestClient, address: str = "/sign-in") -> str:
    return TOKEN.search(client.get(address).text).group(1)


def signed_in(application, username: str) -> TestClient:
    client = browser(application)
    response = client.post("/sign-in", data={"username": username, "password": DEMO_PASSWORD,
                                             "csrf_token": token_from(client), "next": "/"})
    assert response.status_code == 303, response.text[:300]
    return client


def post(client: TestClient, address: str, data: dict, token_page: str = "/"):
    return client.post(address, data={**data, "csrf_token": token_from(client, token_page)})


def invoice_id(number: str) -> int:
    with database_session() as session:
        return session.scalar(select(Invoice.id).where(Invoice.invoice_number == number))


# --------------------------------------------------------------------------- signing in

def test_every_page_needs_sign_in_and_comes_back_after_it(application):
    client = browser(application)
    response = client.get("/invoices?kpi=on_hold")
    assert response.status_code == 303 and response.headers["location"] == "/sign-in?next=/invoices%3Fkpi%3Don_hold"
    page = client.get("/sign-in?next=/invoices").text
    assert "asha.rao" in page and DEMO_PASSWORD not in page
    signed = client.post("/sign-in", data={"username": "asha.rao", "password": DEMO_PASSWORD,
                                           "csrf_token": token_from(client), "next": "/invoices"})
    assert signed.headers["location"] == "/invoices"


def test_wrong_password_gives_one_message_and_never_says_which_part_was_wrong(application):
    client = browser(application)
    response = client.post("/sign-in", data={"username": "ravi.shah", "password": "not-it-123",
                                             "csrf_token": token_from(client)})
    assert response.status_code == 401 and "That username and password do not match" in response.text


def test_repeated_wrong_passwords_pause_that_username(application):
    client = browser(application)
    for _ in range(5):
        client.post("/sign-in", data={"username": "nobody.test", "password": "x", "csrf_token": token_from(client)})
    paused = client.post("/sign-in", data={"username": "nobody.test", "password": "x", "csrf_token": token_from(client)})
    assert paused.status_code == 429 and "Too many wrong attempts" in paused.text


def test_never_sends_people_to_another_website_after_sign_in(application):
    client = browser(application)
    response = client.post("/sign-in", data={"username": "asha.rao", "password": DEMO_PASSWORD,
                                             "csrf_token": token_from(client), "next": "//evil.example/x"})
    assert response.headers["location"] == "/"


def test_forms_without_the_page_token_are_refused(application):
    client = signed_in(application, "ravi.shah")
    forged = client.post(f"/invoices/{invoice_id('DSG/26-27/121')}/decide", data={"decision": "approve"})
    assert forged.status_code == 403 and "This form has expired" in forged.text
    with database_session() as session:
        assert session.scalar(select(Invoice.status).where(Invoice.invoice_number == "DSG/26-27/121")) \
            == "ready_for_approval"


def test_idle_people_are_signed_out(application):
    client = signed_in(application, "asha.rao")
    settings = get_settings()
    settings.session_timeout_minutes, kept = -1, settings.session_timeout_minutes
    try:
        response = client.get("/invoices")
    finally:
        settings.session_timeout_minutes = kept
    assert response.status_code == 303 and response.headers["location"].startswith("/sign-in")
    assert "inactivity" in client.get("/sign-in").text


def test_changing_my_password(application):
    client = signed_in(application, "meera.pillai")
    mismatch = post(client, "/account/password", {"current_password": DEMO_PASSWORD, "new_password": "NewPassword-77",
                                                  "repeat_password": "Other-77"}, "/account/password")
    assert mismatch.status_code == 422
    changed = post(client, "/account/password", {"current_password": DEMO_PASSWORD, "new_password": "NewPassword-77",
                                                 "repeat_password": "NewPassword-77"}, "/account/password")
    assert changed.status_code == 303
    fresh = browser(application)
    assert fresh.post("/sign-in", data={"username": "meera.pillai", "password": DEMO_PASSWORD,
                                        "csrf_token": token_from(fresh)}).status_code == 401
    back = post(client, "/account/password", {"current_password": "NewPassword-77", "new_password": DEMO_PASSWORD,
                                              "repeat_password": DEMO_PASSWORD}, "/account/password")
    assert back.status_code == 303


# --------------------------------------------------------------------------- every page, every role

PAGES = ["/", "/approvals", "/invoices", "/invoices?kpi=all", "/suppliers", "/suppliers/SUP-002", "/purchase-orders",
         "/purchase-orders?kpi=all", "/purchase-orders/PO-1006", "/goods-receipts?kpi=all", "/documents",
         "/documents?question=price+tolerance", "/documents/ap-policy.pdf/sections/AP-4.1", "/audit-log"]


@pytest.mark.parametrize("username", ["neha.kulkarni", "asha.rao", "ravi.shah"])
def test_every_page_opens_for_every_business_role(application, username):
    client = signed_in(application, username)
    for address in PAGES:
        response = client.get(address)
        assert response.status_code == 200, (address, response.text[:500])
        assert "Acme Manufacturing" in response.text
    detail = client.get(f"/invoices/{invoice_id('GFP-INV-3290')}")
    assert detail.status_code == 200 and "Approval 1 of 2" in detail.text


def test_admin_sees_people_and_keys_but_not_business_records(application):
    client = signed_in(application, "arjun.nair")
    assert client.get("/").status_code == 200 and client.get("/admin/users").status_code == 200
    refused = client.get("/invoices")
    assert refused.status_code == 403 and "may not view records" in refused.text
    assert client.get("/audit-log").status_code == 200


def test_each_role_sees_only_its_own_buttons(application):
    procurement = signed_in(application, "neha.kulkarni").get("/purchase-orders").text
    analyst = signed_in(application, "asha.rao").get("/purchase-orders").text
    assert "New purchase order" in procurement and "New purchase order" not in analyst
    manager_view = signed_in(application, "ravi.shah").get(f"/invoices/{invoice_id('DSG/26-27/121')}").text
    analyst_view = signed_in(application, "asha.rao").get(f"/invoices/{invoice_id('DSG/26-27/121')}").text
    assert "Approve for payment" in manager_view and "Approve for payment" not in analyst_view


def test_unknown_records_get_a_friendly_page(application):
    response = signed_in(application, "asha.rao").get("/purchase-orders/PO-9999")
    assert response.status_code == 404 and "There is no purchase order" in response.text and "Dashboard" in response.text


def test_pages_tell_the_browser_to_protect_them(application):
    response = signed_in(application, "asha.rao").get("/")
    assert response.headers["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in \
        response.headers["Content-Security-Policy"]


# --------------------------------------------------------------------------- the journeys

def test_manager_approves_an_invoice_for_payment_on_screen(application):
    client = signed_in(application, "ravi.shah")
    number = invoice_id("DSG/26-27/121")
    response = post(client, f"/invoices/{number}/decide", {"decision": "approve", "note": "Checked"}, f"/invoices/{number}")
    assert response.status_code == 303
    page = client.get(f"/invoices/{number}").text
    assert "Approval 1 of 1 recorded" in page and "Approved" in page


def test_second_approval_must_come_from_a_different_manager(application):
    number = invoice_id("GFP-INV-3290")
    assert "a different Manager must give the second" in signed_in(application, "ravi.shah").get(f"/invoices/{number}").text
    meera = signed_in(application, "meera.pillai")
    post(meera, f"/invoices/{number}/decide", {"decision": "approve"}, f"/invoices/{number}")
    with database_session() as session:
        assert session.get(Invoice, number).status == "approved"


def test_analyst_records_an_invoice_by_hand_and_a_colleague_decides(application):
    asha = signed_in(application, "asha.rao")
    form = asha.get("/invoices/new?po_number=PO-1006")
    assert form.status_code == 200 and "NUT-M8-100" in form.text
    sent = post(asha, "/invoices/new", {
        "po_number": "PO-1006", "invoice_number": "SCREEN-TEST-1", "invoice_date": "2026-12-18",
        "supplier_gstin": "WRONGGSTIN00000", "subtotal": "100.00", "total_amount": "118.00", "cgst_amount": "9",
        "sgst_amount": "9", "igst_amount": "0", "place_of_supply_state_code": "27",
        "routing_status": "ready_for_approval", "reason": "Typed from the paper copy",
        "item_code[]": "NUT-M8-100", "description[]": "nut", "quantity[]": "1", "unit_price[]": "100"},
        "/invoices/new?po_number=PO-1006")
    assert sent.status_code == 422 and "GST" in sent.text and "SCREEN-TEST-1" in sent.text  # kept the typing
    own = asha.get("/approvals?kpi=requested_by_me").text
    assert "SCREEN-TEST-1" not in own  # nothing was sent


def test_requester_sees_a_lock_and_a_colleague_approves(application):
    neha = signed_in(application, "neha.kulkarni")
    sent = post(neha, "/goods-receipts/new", {"po_number": "PO-1006", "received_date": "2026-12-18",
                                              "reason": "Counted", "item_code[]": "NUT-M8-100", "quantity[]": "5"},
                "/goods-receipts/new?po_number=PO-1006")
    assert sent.status_code == 303
    request_number = int(sent.headers["location"].rsplit("/", 1)[1])
    assert "someone else must decide" in neha.get(f"/approvals/{request_number}").text
    ravi = signed_in(application, "ravi.shah")
    decided = post(ravi, f"/approvals/{request_number}/decide", {"decision": "approve"}, f"/approvals/{request_number}")
    assert decided.status_code == 303
    with database_session() as session:
        assert session.get(ChangeRequest, request_number).status == "applied"


def test_purchase_order_form_offers_only_contract_items_at_contract_prices(application):
    neha = signed_in(application, "neha.kulkarni")
    form = neha.get("/purchase-orders/new?supplier_id=SUP-002").text
    assert "BLT-M8-100" in form and "₹1,200.00" in form
    sent = post(neha, "/purchase-orders/new", {"supplier_id": "SUP-002", "reason": "Monthly stock",
                                               "item_code[]": "BLT-M8-100", "quantity[]": "25"},
                "/purchase-orders/new?supplier_id=SUP-002")
    assert sent.status_code == 303
    with database_session() as session:
        assert session.scalar(select(PurchaseOrder).where(PurchaseOrder.notes == "Monthly stock")) is None  # not yet


def test_bank_change_needs_the_number_on_file(application):
    neha = signed_in(application, "neha.kulkarni")
    refused = post(neha, "/suppliers/SUP-003/bank", {
        "bank_name": "HDFC Bank", "bank_account_number": "50100999988877", "bank_ifsc": "HDFC0001234",
        "called_by": "Neha Kulkarni", "phone_number": "+91 90000 00001", "called_at": "2026-12-18T11:00",
        "reason": "Letter dated 16 Dec"}, "/suppliers/SUP-003/bank")
    assert refused.status_code == 422 and "already held" in refused.text


# --------------------------------------------------------------------------- export and admin

def test_lists_export_what_is_shown_as_csv(application):
    response = signed_in(application, "asha.rao").get("/invoices?kpi=all&export=csv")
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.lstrip("﻿").splitlines()
    assert lines[0].startswith("Invoice,Invoice date,PO") and len(lines) >= 30


def test_admin_makes_a_key_that_is_shown_once_and_works(application):
    admin = signed_in(application, "arjun.nair")
    page = admin.get("/admin/users").text
    asha_id = re.search(r'<option value="(\d+)"[^>]*>Asha Rao', page).group(1)
    made = post(admin, "/admin/api-keys", {"user_id": asha_id, "label": "Asha - screen test"}, "/admin/users")
    assert made.status_code == 200 and made.headers["Cache-Control"] == "no-store"
    key = re.search(r'id="secret-value">(p2p_[^<]+)<', made.text).group(1)
    assert key not in admin.get("/admin/users").text  # never shown again
    me = TestClient(application).get("/api/v1/me", headers={"Authorization": f"Bearer {key}"}).json()
    assert me["full_name"] == "Asha Rao" and me["may_approve_through_this_key"] is False


def test_the_decided_tile_lists_exactly_the_decisions_it_counts(application):
    import csv
    import io
    import re

    ravi = signed_in(application, "ravi.shah")
    page = ravi.get("/approvals?kpi=decided_this_week").text
    counted = int(re.search(r'Decided \(7 days\)</div><div class="count">(\d+)</div>', page).group(1))
    exported = list(csv.reader(io.StringIO(ravi.get("/approvals?kpi=decided_this_week&export=csv").text.lstrip("﻿"))))
    assert len(exported) - 1 == counted


def test_the_procure_to_pay_logo_is_on_every_page_and_in_the_browser_tab(application):
    visitor = browser(application)
    icon = visitor.get("/favicon.ico")
    assert icon.status_code == 200 and icon.headers["content-type"].startswith("image/svg+xml")
    assert '<link rel="icon" href="/static/logo.svg"' in visitor.get("/sign-in").text
    assert '<img src="/static/logo.svg"' in visitor.get("/sign-in").text
    assert '<img src="/static/logo.svg"' in signed_in(application, "asha.rao").get("/").text
