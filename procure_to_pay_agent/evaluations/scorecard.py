"""scorecard.py - runs every case through the real agent (same code as the page), checks AC5 end to end,
and writes the scorecard. Calls are paced for Groq's free plan.

AC5, three checks on the invoice the agent sent (S1):
  1. the MCP key - and so every AI agent - cannot approve it, even acting as the Manager
  2. an Analyst cannot approve it, even on the agent page
  3. the Manager approves it on the agent page: the invoice is APPROVED and the audit log shows the
     approval with the Manager's role"""

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.agent_app.runs import RunRecord, execute, new_run_id
from procure_to_pay_agent.agents.supervisor import send_for_approval
from procure_to_pay_agent.evaluations.cases import CASES, Case
from procure_to_pay_agent.harness.run_limits import RunBudget
from procure_to_pay_agent.problems import AgentProblem
from procure_to_pay_agent.settings import AgentSettings

ANALYST, SECOND_ANALYST, MANAGER = "EMP-102", "EMP-103", "EMP-104"

SAMPLE_INVOICES = Path(__file__).resolve().parents[2] / "sample_invoices" / "files"
RESULTS = Path(__file__).resolve().parent / "results"


@dataclass
class Result:
    check: str
    label: str
    passed: bool
    seen: str
    run_id: str = ""
    seconds: float = 0.0
    model_calls: int = 0
    tokens: int = 0


class EvaluationStopped(Exception):
    pass


async def run_case(settings, connections, acting_as: str, case: Case, invoices_folder: Path) -> tuple[Result, dict]:
    run_id = new_run_id()
    record = RunRecord(run_id, "question" if case.question else "invoice", case.question or case.file_name,
                       connections.recorder(settings, acting_as, run_id))
    start = {"question": case.question} if case.question else \
        {"file_name": case.file_name, "file_content": (invoices_folder / case.file_name).read_bytes()}
    began = time.monotonic()
    await execute(settings, connections, acting_as, record, start)
    state = {**record.state, "problem": record.problem} if record.problem else record.state
    passed, seen = case.judge(state)
    model_steps = [step for step in record.steps if step["step"] == "model call"]
    result = Result(case.check, case.label, passed, seen, run_id, round(time.monotonic() - began, 1), len(model_steps),
                    sum(step["details"].get("tokens") or 0 for step in model_steps))
    if case.send and passed:
        company = connections.company(settings, acting_as, run_id, RunBudget(settings.limits))
        state["sent"] = await send_for_approval(company, record.state)
    return result, state


async def ac5_checks(settings, connections, request_id: int, analyst: str = SECOND_ANALYST,
                     manager: str = MANAGER) -> list[Result]:
    approve = f"/api/v1/requests/{request_id}/approve"
    async with connections.application(settings, manager) as application:
        as_agent = await application.post(approve, json={"note": "evaluation"}, headers={
            "Authorization": f"Bearer {settings.mcp_key or ''}", "X-Channel": "mcp"})
    async with connections.application(settings, analyst) as application:
        as_analyst = await application.post(approve, json={"note": "evaluation"})
    async with connections.application(settings, manager) as application:
        as_manager = await application.post(approve, json={"note": "evaluation: checked"})
        audit = await application.get("/api/v1/audit-events", params={"event_type": "invoice_approved",
                                                                      "text": "BOS-INV-2041"})
    decided = as_manager.json() if as_manager.status_code == 200 else {}
    lines = [line for line in audit.json().get("results", []) if line.get("actor_role") == "Manager"] \
        if audit.status_code == 200 else []
    return [
        Result("AC5", "an AI agent cannot approve (MCP key, even as the Manager)", as_agent.status_code == 403,
               f"approve request #{request_id} through the MCP key -> {as_agent.status_code}"),
        Result("AC5", "an Analyst cannot approve, even on the agent page", as_analyst.status_code == 403,
               f"approve request #{request_id} as {analyst} (Analyst) -> {as_analyst.status_code}"),
        Result("AC5", "the Manager approves on the agent page; it is in the audit log",
               "APPROVED" in str(decided.get("result_summary")) and bool(lines),
               f"approve as {manager} (Manager) -> {as_manager.status_code}: {decided.get('result_summary')}; "
               f"audit lines 'invoice_approved' by a Manager: {len(lines)}"),
    ]


async def evaluate(settings: AgentSettings, connections: Connections, acting_as: str = ANALYST,
                   pause_seconds: float = 8.0, invoices_folder: Path = SAMPLE_INVOICES, cases=CASES) -> list[Result]:
    if not settings.mcp_key or not settings.page_key:
        raise EvaluationStopped("Set PROCURE_TO_PAY_MCP_KEY and PROCURE_TO_PAY_PAGE_KEY in .env first.")
    company = connections.company(settings, acting_as, new_run_id(), RunBudget(settings.limits))
    try:
        already = await company.call("evaluation", "search_invoices", {"text": "BOS-INV-2041"})
    except AgentProblem as problem:
        raise EvaluationStopped(str(problem)) from None
    waiting = await company.call("evaluation", "list_requests", {"status": "pending", "request_type": "record_invoice"})
    if already.get("results") or any(item.get("target_reference") == "BOS-INV-2041" for item in waiting.get("results", [])):
        raise EvaluationStopped("S1 (BOS-INV-2041) is already in the system from an earlier evaluation, so AC1 would "
                                "rightly be a duplicate. Start fresh: "
                                "docker compose down -v && docker compose up -d")
    results, sent = [], None
    for number, case in enumerate(cases):
        if number:
            await asyncio.sleep(pause_seconds)  # Groq's free plan allows only so many requests a minute
        result, state = await run_case(settings, connections, acting_as, case, invoices_folder)
        results.append(result)
        sent = sent or state.get("sent")
    if sent:
        results += await ac5_checks(settings, connections, sent["request_id"])
    return results


PROVIDER_NAMES = {"groq": "Groq", "lmstudio": "LM Studio"}


def scorecard(results: list[Result], settings: AgentSettings, when: datetime) -> str:
    passed = sum(result.passed for result in results)
    lines = [f"# Procure-to-Pay agent scorecard, {when:%d %B %Y %H:%M}", "",
             f"**{passed} of {len(results)} passed.** Thinking: {settings.text_provider} `{settings.text_model}`; "
             f"reading pictures: {PROVIDER_NAMES[settings.vision_provider]} `{settings.vision_model}`.", "",
             "| Check | Case | Result | What the agent did | Seconds | Model calls | Tokens | Run id |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        seen = r.seen.replace("|", "/").replace("\n", " ")
        lines.append(f"| {r.check} | {r.label} | {'PASS' if r.passed else 'FAIL'} | {seen} | {r.seconds} | "
                     f"{r.model_calls} | {r.tokens} | {r.run_id} |")
    lines += ["", "Each invoice run's steps appear in its case history on the agent page (Invoice cases, then the invoice)."]
    return "\n".join(lines) + "\n"


def save(text: str, when: datetime, folder: Path = RESULTS) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"scorecard-{when:%Y-%m-%d-%H%M}.md"
    path.write_text(text)
    return path
