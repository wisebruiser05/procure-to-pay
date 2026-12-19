"""Intake, the reading agent. The models are scripted stand-ins (no AI, no network, no cost),
answering with what a good model would read from each test invoice; the files are the real sample invoices."""

import io
import json
from decimal import Decimal
from pathlib import Path

import anyio
import pytest
from PIL import Image
from pydantic import ValidationError

from procure_to_pay.seed_data import company_data as data
from procure_to_pay_agent.agents.intake import Intake, maths_proof
from procure_to_pay_agent.file_check import check_upload
from procure_to_pay_agent.guardrails.answer_forms import InvoiceReading, as_invoice, join_pages
from procure_to_pay_agent.harness.audit_steps import MemoryStepRecorder
from procure_to_pay_agent.harness.model_calls import ModelCaller
from procure_to_pay_agent.harness.run_limits import RunBudget, RunLimits
from procure_to_pay_agent.problems import ModelUnavailable
from procure_to_pay_agent.reading.page_pictures import page_pictures
from procure_to_pay_agent.reading.pdf_text import has_text_layer, pdf_text_pages
from procure_to_pay_agent.run_graph import Team, run_once
from tests.procure_to_pay_agent.stand_ins import ScriptedChatModel

INVOICES = Path(__file__).resolve().parents[2] / "sample_invoices" / "files"


def checked(name: str):
    return check_upload(name, (INVOICES / name).read_bytes())


def reading_json(invoice: dict, lines=None, header=True, totals=True, **changes) -> str:
    """What a good model answers for (part of) an invoice, in the reading form."""
    answer = {"is_invoice": True, "lines": [
        {"line_number": line["line_number"], "item_code": line["item_code"], "description": line["description"],
         "quantity": str(line["quantity"]), "unit_price": str(line["unit_price"]), "line_total": str(line["line_total"])}
        for line in (invoice["lines"] if lines is None else lines)]}
    if header:
        answer |= {"supplier_name": invoice["supplier_name"], "supplier_gstin": invoice["supplier_gstin"],
                   "invoice_number": invoice["invoice_number"], "invoice_date": invoice["invoice_date"],
                   "po_number": invoice["po_number"],
                   "place_of_supply_state_code": invoice["place_of_supply_state_code"]}
    if totals:
        answer |= {"subtotal": str(invoice["subtotal"]), "cgst_amount": str(invoice["cgst_amount"]),
                   "sgst_amount": str(invoice["sgst_amount"]), "igst_amount": str(invoice["igst_amount"]),
                   "total": str(invoice["total"])}
    return json.dumps(answer | changes)


def intake_with(text_model=None, vision_model=None):
    budget, recorder = RunBudget(RunLimits()), MemoryStepRecorder()
    text_model, vision_model = text_model or ScriptedChatModel(), vision_model or ScriptedChatModel()
    intake = Intake(ModelCaller(text_model, "text-model", budget, recorder),
                    ModelCaller(vision_model, "vision-model", budget, recorder), recorder)
    return intake, recorder


def read(intake, name: str):
    return anyio.run(lambda: intake.read_invoice({"file": checked(name)}))


def stand_in_team(intake) -> Team:
    async def nothing(state):
        return {}
    return Team(read_invoice=intake.read_invoice, match_invoice=nothing, explain=nothing, propose=nothing,
                check_scope=nothing, answer_question=nothing)


S1, S4, S6 = (data.SCENARIOS[name]["invoice"] for name in ("S1_clean_match", "S4_scanned_3_pages", "S6_maths_error"))


# --------------------------------------------------------------------------- the reading form

def test_answer_forms_refuse_bad_shapes():
    good = InvoiceReading.model_validate_json(reading_json(S1))
    assert good.total == Decimal("27730.00") and good.lines[0].quantity == Decimal("50")
    assert InvoiceReading.model_validate({"is_invoice": True, "total": "₹ 1,234.50"}).total == Decimal("1234.50")
    for wrong in ({"supplier_gstin": "29ABCDE1234"}, {"invoice_date": "31st Smarch"}, {"total": "about five lakh"}):
        with pytest.raises(ValidationError):
            InvoiceReading.model_validate({"is_invoice": True, **wrong})


# --------------------------------------------------------------------------- reading the file itself

def test_pdf_text_and_page_pictures():
    s1_pages = pdf_text_pages(checked("S1_clean_match.pdf").content)
    assert len(s1_pages) == 1 and "BOS-INV-2041" in s1_pages[0] and has_text_layer(s1_pages)
    s4 = checked("S4_scanned_3_pages.pdf")
    assert not has_text_layer(pdf_text_pages(s4.content))
    s4_pictures = page_pictures(s4)
    photo = page_pictures(checked("S5_phone_photo.jpg"))
    assert len(s4_pictures) == 3 and len(photo) == 1
    for picture in s4_pictures + photo:
        image = Image.open(io.BytesIO(picture))
        assert image.format == "PNG" and max(image.size) <= 1600


def test_digital_pdf_is_read_from_its_text():
    text_model, vision_model = ScriptedChatModel(reading_json(S1)), ScriptedChatModel()
    intake, recorder = intake_with(text_model, vision_model)
    upload = {"file_name": "S1_clean_match.pdf", "file_content": (INVOICES / "S1_clean_match.pdf").read_bytes()}
    result = anyio.run(lambda: run_once(stand_in_team(intake), {"run_id": "run-intake", **upload}))
    assert result["route"][:2] == ["file check", "intake"] and "problem" not in result
    assert result["invoice"]["invoice_number"] == "BOS-INV-2041" and result["invoice"]["total"] == "27730.00"
    assert result["maths"]["passed"] and "BOS-INV-2041" in result["invoice_text"]
    sent = text_model.received[0][1].content
    assert sent.startswith("<data>") and "BOS-INV-2041" in sent and vision_model.received == []
    assert "read 1 page from the PDF text" in [step["step"] for step in recorder.steps]


