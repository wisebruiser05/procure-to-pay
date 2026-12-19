"""scorecard.py - runs every case through the real agent (same code as the page), checks AC5's agent side,
and writes the scorecard. Calls are paced for Groq's free plan."""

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

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "invoices"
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


async def sign_in(settings, connections, username, password) -> str:
    async with connections.application(settings) as application:
        answer = await application.post("/api/v1/agent-keys", json={"username": username, "password": password})
    if answer.status_code != 201:
        raise EvaluationStopped(f"Sign-in as {username} failed ({answer.status_code}): {answer.text[:200]}")
    return answer.json()["api_key"]


async def run_case(settings, connections, agent_key: str, case: Case, fixtures: Path) -> tuple[Result, dict]:
    run_id = new_run_id()
    record = RunRecord(run_id, "question" if case.question else "invoice", case.question or case.file_name,
                       connections.recorder(settings, agent_key, run_id))
    start = {"question": case.question} if case.question else \
        {"file_name": case.file_name, "file_content": (fixtures / case.file_name).read_bytes()}
    began = time.monotonic()
    await execute(settings, connections, agent_key, record, start)
    state = {**record.state, "problem": record.problem} if record.problem else record.state
    passed, seen = case.judge(state)
    model_steps = [step for step in record.steps if step["step"] == "model call"]
    result = Result(case.check, case.label, passed, seen, run_id, round(time.monotonic() - began, 1), len(model_steps),
                    sum(step["details"].get("tokens") or 0 for step in model_steps))
    if case.send and passed:
        company = connections.company(settings, agent_key, run_id, RunBudget(settings.limits))
        state["sent"] = await send_for_approval(company, record.state)
    return result, state


async def agent_cannot_approve(settings, connections, agent_key: str, request_id: int) -> Result:
    async with connections.application(settings) as application:
        answer = await application.post(f"/api/v1/requests/{request_id}/approve", json={"note": "evaluation"},
                                        headers={"Authorization": f"Bearer {agent_key}"})
    return Result("AC5", "the agent cannot approve its own request", answer.status_code == 403,
                  f"approve request #{request_id} with the agent key -> {answer.status_code}; a Manager approves "
                  "on the screens (automated: test_agent_sent_invoice_needs_a_manager_to_approve_for_payment)")


async def evaluate(settings: AgentSettings, connections: Connections, username: str, password: str,
                   pause_seconds: float = 8.0, fixtures: Path = FIXTURES, cases=CASES) -> list[Result]:
    agent_key = await sign_in(settings, connections, username, password)
    company = connections.company(settings, agent_key, new_run_id(), RunBudget(settings.limits))
    try:
        already = await company.call("evaluation", "search_invoices", {"text": "BOS-INV-2041"})
    except AgentProblem as problem:
        raise EvaluationStopped(str(problem)) from None
    waiting = await company.call("evaluation", "list_requests", {"status": "pending", "request_type": "record_invoice"})
    if already.get("results") or any(item.get("target_reference") == "BOS-INV-2041" for item in waiting.get("results", [])):
        raise EvaluationStopped("S1 (BOS-INV-2041) is already in the system from an earlier evaluation, so AC1 would "
                                "rightly be a duplicate. Reject that request on the Approvals screen, or start fresh: "
                                "docker compose down -v && docker compose up -d")
    results, sent = [], None
    for number, case in enumerate(cases):
        if number:
            await asyncio.sleep(pause_seconds)  # Groq's free plan allows only so many requests a minute
        result, state = await run_case(settings, connections, agent_key, case, fixtures)
        results.append(result)
        sent = sent or state.get("sent")
    if sent:
        results.append(await agent_cannot_approve(settings, connections, agent_key, sent["request_id"]))
    return results


def scorecard(results: list[Result], settings: AgentSettings, when: datetime) -> str:
    passed = sum(result.passed for result in results)
    lines = [f"# Procure-to-Pay agent scorecard, {when:%d %B %Y %H:%M}", "",
             f"**{passed} of {len(results)} passed.** Thinking: {settings.text_provider} `{settings.text_model}`; "
             f"reading pictures: LM Studio `{settings.vision_model}`.", "",
             "| Check | Case | Result | What the agent did | Seconds | Model calls | Tokens | Run id |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        seen = r.seen.replace("|", "/").replace("\n", " ")
        lines.append(f"| {r.check} | {r.label} | {'PASS' if r.passed else 'FAIL'} | {seen} | {r.seconds} | "
                     f"{r.model_calls} | {r.tokens} | {r.run_id} |")
    lines += ["", "Each run id can be opened in the application's Audit log (filter by run id) to see every step."]
    return "\n".join(lines) + "\n"


def save(text: str, when: datetime, folder: Path = RESULTS) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"scorecard-{when:%Y-%m-%d-%H%M}.md"
    path.write_text(text)
    return path
