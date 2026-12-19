"""document_ingestion.py - read the company's PDF documents into the search index.

For each PDF in data/company_documents/:
  1. read its text (pypdf) and drop what repeats on every page (letterhead, footer, page numbers);
  2. cut it into sections at the numbered headings - policy rules like "AP-4.1  Price tolerance" and
     contract clauses like "3.1  Price schedule" - so every search hit can be cited exactly;
  3. store each section with its embedding (its meaning as numbers).

Safe to run again: a document whose content has not changed is skipped, and a changed one replaces
its old sections, so nothing is ever stored twice.
"""

import hashlib
import logging
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from sqlalchemy import select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import CompanyDocument, DocumentChunk
from procure_to_pay.documents.text_embedding import embed_passages
from procure_to_pay.settings import get_settings

logger = logging.getLogger("procure_to_pay.documents")

POLICY_HEADING = re.compile(r"^((?:AP|PR|SM|GST)-\d+(?:\.\d+)?)\s{2,}(.+)$")  # AP-4.1  Price tolerance
CONTRACT_CLAUSE = re.compile(r"^(\d+)\.\s{2,}([A-Z][A-Z ,&-]+)$")  # 3.  PRICES
CONTRACT_SUB_CLAUSE = re.compile(r"^(\d+\.\d+)\s{2,}(.+)$")  # 3.1  Price schedule
PAGE_NUMBER = re.compile(r"^Page \d+ of \d+$")


@dataclass
class Section:
    section_id: str  # AP-4.1, 3.1, or "front" for the text before the first heading
    heading_path: str  # "AP-4 Three-way match > AP-4.1 Price tolerance"
    text: str


def read_pdf_text(path: Path) -> tuple[str, list[str]]:
    """The document's title (from the PDF's properties) and its lines without page furniture."""
    reader = PdfReader(path)
    pages = [page.extract_text().splitlines() for page in reader.pages]
    repeated = Counter(line for lines in pages for line in set(lines))
    furniture = {line for line, count in repeated.items() if len(pages) > 1 and count == len(pages)}
    lines = [line.rstrip() for page_lines in pages for line in page_lines
             if line.strip() and line not in furniture and not PAGE_NUMBER.match(line.strip())]
    title = (reader.metadata.title if reader.metadata and reader.metadata.title else path.stem).strip()
    return title, lines


def split_into_sections(lines: list[str], document_type: str) -> list[Section]:
    sections, current_id, current_heading, top_heading, body = [], "front", "Introduction", "", []

    def finish():
        text = "\n".join(body).strip()
        if text:
            path = current_heading if not top_heading or top_heading == current_heading \
                else f"{top_heading} > {current_heading}"
            sections.append(Section(current_id, path, text))
        body.clear()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("IN WITNESS WHEREOF"):
            finish()
            current_id, current_heading, top_heading = "signatures", "Signatures", ""
            body.append(stripped)
            continue
        if document_type == "policy" and (match := POLICY_HEADING.match(stripped)):
            finish()
            current_id, current_heading = match.group(1), f"{match.group(1)} {match.group(2).strip()}"
            if "." not in match.group(1):
                top_heading = current_heading
            continue
        if document_type == "contract" and (match := CONTRACT_CLAUSE.match(stripped)):
            finish()
            current_id, current_heading = match.group(1), f"{match.group(1)}. {match.group(2).title()}"
            top_heading = current_heading
            continue
        if document_type == "contract" and (match := CONTRACT_SUB_CLAUSE.match(stripped)):
            finish()
            current_id, current_heading = match.group(1), f"{match.group(1)} {match.group(2).strip()}"
            continue
        body.append(stripped)
    finish()
    return sections


def content_hash(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def ingest_document(session, path: Path) -> str:
    """Returns 'unchanged', 'added' or 'updated'."""
    file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    existing = session.scalar(select(CompanyDocument).where(CompanyDocument.file_name == path.name))
    if existing and existing.content_hash == file_hash:
        return "unchanged"
    document_type = "contract" if path.name.startswith("contract-") else "policy"
    title, lines = read_pdf_text(path)
    sections = split_into_sections(lines, document_type)
    vectors = embed_passages([f"{section.heading_path}\n{section.text}" for section in sections])
    if existing:
        session.delete(existing)
        session.flush()
    document = CompanyDocument(file_name=path.name, title=title, document_type=document_type,
                               content_hash=file_hash, full_text="\n".join(lines))
    document.chunks = [DocumentChunk(position=position, section_id=section.section_id,
                                     heading_path=section.heading_path, chunk_text=section.text,
                                     content_hash=content_hash(path.name, section.section_id, section.text),
                                     embedding=vector)
                       for position, (section, vector) in enumerate(zip(sections, vectors))]
    session.add(document)
    session.flush()
    return "updated" if existing else "added"


def ingest_all_documents(folder: Path | None = None) -> dict[str, str]:
    folder = folder or get_settings().company_documents_folder
    results = {}
    with database_session() as session:
        for path in sorted(folder.glob("*.pdf")):
            results[path.name] = ingest_document(session, path)
    changed = {name: outcome for name, outcome in results.items() if outcome != "unchanged"}
    logger.info("company documents indexed: %d files, %d new or changed", len(results), len(changed))
    return results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for name, outcome in ingest_all_documents().items():
        print(f"{outcome:9} {name}")
