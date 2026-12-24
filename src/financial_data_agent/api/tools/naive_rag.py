from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from financial_data_agent.api.responses.chat import CitationResponse, NaiveRAGResponse
from financial_data_agent.constants import DEFAULT_CHUNKING_STRATEGY, NAIVE_RAG_TOP_K
from financial_data_agent.db.database import get_session_factory
from financial_data_agent.ingestion.embeddings import Embedder
from financial_data_agent.services.chunk_retrieval import retrieve_chunks

NAIVE_RAG_PROMPT = (
    "Answer the question using only the excerpts of SEC filings below; never invent numbers. "
    "Say which companies and periods the excerpts cover. If they do not contain the answer, say so.\n\n{excerpts}"
)


class NaiveRAG:
    """The `naive_rag` tool: one vector search over the chunks and one answer, with no decomposition, SQL or rerank."""

    def __init__(
        self,
        chat_model: BaseChatModel,
        embedder: Embedder,
        chunking_strategy: str = DEFAULT_CHUNKING_STRATEGY,
        top_k: int = NAIVE_RAG_TOP_K,
    ) -> None:
        """Initialize the tool.

        Args:
            chat_model: The chat model that writes the answer.
            embedder: Embedding backend; must be the one the corpus was embedded with.
            chunking_strategy: Which chunking of the filings to search.
            top_k: How many chunks to put in front of the model.
        """
        self.chat_model = chat_model
        self.embedder = embedder
        self.chunking_strategy = chunking_strategy
        self.top_k = top_k

    def naive_rag(self, question: str) -> str:
        """Answer a question from the filing text closest to it, without breaking it into subquestions.

        Costs one model call, so call it once per question and pass the whole question.

        Args:
            question: The complete question, naming the companies and periods it is about.

        Returns:
            A `NaiveRAGResponse` as JSON, holding the answer and the chunks it was based on.
        """
        with get_session_factory()() as session:
            chunks = retrieve_chunks(session, self.embedder, question, [], [], [], self.top_k, self.chunking_strategy)
        excerpts = "\n\n".join(
            f"[{chunk.ticker} {chunk.reporting_year} Q{chunk.reporting_quarter} {chunk.period_type}] {chunk.content}"
            for chunk in chunks
        )
        reply = self.chat_model.invoke(
            [SystemMessage(NAIVE_RAG_PROMPT.format(excerpts=excerpts)), HumanMessage(question)]
        )
        return NaiveRAGResponse(
            answer=reply.text,
            citations=[CitationResponse.model_validate(chunk, from_attributes=True) for chunk in dict.fromkeys(chunks)],
        ).model_dump_json()
