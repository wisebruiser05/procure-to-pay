"""model_clients.py - builds the connections to the two free models the agent uses.

  text   (thinking: reading digital PDFs into a form, explaining, answering questions, the scope check)
         Groq's free plan (needs GROQ_API_KEY), or a model in LM Studio
  vision (reading scanned and photographed invoices) - a model that can see images: Qwen 3.8 27B on
         Groq's free plan by default, or one in LM Studio (e.g. Qwen2.5-VL 7B). LM Studio speaks the same
         language as OpenAI's API, so the OpenAI client is pointed at LM Studio's own address (no OpenAI
         account, nothing paid)

Retries are switched off here on purpose: the harness (model_calls.py) does its own, visible retrying.
"""

from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

from procure_to_pay_agent.problems import ModelUnavailable
from procure_to_pay_agent.settings import AgentSettings

LM_STUDIO_NEEDS_NO_KEY = "lm-studio"  # LM Studio ignores the key, but the client insists on one
# Groq's free plan lets Qwen write 1,000 tokens a minute and refuses any request that may write more.
# One page read without thinking is about 600, so a page fits, and the next one waits its turn.
VISION_MOST_OUTPUT_TOKENS = 1000


def _lm_studio(settings: AgentSettings, model: str) -> ChatOpenAI:
    return ChatOpenAI(model=model, base_url=settings.lm_studio_url, api_key=LM_STUDIO_NEEDS_NO_KEY,
                      temperature=0, max_retries=0, timeout=settings.limits.seconds_per_model_call)


def _groq_key(settings: AgentSettings, other_way: str) -> str:
    if not settings.groq_api_key:
        raise ModelUnavailable("GROQ_API_KEY is not set. Create a free key at https://console.groq.com, put it in "
                               f".env, and restart - or {other_way}.")
    return settings.groq_api_key


def make_text_model(settings: AgentSettings):
    if settings.text_provider == "lmstudio":
        return _lm_studio(settings, settings.text_model)
    key = _groq_key(settings, "set AGENT_TEXT_PROVIDER=lmstudio to think with LM Studio")
    return ChatGroq(model=settings.text_model, api_key=key, temperature=0, max_retries=0,
                    timeout=settings.limits.seconds_per_model_call)


def make_vision_model(settings: AgentSettings):
    if settings.vision_provider == "lmstudio":
        return _lm_studio(settings, settings.vision_model)
    key = _groq_key(settings, "set AGENT_VISION_PROVIDER=lmstudio to read scans and photos with LM Studio")
    # Copying figures from a picture needs no thinking (reasoning_effort="none"), and thinking would use up the
    # free plan's output; reasoning_format="hidden" makes sure only the answer comes back, so the form reads cleanly
    return ChatGroq(model=settings.vision_model, api_key=key, temperature=0, max_retries=0, reasoning_effort="none",
                    reasoning_format="hidden", max_tokens=VISION_MOST_OUTPUT_TOKENS,
                    timeout=settings.limits.seconds_per_model_call)
