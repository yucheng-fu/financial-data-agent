from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langgraph.errors import GraphRecursionError

from financial_data_agent.agent.tablerag.errors import DecompositionParseError
from financial_data_agent.agent.tablerag.graph import build_tablerag_graph, recursion_limit_for
from financial_data_agent.agent.tablerag.options import DEFAULT_OPTIONS, TableRAGOptions
from financial_data_agent.agent.tablerag.state import initial_state
from financial_data_agent.api.responses.chat import CitationResponse, MissingFilingResponse, TableRAGResponse
from financial_data_agent.db.database import get_llm_reader_session_factory, get_session_factory
from financial_data_agent.ingestion.embeddings import Embedder, get_embedder
from financial_data_agent.ingestion.llm import get_chat_model


class TableRAG:
    """The `table_rag` tool bound to a chat model and an embedder, so evaluations can swap either."""

    def __init__(
        self, chat_model: BaseChatModel, embedder: Embedder, options: TableRAGOptions = DEFAULT_OPTIONS
    ) -> None:
        """Initialize the tool.

        Args:
            chat_model: The chat model for decomposition and intermediate answers.
            embedder: Embedding backend; must be the one the corpus was embedded with.
            options: Stage switches and the chunking strategy to search.
        """
        self.chat_model = chat_model
        self.embedder = embedder
        self.options = options

    def table_rag(self, question: str) -> str:
        """Answer a question from the text and tables of the stored filings, breaking it into subquestions.

        Costs several model calls, so call it once per question. Use it for questions that need filing text or
        several steps, such as comparisons across companies or periods. When `missing` is not empty, the listed
        filings are not stored.

        Args:
            question: The complete question, naming the companies and periods it is about.

        Returns:
            A `TableRAGResponse` as JSON, holding the answer, the chunks it cites and any missing filings, or the
            error that stopped the call.
        """
        with get_session_factory()() as session, get_llm_reader_session_factory()() as reader_session:
            graph = build_tablerag_graph(session, reader_session, self.chat_model, self.embedder, self.options)
            try:
                state = graph.invoke(
                    initial_state(question, self.options.max_iterations),
                    config={"recursion_limit": recursion_limit_for(self.options.max_iterations)},
                )
            except (GraphRecursionError, DecompositionParseError) as error:
                return TableRAGResponse(error=f"TableRAG failed: {error}").model_dump_json()
        return TableRAGResponse(
            answer=state["answer"],
            citations=[
                CitationResponse.model_validate(citation, from_attributes=True) for citation in state["citations"]
            ],
            missing=[MissingFilingResponse.model_validate(item, from_attributes=True) for item in state["missing"]],
            iterations=state["iteration"],
            terminated_at_max=state["answer"] is None,
            error=None if state["answer"] else f"No answer within {self.options.max_iterations} subqueries",
        ).model_dump_json()


def table_rag(question: str) -> str:
    """Answer a question from the text and tables of the stored filings, breaking it into subquestions.

    Costs several model calls, so call it once per question. Use it for questions that need filing text or
    several steps, such as comparisons across companies or periods. When `missing` is not empty, the listed
    filings are not stored.

    Args:
        question: The complete question, naming the companies and periods it is about.

    Returns:
        A `TableRAGResponse` as JSON, holding the answer, the chunks it cites and any missing filings, or the
        error that stopped the call.
    """
    return TableRAG(get_chat_model(), get_embedder()).table_rag(question)
