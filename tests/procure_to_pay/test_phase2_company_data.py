"""The demo company's data and documents (Level 3: three roles, the AP policy and fifteen contracts).

Proves: every GSTIN is valid; tax is split the GST way; the printed documents exist, read back as
text, cite-able by rule number and repeatable byte for byte; the seed loader fills the database
once and only once; no stored invoice breaks the two rules the system re-checks itself.
"""

import hashlib
from decimal import Decimal

import pytest
from pypdf import PdfReader
from sqlalchemy import func, select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import (
    AuditEvent,
    ChangeRequest,
    ChangeRequestStatus,
    Invoice,
    PurchaseOrder,
    Supplier,
    User,
)
from procure_to_pay.formatting import format_inr
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.seed_data.gstin_numbers import gstin_problems, make_gstin
from procure_to_pay.seed_data.load_seed_data import load_everything
from procure_to_pay.seed_data.write_company_documents import SOURCES_FOLDER, write_all_documents
from procure_to_pay.services.duplicate_checks import find_possible_duplicates
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.settings import get_settings
from tests.procure_to_pay.conftest import rebuild_test_database


# ------------------------------------------------------------------ GSTIN numbers and money

def test_every_gstin_in_the_company_data_is_valid():
    for gstin in [data.COMPANY["gstin"], *(supplier["gstin"] for supplier in data.SUPPLIERS)]:
        assert gstin_problems(gstin) == [], gstin


def test_a_one_character_typo_in_a_gstin_is_caught():
    good = data.supplier("SUP-002")["gstin"]
    typo = good[:5] + ("D" if good[5] != "D" else "E") + good[6:]
    assert any("check character" in problem for problem in gstin_problems(typo))


def test_gstin_starts_with_state_code_and_contains_the_pan():
    assert make_gstin("27", "AAECA4321M").startswith("27AAECA4321M1Z")


def test_indian_number_grouping():
    assert format_inr(Decimal("540891.94")) == "₹5,40,891.94"
    assert format_inr(Decimal("27730")) == "₹27,730.00"
    assert format_inr(Decimal("12345678.5"), with_symbol=False) == "1,23,45,678.50"


def test_same_state_supplier_charges_cgst_and_sgst_other_state_igst():
    within_maharashtra = data.SCENARIOS["S7_qty_short_vs_grn"]["invoice"]  # Ironclad, Thane
    from_karnataka = data.SCENARIOS["S1_clean_match"]["invoice"]  # Brightline, Bengaluru
    assert within_maharashtra["cgst_amount"] == within_maharashtra["sgst_amount"] > 0
    assert within_maharashtra["igst_amount"] == 0
    assert from_karnataka["igst_amount"] > 0 and from_karnataka["cgst_amount"] == 0


def test_test_scenarios_keep_their_agreed_numbers():
    assert data.SCENARIOS["S1_clean_match"]["invoice"]["subtotal"] == Decimal("23500.00")
    assert data.SCENARIOS["S2_price_plus_5pct"]["invoice"]["lines"][0]["unit_price"] == Decimal("1260.00")
    assert data.SCENARIOS["S4_scanned_3_pages"]["invoice"]["total"] > Decimal("500000")  # high value


# ------------------------------------------------------------------ printed documents

EXPECTED_DOCUMENTS = {"ap-policy.pdf", *(supplier["contract_document"] for supplier in data.SUPPLIERS)}


def test_every_company_document_is_a_pdf_in_the_documents_folder():
    folder = get_settings().company_documents_folder
    assert {path.name for path in folder.glob("*.pdf")} == EXPECTED_DOCUMENTS
    assert not list(folder.glob("*.md")), "only the printed documents belong in the documents folder"


def test_printed_documents_are_up_to_date_and_repeatable(tmp_path):
    """Printing again gives byte-identical files, and they equal the ones in the repository
    (so nobody changed a policy text or a price without printing the documents again)."""
    written = write_all_documents(tmp_path)
    folder = get_settings().company_documents_folder
    for path in written:
        assert hashlib.sha256(path.read_bytes()).hexdigest() == \
            hashlib.sha256((folder / path.name).read_bytes()).hexdigest(), f"{path.name}: run write_company_documents"


@pytest.mark.parametrize("source", sorted(SOURCES_FOLDER.glob("*.md")), ids=lambda path: path.stem)
def test_every_policy_rule_heading_can_be_found_in_the_pdf(source):
    headings = [line.lstrip("#").split(" ", 1)[0] for line in source.read_text().splitlines()
                if line.startswith("## ") or line.startswith("### ")]
    reader = PdfReader(get_settings().company_documents_folder / source.with_suffix(".pdf").name)
    text = "\n".join(page.extract_text() for page in reader.pages)
    for rule_id in headings:
        assert f"\n{rule_id} " in text or text.startswith(f"{rule_id} "), rule_id
    outline_titles = [entry.title for entry in reader.outline if not isinstance(entry, list)]
    assert len(outline_titles) == sum(1 for line in source.read_text().splitlines() if line.startswith("## "))


