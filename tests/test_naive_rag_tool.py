from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from financial_data_agent.api.tools import naive_rag as naive_rag_module
from financial_data_agent.api.tools.naive_rag import NaiveRAG
from financial_data_agent.db.DTO.document_chunk import RetrievedChunk

CHUNK = RetrievedChunk("Revenue was 94,930.", True, "Item 2", 4, "AAPL", 2024, 3, "quarterly", "0000320193-24-000081")


def test_naive_rag_answers_from_retrieved_chunks_with_citations(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    def fake_retrieve(*args: object) -> list[RetrievedChunk]:
        calls.append(args)
        return [CHUNK, CHUNK]

    monkeypatch.setattr(naive_rag_module, "get_session_factory", lambda: MagicMock())
    monkeypatch.setattr(naive_rag_module, "retrieve_chunks", fake_retrieve)
    model = GenericFakeChatModel(messages=iter([AIMessage(content="Revenue was 94,930 million USD.")]))
    tool = NaiveRAG(model, MagicMock(), chunking_strategy="fixed", top_k=3)

    result = json.loads(tool.naive_rag("Apple revenue Q3 2024?"))

    assert result["answer"] == "Revenue was 94,930 million USD."
    assert [citation["chunk_index"] for citation in result["citations"]] == [4]
    assert calls[0][1:] == (tool.embedder, "Apple revenue Q3 2024?", [], [], [], 3, "fixed")
