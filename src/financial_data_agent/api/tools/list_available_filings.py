from __future__ import annotations

from financial_data_agent.api.responses.chat import FilingCoverageResponse, ListAvailableFilingsResponse
from financial_data_agent.constants import DEFAULT_CHUNKING_STRATEGY
from financial_data_agent.db.database import get_session_factory
from financial_data_agent.db.repositories.document import DocumentRepository


class ListAvailableFilings:
    """The `list_available_filings` tool, counting the chunks of one chunking strategy."""

    def __init__(self, chunking_strategy: str = DEFAULT_CHUNKING_STRATEGY) -> None:
        """Initialize the tool.

        Args:
            chunking_strategy: Which chunking of the filings to count.
        """
        self.chunking_strategy = chunking_strategy

    def list_available_filings(self, ticker: str | None = None) -> str:
        """List the filings stored in the database with the number of searchable text chunks each has.

        Args:
            ticker: Ticker symbol to restrict the list to, or null for every company.

        Returns:
            A `ListAvailableFilingsResponse` as JSON, one entry per ticker, reporting year, reporting quarter and
            period type.
        """
        with get_session_factory()() as session:
            coverage = DocumentRepository(session).list_coverage(ticker, self.chunking_strategy)
        return ListAvailableFilingsResponse(
            filings=[FilingCoverageResponse.model_validate(item, from_attributes=True) for item in coverage]
        ).model_dump_json()


def list_available_filings(ticker: str | None = None) -> str:
    """List the filings stored in the database with the number of searchable text chunks each has.

    Args:
        ticker: Ticker symbol to restrict the list to, or null for every company.

    Returns:
        A `ListAvailableFilingsResponse` as JSON, one entry per ticker, reporting year, reporting quarter and
        period type.
    """
    return ListAvailableFilings().list_available_filings(ticker)
