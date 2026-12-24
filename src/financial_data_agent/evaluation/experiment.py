from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from financial_data_agent.constants import CHUNKING_STRATEGIES, DEFAULT_CHUNKING_STRATEGY

Tier = Literal["closed", "broad", "very_broad"]
TIERS: tuple[Tier, ...] = get_args(Tier)
Approach = Literal["sql_only", "naive_rag", "tablerag"]


class Experiment(BaseModel):
    """One evaluated configuration, read from a TOML file in `evals/experiments/`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[\w.-]+$")
    approach: Approach
    model: str
    judge_model: str
    chunking: str = DEFAULT_CHUNKING_STRATEGY
    reranker: Literal["bm25", "none"] = "bm25"
    use_sql: bool = True
    use_retrieval: bool = True
    tiers: list[Tier] = list(TIERS)
    question_ids: list[str] | None = None

    @field_validator("chunking")
    @classmethod
    def chunking_is_known(cls, value: str) -> str:
        """Reject a chunking strategy that `CHUNKING_STRATEGIES` does not define.

        Args:
            value: The configured strategy name.

        Returns:
            The same name.

        Raises:
            ValueError: If the strategy is unknown.
        """
        if value not in CHUNKING_STRATEGIES:
            raise ValueError(f"unknown chunking strategy {value!r}; expected one of {sorted(CHUNKING_STRATEGIES)}")
        return value


def load_experiment(path: Path) -> Experiment:
    """Read and validate an experiment file.

    Args:
        path: Path of the TOML file.

    Returns:
        The validated experiment.
    """
    return Experiment.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))


def with_overrides(experiment: Experiment, overrides: dict[str, Any]) -> Experiment:
    """Replace single fields of an experiment, e.g. from command-line flags.

    Args:
        experiment: The experiment read from file.
        overrides: Field values to replace; entries whose value is None are ignored.

    Returns:
        A new validated experiment.
    """
    changes = {key: value for key, value in overrides.items() if value is not None}
    return Experiment.model_validate({**experiment.model_dump(), **changes})
