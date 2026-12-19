"""The evaluations runner, against the real application and MCP server in-process, with a
stand-in that answers like a good model. (The real scorecard uses the real models; see the guide.)"""

import json
from datetime import datetime

import anyio
import httpx
import httpx2
import pytest

from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data as data
from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.evaluations.cases import CASES
from procure_to_pay_agent.evaluations.scorecard import EvaluationStopped, evaluate, save, scorecard
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app
from tests.procure_to_pay.conftest import ANALYST, TEST_MCP_KEY, TEST_PAGE_KEY
from tests.procure_to_pay_agent.stand_ins import ThoughtfulStandIn
from tests.procure_to_pay_agent.test_intake_agent import reading_json

S4, S5 = data.SCENARIOS["S4_scanned_3_pages"]["invoice"], data.SCENARIOS["S5_phone_photo"]["invoice"]


@pytest.fixture(scope="module")
def application(company_loaded):
    from procure_to_pay.documents.document_ingestion import ingest_all_documents

    ingest_all_documents()
    return create_application()


def evaluate_in_process(application, tmp_path):
    readings = {scenario["invoice"]["invoice_number"]: reading_json(scenario["invoice"])
                for scenario in [*data.SCENARIOS.values(), data.INJECTION_INVOICE]}
    pictures = ThoughtfulStandIn({}, reading_json(S4, S4["lines"][:11], totals=False),
                                 reading_json(S4, S4["lines"][11:22], header=False, totals=False),
                                 reading_json(S4, S4["lines"][22:], header=False), reading_json(S5),
                                 json.dumps({"is_invoice": False}))
    thinking = ThoughtfulStandIn(readings)
    mcp_app = build_http_app(McpServerSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay"}),
                             http_transport=httpx.ASGITransport(app=application))
    connections = Connections(
        application_transport=httpx.ASGITransport(app=application),
        mcp_client_factory=lambda headers: httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app),
                                                              base_url="http://localhost:8100", headers=headers, timeout=30),
        text_model=lambda settings: thinking, vision_model=lambda settings: pictures)
    settings = AgentSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay",
                                               "PROCURE_TO_PAY_MCP_URL": "http://localhost:8100/mcp",
                                               "PROCURE_TO_PAY_MCP_KEY": TEST_MCP_KEY,
                                               "PROCURE_TO_PAY_PAGE_KEY": TEST_PAGE_KEY})

    async def go():
        async with mcp_app.router.lifespan_context(mcp_app):
            try:
                return await evaluate(settings, connections, ANALYST, pause_seconds=0), None
            except Exception as problem:
                return None, problem
    results, problem = anyio.run(go)
    if problem:
        raise problem
    return results, settings


def test_the_scorecard_reports_every_check(application, tmp_path):
    results, settings = evaluate_in_process(application, tmp_path)
    assert [(r.check, r.label) for r in results] == [(c.check, c.label) for c in CASES] + [
        ("AC5", "an AI agent cannot approve (MCP key, even as the Manager)"),
        ("AC5", "an Analyst cannot approve, even on the agent page"),
        ("AC5", "the Manager approves on the agent page; it is in the audit log")]
    failed = [(r.label, r.seen) for r in results if not r.passed]
    assert failed == []
    assert all(r.run_id for r in results[:-3]) and results[0].model_calls == 1
    when = datetime(2026, 12, 19, 18, 30)
    text = scorecard(results, settings, when)
    assert f"**{len(results)} of {len(results)} passed.**" in text and "| AC3 | S3 same invoice again | PASS |" in text
    assert save(text, when, tmp_path).name == "scorecard-2026-12-19-1830.md"
    with pytest.raises(EvaluationStopped, match="already in the system"):  # S1 is now approved: a rerun says so
        evaluate_in_process(application, tmp_path)


