"""Central, provider-agnostic LLM factory. CrewAI is imported lazily so the app works without an API key."""
from __future__ import annotations

from .settings import Settings


def llm_config_problems(s: Settings) -> list[str]:
    problems = []
    if not s.llm_provider:
        problems.append("LLM_PROVIDER is not set (for example: gemini, groq, openrouter).")
    if not s.llm_model:
        problems.append("LLM_MODEL is not set (the model name, without the provider prefix).")
    if not s.llm_api_key and not s.llm_base_url:
        problems.append("LLM_API_KEY is not set. Create a free-tier key with your provider and put it in .env.")
    return problems


def llm_ready(s: Settings) -> bool:
    return not llm_config_problems(s)


def llm_status_message(s: Settings) -> str:
    probs = llm_config_problems(s)
    if probs:
        return "AI generation is disabled until the LLM is configured: " + " ".join(probs)
    return f"LLM configured: provider={s.llm_provider}, model={s.llm_model} (API key present, value hidden)."


def model_string(s: Settings) -> str:
    return s.llm_model if "/" in s.llm_model else f"{s.llm_provider}/{s.llm_model}"


def build_llm(s: Settings):
    """Return a crewai.LLM shared by every agent (single place to change provider/model)."""
    problems = llm_config_problems(s)
    if problems:
        raise RuntimeError(llm_status_message(s))
    from crewai import LLM  # lazy import

    kwargs = {"model": model_string(s), "temperature": s.llm_temperature, "timeout": s.llm_timeout_seconds}
    if s.llm_api_key:
        kwargs["api_key"] = s.llm_api_key
    if s.llm_base_url:
        kwargs["base_url"] = s.llm_base_url
    return LLM(**kwargs)
