"""question_agent.py - answers typed questions about AP work, with look-ups only.

  check_scope      the length limit (1,000 characters), then a short model call: is this about the
                   company's AP work? Not in scope, or unsure: "I can't help with that."
  answer_question  look-up tools only (no request_* tool is even offered), at most 6 look-ups per question.
                   Results go back to the model as data. The answer may cite only what a look-up returned;
                   an invented citation is pointed out once, then a safe sentence is shown instead.
"""

import json
from pathlib import Path

from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from procure_to_pay_agent.guardrails.citation_check import citations_in, invented
from procure_to_pay_agent.harness.audit_steps import StepRecorder
from procure_to_pay_agent.harness.mcp_connection import CompanySystem
from procure_to_pay_agent.harness.model_calls import ModelCaller
from procure_to_pay_agent.problems import AgentProblem, ToolFailed, ToolRefused

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
LOOK_UP_TOOLS = ("who_am_i", "search_suppliers", "get_supplier", "search_purchase_orders", "get_purchase_order",
                 "get_goods_receipts", "search_invoices", "get_invoice", "list_requests", "get_request",
                 "search_documents", "get_document_section", "get_contract_price")
LONGEST_QUESTION = 1000
COULD_NOT_CONFIRM = ("I couldn't confirm that from the company's records, so I won't guess. Try asking about a "
                     "specific invoice, purchase order, supplier or policy rule.")


class ScopeVerdict(BaseModel):
    in_scope: bool


class QuestionAgent:
    def __init__(self, text_caller: ModelCaller, company: CompanySystem | None, recorder: StepRecorder):
        self.caller, self.company, self.recorder = text_caller, company, recorder

    async def check_scope(self, state: dict) -> dict:
        question = state["question"].strip()
        if len(question) > LONGEST_QUESTION:
            raise AgentProblem(f"Questions can be at most {LONGEST_QUESTION:,} characters; this one has {len(question):,}.")
        verdict = await self.caller.ask_for_form("scope-check", (PROMPTS / "scope_check.txt").read_text(),
                                                 question, ScopeVerdict)
        await self.recorder.record("scope-check", "in scope" if verdict.in_scope else "not in scope",
                                   "success" if verdict.in_scope else "refused")
        return {"in_scope": verdict.in_scope}

    async def answer_question(self, state: dict) -> dict:
        tools = await self.company.tool_list(LOOK_UP_TOOLS)
        returned: list[str] = []

        async def run_tool(name: str, arguments: dict) -> str:
            self.caller.budget.spend_tool_call()
            if name not in LOOK_UP_TOOLS:
                return f"ERROR: {name} is not one of your look-up tools."
            try:
                result = json.dumps(await self.company.call("question-agent", name, arguments), ensure_ascii=False)
            except ToolRefused as problem:
                result = f"REFUSED: {problem}"
            except ToolFailed as problem:
                result = f"ERROR: {problem}"
            returned.append(result)
            return result

        instructions = (PROMPTS / "question_agent.txt").read_text()
        answer, conversation = await self.caller.ask_with_tools("question-agent", instructions, state["question"],
                                                                tools, run_tool)
        wrong = invented(citations_in(answer), citations_in(" ".join(returned)))
        if wrong:
            await self.recorder.record("question-agent", "citation check: asked again", "error", {"invented": wrong})
            note = HumanMessage(f"Your answer cites {', '.join(wrong)}, which none of the look-ups returned. "
                                "Answer again, citing only what the look-ups returned.")
            answer, _ = await self.caller.ask_with_tools("question-agent", instructions, state["question"], tools,
                                                         run_tool, earlier=[*conversation, note])
            if invented(citations_in(answer), citations_in(" ".join(returned))):
                await self.recorder.record("question-agent", "citation check: answer withheld", "error")
                answer = COULD_NOT_CONFIRM
        await self.recorder.record("question-agent", f"answered after {len(returned)} look-ups")
        return {"answer": answer}