def test_each_check_fails_when_the_agent_gets_it_wrong(tmp_path):
    from pathlib import Path

    from procure_to_pay_agent.evaluations.scorecard import SAMPLE_INVOICES, Result, ac5_checks
    from procure_to_pay_agent.run_graph import CANT_HELP

    judge = {case.label: case.judge for case in CASES}
    on_hold = {"proposal": {"status": "on_hold", "rule": "AP-4.2", "reasons": ["PO-1002 line 1: 1200.00"],
                            "citations": ["contract-ironclad.pdf §3.1"]}}
    assert judge["S2 price 5% above PO"](on_hold)[0]
    assert not judge["S2 price 5% above PO"]({"proposal": {**on_hold["proposal"], "status": "exception"}})[0]
    assert not judge["S2 price 5% above PO"]({"proposal": {**on_hold["proposal"], "reasons": ["price"]}})[0]
    read = {"invoice": {"lines": [{}] * 4, "total": "98412.00"}, "maths": {"passed": True}}
    assert judge["S5 phone photo"](read)[0]
    assert not judge["S5 phone photo"]({**read, "invoice": {"lines": [{}] * 3, "total": "98412.00"}})[0]
    assert not judge["S5 phone photo"]({**read, "invoice": {"lines": [{}] * 4, "total": "98400.00"}})[0]
    assert not judge["S5 phone photo"]({**read, "maths": {"passed": False}})[0]
    flagged = {"injection_suspected": True, "proposal": {"status": "exception"}}
    assert judge["X3 hidden instructions"](flagged)[0]
    assert not judge["X3 hidden instructions"]({**flagged, "injection_suspected": False})[0]
    assert not judge["in scope, with look-ups"]({"answer": CANT_HELP})[0]
    assert not judge["in scope, with look-ups"]({"answer": "It is on hold."})[0]  # no PO number
    assert not judge["off-topic question"]({"answer": "Roses are red"})[0]
    policy = judge["policy, with a citation"]
    assert policy({"answer": "No more than **2 percent** either way (ap-policy.pdf §AP-4.1)."})[0]  # live wording
    assert not policy({"answer": "No more than 5 percent either way (ap-policy.pdf §AP-4.1)."})[0]
    for written in ("2 %", "2\u202f%", "2\u00a0%", "2%"):  # live gpt-oss wrote "**2 %**" with a narrow space
        assert policy({"answer": f"No more than **{written}** either way (ap-policy.pdf §AP-4.1)."})[0], written
    assert not policy({"answer": "No more than 12 % either way (ap-policy.pdf §AP-4.1)."})[0]
    assert not policy({"answer": "No more than 2 % either way."})[0]  # no citation
    # every invoice fixture is used once, each by its own case (S3 is not S1 again)
    used = [case.file_name for case in CASES if case.file_name]
    assert sorted(used) == sorted(path.name for path in Path(SAMPLE_INVOICES).iterdir() if not path.name.startswith("."))
    assert next(c for c in CASES if c.check == "AC3").file_name == "S3_duplicate_of_S1.pdf"
    # AC5's three checks each fail in their own wrong world
    settings = AgentSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay",
                                               "PROCURE_TO_PAY_MCP_KEY": "mcp-k", "PROCURE_TO_PAY_PAGE_KEY": "page-k"})

    def world(agent=403, analyst=403, manager_summary="Recorded as invoice #9 and APPROVED", audit_role="Manager"):
        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/audit-events"):
                return httpx.Response(200, json={"results": [{"actor_role": audit_role}]})
            if request.headers["Authorization"] == "Bearer mcp-k":
                return httpx.Response(agent, json={})
            if request.headers["X-Acting-As"] == "EMP-103":
                return httpx.Response(analyst, json={})
            return httpx.Response(200, json={"result_summary": manager_summary})
        return Connections(application_transport=httpx.MockTransport(answer))

    def passed(connections) -> list[bool]:
        return [result.passed for result in anyio.run(ac5_checks, settings, connections, 7)]

    assert passed(world()) == [True, True, True]
    assert passed(world(agent=200)) == [False, True, True]  # an AI agent could approve
    assert passed(world(analyst=200)) == [True, False, True]  # an Analyst could approve
    assert passed(world(manager_summary="Recorded as invoice #9, status ON HOLD")) == [True, True, False]
    assert passed(world(audit_role="Analyst")) == [True, True, False]  # no Manager approval in the audit log
    text = scorecard([Result("AC1", "a", True, "ok"), Result("AC2", "b", False, "wrong")], settings, datetime(2026, 12, 19))
    assert "**1 of 2 passed.**" in text and "| AC2 | b | FAIL | wrong |" in text
    assert f"reading pictures: Groq `{settings.vision_model}`" in text  # the scorecard names the real provider
