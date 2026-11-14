from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from financial_data_agent.constants import CHUNKING_STRATEGIES, DEFAULT_CHUNKING_STRATEGY


class DocumentChunkImportRequest(BaseModel):
    ticker: str
    reporting_year: int = 2020
    reporting_quarter: int = Field(ge=1, le=4)
    force: bool = False
    chunking_strategy: str = DEFAULT_CHUNKING_STRATEGY

    @field_validator("chunking_strategy")
    @classmethod
    def strategy_is_known(cls, value: str) -> str:
        """Reject a chunking strategy that `CHUNKING_STRATEGIES` does not define.

        Args:
            value: The requested strategy name.

        Returns:
            The same name.

        Raises:
            ValueError: If the strategy is unknown.
        """
        if value not in CHUNKING_STRATEGIES:
            raise ValueError(f"unknown chunking strategy {value!r}; expected one of {sorted(CHUNKING_STRATEGIES)}")
        return value
