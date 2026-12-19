"""The demo company's data and documents (Level 3: two roles, the AP policy and seven contracts).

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
