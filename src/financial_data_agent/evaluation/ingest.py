from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session
from tqdm import tqdm

from financial_data_agent.constants import SKIPPED_STATUS
from financial_data_agent.db.repositories.company import CompanyRepository
from financial_data_agent.db.repositories.document import DocumentRepository
from financial_data_agent.db.repositories.financial_metric import FinancialMetricRepository
from financial_data_agent.evaluation.corpus import Corpus
from financial_data_agent.ingestion.embeddings import Embedder
from financial_data_agent.services.company_import import CompanyImportService, CompanyMappingError
from financial_data_agent.services.company_import import CompanyNotFoundError as TickerNotInIndexError
from financial_data_agent.services.document_chunk_import import (
    DocumentChunkImportService,
    EmbeddingDimensionError,
    FilingContentNotFoundError,
)
from financial_data_agent.services.filing_import import CompanyNotFoundError as CompanyNotImportedError
from financial_data_agent.services.filing_import import FilingImportService, FilingNotFoundError
from financial_data_agent.services.financial_metrics_import import (
    DocumentNotFoundError,
    FinancialMetricsImportService,
    MetricsExtractionError,
)

Status = Literal["imported", "updated", "present", "no_filing", "failed"]
STATUS_CELLS: dict[str, str] = {
    "imported": "new",
    "updated": "upd",
    "present": "ok",
    "no_filing": "-",
    "failed": "FAILED",
}


@dataclass(frozen=True, slots=True)
class SlotOutcome:
    """What happened to one (ticker, reporting year, reporting quarter) of the corpus."""

    ticker: str
    reporting_year: int
    reporting_quarter: int
    status: Status
    detail: str | None = None


def import_slot(
    session: Session, ticker: str, reporting_year: int, reporting_quarter: int, force: bool = False
) -> SlotOutcome:
    """Import the filings and metrics of one slot, doing nothing for what is already stored unless forced.

    Args:
        session: Database session used for persistence.
        ticker: Ticker symbol; the company must already be in the database.
        reporting_year: Calendar year the filings were reported in.
        reporting_quarter: Calendar quarter the filings were reported in.
        force: Re-extract the metrics of stored filings and overwrite them; stored filings are not downloaded again.

    Returns:
        `present` if everything was already stored, `imported` if something was downloaded, `updated` if forced
        metrics overwrote stored ones, `no_filing` if the SEC has no filing for the slot, otherwise `failed` with the
        reason.
    """
    company = CompanyRepository(session).get_by_ticker(ticker)
    if company is None:
        return SlotOutcome(ticker, reporting_year, reporting_quarter, "failed", f"{ticker} is not in the database")
    documents = DocumentRepository(session).list_by_period(company.id, reporting_year, reporting_quarter)
    metrics = FinancialMetricRepository(session)
    stored = bool(documents) and all(metrics.get_by_document_id(document.id) is not None for document in documents)
    if stored and not force:
        return SlotOutcome(ticker, reporting_year, reporting_quarter, "present")
    try:
        if not documents:
            FilingImportService(session).import_filings(ticker, reporting_year, reporting_quarter)
        FinancialMetricsImportService(session).import_metrics(ticker, reporting_year, reporting_quarter)
    except FilingNotFoundError:
        return SlotOutcome(ticker, reporting_year, reporting_quarter, "no_filing")
    except (DocumentNotFoundError, MetricsExtractionError) as error:
        return SlotOutcome(ticker, reporting_year, reporting_quarter, "failed", str(error))
    return SlotOutcome(ticker, reporting_year, reporting_quarter, "updated" if stored else "imported")


