from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from financial_data_agent.agent.tablerag.constants import MAX_ITERATIONS
from financial_data_agent.constants import DEFAULT_CHUNKING_STRATEGY


@dataclass(frozen=True, slots=True)
class TableRAGOptions:
    """Switches that turn TableRAG stages off or swap them, for ablations; the defaults are the shipped behaviour."""

    use_sql: bool = True
    use_retrieval: bool = True
    reranker: Literal["bm25", "none"] = "bm25"
    chunking_strategy: str = DEFAULT_CHUNKING_STRATEGY
    max_iterations: int = MAX_ITERATIONS


DEFAULT_OPTIONS = TableRAGOptions()
