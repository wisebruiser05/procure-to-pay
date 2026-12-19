"""write_company_documents.py - print the company's documents as real-looking PDF files.

  Policy     (1)  the AP policy, written as text in seed_data/document_sources/ap-policy.md, printed with
                  the company letterhead, a document control table, revision history, contents, numbered
                  rules and an approval block.
  Contracts  (7)  one supply agreement per supplier, built from company_data.py, so the agreed prices
                  in the contract are exactly the prices on the purchase orders and test invoices.

The PDFs go into data/company_documents/. That folder is what the system reads, searches and cites
("ap-policy.pdf §AP-4.1", "contract-ironclad.pdf §3.1"). Output is byte-for-byte repeatable, so
printing again without a change gives identical files (and the search index sees nothing new).

Run after changing a policy text or a price:   python -m procure_to_pay.seed_data.write_company_documents
"""

from datetime import date
from pathlib import Path

from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents
from xml.sax.saxutils import escape

from procure_to_pay.formatting import format_inr
from procure_to_pay.seed_data.company_data import CATALOGUE, COMPANY, RECEIVING_LOCATIONS, SUPPLIERS
from procure_to_pay.settings import get_settings

rl_config.invariant = 1  # no creation time or random id inside the file: same input, same bytes

SOURCES_FOLDER = Path(__file__).parent / "document_sources"
PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 20 * mm
TEXT_WIDTH = PAGE_WIDTH - 2 * MARGIN

NAVY = colors.HexColor("#14213d")
TEAL = colors.HexColor("#0f9d8a")
GREY_TEXT = colors.HexColor("#5b6475")
RULE_GREY = colors.HexColor("#d5dbe5")
ZEBRA = colors.HexColor("#f4f6f9")
STAMP_BLUE = colors.HexColor("#1f3f8f")

SYNTHETIC_NOTICE = "Synthetic document created for the Procure-to-Pay capstone. All names and numbers are fictional."
WAREHOUSE_ADDRESS = "Gala 5, Rajlaxmi Logistics Park, Bhiwandi 421302, Maharashtra"
BUYER_SIGNATORY = ("Anand Gokhale", "Director - Operations")
ACCOUNTS_PAYABLE_EMAIL = "accounts.payable@acme.example"


# ------------------------------------------------------------------------------------------- text styles

def text_styles(body_font: str, bold_font: str) -> dict[str, ParagraphStyle]:
    body = ParagraphStyle("body", fontName=body_font, fontSize=10, leading=14, alignment=TA_JUSTIFY,
                          spaceAfter=6, textColor=colors.black)
    return {
        "body": body,
        "small": ParagraphStyle("small", parent=body, fontSize=8.5, leading=11, alignment=0),
        "cell": ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11, alignment=0, spaceAfter=0),
        "cell_bold": ParagraphStyle("cell_bold", fontName=bold_font, fontSize=8.5, leading=11, textColor=NAVY),
        "cell_right": ParagraphStyle("cell_right", parent=body, fontSize=8.5, leading=11, alignment=TA_RIGHT,
                                     spaceAfter=0),
        "cell_bold_right": ParagraphStyle("cell_bold_right", fontName=bold_font, fontSize=8.5, leading=11,
                                          textColor=NAVY, alignment=TA_RIGHT),
        "kicker": ParagraphStyle("kicker", fontName=bold_font, fontSize=9, leading=12, textColor=TEAL,
                                 spaceAfter=2),
        "title": ParagraphStyle("title", fontName=bold_font, fontSize=21, leading=26, textColor=NAVY,
                                spaceAfter=10),
        "centred_title": ParagraphStyle("centred_title", fontName=bold_font, fontSize=18, leading=24,
                                        textColor=NAVY, alignment=TA_CENTER, spaceAfter=4),
        "centred": ParagraphStyle("centred", parent=body, alignment=TA_CENTER),
        "section": ParagraphStyle("section", fontName=bold_font, fontSize=12.5, leading=16, textColor=NAVY,
                                  spaceBefore=12, spaceAfter=6, keepWithNext=1),
        "rule": ParagraphStyle("rule", fontName=bold_font, fontSize=10.5, leading=14, textColor=NAVY,
                               spaceBefore=6, spaceAfter=3, keepWithNext=1),
        "table_heading": ParagraphStyle("table_heading", fontName=bold_font, fontSize=10, leading=13,
                                        textColor=NAVY, spaceBefore=10, spaceAfter=4, keepWithNext=1),
        "toc": ParagraphStyle("toc", fontName=body_font, fontSize=9.5, leading=13, leftIndent=0),
    }


