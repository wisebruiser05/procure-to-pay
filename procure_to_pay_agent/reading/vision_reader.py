"""vision_reader.py - reads scans and photos with the vision model (Qwen on Groq, or one in LM Studio): one call per page
(a 7B model reads one page well, and a 3-page invoice stays within the run's model calls), then
the pages are joined into one reading."""

from procure_to_pay_agent.guardrails.answer_forms import InvoiceReading, join_pages
from procure_to_pay_agent.harness.model_calls import ModelCaller


async def read_pictures(caller: ModelCaller, instructions: str, pictures: list[bytes]) -> InvoiceReading:
    readings = []
    for number, picture in enumerate(pictures, 1):
        readings.append(await caller.ask_for_form(
            "intake", instructions, f"Page {number} of {len(pictures)} of the uploaded file, as a picture.",
            InvoiceReading, images=[picture]))
    return join_pages(readings)