def import_corpus(session: Session, corpus: Corpus, force: bool = False) -> Iterator[SlotOutcome]:
    """Import every company, filing and metric set the corpus names; safe to rerun.

    Args:
        session: Database session used for persistence.
        corpus: The corpus to import.
        force: Re-extract and overwrite the metrics of filings that are already stored.

    Yields:
        One outcome per slot, as soon as the slot is done. A ticker that is not in the current S&P 500 table fails
        all of its slots.
    """
    for ticker in corpus.tickers:
        slots = [(ticker, corpus.reporting_year, quarter) for quarter in corpus.quarters]
        if CompanyRepository(session).get_by_ticker(ticker) is None:
            try:
                CompanyImportService(session).import_one(ticker)
            except (TickerNotInIndexError, CompanyMappingError) as error:
                for slot in slots:
                    yield SlotOutcome(*slot, "failed", str(error))
                continue
        for slot in slots:
            yield import_slot(session, *slot, force=force)


def ensure_chunks(
    session: Session, embedder: Embedder, corpus: Corpus, chunking_strategy: str
) -> Iterator[SlotOutcome]:
    """Chunk and embed the corpus filings under a strategy, skipping those already chunked with it.

    Args:
        session: Database session used for persistence.
        embedder: Embedding backend.
        corpus: The corpus whose filings are chunked.
        chunking_strategy: Name of the chunking strategy, from `CHUNKING_STRATEGIES`.

    Yields:
        One outcome per slot, as soon as the slot is done: `present` if every filing was already chunked,
        `imported` if any was chunked now, `no_filing` if the slot has no stored filing, otherwise `failed`
        with the reason.
    """
    service = DocumentChunkImportService(session, embedder=embedder)
    for ticker, year, quarter in corpus.slots():
        try:
            result = service.import_chunks(ticker, year, quarter, chunking_strategy=chunking_strategy)
        except DocumentNotFoundError:
            yield SlotOutcome(ticker, year, quarter, "no_filing")
        except (CompanyNotImportedError, FilingContentNotFoundError, EmbeddingDimensionError) as error:
            yield SlotOutcome(ticker, year, quarter, "failed", str(error))
        else:
            skipped = all(filing.status == SKIPPED_STATUS for filing in result.filings)
            yield SlotOutcome(ticker, year, quarter, "present" if skipped else "imported")


def track_progress(outcomes: Iterable[SlotOutcome], total: int, description: str) -> list[SlotOutcome]:
    """Collect outcomes while showing a progress bar on stderr.

    Args:
        outcomes: The outcomes as they are produced.
        total: How many outcomes to expect.
        description: Label shown in front of the bar.

    Returns:
        Every outcome, in order.
    """
    collected: list[SlotOutcome] = []
    with tqdm(total=total, desc=description, unit="slot") as bar:
        for outcome in outcomes:
            collected.append(outcome)
            bar.set_postfix_str(f"{outcome.ticker} Q{outcome.reporting_quarter}: {STATUS_CELLS[outcome.status]}")
            bar.update()
    return collected


def render_outcomes(outcomes: Sequence[SlotOutcome]) -> str:
    """Render outcomes as a ticker by quarter table, followed by the failure reasons.

    Args:
        outcomes: The slot outcomes.

    Returns:
        Markdown text: `new` was done now, `ok` was already there, `-` means no filing, `FAILED` an error.
    """
    quarters = sorted({outcome.reporting_quarter for outcome in outcomes})
    cells = {(o.ticker, o.reporting_quarter): STATUS_CELLS[o.status] for o in outcomes}
    tickers = list(dict.fromkeys(outcome.ticker for outcome in outcomes))
    lines = [
        "| Ticker | " + " | ".join(f"Q{quarter}" for quarter in quarters) + " |",
        "| --- |" + " --- |" * len(quarters),
        *(
            f"| {ticker} | " + " | ".join(cells.get((ticker, quarter), "") for quarter in quarters) + " |"
            for ticker in tickers
        ),
    ]
    failures = [o for o in outcomes if o.status == "failed"]
    if failures:
        lines += ["", "Failures:"]
        lines += [f"- {o.ticker} Q{o.reporting_quarter}: {o.detail}" for o in failures]
    return "\n".join(lines) + "\n"
