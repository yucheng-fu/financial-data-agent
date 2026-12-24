from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from financial_data_agent.evaluation import ingest
from financial_data_agent.evaluation.__main__ import build_parser
from financial_data_agent.evaluation.corpus import Corpus
from financial_data_agent.evaluation.ingest import (
    SlotOutcome,
    ensure_chunks,
    import_corpus,
    render_outcomes,
    track_progress,
)
from financial_data_agent.services.company_import import CompanyNotFoundError as TickerNotInIndexError
from financial_data_agent.services.filing_import import FilingNotFoundError
from financial_data_agent.services.financial_metrics_import import DocumentNotFoundError, MetricsExtractionError

CORPUS = Corpus(reporting_year=2019, quarters=[1, 2], groups={"technology": ["AAPL", "MSFT"], "other_sectors": ["JPM"]})
SESSION: Any = object()


class FakeCompanies:
    def __init__(self, stored: set[str]) -> None:
        self.stored = stored

    def get_by_ticker(self, ticker: str) -> Any:
        return SimpleNamespace(id=1) if ticker in self.stored else None


class FakeDocuments:
    def __init__(self, stored_quarters: set[int]) -> None:
        self.stored_quarters = stored_quarters

    def list_by_period(self, company_id: int, year: int, quarter: int) -> list[Any]:
        return [SimpleNamespace(id=1)] if quarter in self.stored_quarters else []


class FakeMetrics:
    def get_by_document_id(self, document_id: int) -> Any:
        return SimpleNamespace(id=document_id)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.failures: dict[tuple[str, str, int], Exception] = {}

    def record(self, method: str, ticker: str, quarter: int) -> None:
        self.calls.append((method, (ticker, quarter)))
        error = self.failures.get((method, ticker, quarter))
        if error is not None:
            raise error

    def service(self) -> Any:
        recorder = self

        class Service:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def import_one(self, ticker: str) -> None:
                recorder.record("import_one", ticker, 0)

            def import_filings(self, ticker: str, year: int, quarter: int) -> None:
                recorder.record("import_filings", ticker, quarter)

            def import_metrics(self, ticker: str, year: int, quarter: int) -> None:
                recorder.record("import_metrics", ticker, quarter)

        return Service


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()
    for name in ("CompanyImportService", "FilingImportService", "FinancialMetricsImportService"):
        monkeypatch.setattr(ingest, name, recorder.service())
    monkeypatch.setattr(ingest, "FinancialMetricRepository", lambda session: FakeMetrics())
    return recorder


def use_database(monkeypatch: pytest.MonkeyPatch, companies: set[str], stored_quarters: set[int]) -> None:
    monkeypatch.setattr(ingest, "CompanyRepository", lambda session: FakeCompanies(companies))
    monkeypatch.setattr(ingest, "DocumentRepository", lambda session: FakeDocuments(stored_quarters))


def statuses(outcomes: list[SlotOutcome]) -> dict[tuple[str, int], str]:
    return {(o.ticker, o.reporting_quarter): o.status for o in outcomes}


