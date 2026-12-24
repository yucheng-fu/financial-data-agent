from __future__ import annotations

from typing import Literal

from financial_data_agent.agent.tablerag.constants import RERANK_TOP_K
from financial_data_agent.agent.tablerag.rerank import rerank
from financial_data_agent.agent.tablerag.state import TableRAGState, current_subquery
from financial_data_agent.db.DTO.document_chunk import RetrievedChunk


def rerank_candidates(state: TableRAGState, reranker: Literal["bm25", "none"]) -> dict[str, list[RetrievedChunk]]:
    """Keep the best candidate chunks by fusing vector and keyword rankings.

    Args:
        state: The subgraph state.
        reranker: `bm25` fuses keyword and vector rankings; `none` keeps the closest chunks by vector order.

    Returns:
        The reranked chunks, best first.
    """
    if reranker == "none":
        return {"reranked": state["candidates"][:RERANK_TOP_K]}
    return {"reranked": rerank(current_subquery(state).subquery, state["candidates"], RERANK_TOP_K)}
