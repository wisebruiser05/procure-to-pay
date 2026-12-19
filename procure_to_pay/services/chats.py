"""chats.py - each person's chats with the question agent (the agent page's Ask page).

A chat belongs to the person who started it. Asking for someone else's chat answers "not found", exactly
as for a chat that does not exist, so nobody can even learn that it is there. Deleting a chat removes it
and its messages; the audit log keeps its own lines of the agent runs, as always (it cannot be changed).
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import Chat, ChatMessage
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import BusinessRuleError, NotFound

LONGEST_TITLE = 80
SENDERS = ("person", "agent")


def _title(text: str) -> str:
    title = " ".join((text or "").split()) or "New chat"
    return title if len(title) <= LONGEST_TITLE else title[:LONGEST_TITLE - 1].rstrip() + "…"


def _own_chat(session: Session, caller: Actor, chat_id: int) -> Chat:
    chat = session.get(Chat, chat_id)
    if chat is None or chat.user_id != caller.user_id:
        raise NotFound(f"Chat {chat_id} was not found.")
    return chat


def list_chats(session: Session, caller: Actor) -> dict:
    counts = (select(ChatMessage.chat_id, func.count().label("message_count"))
              .group_by(ChatMessage.chat_id).subquery())
    rows = session.execute(
        select(Chat, func.coalesce(counts.c.message_count, 0))
        .outerjoin(counts, counts.c.chat_id == Chat.id)
        .where(Chat.user_id == caller.user_id)
        .order_by(Chat.updated_at.desc(), Chat.id.desc())).all()
    return {"results": [{"chat_id": chat.id, "title": chat.title, "updated_at": chat.updated_at,
                         "message_count": count} for chat, count in rows]}


def get_chat(session: Session, caller: Actor, chat_id: int) -> dict:
    chat = _own_chat(session, caller, chat_id)
    return {"chat_id": chat.id, "title": chat.title, "created_at": chat.created_at, "updated_at": chat.updated_at,
            "messages": [{"message_id": message.id, "sender": message.sender, "text": message.text,
                          "run_id": message.run_id, "problem": message.problem, "at": message.created_at}
                         for message in chat.messages]}


def start_chat(session: Session, caller: Actor, title: str) -> dict:
    chat = Chat(user_id=caller.user_id, title=_title(title))
    session.add(chat)
    session.flush()
    return {"chat_id": chat.id, "title": chat.title}


def add_message(session: Session, caller: Actor, chat_id: int, sender: str, text: str,
                run_id: str | None = None, problem: bool = False) -> dict:
    chat = _own_chat(session, caller, chat_id)
    if sender not in SENDERS:
        raise BusinessRuleError(f"A message is sent by the person or the agent, not '{sender}'.")
    if not (text or "").strip():
        raise BusinessRuleError("A message needs some text.")
    message = ChatMessage(chat_id=chat.id, sender=sender, text=text.strip(), run_id=run_id, problem=problem)
    session.add(message)
    session.flush()
    chat.updated_at = message.created_at = session.scalar(select(func.clock_timestamp()))
    return {"message_id": message.id, "chat_id": chat.id}


def delete_chat(session: Session, caller: Actor, chat_id: int) -> dict:
    session.delete(_own_chat(session, caller, chat_id))
    return {"deleted": chat_id}
