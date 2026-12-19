"""Phase 2: the demo company's data, documents and the system's own invoice checks.

Proves: every GSTIN is valid; tax is split the GST way; the printed documents exist, read back as
text, cite-able by rule number and repeatable byte for byte; the seed loader fills the database
once and only once, with every stored invoice's status agreeing with what the policy demands.
"""

import hashlib
from decimal import Decimal

import pytest
from pypdf import PdfReader
from sqlalchemy import func, select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import (
    ChangeRequest,
    ChangeRequestStatus,
    Invoice,
    InvoiceApproval,
    PurchaseOrder,
    Supplier,
    User,
)
from procure_to_pay.formatting import format_inr
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.seed_data.gstin_numbers import gstin_problems, make_gstin
from procure_to_pay.seed_data.load_seed_data import load_everything
from procure_to_pay.seed_data.write_company_documents import SOURCES_FOLDER, write_all_documents
from procure_to_pay.services.invoice_checks import routing_the_policy_demands, run_invoice_checks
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

EXPECTED_DOCUMENTS = {"ap-policy.pdf", "procurement-policy.pdf", "supplier-master-data-policy.pdf",
                      "gst-invoice-compliance-guide.pdf", *(supplier["contract_document"] for supplier in data.SUPPLIERS)}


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
        assert count(session, User) == len(data.USERS)
        assert count(session, Supplier) == len(data.SUPPLIERS)
        assert count(session, PurchaseOrder) == len(data.PURCHASE_ORDERS)
        assert count(session, Invoice) == len(data.INVOICE_HISTORY)
        assert session.get(Supplier, "SUP-007").status == "blocked"
        assert session.get(Supplier, "SUP-008") is None, "a supplier waiting for approval is not a supplier yet"
        assert session.get(PurchaseOrder, "PO-1011") is None, "a PO waiting for approval is not a PO yet"


def test_running_the_seed_again_changes_nothing(seeded_database):
    with database_session() as session:
        before = (count(session, Invoice), count(session, ChangeRequest), count(session, InvoiceApproval))
    assert load_everything() is False
    with database_session() as session:
        assert (count(session, Invoice), count(session, ChangeRequest), count(session, InvoiceApproval)) == before


def test_every_open_invoice_has_the_status_the_policy_demands(seeded_database):
    """The stored status of every invoice still being worked on agrees with the system's own checks."""
    with database_session() as session:
        open_invoices = session.scalars(select(Invoice).where(
            Invoice.status.in_(["ready_for_approval", "on_hold", "exception", "duplicate"]))).all()
        assert open_invoices
        for invoice in open_invoices:
            checks = run_invoice_checks(session, InvoiceFacts.from_stored_invoice(invoice))
            status, rule = routing_the_policy_demands(checks)
            assert status == invoice.status, f"{invoice.invoice_number}: {status} ({rule})"


def test_high_value_invoice_waits_for_its_second_manager(seeded_database):
    with database_session() as session:
        invoice = session.scalar(select(Invoice).where(Invoice.invoice_number == "GFP-INV-3290"))
        assert invoice.total_amount > Decimal("500000") and invoice.status == "ready_for_approval"
        approvals = session.scalars(select(InvoiceApproval).where(InvoiceApproval.invoice_id == invoice.id)).all()
        assert [approval.approval_step for approval in approvals] == [1]


def test_the_approvals_queue_has_work_for_every_approver(seeded_database):
    with database_session() as session:
        pending = session.scalars(select(ChangeRequest).where(
            ChangeRequest.status == ChangeRequestStatus.PENDING)).all()
        kinds = {request.request_type for request in pending}
        assert {"change_supplier_bank_account", "create_purchase_order", "create_supplier",
                "record_invoice"} <= kinds
        bank_change = next(request for request in pending if request.request_type == "change_supplier_bank_account")
        assert {"called_by", "phone_number", "called_at"} <= set(bank_change.proposed_values["verification"])
        agent_request = next(request for request in pending if request.requested_via_channel == "agent")
        assert agent_request.run_id and agent_request.agent_name


def test_seed_citations_name_real_documents(seeded_database):
    with database_session() as session:
        for invoice in session.scalars(select(Invoice)).all():
            for citation in invoice.policy_citations:
                assert citation.split(" §")[0] in EXPECTED_DOCUMENTS, citation


# ------------------------------------------------------------------ the system's own checks on the test invoices

@pytest.mark.parametrize("name", [name for name in data.SCENARIOS if name != "S3_duplicate_of_S1"])
def test_erp_checks_route_each_scenario_as_expected(seeded_database, name):
    """Before an agent sends them, the system's own checks agree with the expected outcome."""
    with database_session() as session:
        facts = InvoiceFacts.from_values(data.SCENARIOS[name]["invoice"])
        status, _ = routing_the_policy_demands(run_invoice_checks(session, facts))
        assert status == data.SCENARIOS[name]["expect"]
