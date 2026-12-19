"""run_graph.py - the supervisor's route through the agents, as a LangGraph graph.

    upload   ──► file check ──► intake ──► matching ──┬─(something failed)──► exceptions ──┐
                                                       └─(all passed)───────────────────────┴─► proposal
    question ──► scope check ──┬─(about AP work)──► question agent
                               └─(anything else)──► "I can't help with that."

The route is fixed code (the supervisor never asks a model where to go next), so it is predictable and
testable. The agents themselves are plain async functions handed in as a Team, so the tests can use
stand-ins and the real agents plug in unchanged. A problem in any step ends the run with its message;
what was done so far is kept.
"""

import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from procure_to_pay_agent.file_check import CheckedFile, check_upload
from procure_to_pay_agent.problems import AgentProblem

CANT_HELP = "I can't help with that."
NOTHING_TO_DO = "Type a question or choose an invoice file first."

Agent = Callable[[dict], Awaitable[dict]]


class RunState(TypedDict, total=False):
    run_id: str
    question: str
    history: list[dict]  # a chat's earlier questions and answers: [{question, answer}]
    file_name: str
    file_content: bytes
    file: CheckedFile
    invoice: dict
    maths: dict  # Intake's maths proof (AC4)
    invoice_text: str  # the PDF text Intake read, for the injection detector
    checks: list[dict]  # Matching's checks, each with its citations
    matching: dict  # Matching's detailed results (three-way match, duplicates, system checks)
    injection_suspected: bool
    injection_phrases: list[str]
    explanation: str
    proposal: dict
    in_scope: bool
    answer: str
    problem: str
    route: Annotated[list[str], operator.add]  # the steps taken, in order (each step adds its name)


async def check_the_file(state: RunState) -> dict:
    return {"file": check_upload(state.get("file_name", ""), state.get("file_content", b""))}


@dataclass(frozen=True)
class Team:
    read_invoice: Agent  # Intake
    match_invoice: Agent  # Matching
    explain: Agent  # Exceptions
    propose: Agent  # the supervisor's proposal
    check_scope: Agent
    answer_question: Agent  # the question agent
    check_file: Agent = check_the_file  # the supervisor's file check (the real team also records it)


def as_step(name: str, work: Agent):
    async def step(state: RunState) -> dict[str, Any]:
        try:
            update = await work(state) or {}
        except AgentProblem as problem:
            return {"route": [name], "problem": str(problem)}
        return {"route": [name], **update}
    return step


async def nothing_to_do(state: RunState) -> dict:
    return {"problem": NOTHING_TO_DO}


async def cant_help(state: RunState) -> dict:
    return {"answer": CANT_HELP}


def start_route(state: RunState) -> str:
    if state.get("file_content") is not None:
        return "file check"
    if (state.get("question") or "").strip():
        return "scope check"
    return "nothing to do"


def unless_problem(next_step: str):
    return lambda state: END if state.get("problem") else next_step


def after_matching(state: RunState) -> str:
    if state.get("problem"):
        return END
    failed = any(not check.get("passed") for check in state.get("checks", []))
    return "exceptions" if failed or state.get("injection_suspected") else "proposal"


def after_scope(state: RunState) -> str:
    if state.get("problem"):
        return END
    return "question agent" if state.get("in_scope") else "can't help"


def build_run_graph(team: Team):
    graph = StateGraph(RunState)
    graph.add_node("nothing to do", nothing_to_do)
    graph.add_node("file check", as_step("file check", team.check_file))
    graph.add_node("intake", as_step("intake", team.read_invoice))
    graph.add_node("matching", as_step("matching", team.match_invoice))
    graph.add_node("exceptions", as_step("exceptions", team.explain))
    graph.add_node("proposal", as_step("proposal", team.propose))
    graph.add_node("scope check", as_step("scope check", team.check_scope))
    graph.add_node("question agent", as_step("question agent", team.answer_question))
    graph.add_node("can't help", cant_help)

    graph.add_conditional_edges(START, start_route, ["file check", "scope check", "nothing to do"])
    graph.add_conditional_edges("file check", unless_problem("intake"), ["intake", END])
    graph.add_conditional_edges("intake", unless_problem("matching"), ["matching", END])
    graph.add_conditional_edges("matching", after_matching, ["exceptions", "proposal", END])
    graph.add_conditional_edges("exceptions", unless_problem("proposal"), ["proposal", END])
    graph.add_conditional_edges("scope check", after_scope, ["question agent", "can't help", END])
    for last in ("proposal", "question agent", "can't help", "nothing to do"):
        graph.add_edge(last, END)
    return graph.compile()


async def run_once(team: Team, start: RunState) -> RunState:
    """Run one upload or question from start to finish and return everything the run produced."""
    return await build_run_graph(team).ainvoke({"route": [], **start})
