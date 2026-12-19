"""document_search.py - find the policy rule or contract clause that answers a question, with a citation.

  search_documents      the sections closest in meaning to a question, each cited "file §section";
                        weak matches are dropped rather than shown as if they were relevant
  get_document_section  the exact text of a known section, for quoting (e.g. ap-policy.pdf §AP-4.1)
  get_contract_price    the agreed unit price of an item, quoted from the supplier's contract §3.1
  list_documents        what can be searched
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import CompanyDocument, DocumentChunk, Supplier
from procure_to_pay.documents.text_embedding import embed_question
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.settings import get_settings

WEAKEST_RELEVANT_MATCH = 0.45  # cosine distance: 0 = same meaning; above this a section is not relevant
MAXIMUM_RESULTS = 8


def citation(chunk: DocumentChunk) -> str:
    return f"{chunk.document.file_name} §{chunk.section_id}"


def section_result(chunk: DocumentChunk, distance: float | None = None) -> dict:
    result = {"citation": citation(chunk), "file_name": chunk.document.file_name, "document_title": chunk.document.title,
              "section_id": chunk.section_id, "heading": chunk.heading_path, "text": chunk.chunk_text}
    if distance is not None:
        result["relevance"] = round(1 - float(distance), 3)  # 1 = same meaning
    return result


def list_documents(session: Session, actor: Actor) -> list[dict]:
    require(actor, Permission.VIEW_RECORDS)
    return [{"file_name": document.file_name, "title": document.title, "document_type": document.document_type,
             "sections": len(document.chunks)}
            for document in session.scalars(select(CompanyDocument).order_by(CompanyDocument.file_name))]


def search_documents(session: Session, actor: Actor, question: str, file_name: str | None = None,
                     limit: int = 4) -> list[dict]:
    require(actor, Permission.VIEW_RECORDS)
    if not (question or "").strip():
        raise BusinessRuleError("Type what you are looking for, e.g. 'price tolerance' or 'bank account change'.")
    distance = DocumentChunk.embedding.cosine_distance(embed_question(question.strip()))
    query = select(DocumentChunk, distance.label("distance")).join(CompanyDocument)
    if file_name:
        query = query.where(CompanyDocument.file_name == file_name.strip())
    rows = session.execute(query.order_by(distance).limit(max(1, min(int(limit), MAXIMUM_RESULTS))))
    return [section_result(chunk, found_distance) for chunk, found_distance in rows
            if found_distance <= WEAKEST_RELEVANT_MATCH]


def get_document_section(session: Session, actor: Actor, file_name: str, section_id: str) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    chunk = session.scalar(select(DocumentChunk).join(CompanyDocument).where(
        CompanyDocument.file_name == (file_name or "").strip(), DocumentChunk.section_id == (section_id or "").strip()))
    if chunk is None:
        raise NotFound(f"There is no section {section_id} in {file_name}.")
    return section_result(chunk)


def get_contract_price(session: Session, actor: Actor, supplier_id: str, item_code: str) -> dict:
    """Quote the agreed price straight from the contract's price schedule (clause 3.1)."""
    require(actor, Permission.VIEW_RECORDS)
    supplier = session.get(Supplier, (supplier_id or "").strip().upper())
    if supplier is None or not supplier.contract_document:
        raise NotFound(f"There is no supplier contract for '{supplier_id}'.")
    schedule = get_document_section(session, actor, supplier.contract_document, "3.1")
    code = (item_code or "").strip().upper()
    for row in schedule["text"].splitlines():
        match = re.match(rf"^{re.escape(code)}\s+(.+?)\s+(\S+)\s+(\d{{4,8}})\s+(\d+(?:\.\d+)?)%\s+([\d,]+\.\d{{2}})$",
                         row.strip())
        if match:
            return {"citation": schedule["citation"], "supplier_id": supplier.id, "item_code": code,
                    "description": match.group(1), "unit": match.group(2), "hsn_code": match.group(3),
                    "gst_rate_percent": match.group(4), "agreed_unit_price": match.group(5).replace(",", ""),
                    "quote": row.strip()}
    raise BusinessRuleError(f"Item {code} is not in the price schedule of {supplier.contract_document}.")


def document_file_path(session: Session, actor: Actor, file_name: str):
    """The PDF itself, for viewing or downloading (only files that are in the index)."""
    require(actor, Permission.VIEW_RECORDS)
    known = session.scalar(select(CompanyDocument.file_name).where(CompanyDocument.file_name == (file_name or "")))
    if known is None:
        raise NotFound(f"There is no company document '{file_name}'.")
    return get_settings().company_documents_folder / known
