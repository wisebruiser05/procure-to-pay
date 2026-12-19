"""citation_check.py - an AI may cite only what the company's records gave it.

A citation looks like "ap-policy.pdf §AP-4.1" or "contract-ironclad.pdf §3.1". The Exceptions agent may
cite only rules that Matching's checks found; the question agent only what its look-ups returned. Anything
else is "invented": the agent is asked once more, then a safe fixed text is used instead."""

import re

CITATION = re.compile(r"[a-z0-9][a-z0-9-]*\.pdf\s*§\s*[A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9]")


def normal(citation: str) -> str:
    file_name, section = citation.split("§", 1)
    return f"{file_name.strip()} §{section.strip()}"


def citations_in(text: str) -> list[str]:
    return [normal(found) for found in CITATION.findall(text or "")]


def invented(cited: list[str], allowed: list[str]) -> list[str]:
    allowed_set = {normal(citation) for citation in allowed}
    return sorted({normal(citation) for citation in cited} - allowed_set)
