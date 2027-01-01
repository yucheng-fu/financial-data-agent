from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from financial_data_agent.db.repositories.company import CompanyRepository
from financial_data_agent.db.repositories.document import DocumentRepository
from financial_data_agent.ingestion.storage import DataStorage, build_data_storage


class CompanyNotFoundError(Exception):
    """Raised when a filing is requested for a company not in the database."""


class FilingNotFoundError(Exception):
    """Raised when no stored filing matches the requested period."""


@dataclass(frozen=True, slots=True)
class FilingDocument:
    """Where to open a stored filing, or its markdown when the storage has no public URL."""

    url: str | None
    content: str | None


class FilingDocumentService:
    """Locate the stored markdown of filings."""

    def __init__(self, session: Session, storage: DataStorage | None = None) -> None:
        """Initialize the service.

        Args:
            session: Database session used for lookups.
            storage: Optional storage backend holding the filings.
        """
        self.company_repository = CompanyRepository(session)
        self.document_repository = DocumentRepository(session)
        self.storage = storage or build_data_storage()

    def open(self, ticker: str, reporting_year: int, reporting_quarter: int, period_type: str) -> FilingDocument:
        """Locate the markdown of the filing a company reported in a calendar quarter.

        Args:
            ticker: Ticker symbol of the company.
            reporting_year: Calendar year the filing was reported in.
            reporting_quarter: Calendar quarter the filing was reported in, from 1 to 4.
            period_type: "quarterly" for a 10-Q or "annual" for a 10-K.

        Returns:
            The public URL of the most recently stored matching filing, or its content if it has none.

        Raises:
            CompanyNotFoundError: If the company is not in the database.
            FilingNotFoundError: If no matching filing is stored, or its file is missing.
        """
        company = self.company_repository.get_by_ticker(ticker)
        if company is None:
            raise CompanyNotFoundError(f"Company {ticker} was not found")

        documents = [
            document
            for document in self.document_repository.list_by_period(company.id, reporting_year, reporting_quarter)
            if document.period_type == period_type
        ]
        if not documents:
            raise FilingNotFoundError(f"No {period_type} filing of {ticker} for Q{reporting_quarter} {reporting_year}")

        path = documents[-1].raw_document_path
        url = self.storage.public_url(path)
        if url is not None:
            return FilingDocument(url=url, content=None)
        try:
            return FilingDocument(url=None, content=self.storage.read_text(path))
        except FileNotFoundError as error:
            raise FilingNotFoundError(str(error)) from None