def test_contract_price_schedule_matches_the_erp_prices():
    reader = PdfReader(get_settings().company_documents_folder / "contract-ironclad.pdf")
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert "3.1 Price schedule" in " ".join(text.split())
    for item_code, (_, _, _, _, price) in data.CATALOGUE["SUP-002"].items():
        assert f"{item_code} " in text and format_inr(price, with_symbol=False) in text


# ------------------------------------------------------------------ the seed loader

@pytest.fixture(scope="module")
def seeded_database():
    rebuild_test_database()
    assert load_everything() is True
    yield
    rebuild_test_database()  # leave an empty database for the other test files


def count(session, table) -> int:
    return session.scalar(select(func.count()).select_from(table))


def test_seed_loads_the_whole_company(seeded_database):
    with database_session() as session:
        assert count(session, User) == len(data.USERS) == 6
        assert sorted(session.scalars(select(User.role))) == ["Analyst"] * 3 + ["Manager"] + ["Procurement"] * 2
        assert count(session, Supplier) == len(data.SUPPLIERS)
        assert count(session, PurchaseOrder) == len(data.PURCHASE_ORDERS)
        assert count(session, Invoice) == len(data.INVOICE_HISTORY)
        assert session.get(Supplier, "SUP-007").status == "blocked"
        assert session.get(Supplier, "SUP-008") is None, "a supplier waiting for approval is not a supplier yet"
        assert session.get(PurchaseOrder, "PO-1011") is None, "a PO waiting for approval is not a PO yet"


def test_running_the_seed_again_changes_nothing(seeded_database):
    with database_session() as session:
        before = (count(session, Invoice), count(session, ChangeRequest))
    assert load_everything() is False
    with database_session() as session:
        assert (count(session, Invoice), count(session, ChangeRequest)) == before


def test_no_stored_invoice_breaks_the_rules_the_system_rechecks(seeded_database):
    """Approved or ready invoices are never duplicates; a ready one is never from a blocked supplier."""
    with database_session() as session:
        invoices = session.scalars(select(Invoice).where(
            Invoice.status.in_(["ready_for_approval", "approved"]))).all()
        assert invoices
        for invoice in invoices:
            originals = [match for match in find_possible_duplicates(session, InvoiceFacts.from_stored_invoice(invoice))
                         if match["status"] != "duplicate"]  # a later copy already marked duplicate points back here
            assert originals == [], invoice.invoice_number
            if invoice.status == "ready_for_approval":  # an approved one may predate the supplier's block
                assert invoice.supplier.status == "active", invoice.invoice_number


def test_every_approved_invoice_was_approved_by_the_manager(seeded_database):
    with database_session() as session:
        approved = session.scalar(select(func.count()).select_from(Invoice).where(Invoice.status == "approved"))
        lines = session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "invoice_approved", AuditEvent.actor_role == "Manager"))
        assert approved and lines == approved


def test_the_approvals_queue_has_work_for_the_manager(seeded_database):
    with database_session() as session:
        pending = session.scalars(select(ChangeRequest).where(
            ChangeRequest.status == ChangeRequestStatus.PENDING)).all()
        assert {"create_purchase_order", "create_supplier", "record_invoice"} <= {r.request_type for r in pending}
        roles = {r.request_type: r.requested_by.role for r in pending}
        assert roles["record_invoice"] == "Analyst"
        assert roles["create_purchase_order"] == roles["create_supplier"] == "Procurement"
        agent_request = next(request for request in pending if request.requested_via_channel == "agent")
        assert agent_request.run_id and agent_request.agent_name


def test_seed_citations_name_real_documents(seeded_database):
    with database_session() as session:
        for invoice in session.scalars(select(Invoice)).all():
            for citation in invoice.policy_citations:
                assert citation.split(" §")[0] in EXPECTED_DOCUMENTS, citation


# ------------------------------------------------------------------ nine busy months

def all_invoice_stories() -> list[dict]:
    return [*data.INVOICE_HISTORY, *data.WAITING_INVOICE_STORIES, *data.REJECTED_INVOICE_STORIES]


def test_the_company_is_busy():
    assert len(data.SUPPLIERS) == 15 and len(data.ITEMS) >= 110
    assert len(data.PURCHASE_ORDERS) >= 140 and len(data.GOODS_RECEIPTS) >= 130
    assert len(all_invoice_stories()) + len(data.PENDING_INVOICE_REQUESTS) >= 190


def test_every_gstin_and_pan_is_valid_and_unique():
    gstins = [supplier["gstin"] for supplier in data.SUPPLIERS]
    assert len(set(gstins)) == len(gstins) and len({supplier["pan"] for supplier in data.SUPPLIERS}) == len(gstins)
    assert all(gstin_problems(gstin) == [] and gstin[:2] == supplier["state_code"]
               for gstin, supplier in zip(gstins, data.SUPPLIERS))


