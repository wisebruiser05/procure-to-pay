"""Speaking a question on the Ask page. The browser records it, Whisper (on Groq) writes it out, and the text
lands in the question box: the person reads it, fixes it if needed, and only then presses Ask. Nothing is
sent to the agent on its own, and the recording is never kept. Whisper is a stand-in here."""

import pytest
from sqlalchemy import select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import AuditEvent
from procure_to_pay.main import create_application
from procure_to_pay_agent.problems import FileRefused, ModelUnavailable
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_agent.speech import MOST_AUDIO_BYTES, SPEECH_HINT, check_audio, make_transcriber, \
    readable_speech_problem
from tests.procure_to_pay_agent.stand_ins import FakeRateLimit, FakeTimeout
from tests.procure_to_pay_agent.test_agent_page import agent_page, csrf, log_in

WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 200  # what Chrome and Firefox record
MP4 = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 200  # what Safari records
SPOKEN = "Why is GFP-INV-3301 on hold?"


@pytest.fixture(scope="module")
def application(company_loaded):
    return create_application()


class StandInWhisper:
    def __init__(self, *answers):
        self.answers, self.heard = list(answers), []

    async def __call__(self, audio: bytes, file_name: str) -> str:
        self.heard.append(audio)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def speak(client, audio=WEBM, token=None):
    token = token if token is not None else csrf(client.get("/ask").text)
    return client.post("/ask/transcribe", data={"csrf": token}, files={"audio": ("question.webm", audio, "audio/webm")})


# --------------------------------------------------------------------------- the recording and Whisper

def test_only_real_recordings_of_a_sensible_size_are_accepted():
    for recording in (WEBM, MP4, b"OggS" + b"\x00" * 50, b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 50,
                      b"ID3" + b"\x00" * 50, b"fLaC" + b"\x00" * 50):
        check_audio(recording)
    for not_a_recording in (b"", b"%PDF-1.7 an invoice", b"print('hello')", WEBM[:4] + b"\x00" * MOST_AUDIO_BYTES):
        with pytest.raises(FileRefused):
            check_audio(not_a_recording)


def test_whisper_runs_on_groq_and_knows_the_company_words():
    with pytest.raises(ModelUnavailable, match="GROQ_API_KEY"):
        make_transcriber(AgentSettings.from_environment({}))
    assert callable(make_transcriber(AgentSettings.from_environment({"GROQ_API_KEY": "test-key-not-real"})))
    for word in ("PO-1001", "GSTIN", "GFP-INV-3301", "goods receipt"):
        assert word in SPEECH_HINT  # so Whisper spells the codes the way the company writes them


def test_speech_problems_become_plain_sentences():
    assert "busy" in str(readable_speech_problem(FakeRateLimit()))
    refused_key = type("Refused", (Exception,), {"status_code": 401})()
    assert "GROQ_API_KEY" in str(readable_speech_problem(refused_key))
    assert "did not answer" in str(readable_speech_problem(FakeTimeout()))
    assert "could not turn" in str(readable_speech_problem(RuntimeError("anything else")))


# --------------------------------------------------------------------------- on the Ask page

def test_the_ask_page_offers_a_microphone_only_when_the_browser_can_record(application):
    client, _ = agent_page(application)
    log_in(client)
    page = client.get("/ask").text
    assert 'data-speech' in page and "hidden" in page.split("data-speech")[1].split(">")[0]  # shown by the script
    assert '<script src="/static/speech.js" defer></script>' in page
    script = client.get("/static/speech.js")
    assert script.status_code == 200 and "/ask/transcribe" in script.text and "60" in script.text


def test_a_spoken_question_comes_back_as_text_to_check_before_sending(application):
    whisper = StandInWhisper(f"  {SPOKEN}  ")
    client, text_model = agent_page(application, transcriber=whisper)
    log_in(client)
    answer = speak(client)
    assert answer.status_code == 200 and answer.json() == {"text": SPOKEN}
    assert whisper.heard == [WEBM]
    assert text_model.received == []  # nothing went to the agent: the person still has to press Ask
    with database_session() as session:
        step = session.scalars(select(AuditEvent).where(AuditEvent.agent_name == "speech")
                               .order_by(AuditEvent.id.desc())).first()
    assert step.event_type == "agent_step" and step.actor_employee_code == "EMP-102"
    assert step.details["model"] == "whisper-large-v3" and "audio" not in step.details  # the recording is not kept


def test_transcribing_needs_a_logged_in_person_the_form_token_and_a_real_recording(application):
    whisper = StandInWhisper()
    client, _ = agent_page(application, transcriber=whisper)
    logged_out = client.post("/ask/transcribe", data={"csrf": "x"}, files={"audio": ("q.webm", WEBM, "audio/webm")})
    assert logged_out.status_code == 401 and "log in" in logged_out.json()["error"].lower()
    log_in(client)
    assert speak(client, token="not-the-token").status_code == 403
    empty = speak(client, audio=b"")
    assert empty.status_code == 400 and "empty" in empty.json()["error"]
    not_audio = speak(client, audio=b"%PDF-1.7 an invoice")
    assert not_audio.status_code == 400 and "recording" in not_audio.json()["error"]
    assert whisper.heard == []  # none of these reached Whisper


def test_a_busy_whisper_or_silence_gives_a_plain_message(application):
    whisper = StandInWhisper(ModelUnavailable("The free Groq plan is busy (too many requests right now)."), "   ")
    client, _ = agent_page(application, transcriber=whisper)
    log_in(client)
    busy = speak(client)
    assert busy.status_code == 503 and "busy" in busy.json()["error"]
    silence = speak(client)
    assert silence.status_code == 422 and "couldn't hear" in silence.json()["error"]
