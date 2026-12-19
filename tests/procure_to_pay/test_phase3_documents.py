"""Phase 3: the company's PDF documents are searchable, and every answer comes with a citation."""

import pytest

from procure_to_pay.documents import document_search
from procure_to_pay.documents.document_ingestion import ingest_all_documents
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from tests.procure_to_pay.conftest import acting


@pytest.fixture(scope="module")
def documents_indexed(company_loaded):
    first = ingest_all_documents()
    assert set(first.values()) == {"added"} and len(first) == 11
    return first


@pytest.fixture
def analyst(session, documents_indexed):
    return acting(session, "asha.rao")


def test_indexing_again_changes_nothing(documents_indexed):
    assert set(ingest_all_documents().values()) == {"unchanged"}


def test_every_policy_rule_is_its_own_citable_section(session, analyst):
    section = document_search.get_document_section(session, analyst, "ap-policy.pdf", "AP-4.1")
    assert section["citation"] == "ap-policy.pdf §AP-4.1"
    assert "2% (two percent)" in section["text"] and section["heading"] == "AP-4 Three-way match > AP-4.1 Price tolerance"


@pytest.mark.parametrize("question, expected_citation", [
    ("How far may the invoice unit price differ from the purchase order price?", "ap-policy.pdf §AP-4.1"),
    ("What must be done before changing a supplier's bank account?", "supplier-master-data-policy.pdf §SM-4.1"),
    ("Which tax applies when the supplier is in another state?", "gst-invoice-compliance-guide.pdf §GST-3.2"),
    ("Who must approve an invoice above five lakh rupees?", "ap-policy.pdf §AP-7.6"),
])
def test_questions_find_the_right_rule(session, analyst, question, expected_citation):
    citations = [hit["citation"] for hit in document_search.search_documents(session, analyst, question)]
    assert expected_citation in citations[:3], citations


def test_search_can_stay_inside_one_document(session, analyst):
    hits = document_search.search_documents(session, analyst, "payment terms", file_name="contract-voltway.pdf")
    assert hits and {hit["file_name"] for hit in hits} == {"contract-voltway.pdf"}


def test_contract_price_is_quoted_from_the_signed_contract(session, analyst):
    price = document_search.get_contract_price(session, analyst, "SUP-002", "blt-m8-100")
    assert price["agreed_unit_price"] == "1200.00" and price["citation"] == "contract-ironclad.pdf §3.1"
    assert price["quote"].startswith("BLT-M8-100")


def test_empty_questions_and_unknown_sections_get_a_clear_answer(session, analyst):
    with pytest.raises(BusinessRuleError, match="Type what you are looking for"):
        document_search.search_documents(session, analyst, "   ")
    with pytest.raises(BusinessRuleError, match="no section"):
        document_search.get_document_section(session, analyst, "ap-policy.pdf", "AP-99")


def test_admin_cannot_read_business_documents(session, documents_indexed):
    with pytest.raises(NotAllowed):
        document_search.search_documents(session, acting(session, "arjun.nair"), "price tolerance")