def test_import_corpus_imports_missing_filings_and_metrics(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    use_database(monkeypatch, companies={"AAPL", "MSFT", "JPM"}, stored_quarters=set())

    outcomes = list(import_corpus(SESSION, CORPUS))

    assert set(statuses(outcomes).values()) == {"imported"}
    assert len(outcomes) == 6
    assert ("import_filings", ("JPM", 2)) in recorder.calls
    assert ("import_metrics", ("JPM", 2)) in recorder.calls


def test_import_corpus_imports_a_company_that_is_not_stored_yet(
    monkeypatch: pytest.MonkeyPatch, recorder: Recorder
) -> None:
    use_database(monkeypatch, companies={"MSFT", "JPM"}, stored_quarters={1, 2})

    list(import_corpus(SESSION, CORPUS))

    assert [call for call in recorder.calls if call[0] == "import_one"] == [("import_one", ("AAPL", 0))]


def test_import_corpus_does_nothing_for_slots_that_are_already_stored(
    monkeypatch: pytest.MonkeyPatch, recorder: Recorder
) -> None:
    use_database(monkeypatch, companies={"AAPL", "MSFT", "JPM"}, stored_quarters={1, 2})

    outcomes = list(import_corpus(SESSION, CORPUS))

    assert set(statuses(outcomes).values()) == {"present"}
    assert recorder.calls == []


def test_forced_import_overwrites_the_metrics_of_stored_slots_without_downloading_filings_again(
    monkeypatch: pytest.MonkeyPatch, recorder: Recorder
) -> None:
    use_database(monkeypatch, companies={"AAPL", "MSFT", "JPM"}, stored_quarters={1, 2})

    outcomes = list(import_corpus(SESSION, CORPUS, force=True))

    assert set(statuses(outcomes).values()) == {"updated"}
    assert sorted(args for method, args in recorder.calls if method == "import_metrics") == [
        ("AAPL", 1),
        ("AAPL", 2),
        ("JPM", 1),
        ("JPM", 2),
        ("MSFT", 1),
        ("MSFT", 2),
    ]
    assert not [call for call in recorder.calls if call[0] == "import_filings"]


def test_forced_import_still_downloads_a_missing_filing(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    use_database(monkeypatch, companies={"AAPL", "MSFT", "JPM"}, stored_quarters={1})

    outcomes = statuses(list(import_corpus(SESSION, CORPUS, force=True)))

    assert outcomes[("AAPL", 1)] == "updated" and outcomes[("AAPL", 2)] == "imported"
    assert ("import_filings", ("AAPL", 2)) in recorder.calls


def test_import_takes_a_force_flag_that_defaults_to_off() -> None:
    parser = build_parser()

    assert parser.parse_args(["import"]).force is False
    assert parser.parse_args(["import", "--force"]).force is True


def test_import_corpus_records_failures_and_continues(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    use_database(monkeypatch, companies={"MSFT", "JPM"}, stored_quarters=set())
    recorder.failures[("import_one", "AAPL", 0)] = TickerNotInIndexError("Ticker AAPL was not found")
    recorder.failures[("import_filings", "MSFT", 1)] = FilingNotFoundError("no filing")
    recorder.failures[("import_metrics", "MSFT", 2)] = MetricsExtractionError("no facts")

    result = statuses(list(import_corpus(SESSION, CORPUS)))

    assert result[("AAPL", 1)] == result[("AAPL", 2)] == "failed"
    assert result[("MSFT", 1)] == "no_filing"
    assert result[("MSFT", 2)] == "failed"
    assert result[("JPM", 1)] == result[("JPM", 2)] == "imported"


def test_ensure_chunks_passes_the_strategy_and_reports_each_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, int, str]] = []

    class FakeChunkService:
        def __init__(self, session: object, embedder: object) -> None:
            pass

        def import_chunks(self, ticker: str, year: int, quarter: int, chunking_strategy: str) -> Any:
            calls.append((ticker, year, quarter, chunking_strategy))
            if ticker == "JPM":
                raise DocumentNotFoundError("no filing")
            status = "skipped" if ticker == "AAPL" else "created"
            return SimpleNamespace(filings=[SimpleNamespace(status=status)])

    monkeypatch.setattr(ingest, "DocumentChunkImportService", FakeChunkService)

    result = statuses(list(ensure_chunks(SESSION, object(), CORPUS, "fixed")))  # type: ignore[arg-type]

    assert result[("AAPL", 1)] == "present"
    assert result[("MSFT", 1)] == "imported"
    assert result[("JPM", 2)] == "no_filing"
    assert {call[3] for call in calls} == {"fixed"}
    assert len(calls) == 6


def test_render_outcomes_shows_a_ticker_by_quarter_table_and_the_failures() -> None:
    text = render_outcomes(
        [
            SlotOutcome("AAPL", 2019, 1, "imported"),
            SlotOutcome("AAPL", 2019, 2, "failed", "boom"),
            SlotOutcome("MSFT", 2019, 1, "present"),
            SlotOutcome("MSFT", 2019, 2, "no_filing"),
        ]
    )

    assert "| AAPL | new | FAILED |" in text
    assert "| MSFT | ok | - |" in text
    assert "- AAPL Q2: boom" in text


def test_track_progress_returns_every_outcome_in_order_while_drawing_a_bar(
    capsys: pytest.CaptureFixture[str],
) -> None:
    outcomes = [SlotOutcome("AAPL", 2019, 1, "imported"), SlotOutcome("AAPL", 2019, 2, "present")]

    collected = track_progress(iter(outcomes), total=2, description="Importing")

    assert collected == outcomes
    error_output = capsys.readouterr().err
    assert "Importing" in error_output and "2/2" in error_output
