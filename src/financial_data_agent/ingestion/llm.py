from __future__ import annotations

from functools import lru_cache

from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI

from financial_data_agent.config import get_llm_model
from financial_data_agent.constants import AGENT_TEMPERATURE, LLM_MAX_RETRIES


def build_chat_model(model: str | None = None, temperature: float = AGENT_TEMPERATURE) -> BaseChatModel:
    """Build a chat model.

    The API key is read from `GOOGLE_API_KEY` by the library. `max_retries` makes the SDK retry 408, 429 and
    5xx itself, so a transient blip does not reach the caller.

    Args:
        model: The model name, or None for the configured `LLM_MODEL`.
        temperature: Sampling temperature; the evaluation judge uses `JUDGE_TEMPERATURE`.

    Returns:
        A Gemini chat model.

    Raises:
        RuntimeError: If `model` is None and `LLM_MODEL` is not set.
    """
    return ChatGoogleGenerativeAI(model=model or get_llm_model(), temperature=temperature, max_retries=LLM_MAX_RETRIES)


@lru_cache(maxsize=1)
def get_chat_model() -> BaseChatModel:
    """Return the shared chat model, building it on first use.

    Returns:
        The process wide chat model.

    Raises:
        RuntimeError: If `LLM_MODEL` is not set.
    """
    return build_chat_model()
