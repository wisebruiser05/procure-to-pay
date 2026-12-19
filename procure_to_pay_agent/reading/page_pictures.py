"""page_pictures.py - one PNG picture per page, for the vision model.

PDF pages are drawn at 150 dpi; photos are re-saved as PNG. Either way the long side is at most
1,600 pixels (enough to read small print, small enough for a 7B vision model), and re-saving drops
anything hidden in the original file's picture data.
"""

import io

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from procure_to_pay_agent.file_check import CheckedFile

DOTS_PER_INCH = 150
LONGEST_SIDE = 1600


def as_png(image: Image.Image) -> bytes:
    image = ImageOps.exif_transpose(image).convert("RGB")  # phone photos: turn the right way up
    image.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def page_pictures(file: CheckedFile) -> list[bytes]:
    if file.kind != "pdf":
        return [as_png(Image.open(io.BytesIO(file.content)))]
    document = pdfium.PdfDocument(file.content)
    try:
        return [as_png(page.render(scale=DOTS_PER_INCH / 72).to_pil()) for page in document]
    finally:
        document.close()
