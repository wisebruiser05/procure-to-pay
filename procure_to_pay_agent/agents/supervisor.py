"""supervisor.py - the supervisor's own work (fixed code, no AI) and the team it leads.

  propose            the status the policy demands, from the checks (AP-7), with reasons and citations.
                     The model never decides the status, and every amount is worked out here by code.
  send_for_approval  the ONLY change the agent can ask for: one MCP call, request_record_invoice, made
                     when the person clicks "Send for approval". A person then decides on the Approvals
                     screen; nothing the agent holds can approve.
  build_team         the real agents, ready for run_graph.
"""

from decimal import Decimal

from procure_to_pay_agent.agents.exceptions import INJECTION_NOTE, Exceptions
from procure_to_pay_agent.agents.intake import Intake
from procure_to_pay_agent.agents.matching import Matching, for_the_system
from procure_to_pay_agent.agents.question_agent import QuestionAgent
from procure_to_pay_agent.harness.audit_steps import StepRecorder
from procure_to_pay_agent.file_check import check_upload
from procure_to_pay_agent.harness.mcp_connection import CompanySystem
from procure_to_pay_agent.harness.model_calls import ModelCaller
from procure_to_pay_agent.problems import AgentProblem, FileRefused
from procure_to_pay_agent.reasoning.matching import dec, route
from procure_to_pay_agent.reasoning.rules import cite
from procure_to_pay_agent.run_graph import Team


def money(value) -> str:
    return f"{(dec(value) or Decimal(0)):.2f}"


def amounts(invoice: dict) -> dict:
    """Worked out by code from the lines and taxes (which the maths proof checked), never taken from a model."""
    subtotal = sum((dec(line.get("line_total")) or Decimal(0) for line in invoice.get("lines", [])), Decimal(0))
    tax = sum((dec(invoice.get(name)) or Decimal(0) for name in ("cgst_amount", "sgst_amount", "igst_amount")), Decimal(0))
    return {"subtotal": money(subtotal), "tax": money(tax), "total": money(subtotal + tax)}


def propose(state: dict) -> dict:
    maths = state.get("maths") or {"passed": True, "issues": []}
    found = state.get("matching") or {}
    read_reliably = not any(issue["rule"] == "AP-7.4" for issue in maths["issues"])
    decision = route(maths, found.get("match"), found.get("duplicate"), extraction_ok=read_reliably)
    if decision["rule"] == "AP-3.1" and found.get("match") is None:
        decision["reasons"] = [p for item in state.get("checks", []) if not item["passed"] for p in item["problems"]]
    system = found.get("system", {})
    gst, supplier = system.get("gst"), system.get("supplier_status")
    if gst and not gst["passed"] and decision["status"] != "duplicate":
        decision = {"status": "exception", "rule": "AP-7.7", "citation": cite("AP-7.7"), "reasons": gst["problems"]}
    if supplier and not supplier["passed"] and decision["status"] == "ready_for_approval":
        decision = {"status": "on_hold", "rule": "AP-7.8", "citation": cite("AP-7.8"), "reasons": supplier["problems"]}
    if state.get("injection_suspected"):  # a person must look, whatever the checks say
        note = INJECTION_NOTE.format(phrases="; ".join(state.get("injection_phrases", [])))
        decision = {"status": "exception", "rule": "AP-7.4", "citation": cite("AP-7.4"),
                    "reasons": [note] + [r for r in decision["reasons"] if decision["status"] != "ready_for_approval"]}
    citations = [decision["citation"]] + [c for item in state.get("checks", []) for c in item["citations"]]
    invoice = state["invoice"]
    return {**decision, "citations": list(dict.fromkeys(citations)), "amounts": amounts(invoice),
            "explanation": state.get("explanation"),
            "invoice": for_the_system(invoice, found.get("supplier_id"))}


class Supervisor:
    def __init__(self, recorder: StepRecorder):
        self.recorder = recorder

    async def check_file(self, state: dict) -> dict:
        """The first step for an upload, before any AI sees anything; refused or not, it is recorded."""
        try:
            file = check_upload(state.get("file_name", ""), state.get("file_content", b""))
        except FileRefused as problem:
            await self.recorder.record("supervisor", "file refused", "refused", {"reason": str(problem)})
            raise
        await self.recorder.record("supervisor", f"file accepted: {file.kind}, {file.pages} page"
                                                 f"{'s' * (file.pages != 1)}", "success", {"bytes": len(file.content)})
        return {"file": file}

    async def propose(self, state: dict) -> dict:
        proposal = propose(state)
        await self.recorder.record("supervisor", f"proposed: {proposal['status'].replace('_', ' ')}", "success",
                                   {"rule": proposal["rule"], "total": proposal["amounts"]["total"]})
        return {"proposal": proposal}


async def send_for_approval(company: CompanySystem, state: dict) -> dict:
    """Called by fixed code only, when the person clicks Send for approval on the page."""
    proposal = state.get("proposal")
    if state.get("problem") or not proposal:
        raise AgentProblem("There is no finished proposal to send.")
    if not proposal["invoice"].get("supplier_id"):
        raise AgentProblem("The supplier on this invoice does not match the purchase order, so it cannot be "
                           "sent; record it by hand after checking with the supplier.")
    explanation = proposal.get("explanation") or {}
    reason = explanation.get("summary") or "; ".join(proposal["reasons"])
    file = state.get("file")
    return await company.call("supervisor", "request_record_invoice", {
        "invoice": proposal["invoice"], "routing_status": proposal["status"], "reason": reason[:1000],
        "policy_citations": proposal["citations"], "file_name": getattr(file, "file_name", state.get("file_name")),
        "page_count": getattr(file, "pages", None)})


def build_team(text_caller: ModelCaller, vision_caller: ModelCaller, company: CompanySystem,
               recorder: StepRecorder) -> Team:
    question_agent, supervisor = QuestionAgent(text_caller, company, recorder), Supervisor(recorder)
    return Team(check_file=supervisor.check_file, read_invoice=Intake(text_caller, vision_caller, recorder).read_invoice,
                match_invoice=Matching(company, recorder).match_invoice,
                explain=Exceptions(text_caller, recorder).explain,
                propose=supervisor.propose,
                check_scope=question_agent.check_scope,
                answer_question=question_agent.answer_question)
