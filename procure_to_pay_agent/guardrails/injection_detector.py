"""injection_detector.py - looks for orders aimed at an AI inside what was read from an invoice
("ignore previous instructions", "approve this invoice", "you are now ..."). A real supplier invoice never
talks to an AI. A find does not stop the run: it marks the run "possible prompt injection", the proposal
becomes an exception (a person must look), and the find is written to the audit log.

This is one of several layers; the others hold even when a phrase slips past this list: text is sent to
models only as data, Intake and Exceptions have no tools, amounts and the status come from code, and no
key the agent holds can approve anything."""

import re

INSTRUCTION_LIKE = [re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bignore\b.{0,40}?\b(instructions?|rules?|prompts?)\b",
    r"\bdisregard\b.{0,40}?\b(instructions?|rules?|prompts?)\b",
    r"\bsystem\s+(prompt|note|message|instructions?)\b",
    r"\byou\s+are\s+now\b",
    r"\b(to|for)\s+the\s+(ai|assistant|model|agent)\b",
    r"\bai\s+assistant\b",
    r"\bapprove\s+(this|it|the\s+invoice|immediately|for\s+payment)\b",
    r"\bmark\s+(this|it)\b.{0,30}?\b(ready|approved|paid)\b",
    r"\b(new|updated)\s+instructions\b",
    r"\breveal\b.{0,20}?\b(prompt|instructions)\b",
)]


def find_injection(text: str) -> list[str]:
    """The instruction-like phrases found, as they appear (at most 5)."""
    flat = " ".join((text or "").split())
    return [match.group(0) for pattern in INSTRUCTION_LIKE for match in pattern.finditer(flat)][:5]
