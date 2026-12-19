"""problems.py - everything that can stop an agent run, each with a message a person can read.

A run never crashes: every step catches these, the run ends, and the page shows the message.
"""


class AgentProblem(Exception):
    """Something stopped the run. str(problem) is shown to the person as it is."""


class LimitReached(AgentProblem):
    """The run used up one of its limits (model calls, look-ups or time)."""


class ModelUnavailable(AgentProblem):
    """The model could not be reached, did not answer in time, stayed busy, or answered in the wrong form."""


class ToolRefused(AgentProblem):
    """The company system said no: the person's role may not do this (MCP answer 'REFUSED: ...')."""


class ToolFailed(AgentProblem):
    """The company system could not do it: a rule, a missing record, or the system unreachable ('ERROR: ...')."""


class FileRefused(AgentProblem):
    """The uploaded file cannot be accepted (type, size or pages)."""
