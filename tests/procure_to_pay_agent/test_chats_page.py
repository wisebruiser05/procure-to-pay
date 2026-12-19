"""The Ask page as chats: every question starts or continues a chat that is saved for the person, so it is
still there after logging out. A follow-up in the same chat is understood (the agent sees the last messages),
New chat starts fresh, a chat can be deleted after a confirm step, and nobody sees anyone else's chats."""

import re

import pytest

from procure_to_pay.main import create_application
from tests.procure_to_pay_agent.stand_ins import ScriptedChatModel, look_up
from tests.procure_to_pay_agent.test_agent_page import ASHA, RAVI, agent_page, csrf, log_in

BLOCKED = "SUP-007 Narmada and SUP-014 Ganga are blocked (ap-policy.pdf §AP-7.8)."
WHY = "SUP-014's GSTIN is suspended for returns not filed since September (ap-policy.pdf §AP-7.8)."


@pytest.fixture(scope="module")
def application(company_loaded):
    from procure_to_pay.documents.document_ingestion import ingest_all_documents

    ingest_all_documents()
    return create_application()


def ask(client, question: str, chat_id: int | None = None):
    page = client.get(f"/ask/chats/{chat_id}" if chat_id else "/ask")
    data = {"question": question, "csrf": csrf(page.text), **({"chat_id": str(chat_id)} if chat_id else {})}
    return client.post("/runs", data=data, files={"invoice": ("", b"", "application/octet-stream")})


def chat_id_of(response) -> int:
    return int(re.search(r"/ask/chats/(\d+)", str(response.url)).group(1))


def test_a_question_starts_a_saved_chat_that_is_still_there_after_logging_out(application):
    client, _ = agent_page(application, '{"in_scope": true}', look_up("search_suppliers", status="blocked"), BLOCKED)
    with client:
        log_in(client, ASHA)
        shown = ask(client, "Which suppliers are blocked?")
        chat_id = chat_id_of(shown)
        assert "Which suppliers are blocked?" in shown.text and "SUP-014 Ganga" in shown.text
        assert '<span class="cite">ap-policy.pdf <span class="sect">§</span>AP-7.8</span>' in shown.text  # a label
        client.post("/logout", data={"csrf": csrf(shown.text)})
        log_in(client, ASHA)
        listed = client.get("/ask").text
        assert f'href="/ask/chats/{chat_id}"' in listed and "Which suppliers are blocked?" in listed
        again = client.get(f"/ask/chats/{chat_id}").text
        assert "SUP-014 Ganga" in again


def test_a_follow_up_in_the_same_chat_is_understood(application):
    client, model = agent_page(application, '{"in_scope": true}', look_up("search_suppliers", status="blocked"), BLOCKED,
                               '{"in_scope": true}', look_up("get_supplier", supplier_id="SUP-014"), WHY)
    with client:
        log_in(client, ASHA)
        chat_id = chat_id_of(ask(client, "Which suppliers are blocked?"))
        follow_up = ask(client, "and why is the second one blocked?", chat_id)
        assert chat_id_of(follow_up) == chat_id
        sent_to_model = model.received[-2][1].content  # the follow-up's first answer call
        assert "Which suppliers are blocked?" in sent_to_model and "SUP-014 Ganga" in sent_to_model
        page = follow_up.text
        assert page.index("Which suppliers are blocked?") < page.index("and why is the second one blocked?") \
            < page.index("returns not filed")


def test_new_chat_starts_fresh_without_the_earlier_messages(application):
    client, model = agent_page(application, '{"in_scope": true}', look_up("search_suppliers", status="blocked"), BLOCKED,
                               '{"in_scope": true}', look_up("search_documents", question="price tolerance"),
                               "At most ±2% (ap-policy.pdf §AP-4.1).")
    with client:
        log_in(client, ASHA)
        first = chat_id_of(ask(client, "Which suppliers are blocked?"))
        new_chat = client.get("/ask").text
        assert "New chat" in new_chat and BLOCKED not in new_chat
        second = chat_id_of(ask(client, "What is the price tolerance?"))
        assert second != first and "Which suppliers are blocked?" not in model.received[-2][1].content


def test_a_chat_is_deleted_only_after_confirming(application):
    client, _ = agent_page(application, '{"in_scope": true}', look_up("search_suppliers", status="blocked"), BLOCKED)
    with client:
        log_in(client, ASHA)
        chat_id = chat_id_of(ask(client, "Which suppliers are blocked?"))
        asking = client.get(f"/ask/chats/{chat_id}?delete=1").text
        assert "Delete this chat?" in asking and f'action="/ask/chats/{chat_id}/delete"' in asking
        assert client.post(f"/ask/chats/{chat_id}/delete", data={}).status_code == 403  # the form's token is needed
        done = client.post(f"/ask/chats/{chat_id}/delete", data={"csrf": csrf(asking)})
        assert str(done.url).endswith("/ask") and "Chat deleted." in done.text
        assert f'href="/ask/chats/{chat_id}"' not in done.text
        assert client.get(f"/ask/chats/{chat_id}").status_code == 404


def test_nobody_sees_or_deletes_someone_elses_chat(application):
    client, _ = agent_page(application, '{"in_scope": true}', look_up("search_suppliers", status="blocked"), BLOCKED)
    with client:
        log_in(client, ASHA)
        chat_id = chat_id_of(ask(client, "Which suppliers are blocked? (Asha's own chat)"))
        client.post("/logout", data={"csrf": csrf(client.get("/ask").text)})
        log_in(client, RAVI)
        assert "Asha's own chat" not in client.get("/ask").text
        theirs = client.get(f"/ask/chats/{chat_id}")
        assert theirs.status_code == 404 and "SUP-014" not in theirs.text
        token = csrf(client.get("/ask").text)
        assert client.post(f"/ask/chats/{chat_id}/delete", data={"csrf": token}).status_code == 404


def test_an_answer_that_failed_stays_in_the_chat_as_a_message(application):
    client, _ = agent_page(application, text_model=ScriptedChatModel(ConnectionError("refused")))
    with client:
        log_in(client, ASHA)
        shown = ask(client, "Which suppliers are blocked?")
        again = client.get(f"/ask/chats/{chat_id_of(shown)}").text
        assert "Could not reach the model" in again and 'class="message-body problem"' in again
