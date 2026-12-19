"""Chats: each person's conversations with the question agent on the Ask page, kept in the system so they
survive logout and restarts. Only the agent page (its key) reads or writes them, and a person sees only
their own chats: someone else's chat answers 404, as if it did not exist."""

import pytest
from fastapi.testclient import TestClient

from procure_to_pay.main import create_application
from tests.procure_to_pay.conftest import ANALYST, MANAGER, mcp_headers, page_headers


@pytest.fixture(scope="module")
def client(company_loaded) -> TestClient:
    return TestClient(create_application())


def start_chat(client, title: str, who=ANALYST) -> int:
    started = client.post("/api/v1/chats", json={"title": title}, headers=page_headers(who))
    assert started.status_code == 201, started.text
    return started.json()["chat_id"]


def add(client, chat_id: int, sender: str, text: str, who=ANALYST, **more):
    return client.post(f"/api/v1/chats/{chat_id}/messages", json={"sender": sender, "text": text, **more},
                       headers=page_headers(who))


def test_a_chat_keeps_its_questions_and_answers_in_order(client):
    chat_id = start_chat(client, "Which suppliers are blocked?")
    assert add(client, chat_id, "person", "Which suppliers are blocked?").status_code == 201
    assert add(client, chat_id, "agent", "SUP-007 and SUP-014 (ap-policy.pdf §AP-7.8).", run_id="run-1").status_code == 201
    assert add(client, chat_id, "person", "and why is SUP-014 blocked?").status_code == 201
    assert add(client, chat_id, "agent", "The model gave an error. Please try again.", problem=True).status_code == 201

    chat = client.get(f"/api/v1/chats/{chat_id}", headers=page_headers(ANALYST)).json()
    assert chat["title"] == "Which suppliers are blocked?"
    assert [(m["sender"], m["problem"]) for m in chat["messages"]] == \
        [("person", False), ("agent", False), ("person", False), ("agent", True)]
    assert chat["messages"][1]["run_id"] == "run-1" and chat["messages"][1]["at"]


def test_the_chat_list_is_the_persons_own_newest_activity_first(client):
    older, newer = start_chat(client, "Older chat"), start_chat(client, "Newer chat")
    add(client, older, "person", "a new question in the older chat")  # activity moves it to the top
    mine = client.get("/api/v1/chats", headers=page_headers(ANALYST)).json()["results"]
    ids = [chat["chat_id"] for chat in mine]
    assert ids.index(older) < ids.index(newer)
    assert {"chat_id", "title", "updated_at", "message_count"} <= mine[0].keys()
    ravi = client.get("/api/v1/chats", headers=page_headers(MANAGER)).json()["results"]
    assert not {chat["chat_id"] for chat in ravi} & set(ids)


def test_nobody_can_read_add_to_or_delete_someone_elses_chat(client):
    chat_id = start_chat(client, "Asha's chat")
    add(client, chat_id, "person", "private question")
    for answer in (client.get(f"/api/v1/chats/{chat_id}", headers=page_headers(MANAGER)),
                   add(client, chat_id, "person", "sneaking in", who=MANAGER),
                   client.delete(f"/api/v1/chats/{chat_id}", headers=page_headers(MANAGER))):
        assert answer.status_code == 404, answer.text
    assert len(client.get(f"/api/v1/chats/{chat_id}", headers=page_headers(ANALYST)).json()["messages"]) == 1


def test_the_mcp_key_cannot_reach_chats(client):
    assert client.get("/api/v1/chats", headers=mcp_headers(ANALYST)).status_code == 403
    assert client.post("/api/v1/chats", json={"title": "x"}, headers=mcp_headers(ANALYST)).status_code == 403


def test_deleting_a_chat_removes_it_and_its_messages(client):
    chat_id = start_chat(client, "To delete")
    add(client, chat_id, "person", "question")
    assert client.delete(f"/api/v1/chats/{chat_id}", headers=page_headers(ANALYST)).status_code == 200
    assert client.get(f"/api/v1/chats/{chat_id}", headers=page_headers(ANALYST)).status_code == 404
    mine = client.get("/api/v1/chats", headers=page_headers(ANALYST)).json()["results"]
    assert chat_id not in [chat["chat_id"] for chat in mine]


def test_empty_or_unknown_messages_are_refused_and_long_titles_are_shortened(client):
    chat_id = start_chat(client, "x" * 300)
    assert len(client.get(f"/api/v1/chats/{chat_id}", headers=page_headers(ANALYST)).json()["title"]) <= 80
    assert add(client, chat_id, "person", "   ").status_code in (400, 422)
    assert add(client, chat_id, "robot", "hello").status_code in (400, 422)
