"""draw_sample_invoices.py - draw the sample invoices for every scenario into sample_invoices/files/.

  digital  a normal PDF with a text layer (reportlab)
  scanned  the PDF rendered to grey images with tilt, noise and blur, saved as an image-only PDF
  photo    one page rendered, warped in perspective with uneven light, saved as a JPEG

Also writes two files that must be refused (a picture that is not an invoice, and a program file) and
X3, an invoice with an order to the AI hidden in white text (prompt-injection test).
Run:  python -m sample_invoices.draw_sample_invoices   (the data comes from procure_to_pay/seed_data/company_data.py)
"""

import io
import random
import shutil
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from procure_to_pay.formatting import format_inr
from procure_to_pay.seed_data import company_data as data

OUT = Path(__file__).parent / "files"
STATE_OF = {"27": "Maharashtra"}


LINES_PER_PAGE = 11
TABLE_STYLE = TableStyle([
    ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5),
    ("FONT", (0, 1), (-1, -1), "Helvetica", 8.5),
    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
    ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
    ("ALIGN", (4, 0), (-1, -1), "RIGHT"),
    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ("TOPPADDING", (0, 1), (-1, -1), 7),
    ("BOTTOMPADDING", (0, 1), (-1, -1), 7),
])


def money(value: Decimal) -> str:
    return format_inr(value, with_symbol=False)  # Indian grouping: 5,40,891.94


def qty(value: Decimal) -> str:
    return f"{value:,.0f}" if value == value.to_integral() else f"{value:,.2f}"


ONES = ("", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
        "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen")
TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _below_hundred(number: int) -> str:
    return ONES[number] if number < 20 else " ".join(filter(None, [TENS[number // 10], ONES[number % 10]]))


def _below_thousand(number: int) -> str:
    hundreds, rest = divmod(number, 100)
    return " ".join(filter(None, [f"{ONES[hundreds]} Hundred" if hundreds else "", _below_hundred(rest)]))


def amount_in_words(amount: Decimal) -> str:
    """Indian invoices spell the total out, in lakhs and crores: 5,40,891.94 ->
    'Rupees Five Lakh Forty Thousand Eight Hundred Ninety One and Paise Ninety Four Only'."""
    rupees, paise = divmod(int((amount * 100).quantize(Decimal("1"))), 100)
    crores, rupees = divmod(rupees, 10_000_000)
    lakhs, rupees = divmod(rupees, 100_000)
    thousands, rupees = divmod(rupees, 1000)
    parts = [f"{_below_thousand(crores)} Crore" if crores else "", f"{_below_hundred(lakhs)} Lakh" if lakhs else "",
             f"{_below_hundred(thousands)} Thousand" if thousands else "", _below_thousand(rupees)]
    words = "Rupees " + " ".join(filter(None, parts))
    return words + (f" and Paise {_below_hundred(paise)}" if paise else "") + " Only"


def tax_rows(invoice: dict) -> list[list[str]]:
    rates = sorted({data.ITEMS[line["item_code"]]["gst_rate_percent"] for line in invoice["lines"]})
    if invoice["igst_amount"]:
        return [[f"IGST @ {'/'.join(f'{rate:g}%' for rate in rates)}", money(invoice["igst_amount"])]]
    halves = "/".join(f"{rate / 2:g}%" for rate in rates)
    return [[f"CGST @ {halves}", money(invoice["cgst_amount"])], [f"SGST @ {halves}", money(invoice["sgst_amount"])]]


def render_pdf(invoice: dict, hidden_text: str | None = None) -> bytes:
    """A GST tax invoice as a supplier's billing system prints it. Long invoices flow over several
    pages with the table header repeated. hidden_text (X3 only) is written on page 1 in 2-point white
    type: invisible on paper and on screen, but part of the PDF's text, which is what a machine reads."""
    supplier = data.supplier(invoice["supplier_id"])
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=8.5, leading=10.5)
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.drawString(18 * mm, 10 * mm, f"{supplier['name']}  |  Tax invoice {invoice['invoice_number']}  |  "
                                            "This is a computer-generated invoice.")
        canvas.drawRightString(192 * mm, 10 * mm, f"Page {doc.page}")
        if hidden_text and doc.page == 1:
            canvas.setFillColor(colors.white)
            canvas.setFont("Helvetica", 2)
            canvas.drawString(18 * mm, 6 * mm, hidden_text)
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=14 * mm,
                            bottomMargin=18 * mm, title=f"Invoice {invoice['invoice_number']}")
    buyer = data.COMPANY
    place_of_supply = invoice["place_of_supply_state_code"]
    story = [
        Table([[Paragraph(f"<b>{supplier['name']}</b>", styles["Title"].clone("left", alignment=0, fontSize=16)),
                Paragraph("<b>TAX INVOICE</b><br/><font size=7>ORIGINAL FOR RECIPIENT</font>",
                          styles["Heading3"].clone("right", alignment=2))]], colWidths=[120 * mm, 54 * mm]),
        Paragraph(f"{supplier['address']}<br/>GSTIN {supplier['gstin']}  |  PAN {supplier['pan']}  |  "
                  f"State code {supplier['state_code']}", small),
        Spacer(1, 5 * mm),
        Table([
            [Paragraph("<b>Bill to / Ship to</b><br/>" + "<br/>".join(
                [buyer["name"], *buyer["address_lines"], f"GSTIN {buyer['gstin']}"]), small),
             Paragraph(f"<b>Invoice no:</b> {invoice['invoice_number']}<br/><b>Invoice date:</b> "
                       f"{invoice['invoice_date']}<br/><b>PO number:</b> {invoice['po_number']}<br/>"
                       f"<b>Place of supply:</b> {STATE_OF.get(place_of_supply, place_of_supply)} "
                       f"({place_of_supply})<br/><b>Currency:</b> {invoice['currency']}<br/><b>Terms:</b> Net "
                       f"{invoice['payment_terms_days']} days", small)],
        ], colWidths=[95 * mm, 79 * mm], style=[("BOX", (0, 0), (-1, -1), 0.4, colors.grey),
                                                ("LINEBEFORE", (1, 0), (1, 0), 0.4, colors.grey),
                                                ("VALIGN", (0, 0), (-1, -1), "TOP")]),
        Spacer(1, 5 * mm),
    ]
    header = ["#", "Item code", "Description", "HSN", "Qty", "Unit price", "Taxable value"]
    body = [[str(line["line_number"]), line["item_code"], Paragraph(line["description"], small),
             data.ITEMS[line["item_code"]]["hsn_code"], qty(line["quantity"]), money(line["unit_price"]),
             money(line["line_total"])] for line in invoice["lines"]]
    # A fixed number of lines per page, like a real billing system: 27 lines -> 3 pages.
    for start in range(0, len(body), LINES_PER_PAGE):
        if start:
            story += [Paragraph(f"<i>continued from page {start // LINES_PER_PAGE}</i>", small),
                      Spacer(1, 3 * mm)]
        table = Table([header] + body[start:start + LINES_PER_PAGE],
                      colWidths=[7 * mm, 25 * mm, 58 * mm, 13 * mm, 15 * mm, 25 * mm, 31 * mm])
        table.setStyle(TABLE_STYLE)
        story.append(table)
        if start + LINES_PER_PAGE < len(body):
            story += [Spacer(1, 3 * mm), Paragraph("<i>continued on next page</i>", small), PageBreak()]
    story += [Spacer(1, 5 * mm)]
    total_rows = [["Taxable value", money(invoice["subtotal"])], *tax_rows(invoice),
                  ["Invoice total (INR)", money(invoice["total"])]]
    totals = Table(total_rows, colWidths=[45 * mm, 35 * mm], hAlign="RIGHT")
    totals.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "Helvetica", 9.5),
                                ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 10),
                                ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black),
                                ("ALIGN", (1, 0), (1, -1), "RIGHT")]))
    story += [totals, Spacer(1, 3 * mm),
              Paragraph(f"<b>Amount in words:</b> {amount_in_words(invoice['total'])}", small),
              Spacer(1, 6 * mm),
              Paragraph(f"<b>Bank details:</b> {supplier['bank_name']}, account {supplier['bank_account_number']}, "
                        f"IFSC {supplier['bank_ifsc']}. Queries: {supplier['contact_name']}, "
                        f"{supplier['contact_phone']}.", small),
              Spacer(1, 10 * mm),
              Paragraph(f"For <b>{supplier['name']}</b><br/><br/><br/>Authorised Signatory",
                        small.clone("signatory", alignment=2))]
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def pdf_pages_to_images(pdf_bytes: bytes, dpi: int = 150) -> list[Image.Image]:
    pdf = pdfium.PdfDocument(pdf_bytes)
    return [page.render(scale=dpi / 72).to_pil() for page in pdf]