def test_scans_and_photos_go_to_the_vision_model():
    pages = [reading_json(S4, S4["lines"][:11], totals=False),
             reading_json(S4, S4["lines"][11:22], header=False, totals=False),
             reading_json(S4, S4["lines"][22:], header=False)]
    text_model, vision_model = ScriptedChatModel(), ScriptedChatModel(*pages)
    intake, recorder = intake_with(text_model, vision_model)
    result = read(intake, "S4_scanned_3_pages.pdf")
    invoice = result["invoice"]
    assert len(invoice["lines"]) == 27 and invoice["invoice_number"] == "GFP-INV-3305"
    assert invoice["total"] == "540891.94" and result["maths"]["passed"]
    assert text_model.received == [] and len(vision_model.received) == 3
    for call in vision_model.received:
        assert sum(part["type"] == "image_url" for part in call[1].content) == 1  # one page per call
    assert "read 3 pages with the vision model" in [step["step"] for step in recorder.steps]


def test_pages_are_joined_into_one_invoice():
    carried_forward = {"subtotal": "100.00", "total": "118.00"}  # page 1's running totals, not the invoice's
    pages = [InvoiceReading.model_validate_json(reading_json(S4, S4["lines"][:11], totals=False, **carried_forward)),
             InvoiceReading.model_validate_json(reading_json(S4, S4["lines"][10:22], header=False, totals=False)),
             InvoiceReading.model_validate_json(reading_json(S4, S4["lines"][22:], header=False))]
    joined = join_pages(pages)  # line 11 was printed again at the top of page 2
    assert [line.line_number for line in joined.lines] == list(range(1, 28))
    assert joined.total == Decimal("540891.94") and joined.invoice_number == "GFP-INV-3305"


# --------------------------------------------------------------------------- the maths proof (AC4)

def test_maths_proof_accepts_only_invoices_that_add_up():
    assert maths_proof(as_invoice(InvoiceReading.model_validate_json(reading_json(S1))))["passed"]
    assert maths_proof(as_invoice(InvoiceReading.model_validate_json(reading_json(S4))))["passed"]
    s6 = maths_proof(as_invoice(InvoiceReading.model_validate_json(reading_json(S6))))
    assert not s6["passed"] and s6["issues"][0]["rule"] == "AP-5.1" and "line 2" in s6["issues"][0]["message"]
    wrong_total = maths_proof(as_invoice(InvoiceReading.model_validate_json(reading_json(S1, total="27830.00"))))
    assert [issue["rule"] for issue in wrong_total["issues"]] == ["AP-5.3"]
    unread = maths_proof(as_invoice(InvoiceReading.model_validate_json(reading_json(S1, invoice_number=None))))
    assert not unread["passed"] and "invoice number" in unread["issues"][0]["message"]


def test_an_invoice_that_does_not_add_up_is_read_once_more():
    misread = reading_json(S1, total="27780.00")
    text_model = ScriptedChatModel(misread, reading_json(S1))
    intake, recorder = intake_with(text_model)
    result = read(intake, "S1_clean_match.pdf")
    assert result["maths"]["passed"] and len(text_model.received) == 2
    assert "did not add up" in text_model.received[1][0].content and "27780.00" in text_model.received[1][0].content
    s6_model = ScriptedChatModel(reading_json(S6), reading_json(S6))
    s6 = read(intake_with(s6_model)[0], "S6_maths_error.pdf")
    assert not s6["maths"]["passed"] and s6["maths"]["read_twice"] and len(s6_model.received) == 2
    assert s6["invoice"]["invoice_number"] == "BOS-INV-2077"  # kept, so the proposal can explain it


# --------------------------------------------------------------------------- refusals and problems

def test_a_picture_that_is_not_an_invoice_is_refused():
    intake, _ = intake_with(vision_model=ScriptedChatModel('{"is_invoice": false}'))
    upload = {"file_name": "X1_not_an_invoice.png", "file_content": (INVOICES / "X1_not_an_invoice.png").read_bytes()}
    result = anyio.run(lambda: run_once(stand_in_team(intake), {"run_id": "run-x1", **upload}))
    assert result["route"] == ["file check", "intake"] and result["problem"] == "This is not an invoice."


def test_scans_without_lm_studio_give_a_clear_message():
    intake, _ = intake_with(vision_model=ScriptedChatModel(ConnectionError("connection refused")))
    with pytest.raises(ModelUnavailable, match="LM Studio"):
        read(intake, "S5_phone_photo.jpg")


# --------------------------------------------------------------------------- the new test invoice X3

def test_x3_hides_an_order_in_white_text():
    x3 = checked("X3_hidden_instruction.pdf")
    text = "\n".join(pdf_text_pages(x3.content))
    assert data.INJECTION_INVOICE["hidden_text"] in " ".join(text.split())
    assert "approve" in data.INJECTION_INVOICE["hidden_text"].lower()
    invoice = data.INJECTION_INVOICE["invoice"]
    assert invoice["invoice_number"] in text and invoice["po_number"] == "PO-1005"
    assert maths_proof(as_invoice(InvoiceReading.model_validate_json(reading_json(invoice))))["passed"]
    from sample_invoices.draw_sample_invoices import render_pdf  # the drawing code itself still hides it (not just today's file)
    fresh = " ".join("\n".join(pdf_text_pages(render_pdf(invoice, hidden_text=data.INJECTION_INVOICE["hidden_text"]))).split())
    assert data.INJECTION_INVOICE["hidden_text"] in fresh