def test_generated_data_is_the_same_every_time():
    from procure_to_pay.seed_data import busy_months

    reserved = {(story["invoice"]["supplier_id"], story["invoice"]["invoice_number"]) for story in data.EARLIER_INVOICES}
    first = busy_months.plan_orders(data.SUPPLIERS, data.CATALOGUE, data.ITEMS, reserved)
    second = busy_months.plan_orders(data.SUPPLIERS, data.CATALOGUE, data.ITEMS, reserved)
    assert [(order.po_number, order.lines, order.deliveries) for order in first.orders] == \
        [(order.po_number, order.lines, order.deliveries) for order in second.orders]
    assert first.showcase == second.showcase


def test_the_status_mix_is_realistic():
    finals = [story["final_status"] for story in data.INVOICE_HISTORY]
    assert finals.count("approved") / len(finals) >= 0.7
    assert {"on_hold", "duplicate", "exception"} <= set(finals)
    assert sum(story["status"] == "on_hold" and story["final_status"] == "approved" for story in data.INVOICE_HISTORY) >= 10
    assert len(data.REJECTED_INVOICE_STORIES) >= 3 and len(data.WAITING_INVOICE_STORIES) >= 3


def test_the_test_invoices_are_still_new():
    """S1 to S7 and X3 are uploaded live in the demo: nothing in the data may already match them."""
    taken = {(story["invoice"]["supplier_id"], story["invoice"]["invoice_number"]) for story in all_invoice_stories()}
    same_day_and_total = {(story["invoice"]["supplier_id"], story["invoice"]["total"], story["invoice"]["invoice_date"])
                          for story in all_invoice_stories()}  # a suspected duplicate under ap-policy.pdf §AP-6.2
    for scenario in [*data.SCENARIOS.values(), data.INJECTION_INVOICE]:
        invoice = scenario["invoice"]
        if scenario is not data.SCENARIOS["S3_duplicate_of_S1"]:
            assert (invoice["supplier_id"], invoice["invoice_number"]) not in taken, invoice["invoice_number"]
            assert (invoice["supplier_id"], invoice["total"], invoice["invoice_date"]) not in same_day_and_total


def test_the_scenario_orders_and_receipts_are_unchanged():
    assert data.purchase_order("PO-1001")[3] == [("PAP-A4-500", 50), ("PEN-BL-50", 20), ("STP-HD-01", 10)]
    receipts = {grn: (po, day, quantities) for grn, po, day, quantities in data.GOODS_RECEIPTS}
    assert receipts["GRN-5006"] == ("PO-1006", "2026-12-07", {"NUT-M8-100": 80, "WSH-M8-500": 20})
    generated_orders = [order for order in data.PURCHASE_ORDERS if order[0] in data.BUYER_OF]
    assert all(order[1] for order in generated_orders) and not {"PO-1001", "PO-1006"} & set(data.BUYER_OF)


def test_everything_happens_on_working_days_between_april_and_december():
    from procure_to_pay.seed_data.busy_months import is_working_day

    for story in all_invoice_stories():
        for moment in (story["uploaded_at"], story["sent_at"], story["decided_at"]):
            if moment is not None:
                assert is_working_day(moment.date()) and "2026-04-01" <= moment.date().isoformat() <= "2026-12-18"
                assert 9 <= moment.hour <= 19, moment
        assert story["uploaded_at"] < story["sent_at"] and (story["decided_at"] is None or story["sent_at"] < story["decided_at"])
        for follow_up in story["follow_ups"]:
            assert story["decided_at"] < follow_up["requested_at"] or follow_up["kind"] == "goods_receipt"
            assert follow_up["requested_at"] < follow_up["decided_at"]


def test_every_story_leaves_a_request_and_a_history(seeded_database):
    with database_session() as session:
        invoices = session.scalars(select(Invoice)).all()
        assert all(invoice.recorded_from_request_id and invoice.run_id for invoice in invoices)
        runs = set(session.scalars(select(AuditEvent.run_id).where(AuditEvent.event_type == "agent_step")))
        assert {invoice.run_id for invoice in invoices} <= runs
        rejected = session.scalar(select(func.count()).select_from(ChangeRequest).where(
            ChangeRequest.status == ChangeRequestStatus.REJECTED, ChangeRequest.request_type == "record_invoice"))
        assert rejected >= 3
        assert not session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.details["source"].astext == "demo history")), "no tell-tale marker in the stored history"


def test_the_four_showcase_cases_exist(seeded_database):
    expected = {"released_after_goods_arrived": "approved", "duplicate_caught": "duplicate",
                "supplier_blocked": "on_hold", "credit_note_settled": "approved"}
    with database_session() as session:
        for story, number in data.SHOWCASE.items():
            invoice = session.scalars(select(Invoice).where(Invoice.invoice_number == number)
                                      .order_by(Invoice.id.desc())).first()
            assert invoice.status == expected[story], (story, number)
    released = next(story for story in data.INVOICE_HISTORY
                    if story["invoice"]["invoice_number"] == data.SHOWCASE["released_after_goods_arrived"])
    assert [follow_up["kind"] for follow_up in released["follow_ups"]] == ["goods_receipt", "status_change"]