POLICY_STYLES = text_styles("Helvetica", "Helvetica-Bold")
CONTRACT_STYLES = text_styles("Times-Roman", "Times-Bold")


def plain(text: str) -> str:
    """Text made safe for the PDF paragraph markup (which treats < > & as special)."""
    return escape(text)


def data_table(rows: list[list], column_widths: list[float], styles: dict, header: bool = True,
               right_align_last: bool = False) -> Table:
    """A table in the company style: navy heading row, light zebra rows, thin grey lines."""
    def style_for(row_number: int, column_number: int) -> ParagraphStyle:
        name = "cell_bold" if header and row_number == 0 else "cell"
        if right_align_last and column_number == len(rows[0]) - 1:
            name += "_right"
        return styles[name]

    cells = [[cell if isinstance(cell, Flowable) else Paragraph(plain(str(cell)), style_for(row_number, column))
              for column, cell in enumerate(row)] for row_number, row in enumerate(rows)]
    table = Table(cells, colWidths=column_widths, repeatRows=1 if header else 0)
    commands = [("GRID", (0, 0), (-1, -1), 0.5, RULE_GREY), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    if header:
        commands.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf4")))
        commands += [("BACKGROUND", (0, row), (-1, row), ZEBRA) for row in range(2, len(rows), 2)]
    table.setStyle(TableStyle(commands))
    return table


# ------------------------------------------------------------------------------- drawn elements

def draw_company_logo(canvas, x: float, y: float, size: float = 9 * mm) -> None:
    """The company mark: a navy tile with two white mountain peaks on a teal ground line, followed by the
    company name."""
    canvas.saveState()
    canvas.setFillColor(NAVY)
    canvas.roundRect(x, y, size, size, 1.6 * mm, stroke=0, fill=1)
    peaks = canvas.beginPath()
    peaks.moveTo(x + 0.12 * size, y + 0.25 * size)
    peaks.lineTo(x + 0.40 * size, y + 0.72 * size)
    peaks.lineTo(x + 0.55 * size, y + 0.50 * size)
    peaks.lineTo(x + 0.68 * size, y + 0.66 * size)
    peaks.lineTo(x + 0.88 * size, y + 0.25 * size)
    peaks.close()
    canvas.setFillColor(colors.white)
    canvas.drawPath(peaks, stroke=0, fill=1)
    canvas.setFillColor(TEAL)
    canvas.rect(x + 0.12 * size, y + 0.16 * size, 0.76 * size, 0.07 * size, stroke=0, fill=1)
    canvas.setFillColor(NAVY)
    canvas.setFont("Helvetica-Bold", 10.5)
    canvas.drawString(x + size + 2.5 * mm, y + 0.52 * size, "ACME")
    canvas.setFont("Helvetica", 6.8)
    canvas.setFillColor(GREY_TEXT)
    canvas.drawString(x + size + 2.5 * mm, y + 0.14 * size, "MANUFACTURING PVT LTD")
    canvas.restoreState()


class PageNumberingCanvas(pdf_canvas.Canvas):
    """Writes 'Page 2 of 5' on every page. The total is only known at the end, so every page is held
    back until the document is complete, then numbered and written."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.held_pages = []

    def showPage(self):
        self.held_pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total_pages = len(self.held_pages)
        for page_state in self.held_pages:
            self.__dict__.update(page_state)
            self.setFont("Helvetica", 7.5)
            self.setFillColor(GREY_TEXT)
            self.drawRightString(PAGE_WIDTH - MARGIN, 10 * mm, f"Page {self._pageNumber} of {total_pages}")
            super().showPage()
        super().save()


class RubberStamp(Flowable):
    """An ink stamp, slightly tilted, the way approved documents are stamped in an Indian office."""

    def __init__(self, lines: list[str], width: float = 58 * mm, height: float = 19 * mm, tilt: float = 4):
        super().__init__()
        self.lines, self.width, self.height, self.tilt = lines, width, height, tilt

    def wrap(self, available_width, available_height):
        return self.width, self.height + 4 * mm

    def draw(self):
        canvas = self.canv
        canvas.saveState()
        canvas.translate(self.width / 2, self.height / 2 + 2 * mm)
        canvas.rotate(self.tilt)
        canvas.setStrokeColor(STAMP_BLUE)
        canvas.setFillColor(STAMP_BLUE)
        canvas.setFillAlpha(0.85)
        canvas.setStrokeAlpha(0.85)
        canvas.setLineWidth(1.4)
        canvas.roundRect(-self.width / 2, -self.height / 2, self.width, self.height, 2.5 * mm)
        canvas.setLineWidth(0.5)
        canvas.roundRect(-self.width / 2 + 1.2 * mm, -self.height / 2 + 1.2 * mm,
                         self.width - 2.4 * mm, self.height - 2.4 * mm, 2 * mm)
        line_gap = self.height / (len(self.lines) + 1)
        for position, line in enumerate(self.lines, start=1):
            font = "Helvetica-Bold" if position == 1 else "Helvetica"
            size = 7.5 if position == 1 else 6.8
            while canvas.stringWidth(line, font, size) > self.width - 6 * mm and size > 4.5:
                size -= 0.25  # shrink a long company name until it fits
            canvas.setFont(font, size)
            canvas.drawCentredString(0, self.height / 2 - position * line_gap - 1, line)
        canvas.restoreState()


class DigitalSignature(Flowable):
    """How a document signed with a digital signature certificate (DSC) shows its signature."""

    def __init__(self, signer: str, signed_at: str, reason: str, width: float = 72 * mm):
        super().__init__()
        self.signer, self.signed_at, self.reason, self.width = signer, signed_at, reason, width

    def wrap(self, available_width, available_height):
        return self.width, 15 * mm

    def draw(self):
        canvas = self.canv
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#0b7a3b"))
        canvas.setLineWidth(2.2)
        canvas.setLineCap(1)
        canvas.lines([(0.6 * mm, 8.2 * mm, 2.4 * mm, 6.0 * mm), (2.4 * mm, 6.0 * mm, 5.4 * mm, 11.0 * mm)])  # a tick
        canvas.setFillColor(colors.black)
        canvas.setFont("Helvetica", 7.2)
        canvas.drawString(7 * mm, 10.5 * mm, f"Digitally signed by {self.signer.upper()}")
        canvas.drawString(7 * mm, 7 * mm, f"Date: {self.signed_at}")
        canvas.drawString(7 * mm, 3.5 * mm, f"Reason: {self.reason}")
        canvas.restoreState()


# ---------------------------------------------------------------------------- document templates

class CompanyDocument(BaseDocTemplate):
    """A4 document with the company letterhead on every page, PDF bookmarks for every numbered
    section (the sidebar in a PDF reader) and a contents list with real page numbers."""

    def __init__(self, path: Path, header_right: list[str], footer_left: str, title: str, subject: str,
                 initials_boxes: bool = False):
        super().__init__(str(path), pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=30 * mm,
                         bottomMargin=24 * mm, title=title, author=COMPANY["name"], subject=subject,
                         creator="Document Management System", producer="DMS")
        self.header_right, self.footer_left, self.initials_boxes = header_right, footer_left, initials_boxes
        frame = Frame(MARGIN, 24 * mm, TEXT_WIDTH, PAGE_HEIGHT - 54 * mm, id="body")
        self.addPageTemplates([PageTemplate("page", frames=[frame], onPage=self.draw_letterhead)])
        self.bookmark_number = 0

    def beforeDocument(self):
        """The contents list needs several passes to learn page numbers; every pass starts counting at 1,
        so the entries are identical from one pass to the next and the build can finish."""
        self.bookmark_number = 0

    def draw_letterhead(self, canvas, document):
        canvas.saveState()
        draw_company_logo(canvas, MARGIN, PAGE_HEIGHT - 20 * mm)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(GREY_TEXT)
        for position, line in enumerate(self.header_right):
            canvas.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 13.5 * mm - position * 3.6 * mm, line)
        canvas.setStrokeColor(TEAL)
        canvas.setLineWidth(1.2)
        canvas.line(MARGIN, PAGE_HEIGHT - 23.5 * mm, PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 23.5 * mm)
        canvas.setStrokeColor(RULE_GREY)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, 17 * mm, PAGE_WIDTH - MARGIN, 17 * mm)
        canvas.drawString(MARGIN, 12.5 * mm, self.footer_left)
        canvas.setFont("Helvetica-Oblique", 6.5)
        canvas.drawString(MARGIN, 8.5 * mm, SYNTHETIC_NOTICE)
        if self.initials_boxes:  # both parties initial every page of a contract
            canvas.setFont("Helvetica", 6.5)
            for box_left, label in ((PAGE_WIDTH - MARGIN - 72 * mm, "Buyer initials"),
                                    (PAGE_WIDTH - MARGIN - 38 * mm, "Supplier initials")):
                canvas.drawRightString(box_left - 1.5 * mm, 12.5 * mm, label)
                canvas.rect(box_left, 11 * mm, 10 * mm, 5 * mm)
        canvas.restoreState()

    def afterFlowable(self, flowable):
        """After each numbered heading is placed: add a bookmark, and an entry in the contents list."""
        outline_text = getattr(flowable, "outline_text", None)
        if outline_text is None:
            return
        self.bookmark_number += 1
        key = f"section-{self.bookmark_number}"
        self.canv.bookmarkPage(key)
        self.canv.addOutlineEntry(outline_text, key, level=flowable.outline_level, closed=True)
        if flowable.outline_level == 0:
            self.notify("TOCEntry", (0, plain(outline_text), self.page, key))


def numbered_heading(identifier: str, heading: str, style: ParagraphStyle, level: int) -> Paragraph:
    paragraph = Paragraph(f'<font color="#0f9d8a">{plain(identifier)}</font>&nbsp;&nbsp;{plain(heading)}', style)
    paragraph.outline_text, paragraph.outline_level = f"{identifier} {heading}", level
    return paragraph


def contents_list(styles: dict) -> TableOfContents:
    contents = TableOfContents()
    contents.levelStyles = [styles["toc"]]
    contents.dotsMinLevel = 0
    return contents


# ---------------------------------------------------------------------------------------- policies

def read_document_source(path: Path) -> tuple[dict, list[str]]:
    """Split a policy text file into its document-control details (the part between the --- lines)
    and its body lines."""
    _, control_block, body = path.read_text(encoding="utf-8").split("---", 2)
    details: dict = {"revision": []}
    for line in control_block.strip().splitlines():
        key, value = (part.strip() for part in line.split(":", 1))
        if key == "revision":
            details["revision"].append([part.strip() for part in value.split("|")])
        else:
            details[key] = value
    return details, body.strip().splitlines()


def policy_body(lines: list[str], styles: dict) -> tuple[str, list]:
    """Turn the text lines into headings and paragraphs. '## AP-4 Three-way match' is a section,
    '### AP-4.1 Price tolerance' is a rule, anything else is a paragraph."""
    title, story, paragraph_lines = "", [], []

    def finish_paragraph():
        if paragraph_lines:
            story.append(Paragraph(plain(" ".join(paragraph_lines)), styles["body"]))
            paragraph_lines.clear()

    for line in lines + [""]:
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## ") or line.startswith("### "):
            finish_paragraph()
            level = 0 if line.startswith("## ") else 1
            identifier, heading = line.lstrip("#").strip().split(" ", 1)
            if level == 0:
                story.append(CondPageBreak(30 * mm))
            story.append(numbered_heading(identifier, heading, styles["section" if level == 0 else "rule"], level))
        elif not line.strip():
            finish_paragraph()
        else:
            paragraph_lines.append(line.strip())
    return title, story


def write_policy(source: Path, folder: Path) -> Path:
    styles = POLICY_STYLES
    details, lines = read_document_source(source)
    title, body = policy_body(lines, styles)
    version_line = f"{details['document_number']} · Version {details['version']}"
    output = folder / source.with_suffix(".pdf").name
    document = CompanyDocument(output, [title, version_line, f"Effective {details['effective_date']}"],
                               f"{details['classification']} · Uncontrolled when printed · {version_line}",
                               title=title, subject=f"{details['document_type'].title()} {version_line}")

    def label(text):
        return Paragraph(plain(text), styles["cell_bold"])

    control_rows = [
        [label("Document number"), details["document_number"], label("Version"), details["version"]],
        [label("Owner"), details["owner"], label("Approved by"), details["approved_by"]],
        [label("Effective date"), details["effective_date"], label("Last revised"),
         details.get("last_revised", details["effective_date"])],
        [label("Classification"), details["classification"], label("Applies to"), COMPANY["name"]],
    ]
    width = TEXT_WIDTH / 4
    revision_rows = [["Version", "Date", "What changed"]] + details["revision"]
    approval_date = details.get("last_revised", details["effective_date"])
    approval_rows = [
        ["", "Prepared by", "Reviewed by", "Approved by"],
        [label("Role"), details["owner"], "Internal Audit", details["approved_by"]],
        [label("Date"), approval_date, approval_date, approval_date],
    ]
    story = [
        Paragraph(f"COMPANY {details['document_type'].upper()}", styles["kicker"]),
        Paragraph(plain(title), styles["title"]),
        data_table(control_rows, [width * 0.85, width * 1.15, width * 0.85, width * 1.15], styles, header=False),
        Paragraph("Revision history", styles["table_heading"]),
        data_table(revision_rows, [20 * mm, 32 * mm, TEXT_WIDTH - 52 * mm], styles),
        Paragraph("Contents", styles["table_heading"]),
        contents_list(styles),
        Spacer(1, 4 * mm),
        *body,
        CondPageBreak(60 * mm),
        Paragraph("Document approval", styles["table_heading"]),
        KeepTogether([
            data_table(approval_rows, [22 * mm] + [(TEXT_WIDTH - 22 * mm) / 3] * 3, styles),
            Spacer(1, 3 * mm),
            RubberStamp(["APPROVED", f"{details['document_number']} v{details['version']}",
                         f"{approval_date} · {details['approved_by']}"]),
        ]),
    ]
    document.multiBuild(story, canvasmaker=PageNumberingCanvas)
    return output


# --------------------------------------------------------------------------------------- contracts

def contract_clauses(supplier: dict) -> list[tuple[str, str, list[tuple[str, str, str]]]]:
    """The clauses of the agreement: (number, title, [(sub-number, sub-title, text), ...])."""
    same_state = supplier["state_code"] == COMPANY["state_code"]
    tax_kind = "Central GST (CGST) and State GST (SGST) in equal halves" if same_state \
        else "Integrated GST (IGST)"
    tax_columns = "CGST and SGST" if same_state else "IGST"
    location = RECEIVING_LOCATIONS.get(supplier["id"], "Stores - Pune")
    delivery_address = WAREHOUSE_ADDRESS if "Bhiwandi" in location else ", ".join(COMPANY["address_lines"])
    days = supplier["payment_terms_days"]
    return [
        ("1", "TERM", [
            ("1.1", "Period", "This Agreement takes effect on 1 April 2026 and remains in force until "
                              "31 March 2027 (the \"Term\"), unless ended earlier under clause 8."),
            ("1.2", "Renewal", "The Agreement may be renewed only by a written agreement signed by both parties."),
        ]),
        ("2", "SCOPE OF SUPPLY", [
            ("2.1", "Goods", "The Supplier will supply the goods listed in the price schedule in clause 3.1 "
                             "(the \"Goods\") against purchase orders issued by the Buyer."),
            ("2.2", "Purchase orders", "Only a purchase order approved in the Buyer's Procure-to-Pay system is a valid order. "
                                       "Goods supplied without a valid purchase order will not be paid for."),
            ("2.3", "Delivery", f"Goods are delivered to the Buyer's {location} ({delivery_address}) within "
                                "seven (7) days of the purchase order date unless the purchase order states "
                                "otherwise."),
        ]),
        ("3", "PRICES", [
            ("3.1", "Price schedule", "The Supplier will charge the following agreed unit prices, in Indian "
                                      "Rupees (INR), excluding GST, for the whole Term:"),
            ("3.2", "Price changes", "Prices in clause 3.1 are fixed for the Term. A price change needs at least "
                                     "sixty (60) days' written notice and a written amendment signed by both "
                                     "parties. An invoice at any price other than the agreed unit price will be "
                                     "placed on hold by the Buyer until a credit note or a corrected invoice is "
                                     "received."),
            ("3.3", "Taxes", f"Prices exclude GST. The Supplier will charge {tax_kind} at the rate shown for "
                             "each item in clause 3.1, and will show the HSN code of each item on its invoice."),
        ]),
        ("4", "PAYMENT", [
            ("4.1", "Payment terms", f"The Buyer will pay each correct invoice within {days} days of the invoice "
                                     f"date (net {days}) by bank transfer."),
            ("4.2", "Bank account", "Payment is made only to the bank account held for the Supplier in the "
                                    "Buyer's supplier master. A change of bank account must be requested on the "
                                    "Supplier's letterhead and takes effect only after the Buyer has confirmed it "
                                    "by telephone with the Supplier's known contact named in clause 11."),
        ]),
        ("5", "INVOICING", [
            ("5.1", "Content of an invoice", "Each invoice must be a valid GST tax invoice, quote one purchase "
                                             "order number, and show for each line the item code, HSN code, "
                                             f"quantity and unit price, and show the {tax_columns} amounts "
                                             "separately."),
            ("5.2", "Quantities", "The Supplier may invoice only for Goods the Buyer has received. Partial "
                                  "deliveries are invoiced for the quantity delivered."),
            ("5.3", "Duplicate invoices", "Each invoice has a unique number. A copy sent again must be marked "
                                          "\"DUPLICATE COPY\"; an invoice is never paid twice."),
            ("5.4", "Where to send invoices", f"Invoices are sent by email to {ACCOUNTS_PAYABLE_EMAIL}."),
        ]),
        ("6", "INSPECTION AND ACCEPTANCE", [
            ("6.1", "Delivery note", "Every delivery carries a delivery note quoting the purchase order number."),
            ("6.2", "Inspection", "The Buyer inspects the Goods within three (3) working days of delivery. Goods "
                                  "that are rejected are collected by the Supplier at its own cost."),
            ("6.3", "Short deliveries", "The quantity accepted is recorded on the Buyer's goods receipt note, which "
                                        "is final for invoicing."),
        ]),
        ("7", "QUALITY AND WARRANTY", [
            ("7.1", "Warranty", "The Supplier warrants that the Goods match their description and are free from "
                                "defects for twelve (12) months from delivery, and will replace defective Goods "
                                "free of charge."),
        ]),
        ("8", "TERMINATION", [
            ("8.1", "By notice", "Either party may end this Agreement by giving thirty (30) days' written notice."),
            ("8.2", "Immediately", "The Buyer may end this Agreement immediately if the Supplier's GST registration "
                                   "is cancelled or suspended, or in case of fraud."),
        ]),
        ("9", "CONFIDENTIALITY AND DATA PROTECTION", [
            ("9.1", "Confidentiality", "Each party keeps the terms of this Agreement and the other party's "
                                       "business information confidential."),
            ("9.2", "Personal data", "Personal data of either party's staff is used only to perform this "
                                     "Agreement and is protected in line with the Digital Personal Data "
                                     "Protection Act, 2023."),
        ]),
        ("10", "GOVERNING LAW AND DISPUTES", [
            ("10.1", "Law and courts", "This Agreement is governed by the laws of India. Disputes not settled by "
                                       "discussion are referred to arbitration under the Arbitration and "
                                       "Conciliation Act, 1996, with the seat of arbitration at Pune."),
        ]),
        ("11", "NOTICES AND CONTACTS", [
            ("11.1", "Buyer", f"Head of Procurement, {COMPANY['name']}, {', '.join(COMPANY['address_lines'])}."),
            ("11.2", "Supplier", f"{supplier['contact_name']}, account manager, phone {supplier['contact_phone']}, "
                                 f"email {supplier['contact_email']}."),
        ]),
    ]


def price_schedule_table(supplier_id: str, styles: dict) -> Table:
    rows = [["Item code", "Description", "Unit", "HSN", "GST", "Agreed unit price (INR)"]]
    for item_code, (description, unit, hsn, rate, price) in CATALOGUE[supplier_id].items():
        rows.append([item_code, description, unit, hsn, f"{rate}%", format_inr(price, with_symbol=False)])
    return data_table(rows, [26 * mm, 62 * mm, 16 * mm, 15 * mm, 13 * mm, TEXT_WIDTH - 132 * mm], styles,
                      right_align_last=True)


def supplier_town_name(supplier: dict) -> str:
    """'Unit 7, Thane Industrial Estate, Thane 400604, Maharashtra' -> 'Thane'"""
    town_and_pin = supplier["address"].split(",")[-2]
    return " ".join(word for word in town_and_pin.split() if not word.isdigit())


def signature_block(supplier: dict, signed_on: date, styles: dict) -> Table:
    signed_at = f"{signed_on:%Y.%m.%d} 11:{20 + signed_on.day % 30:02d}:14 +05:30"
    buyer_name, buyer_title = BUYER_SIGNATORY
    column = TEXT_WIDTH / 2

    def party(heading, company, name, title, place, stamp_lines):
        return [Paragraph(f"<b>{plain(heading)}</b>", styles["body"]),
                Paragraph(f"For and on behalf of<br/><b>{plain(company)}</b>", styles["body"]),
                DigitalSignature(name, signed_at, "I agree to the terms of this Agreement"),
                Paragraph(f"Name: {plain(name)}<br/>Designation: {plain(title)}<br/>Place: {plain(place)}",
                          styles["small"]),
                RubberStamp(stamp_lines, width=52 * mm, height=16 * mm, tilt=-3 if heading == "BUYER" else 3)]

    supplier_town = supplier_town_name(supplier)
    table = Table([[party("BUYER", COMPANY["name"], buyer_name, buyer_title, "Pune",
                          [f"FOR {COMPANY['name'].upper()}", "Authorised Signatory", "Pune"]),
                    party("SUPPLIER", supplier["name"], supplier["contact_name"], "Authorised Signatory",
                          supplier_town, [f"FOR {supplier['name'].upper()}", "Authorised Signatory", supplier_town])]],
                  colWidths=[column, column])
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return table


def write_contract(supplier: dict, agreement_number: int, folder: Path) -> Path:
    styles = CONTRACT_STYLES
    reference = f"SA-{agreement_number:03d}-2026"
    signed_on = date(2026, 3, 16 + agreement_number)
    output = folder / supplier["contract_document"]
    document = CompanyDocument(
        output, ["Supply Agreement", reference, supplier["name"]], f"Confidential · Supply Agreement {reference}",
        title=f"Supply Agreement {reference} - {supplier['name']}", subject="Supply agreement", initials_boxes=True)
    buyer = (f"<b>{plain(COMPANY['name'])}</b>, a company incorporated under the Companies Act, 2013, having "
             f"its registered office at {plain(', '.join(COMPANY['address_lines']))}, GSTIN {COMPANY['gstin']}, "
             f"PAN {COMPANY['pan']} (the <b>\"Buyer\"</b>)")
    seller = (f"<b>{plain(supplier['name'])}</b>, having its principal place of business at "
              f"{plain(supplier['address'])}, GSTIN {supplier['gstin']}, PAN {supplier['pan']}, Buyer's supplier "
              f"code {supplier['id']} (the <b>\"Supplier\"</b>)")
    story = [
        Paragraph("SUPPLY AGREEMENT", styles["centred_title"]),
        Paragraph(f"Agreement No. {reference}", styles["centred"]),
        Spacer(1, 4 * mm),
        Paragraph(f"This Supply Agreement is made at Pune on {signed_on.day} {signed_on:%B %Y}", styles["body"]),
        Paragraph("BETWEEN", styles["centred"]),
        Paragraph(f"(1) {buyer};", styles["body"]),
        Paragraph("AND", styles["centred"]),
        Paragraph(f"(2) {seller}.", styles["body"]),
        Paragraph("WHEREAS the Buyer manufactures industrial products at Pune and wishes to buy the Goods "
                  "described below on a regular basis, and the Supplier is in the business of supplying such "
                  "Goods; NOW, THEREFORE, the parties agree as follows:", styles["body"]),
    ]
    for number, title, sub_clauses in contract_clauses(supplier):
        story += [CondPageBreak(25 * mm), numbered_heading(f"{number}.", title, styles["section"], 0)]
        for sub_number, sub_title, text in sub_clauses:
            sub_clause = [numbered_heading(sub_number, sub_title, styles["rule"], 1),
                          Paragraph(plain(text), styles["body"])]
            if sub_number == "3.1":  # the price schedule stays on the same page as its clause heading
                story.append(KeepTogether(sub_clause + [price_schedule_table(supplier["id"], styles),
                                                        Spacer(1, 4 * mm)]))
            else:
                story += sub_clause
    story += [
        CondPageBreak(95 * mm),
        Spacer(1, 4 * mm),
        Paragraph("IN WITNESS WHEREOF the parties have signed this Agreement on the date written above.",
                  styles["body"]),
        Spacer(1, 3 * mm),
        signature_block(supplier, signed_on, styles),
    ]
    document.multiBuild(story, canvasmaker=PageNumberingCanvas)
    return output


# -------------------------------------------------------------------------------------------- run

def write_all_documents(folder: Path | None = None) -> list[Path]:
    folder = folder or get_settings().company_documents_folder
    folder.mkdir(parents=True, exist_ok=True)
    written = [write_policy(source, folder) for source in sorted(SOURCES_FOLDER.glob("*.md"))]
    written += [write_contract(supplier, number, folder) for number, supplier in enumerate(SUPPLIERS, start=1)]
    return written


if __name__ == "__main__":
    for path in write_all_documents():
        print("wrote", path.name, f"({path.stat().st_size // 1024} KB)")
