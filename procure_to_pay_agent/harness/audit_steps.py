"""audit_steps.py - every step of a run is written down.

  ApplicationStepRecorder   writes each step into the application's audit log (POST /api/v1/agent-steps,
                            with the page key, the person acting and the run id), so a run reads as one
                            story there
  MemoryStepRecorder        keeps the steps in a list: for the tests, and for the page's live step list

Both are given the same thing: which agent, what it did, how it went, and details such as the model,
the time taken and the tokens used. Personal data is masked by the application before it is stored.
"""

import logging
from typing import Protocol

import httpx

logger = logging.getLogger("procure_to_pay_agent.steps")


class StepRecorder(Protocol):
    async def record(self, agent: str, step: str, outcome: str = "success", details: dict | None = None) -> None: ...


class MemoryStepRecorder:
    def __init__(self):
        self.steps: list[dict] = []

    async def record(self, agent: str, step: str, outcome: str = "success", details: dict | None = None) -> None:
        self.steps.append({"agent": agent, "step": step, "outcome": outcome, "details": details or {}})


class ApplicationStepRecorder(MemoryStepRecorder):
    """Keeps the steps (for the page) and writes each one to the application's audit log."""

    def __init__(self, application_url: str, page_key: str, acting_as: str, run_id: str,
                 transport: httpx.AsyncBaseTransport | None = None):
        super().__init__()
        self.address = f"{application_url.rstrip('/')}/api/v1/agent-steps"
        self.headers = {"Authorization": f"Bearer {page_key}", "X-Acting-As": acting_as, "X-Channel": "agent",
                        "X-Run-Id": run_id}
        self.transport = transport

    async def record(self, agent: str, step: str, outcome: str = "success", details: dict | None = None) -> None:
        await super().record(agent, step, outcome, details)
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=10) as client:
                answer = await client.post(self.address, headers=self.headers,
                                           json={"agent": agent, "step": step[:120], "outcome": outcome,
                                                 "details": details or {}})
            answer.raise_for_status()
        except httpx.HTTPError:  # the run goes on; the gap is reported loudly in the agent's own log
            logger.exception("Could not write agent step to the audit log: %s / %s", agent, step)
