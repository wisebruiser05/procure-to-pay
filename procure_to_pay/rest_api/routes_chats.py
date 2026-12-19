"""routes_chats.py - each person's chats on the agent page's Ask page (page key only, and only their own).

  GET    /chats                    the person's chats, newest activity first
  POST   /chats                    start a chat (its title is usually the first question)
  GET    /chats/{chat_id}          one chat with its messages, in order
  POST   /chats/{chat_id}/messages add a question (sender person) or an answer (sender agent)
  DELETE /chats/{chat_id}          delete a chat and its messages

The audit log records each call (who, which chat), never the text of the messages.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from procure_to_pay.rest_api.api_authentication import database_work, page_caller
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services import chats
from procure_to_pay.services.access_control import Actor

router = APIRouter()


class NewChat(BaseModel):
    title: str = Field("", max_length=1000)


class NewMessage(BaseModel):
    sender: str = Field(..., max_length=10)
    text: str = Field(..., max_length=20000)
    run_id: str | None = Field(None, max_length=64)
    problem: bool = False


@router.get("/chats", tags=["chats"], summary="The person's own chats, newest first (agent page only)")
def list_chats(caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    return answer(chats.list_chats(session, caller))


@router.post("/chats", tags=["chats"], status_code=201, summary="Start a chat (agent page only)")
def start_chat(sent: NewChat, caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    started = chats.start_chat(session, caller, sent.title)
    session.commit()
    return answer(started, status_code=201)


@router.get("/chats/{chat_id}", tags=["chats"], summary="One of the person's chats with its messages (agent page only)")
def get_chat(chat_id: int, caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    return answer(chats.get_chat(session, caller, chat_id))


@router.post("/chats/{chat_id}/messages", tags=["chats"], status_code=201,
             summary="Add a question or an answer to the person's chat (agent page only)")
def add_message(chat_id: int, sent: NewMessage, caller: Actor = Depends(page_caller),
                session: Session = Depends(database_work)):
    added = chats.add_message(session, caller, chat_id, sent.sender, sent.text, sent.run_id, sent.problem)
    session.commit()
    return answer(added, status_code=201)


@router.delete("/chats/{chat_id}", tags=["chats"], summary="Delete one of the person's chats (agent page only)")
def delete_chat(chat_id: int, caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    deleted = chats.delete_chat(session, caller, chat_id)
    session.commit()
    return answer(deleted)
