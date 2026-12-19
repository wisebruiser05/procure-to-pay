"""model_clients.py - builds the connections to the two free models the agent uses.

  text   (thinking: reading digital PDFs into a form, explaining, answering questions, the scope check)
         Groq's free plan (needs GROQ_API_KEY), or a model in LM Studio
  vision (reading scanned and photographed invoices) - a model in LM Studio that can see images,
         e.g. Qwen2.5-VL 7B; LM Studio speaks the same language as OpenAI's API, so the OpenAI client
         is pointed at LM Studio's own address (no OpenAI account, nothing paid)

Retries are switched off here on purpose: the harness (model_calls.py) does its own, visible retrying.
"""

from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

from procure_to_pay_agent.problems import ModelUnavailable
from procure_to_pay_agent.settings import AgentSettings

LM_STUDIO_NEEDS_NO_KEY = "lm-studio"  # LM Studio ignores the key, but the client insists on one


def _lm_studio(settings: AgentSettings, model: str) -> ChatOpenAI:
    return ChatOpenAI(model=model, base_url=settings.lm_studio_url, api_key=LM_STUDIO_NEEDS_NO_KEY,
                      temperature=0, max_retries=0, timeout=settings.limits.seconds_per_model_call)


def make_text_model(settings: AgentSettings):
    if settings.text_provider == "lmstudio":
        return _lm_studio(settings, settings.text_model)
    if not settings.groq_api_key:
        raise ModelUnavailable("GROQ_API_KEY is not set. Create a free key at https://console.groq.com, put it in "
                               ".env, and restart - or set AGENT_TEXT_PROVIDER=lmstudio to think with LM Studio.")
    return ChatGroq(model=settings.text_model, api_key=settings.groq_api_key, temperature=0, max_retries=0,
                    timeout=settings.limits.seconds_per_model_call)


def make_vision_model(settings: AgentSettings) -> ChatOpenAI:
    return _lm_studio(settings, settings.vision_model)
