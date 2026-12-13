from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel

from financial_data_agent.agent.tablerag.options import TableRAGOptions
from financial_data_agent.api.tools.get_fourth_quarter import get_fourth_quarter
from financial_data_agent.api.tools.list_available_filings import ListAvailableFilings
from financial_data_agent.api.tools.naive_rag import NaiveRAG
from financial_data_agent.api.tools.query_database import query_database
from financial_data_agent.api.tools.table_rag import TableRAG
from financial_data_agent.evaluation.experiment import Experiment
from financial_data_agent.ingestion.embeddings import Embedder


@dataclass(frozen=True, slots=True)
class Dependencies:
    """What approaches need to build their tools."""

    chat_model: BaseChatModel
    embedder: Embedder


ToolFactory = Callable[[Experiment, Dependencies], list[Callable[..., Any]]]


def sql_only_tools(experiment: Experiment, dependencies: Dependencies) -> list[Callable[..., Any]]:
    """Give the model only the SQL tools.

    Args:
        experiment: The experiment being run.
        dependencies: The shared model and embedder.

    Returns:
        The tools to bind.
    """
    return [query_database, get_fourth_quarter]


def naive_rag_tools(experiment: Experiment, dependencies: Dependencies) -> list[Callable[..., Any]]:
    """Give the model only a single-shot vector search over the filing text.

    Args:
        experiment: The experiment being run.
        dependencies: The shared model and embedder.

    Returns:
        The tools to bind.
    """
    return [NaiveRAG(dependencies.chat_model, dependencies.embedder, experiment.chunking).naive_rag]


def tablerag_tools(experiment: Experiment, dependencies: Dependencies) -> list[Callable[..., Any]]:
    """Give the model TableRAG next to the SQL tools.

    Args:
        experiment: The experiment being run.
        dependencies: The shared model and embedder.

    Returns:
        The tools to bind.
    """
    options = TableRAGOptions(
        use_sql=experiment.use_sql,
        use_retrieval=experiment.use_retrieval,
        reranker=experiment.reranker,
        chunking_strategy=experiment.chunking,
    )
    table_rag = TableRAG(dependencies.chat_model, dependencies.embedder, options).table_rag
    coverage = ListAvailableFilings(experiment.chunking).list_available_filings
    return [query_database, table_rag, coverage, get_fourth_quarter]


APPROACHES: dict[str, ToolFactory] = {
    "sql_only": sql_only_tools,
    "naive_rag": naive_rag_tools,
    "tablerag": tablerag_tools,
}
