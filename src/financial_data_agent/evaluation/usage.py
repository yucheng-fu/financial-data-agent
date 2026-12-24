from __future__ import annotations

from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult


class UsageCounter(BaseCallbackHandler):
    """Counts the model requests and tokens of every call made through a chat model, tool internals included."""

    def __init__(self) -> None:
        """Start counting from zero."""
        self.requests = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        """Add one finished model call.

        Args:
            response: The model's result.
            **kwargs: Unused callback context.
        """
        self.requests += 1
        for generations in response.generations:
            for generation in generations:
                usage = getattr(getattr(generation, "message", None), "usage_metadata", None)
                if usage:
                    self.input_tokens += usage["input_tokens"]
                    self.output_tokens += usage["output_tokens"]
