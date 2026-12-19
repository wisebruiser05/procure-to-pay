"""speech.py - a spoken question becomes text, with Whisper on Groq's free plan (whisper-large-v3).

  check_audio            the recording must really be audio (judged by its first bytes, not its name) and at
                         most 5 MB (about a minute of speech; the page stops recording after 60 seconds)
  make_transcriber       the Whisper connection: audio in, text out. The company's words go with it as a
                         hint, so codes such as PO-1001 or GFP-INV-3301 come back spelled the company's way
  readable_speech_problem  every failure as a sentence a person can act on

The text only goes back into the question box: the person reads it, fixes it if needed, and presses Ask
themselves. The recording is never stored.
"""

from collections.abc import Awaitable, Callable

from groq import AsyncGroq

from procure_to_pay_agent.problems import FileRefused, ModelUnavailable
from procure_to_pay_agent.settings import AgentSettings

MOST_AUDIO_BYTES = 5 * 1024 * 1024
SPEECH_HINT = ("Accounts payable questions at Acme Manufacturing: invoice GFP-INV-3301, BOS-INV-2041, purchase order "
               "PO-1001, goods receipt GRN-5006, supplier SUP-002, GSTIN, credit note, on hold, ready for approval, "
               "ap-policy.pdf section AP-4.1.")

Transcriber = Callable[[bytes, str], Awaitable[str]]


def check_audio(audio: bytes) -> str:
    """The kind of recording ('webm', 'mp4', ...), or FileRefused."""
    if not audio:
        raise FileRefused("The recording is empty. Press the microphone, speak, then press it again.")
    if len(audio) > MOST_AUDIO_BYTES:
        raise FileRefused("The recording is too long. Please speak for at most a minute.")
    if audio.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"  # Chrome, Edge, Firefox
    if audio[4:8] == b"ftyp":
        return "mp4"  # Safari
    if audio.startswith(b"OggS"):
        return "ogg"
    if audio.startswith(b"RIFF") and audio[8:12] == b"WAVE":
        return "wav"
    if audio.startswith(b"ID3") or audio[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    if audio.startswith(b"fLaC"):
        return "flac"
    raise FileRefused("That is not a recording the page can read. Use the microphone button to record your question.")


def readable_speech_problem(error: Exception) -> ModelUnavailable:
    status, name = getattr(error, "status_code", None), type(error).__name__
    if status == 429:
        return ModelUnavailable("The free Groq plan is busy or today's limit is used up. Type your question instead, "
                                "or try speaking again later.")
    if status in (401, 403):
        return ModelUnavailable("Groq refused the key for speech. Check GROQ_API_KEY in .env, then restart the agent app.")
    if "Timeout" in name:
        return ModelUnavailable("Whisper did not answer in time. Please try again, or type your question.")
    if "Connection" in name or isinstance(error, (ConnectionError, OSError)):
        return ModelUnavailable("Could not reach Groq to write out your question. Please type it instead.")
    return ModelUnavailable("Whisper could not turn the recording into text. Please try again, or type your question.")


def make_transcriber(settings: AgentSettings) -> Transcriber:
    if not settings.groq_api_key:
        raise ModelUnavailable("GROQ_API_KEY is not set, so questions cannot be spoken. Create a free key at "
                               "https://console.groq.com, put it in .env and restart - or type your question.")
    client = AsyncGroq(api_key=settings.groq_api_key, max_retries=0, timeout=settings.limits.seconds_per_model_call)

    async def transcribe(audio: bytes, file_name: str) -> str:
        try:
            written = await client.audio.transcriptions.create(
                file=(file_name, audio), model=settings.speech_model, prompt=SPEECH_HINT, response_format="json",
                temperature=0.0)
        except Exception as error:  # every failure becomes a sentence the person can act on
            raise readable_speech_problem(error) from None
        return written.text

    return transcribe
