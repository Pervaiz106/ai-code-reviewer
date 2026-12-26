"""Chat model factory: one provider, a model per agent role, automatic fallback."""
from functools import lru_cache

from langchain_core.language_models import BaseChatModel

from . import config

ROLE_MODELS = {"planner": "PLANNER_MODEL", "verifier": "VERIFIER_MODEL", "reviewer": "REVIEWER_MODEL"}


def make_chat_model(provider: str, model: str) -> BaseChatModel:
    t = config.TEMPERATURE
    if provider == "groq":
        from langchain_groq import ChatGroq
        if not config.GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY is not set. Add it to .env (free key at console.groq.com).")
        return ChatGroq(model=model, temperature=t, max_retries=3, api_key=config.GROQ_API_KEY)
    if provider == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=model, temperature=t, max_retries=3)
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, temperature=t, max_retries=3)
    if provider == "google":
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(model=model, temperature=t, max_retries=3)
    raise ValueError(f"Unknown LLM_PROVIDER '{provider}'. Use groq, openai, anthropic or google.")


class ModelProvider:
    """Returns the chat model for an agent role. Tests pass their own provider with fake models."""

    @lru_cache(maxsize=8)  # noqa: B019 (one provider instance per process)
    def get(self, role: str) -> tuple[BaseChatModel, BaseChatModel | None]:
        model = getattr(config, ROLE_MODELS.get(role, "REVIEWER_MODEL"))
        primary = make_chat_model(config.LLM_PROVIDER, model)
        fallback = (make_chat_model(config.LLM_PROVIDER, config.FALLBACK_MODEL)
                    if config.FALLBACK_MODEL and config.FALLBACK_MODEL != model else None)
        return primary, fallback
