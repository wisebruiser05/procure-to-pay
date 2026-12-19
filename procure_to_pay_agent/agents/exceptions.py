"""exceptions.py - Exceptions: explains in plain words why checks failed, and what to do next.

It sees only Matching's failed checks (as data) and has no tools. The citation check: it may cite only
what those checks cite. An invented citation is pointed out once; if it invents again, a fixed template
built from the checks themselves is used instead, so a made-up rule never reaches a person.
"""

import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field

from procure_to_pay_agent.guardrails.citation_check import citations_in, invented
from procure_to_pay_agent.harness.audit_steps import StepRecorder
from procure_to_pay_agent.harness.model_calls import ModelCaller
from procure_to_pay_agent.reasoning.rules import cite

INSTRUCTIONS = (Path(__file__).resolve().parents[1] / "prompts" / "exceptions.txt").read_text()
INJECTION_NOTE = ("possible prompt injection: the invoice contains hidden instructions aimed at an AI "
                  "({phrases}); a person must check the original")
TEMPLATE_STEPS = ["Open the failed checks below and compare them with the original invoice.",
                  "Contact the supplier if a corrected invoice or credit note is needed."]


class Explanation(BaseModel):
    summary: str = Field(max_length=1200)
    next_steps: list[str] = Field(default_factory=list, max_length=5)
    citations: list[str] = Field(default_factory=list)


def failed_findings(state: dict) -> tuple[list[dict], list[str]]:
    failed = [item for item in state.get("checks", []) if not item["passed"]]
    allowed = [citation for item in failed for citation in item["citations"]]
    if state.get("injection_suspected"):
        failed.append({"name": "Prompt-injection check", "passed": False,
                       "problems": [INJECTION_NOTE.format(phrases="; ".join(state.get("injection_phrases", [])))],
                       "citations": [cite("AP-7.4")]})
        allowed.append(cite("AP-7.4"))
    return failed, allowed


def template_explanation(failed: list[dict], allowed: list[str]) -> dict:
    problems = [problem for item in failed for problem in item["problems"]]
    return {"summary": "; ".join(problems) or "Some checks failed.", "next_steps": TEMPLATE_STEPS,
            "citations": sorted(set(allowed)), "from_template": True}


class Exceptions:
    def __init__(self, text_caller: ModelCaller, recorder: StepRecorder):
        self.caller, self.recorder = text_caller, recorder

    async def explain(self, state: dict) -> dict:
        failed, allowed = failed_findings(state)
        data = json.dumps({"failed_checks": failed}, ensure_ascii=False, indent=1)
        answer = await self.caller.ask_for_form("exceptions", INSTRUCTIONS, data, Explanation)
        wrong = self.invented_in(answer, allowed)
        if wrong:
            await self.recorder.record("exceptions", "citation check: asked again", "error", {"invented": wrong})
            correction = HumanMessage(f"Your answer cited {', '.join(wrong)}, which the checks did not. Use only "
                                      f"these citations: {', '.join(sorted(set(allowed))) or 'none'}. Answer again.")
            answer = await self.caller.ask_for_form("exceptions", INSTRUCTIONS, data, Explanation,
                                                    follow_up=[AIMessage(answer.model_dump_json()), correction])
            if self.invented_in(answer, allowed):
                await self.recorder.record("exceptions", "citation check: template used", "error")
                return {"explanation": template_explanation(failed, allowed)}
        await self.recorder.record("exceptions", f"explained {len(failed)} failed check{'s' * (len(failed) != 1)}")
        return {"explanation": {**answer.model_dump(), "from_template": False}}

    @staticmethod
    def invented_in(answer: Explanation, allowed: list[str]) -> list[str]:
        written = " ".join([answer.summary, *answer.next_steps])
        return invented([*answer.citations, *citations_in(written)], allowed)
