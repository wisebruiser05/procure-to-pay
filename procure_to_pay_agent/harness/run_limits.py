"""run_limits.py - every run has limits, so a confused model or a slow system can never run on forever
(or use up the free Groq allowance)."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from procure_to_pay_agent.problems import LimitReached


@dataclass(frozen=True)
class RunLimits:
    model_calls: int = 12  # per run
    tool_calls: int = 6  # look-ups the question agent may make
    seconds_per_model_call: int = 60
    seconds_per_run: int = 180


class RunBudget:
    """What one run has used so far. Every model call and look-up is spent here first."""

    def __init__(self, limits: RunLimits, clock: Callable[[], float] = time.monotonic):
        self.limits, self.clock = limits, clock
        self.started = clock()
        self.model_calls = self.tool_calls = 0

    def check_time(self) -> None:
        if self.clock() - self.started > self.limits.seconds_per_run:
            raise LimitReached(f"The run took longer than {self.limits.seconds_per_run // 60} minutes and was "
                               "stopped. Please try again.")

    def spend_model_call(self) -> None:
        self.check_time()
        if self.model_calls >= self.limits.model_calls:
            raise LimitReached(f"The run used its {self.limits.model_calls} model calls and was stopped.")
        self.model_calls += 1

    def spend_tool_call(self) -> None:
        self.check_time()
        if self.tool_calls >= self.limits.tool_calls:
            raise LimitReached(f"The question needed more than {self.limits.tool_calls} look-ups and was stopped. "
                               "Try asking something narrower.")
        self.tool_calls += 1
