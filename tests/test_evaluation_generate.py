from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from financial_data_agent.db.DTO.company import CompanyDTO
from financial_data_agent.db.DTO.document import DocumentDTO
from financial_data_agent.db.DTO.financial_metric import FinancialMetricDTO
from financial_data_agent.db.models.base import Base
from financial_data_agent.db.repositories.company import CompanyRepository
from financial_data_agent.db.repositories.document import DocumentRepository
from financial_data_agent.db.repositories.financial_metric import FinancialMetricRepository
from financial_data_agent.evaluation.dataset import Question
from financial_data_agent.evaluation.generate import (
    TOP_COMPANY_SQL,
    broad_questions,
    closed_questions,
    render_sql,
    write_dataset,
)


def seeded_session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    for ticker, revenue in (("NVDA", "3870000000"), ("MSFT", "33000000000")):
        company = CompanyRepository(session).create(
            CompanyDTO(ticker=ticker, name=ticker, gics_sector="Information Technology", cik=ticker.zfill(10))
        )
        document = DocumentRepository(session).create(
            DocumentDTO(
                company_id=company.id,
                accession_number=f"{ticker}-1",
                document_type="10-Q",
                reporting_year=2020,
                reporting_quarter=2,
                period_type="quarterly",
                filing_date=date(2020, 5, 1),
                period_of_report=date(2020, 3, 31),
                raw_document_path=f"{ticker}.md",
            )
        )
        FinancialMetricRepository(session).create(
            FinancialMetricDTO(
                document_id=document.id,
                revenue=Decimal(revenue),
                supplied_fields=frozenset({"document_id", "revenue"}),
            )
        )
    return session


def test_closed_questions_take_the_gold_value_from_the_database() -> None:
    questions = closed_questions(seeded_session(), per_metric=5, seed=0)

    ids = {question.id for question in questions}
    assert ids == {"closed-revenue-MSFT-2020q2", "closed-revenue-NVDA-2020q2"}
    nvda = next(question for question in questions if question.id.endswith("NVDA-2020q2"))
    assert nvda.gold_value == 3.87e9
    assert nvda.question == "What was NVDA's revenue in Q2 2020?"


def test_broad_questions_state_the_largest_company_and_the_sector_total() -> None:
    questions = {question.id: question for question in broad_questions(seeded_session())}

    assert questions["broad-top-revenue-2020q2"].answer == "MSFT"
    assert questions["broad-sum-revenue-2020q2"].gold_value == 36870000000.0
    assert "'Information Technology'" in (questions["broad-top-revenue-2020q2"].gold_sql or "")


def test_render_sql_inlines_parameters() -> None:
    sql = render_sql(TOP_COMPANY_SQL, sector="Information Technology", year=2020, quarter=2)

    assert ":" not in sql.replace("::", "")
    assert "d.reporting_year = 2020" in sql


def test_write_dataset_round_trips_through_load(tmp_path) -> None:
    from financial_data_agent.evaluation.dataset import load_dataset

    questions = closed_questions(seeded_session(), per_metric=1, seed=0)
    write_dataset(tmp_path / "out" / "d.jsonl", questions)

    assert [q.id for q in load_dataset(tmp_path / "out" / "d.jsonl").questions] == [q.id for q in questions]
    assert isinstance(questions[0], Question)
