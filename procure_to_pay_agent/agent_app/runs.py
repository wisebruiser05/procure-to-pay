"""runs.py - one agent run (a question or an uploaded invoice), working in the background while the page
shows its steps. Whatever happens, the run ends with a result or a readable message, never a crash."""

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.agents.supervisor import build_team
from procure_to_pay_agent.harness.audit_steps import MemoryStepRecorder
from procure_to_pay_agent.harness.model_calls import ModelCaller
from procure_to_pay_agent.harness.run_limits import RunBudget
from procure_to_pay_agent.problems import AgentProblem
from procure_to_pay_agent.run_graph import run_once
from procure_to_pay_agent.settings import AgentSettings

logger = logging.getLogger("procure_to_pay_agent.runs")
SOMETHING_WENT_WRONG = ("Something went wrong inside the agent, so this run was stopped. Please try again; if it "
                        "keeps happening, the agent app's log has the details.")


def new_run_id() -> str:
    return "run-" + secrets.token_hex(8)


@dataclass
class RunRecord:
    run_id: str
    kind: str  # "question" or "invoice"
    label: str  # the question, or the file name
    recorder: MemoryStepRecorder
    state: dict = field(default_factory=dict)
    problem: str | None = None
    sent: dict | None = None
    send_problem: str | None = None
    task: asyncio.Task | None = None
    chat_id: int | None = None  # a question's chat on the Ask page

    @property
    def done(self) -> bool:
        return self.task is None or self.task.done()

    @property
    def steps(self) -> list[dict]:
        return self.recorder.steps


async def execute(settings: AgentSettings, connections: Connections, acting_as: str, record: RunRecord, start: dict,
                  when_done: Callable[[RunRecord], Awaitable[None]] | None = None):
    budget = RunBudget(settings.limits)
    try:
        text = ModelCaller(connections.text_model(settings), settings.text_model, budget, record.recorder)
        vision = ModelCaller(connections.vision_model(settings), settings.vision_model, budget, record.recorder)
        team = build_team(text, vision, connections.company(settings, acting_as, record.run_id, budget), record.recorder)
        record.state = await run_once(team, {"run_id": record.run_id, **start})
        record.problem = record.state.get("problem")
    except AgentProblem as problem:
        record.problem = str(problem)
    except Exception:
        logger.exception("Agent run %s failed", record.run_id)
        record.problem = SOMETHING_WENT_WRONG
    if when_done:  # e.g. save a question's answer in its chat; a failure here must not lose the run
        try:
            await when_done(record)
        except Exception:
            logger.exception("Saving the result of run %s failed", record.run_id)
