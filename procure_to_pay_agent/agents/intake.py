"""intake.py - Intake, the reading agent: an uploaded file -> one checked invoice.

  digital PDF    its text layer goes to the text model (Groq, or LM Studio)
  scan or photo  one picture per page goes to the vision model (Qwen on Groq, or LM Studio), and the pages are joined
  then           the maths proof (AC4): every line = quantity x unit price, lines add up to the subtotal,
                 subtotal + GST = total, to the paisa, and the key details are present. If it fails, the
                 invoice is read once more, with the problem named. If it still fails, the failure is kept
                 and the proposal becomes an exception (AP-7.3 or AP-7.4).

Intake has no tools: it cannot look anything up or ask for any change.
"""

from pathlib import Path

from procure_to_pay_agent.guardrails.answer_forms import InvoiceReading, as_invoice
from procure_to_pay_agent.guardrails.injection_detector import find_injection
from procure_to_pay_agent.harness.audit_steps import StepRecorder
from procure_to_pay_agent.harness.model_calls import ModelCaller
from procure_to_pay_agent.problems import AgentProblem
from procure_to_pay_agent.reading.page_pictures import page_pictures
from procure_to_pay_agent.reading.pdf_text import as_model_text, has_text_layer, pdf_text_pages
from procure_to_pay_agent.reading.vision_reader import read_pictures
from procure_to_pay_agent.reasoning.matching import check_invoice_math
from procure_to_pay_agent.reasoning.rules import cite

INSTRUCTIONS = (Path(__file__).resolve().parents[1] / "prompts" / "intake.txt").read_text()
MUST_BE_READ = {"supplier_name": "supplier name", "invoice_number": "invoice number", "invoice_date": "invoice date",
                "po_number": "PO number", "subtotal": "subtotal", "total": "total"}


class NotAnInvoice(AgentProblem):
    def __init__(self):
        super().__init__("This is not an invoice.")


def maths_proof(invoice: dict) -> dict:
    """AC4. The key details must be present (AP-7.4) and the arithmetic must hold (AP-5.1 to AP-5.3)."""
    missing = [label for name, label in MUST_BE_READ.items() if invoice.get(name) in (None, "")]
    if not invoice.get("lines"):
        missing.append("item lines")
    if missing:
        return {"passed": False, "rules_checked": [cite("AP-7.4")], "issues": [{
            "rule": "AP-7.4", "citation": cite("AP-7.4"),
            "message": f"could not read the {', '.join(missing)} with confidence"}]}
    return check_invoice_math(invoice)


class Intake:
    def __init__(self, text_caller: ModelCaller, vision_caller: ModelCaller, recorder: StepRecorder):
        self.text_caller, self.vision_caller, self.recorder = text_caller, vision_caller, recorder

    async def read_invoice(self, state: dict) -> dict:
        file = state["file"]
        text_pages = pdf_text_pages(file.content) if file.kind == "pdf" else []
        by_text = has_text_layer(text_pages)
        pictures = [] if by_text else page_pictures(file)
        how = (f"read {len(text_pages)} page{'s' * (len(text_pages) != 1)} from the PDF text" if by_text else
               f"read {len(pictures)} page{'s' * (len(pictures) != 1)} with the vision model")

        reading = await self._read(by_text, text_pages, pictures, INSTRUCTIONS)
        if not reading.is_invoice:
            await self.recorder.record("intake", "not an invoice", "refused", {"file": file.file_name})
            raise NotAnInvoice()
        invoice = as_invoice(reading)
        proof = maths_proof(invoice)
        await self.recorder.record("intake", how, "success", {"lines": len(invoice["lines"]), "pages": file.pages})

        if not proof["passed"]:
            problems = "; ".join(issue["message"] for issue in proof["issues"])
            await self.recorder.record("intake", "maths proof failed, reading once more", "error",
                                       {"problems": problems[:500]})
            again = INSTRUCTIONS + ("\n\nA first reading of this invoice did not add up: " + problems +
                                    ". Read it again carefully and copy every figure exactly as printed.")
            reading = await self._read(by_text, text_pages, pictures, again)
            if reading.is_invoice:
                invoice = as_invoice(reading)
                proof = {**maths_proof(invoice), "read_twice": True}
        await self.recorder.record("intake", "maths proof " + ("passed" if proof["passed"] else "failed"),
                                   "success" if proof["passed"] else "error",
                                   {"issues": [issue["message"] for issue in proof["issues"]][:10]})
        invoice_text = as_model_text(text_pages) if by_text else ""
        # Prompt-injection check over everything read: the PDF text (which can hide white or tiny text)
        # and the words the model copied (a photo can show printed orders too).
        phrases = find_injection(invoice_text + "\n" + " ".join(
            str(value) for line in invoice["lines"] for value in line.values() if isinstance(value, str)))
        if phrases:
            await self.recorder.record("intake", "possible prompt injection", "refused", {"phrases": phrases})
        return {"invoice": invoice, "maths": proof, "invoice_text": invoice_text,
                "injection_suspected": bool(phrases), "injection_phrases": phrases}

    async def _read(self, by_text: bool, text_pages: list[str], pictures: list[bytes], instructions: str) -> InvoiceReading:
        if by_text:
            return await self.text_caller.ask_for_form("intake", instructions, as_model_text(text_pages), InvoiceReading)
        return await read_pictures(self.vision_caller, instructions, pictures)
