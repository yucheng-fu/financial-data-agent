from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from financial_data_agent.db.DTO.company import CompanyDTO
from financial_data_agent.db.DTO.document import DocumentDTO
from financial_data_agent.db.DTO.financial_metric import FinancialMetricDTO
from financial_data_agent.db.models.base import Base
from financial_data_agent.db.repositories.company import CompanyRepository
from financial_data_agent.db.repositories.document import DocumentRepository
from financial_data_agent.db.repositories.financial_metric import FinancialMetricRepository
from financial_data_agent.evaluation.corpus import Corpus
from financial_data_agent.evaluation.dataset import Question, load_dataset
from financial_data_agent.evaluation.generate import (
    TOP_COMPANY_SQL,
    broad_questions,
    closed_questions,
    generate_dataset,
    render_sql,
    very_broad_questions,
    with_tickers,
    write_dataset,
)

CORPUS = Corpus(
    reporting_year=2019,
    quarters=[2, 3],
    groups={"technology": ["NVDA", "MSFT"], "other_sectors": ["JPM"]},
)


def add_filing(session: Session, ticker: str, year: int, quarter: int, revenue: str) -> None:
    repository = CompanyRepository(session)
    company = repository.get_by_ticker(ticker) or repository.create(
        CompanyDTO(ticker=ticker, name=ticker, cik=ticker.zfill(10))
    )
    document = DocumentRepository(session).create(
        DocumentDTO(
            company_id=company.id,
            accession_number=f"{ticker}-{year}-{quarter}",
            document_type="10-Q",
            reporting_year=year,
            reporting_quarter=quarter,
            period_type="quarterly",
            filing_date=date(year, 5, 1),
            period_of_report=date(year, 3, 31),
            raw_document_path=f"{ticker}.md",
        )
    )
    FinancialMetricRepository(session).create(
        FinancialMetricDTO(
            document_id=document.id, revenue=Decimal(revenue), supplied_fields=frozenset({"document_id", "revenue"})
        )
    )


def seeded_session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    add_filing(session, "NVDA", 2019, 2, "3870000000")
    add_filing(session, "MSFT", 2019, 2, "33000000000")
    add_filing(session, "JPM", 2019, 2, "29000000000")
    add_filing(session, "NVDA", 2019, 3, "4000000000")
    add_filing(session, "MSFT", 2019, 3, "31000000000")
    add_filing(session, "JPM", 2019, 3, "30000000000")
    add_filing(session, "AAPL", 2019, 2, "99000000000")
    add_filing(session, "NVDA", 2020, 2, "3000000000")
    return session


def test_closed_questions_use_only_corpus_filings_and_take_the_gold_from_the_database() -> None:
    questions = closed_questions(seeded_session(), CORPUS, per_metric=10, seed=0)

    assert {question.id for question in questions} == {
        f"closed-revenue-{ticker}-2019q{quarter}" for ticker in ("NVDA", "MSFT", "JPM") for quarter in (2, 3)
    }
    nvda = next(question for question in questions if question.id.endswith("NVDA-2019q2"))
    assert nvda.gold_value == 3.87e9
    assert nvda.question == "What was NVDA's revenue for the quarter ended March 31, 2019?"


def test_broad_questions_compare_a_group_and_ignore_filings_outside_the_corpus() -> None:
    questions = {question.id: question for question in broad_questions(seeded_session(), CORPUS)}

    assert set(questions) == {"broad-top-revenue-technology-2019q2", "broad-sum-revenue-technology-2019q2"}
    top = questions["broad-top-revenue-technology-2019q2"]
    assert top.answer == "MSFT"
    assert "AAPL" not in top.question and "NVDA" in top.question
    assert "'NVDA'" in (top.gold_sql or "") and "'AAPL'" not in (top.gold_sql or "")
    assert questions["broad-sum-revenue-technology-2019q2"].gold_value == 36870000000.0
    assert {filing.ticker for filing in top.expected_filings} == {"NVDA", "MSFT"}
    assert top.question.endswith("in the quarterly filings they filed in Q2 2019?")


def test_render_sql_inlines_parameters_and_tickers() -> None:
    sql = render_sql(with_tickers(TOP_COMPANY_SQL, ["NVDA", "MSFT"]), year=2019, quarter=2)

    assert "c.ticker IN ('NVDA', 'MSFT')" in sql
    assert "d.reporting_year = 2019" in sql
    assert ":" not in sql.replace("::", "")


def test_write_dataset_round_trips_through_load(tmp_path: Path) -> None:
    questions = closed_questions(seeded_session(), CORPUS, per_metric=1, seed=0)
    write_dataset(tmp_path / "out" / "d.jsonl", questions)

    assert [q.id for q in load_dataset(tmp_path / "out" / "d.jsonl").questions] == [q.id for q in questions]
    assert isinstance(questions[0], Question)


def test_very_broad_rubric_is_computed_from_the_stored_revenue() -> None:
    questions = very_broad_questions(seeded_session(), CORPUS)

    assert [question.id for question in questions] == ["very-broad-revenue-trend-technology-2019"]
    question = questions[0]
    assert question.tier == "very_broad" and question.rubric == question.answer
    assert "1 of 2 companies" in question.answer
    assert "$36.87 billion to $35.00 billion (-5.1%)" in question.answer
    assert "MSFT ($31.00 billion)" in question.answer
    assert "NVDA (+3.4%)" in question.answer and "MSFT (-6.1%)" in question.answer
    assert {(f.ticker, f.reporting_quarter) for f in question.expected_filings} == {
        (ticker, quarter) for ticker in ("NVDA", "MSFT") for quarter in (2, 3)
    }


def test_very_broad_questions_need_two_reporting_quarters_with_two_companies() -> None:
    single_quarter = Corpus(reporting_year=2019, quarters=[2], groups={"technology": ["NVDA", "MSFT"]})

    assert very_broad_questions(seeded_session(), single_quarter) == []


def test_generated_dataset_is_identical_on_every_run_and_stays_inside_the_corpus(tmp_path: Path) -> None:
    first = generate_dataset(seeded_session(), CORPUS, per_metric=3, seed=0)
    second = generate_dataset(seeded_session(), CORPUS, per_metric=3, seed=0)
    write_dataset(tmp_path / "a.jsonl", first)
    write_dataset(tmp_path / "b.jsonl", second)

    assert first == second
    assert (tmp_path / "a.jsonl").read_bytes() == (tmp_path / "b.jsonl").read_bytes()
    assert {question.tier for question in first} == {"closed", "broad", "very_broad"}
    assert all(
        CORPUS.covers(filing.ticker, filing.reporting_year, filing.reporting_quarter)
        for question in first
        for filing in question.expected_filings
    )
    assert not any("draft" in question.tags for question in first)