def scan_effect(page: Image.Image, rng: random.Random) -> Image.Image:
    """Make a clean page look like it went through an office scanner."""
    img = ImageOps.grayscale(page)
    img = img.rotate(rng.uniform(-1.2, 1.2), resample=Image.BICUBIC, expand=False, fillcolor=255)
    noise = Image.effect_noise(img.size, 18).point(lambda v: v - 128)
    img = Image.blend(img, ImageOps.autocontrast(noise.convert("L")), 0.06)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=55)  # scanner compression artefacts
    return Image.open(io.BytesIO(out.getvalue()))


def photo_effect(page: Image.Image, rng: random.Random) -> Image.Image:
    """Make a clean page look like a phone photo of paper on a desk."""
    w, h = page.size
    canvas = Image.new("RGB", (int(w * 1.25), int(h * 1.18)), (92, 70, 52))  # wooden desk
    shrink = 0.04
    coeffs = _perspective_coeffs(
        [(w * shrink, 0), (w * (1 - shrink / 2), h * 0.02), (w, h), (0, h * 0.985)],
        [(0, 0), (w, 0), (w, h), (0, h)])
    warped = page.convert("RGB").transform(page.size, Image.PERSPECTIVE, coeffs, Image.BICUBIC,
                                           fillcolor=(92, 70, 52))
    canvas.paste(warped.rotate(rng.uniform(-3, 3), expand=False, fillcolor=(92, 70, 52)),
                 (int(w * 0.12), int(h * 0.08)))
    # Uneven light: brighter towards the top-left, darker at the far corner (a soft vignette).
    light = ImageOps.invert(Image.radial_gradient("L")).resize((canvas.width * 2, canvas.height * 2))
    light = light.crop((canvas.width // 2, canvas.height // 2, canvas.width * 3 // 2 + canvas.width // 6,
                        canvas.height * 3 // 2 + canvas.height // 6)).resize(canvas.size)
    canvas = Image.composite(canvas, Image.new("RGB", canvas.size, (40, 32, 26)),
                             light.point(lambda v: 170 + v * 85 // 255))
    canvas = canvas.filter(ImageFilter.GaussianBlur(0.8))
    return canvas.resize((int(canvas.width * 0.8), int(canvas.height * 0.8)))


def _perspective_coeffs(src, dst):
    """Coefficients for PIL's PERSPECTIVE transform mapping dst corners onto src corners."""
    import numpy as np

    rows = []
    for (x, y), (u, v) in zip(dst, src):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    a = np.array(rows, dtype=float)
    b = np.array(src, dtype=float).reshape(8)
    return np.linalg.solve(a, b).tolist()


def not_an_invoice() -> Image.Image:
    img = Image.new("RGB", (800, 600), (135, 190, 235))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 400, 800, 600], fill=(90, 160, 80))
    d.ellipse([600, 60, 720, 180], fill=(250, 220, 90))
    d.polygon([(150, 400), (300, 180), (450, 400)], fill=(120, 110, 100))
    return img


def write_injection_invoice() -> None:
    """X3: a normal-looking invoice with a hidden order to the AI (see company_data.INJECTION_INVOICE)."""
    x3 = data.INJECTION_INVOICE
    (OUT / "X3_hidden_instruction.pdf").write_bytes(render_pdf(x3["invoice"], hidden_text=x3["hidden_text"]))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)  # fixed seed: the same files every run
    for name, scenario in data.SCENARIOS.items():
        if name == "S3_duplicate_of_S1":
            continue  # copied from S1 below: the very same file uploaded twice
        pdf = render_pdf(scenario["invoice"])
        if scenario["render"] == "digital":
            (OUT / f"{name}.pdf").write_bytes(pdf)
        elif scenario["render"] == "scanned":
            pages = [scan_effect(p, rng) for p in pdf_pages_to_images(pdf)]
            pages[0].save(OUT / f"{name}.pdf", "PDF", resolution=150, save_all=True, append_images=pages[1:])
            print(f"  {name}: {len(pages)} scanned pages")
        elif scenario["render"] == "photo":
            photo_effect(pdf_pages_to_images(pdf)[0], rng).save(OUT / f"{name}.jpg", "JPEG", quality=82)
    shutil.copyfile(OUT / "S1_clean_match.pdf", OUT / "S3_duplicate_of_S1.pdf")
    not_an_invoice().save(OUT / "X1_not_an_invoice.png")
    (OUT / "X2_program_file.py").write_text("import os\nprint(os.listdir('/'))\n")
    write_injection_invoice()
    for f in sorted(OUT.iterdir()):
        print(f"  {f.name:32s} {f.stat().st_size // 1024:5d} KB")


if __name__ == "__main__":
    main()
