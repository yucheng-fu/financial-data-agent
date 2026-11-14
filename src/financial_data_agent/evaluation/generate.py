from __future__ import annotations

import json
import random
from decimal import Decimal
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from financial_data_agent.agent.tablerag.parsing import BARE_JSON_PATTERN, FENCED_JSON_PATTERN
from financial_data_agent.db.models.company import Company
from financial_data_agent.db.models.document import Document
from financial_data_agent.db.models.financial_metric import FinancialMetric
from financial_data_agent.evaluation.dataset import ExpectedFiling, Question

CLOSED_METRICS: dict[str, str] = {
    "revenue": "revenue",
    "net_income": "net income",
    "operating_income": "operating income",
    "total_assets": "total assets",
}
DEFAULT_SECTOR = "Information Technology"
SECTOR_SLOT_SQL = """\
SELECT c.ticker, m.revenue
FROM documents d JOIN companies c ON c.id = d.company_id JOIN financial_metrics m ON m.document_id = d.id
WHERE c.gics_sector = :sector AND d.reporting_year = :year AND d.reporting_quarter = :quarter
AND d.period_type = 'quarterly' AND m.revenue IS NOT NULL
ORDER BY m.revenue DESC"""
TOP_COMPANY_SQL = SECTOR_SLOT_SQL + " LIMIT 1"
SECTOR_REVENUE_SQL = """\
SELECT SUM(m.revenue) AS revenue
FROM documents d JOIN companies c ON c.id = d.company_id JOIN financial_metrics m ON m.document_id = d.id
WHERE c.gics_sector = :sector AND d.reporting_year = :year AND d.reporting_quarter = :quarter
AND d.period_type = 'quarterly' AND m.revenue IS NOT NULL"""
VERY_BROAD_PROMPT = """\
Below are quarterly figures (USD) of several companies in {year}. Write one broad question about the general
tendencies across these companies in {year}, and a rubric of three short points a correct answer must contain,
each supported by the figures. Reply with one JSON object: {{"question": "...", "rubric": "1. ... 2. ... 3. ..."}}

{figures}"""


def to_plain(value: Any) -> Any:
    """Convert database numbers to JSON-friendly ones.

    Args:
        value: A cell of a result row.

    Returns:
        A float for Decimal values, otherwise the value unchanged.
    """
    return float(value) if isinstance(value, Decimal) else value


def run_gold_sql(session: Session, sql: str, **parameters: Any) -> list[dict[str, Any]]:
    """Execute a gold query.

    Args:
        session: Database session.
        sql: The query, with named parameters.
        **parameters: Parameter values.

    Returns:
        The rows as plain dictionaries.
    """
    return [
        {key: to_plain(value) for key, value in row._mapping.items()} for row in session.execute(text(sql), parameters)
    ]


def render_sql(sql: str, **parameters: Any) -> str:
    """Inline parameters into a gold query so the stored `gold_sql` is runnable as written.

    Args:
        sql: The query, with named parameters.
        **parameters: Parameter values.

    Returns:
        The query with literals in place of parameters.
    """
    for key, value in parameters.items():
        sql = sql.replace(f":{key}", f"'{value}'" if isinstance(value, str) else str(value))
    return sql


def closed_questions(session: Session, per_metric: int, seed: int) -> list[Question]:
    """Build single-metric lookup questions whose gold answer is read from the database.

    Args:
        session: Database session.
        per_metric: How many questions to draw for each metric.
        seed: Seed of the sampling, so the dataset is reproducible.

    Returns:
        The questions in a stable order.
    """
    rng = random.Random(seed)
    questions: list[Question] = []
    for field, label in CLOSED_METRICS.items():
        column = getattr(FinancialMetric, field)
        statement = (
            select(Company.ticker, Company.name, Document.reporting_year, Document.reporting_quarter, column)
            .join(Document, Document.company_id == Company.id)
            .join(FinancialMetric, FinancialMetric.document_id == Document.id)
            .where(Document.period_type == "quarterly", column.is_not(None))
            .order_by(Company.ticker, Document.reporting_year, Document.reporting_quarter)
        )
        rows = list(session.execute(statement))
        for ticker, name, year, quarter, value in rng.sample(rows, min(per_metric, len(rows))):
            questions.append(
                Question(
                    id=f"closed-{field}-{ticker}-{year}q{quarter}",
                    question=f"What was {name}'s {label} in Q{quarter} {year}?",
                    answer=f"{float(value):,.0f} USD",
                    answer_type="number",
                    tier="closed",
                    source="sql",
                    gold_value=float(value),
                    expected_tools=["query_database"],
                    expected_filings=[ExpectedFiling(ticker=ticker, reporting_year=year, reporting_quarter=quarter)],
                    tags=["generated", field],
                )
            )
    return questions


def sector_slots(session: Session, sector: str) -> list[tuple[int, int]]:
    """List the calendar quarters in which at least two companies of a sector have quarterly revenue.

    Args:
        session: Database session.
        sector: GICS sector name.

    Returns:
        The (year, quarter) slots in order.
    """
    statement = (
        select(Document.reporting_year, Document.reporting_quarter)
        .join(Company, Document.company_id == Company.id)
        .join(FinancialMetric, FinancialMetric.document_id == Document.id)
        .where(Company.gics_sector == sector, Document.period_type == "quarterly", FinancialMetric.revenue.is_not(None))
        .distinct()
        .order_by(Document.reporting_year, Document.reporting_quarter)
    )
    slots = []
    for year, quarter in session.execute(statement):
        if len(run_gold_sql(session, SECTOR_SLOT_SQL, sector=sector, year=year, quarter=quarter)) >= 2:
            slots.append((year, quarter))
    return slots


def broad_questions(session: Session, sector: str = DEFAULT_SECTOR) -> list[Question]:
    """Build cross-company questions, one largest-company and one combined-revenue question per quarter.

    Args:
        session: Database session.
        sector: GICS sector the questions compare.

    Returns:
        The questions in quarter order; empty when no quarter has two companies of the sector.
    """
    questions: list[Question] = []
    for year, quarter in sector_slots(session, sector):
        parameters = {"sector": sector, "year": year, "quarter": quarter}
        slot = f"Q{quarter} {year}"
        top = run_gold_sql(session, TOP_COMPANY_SQL, **parameters)
        total = run_gold_sql(session, SECTOR_REVENUE_SQL, **parameters)
        companies = [row["ticker"] for row in run_gold_sql(session, SECTOR_SLOT_SQL, **parameters)]
        filings = [
            ExpectedFiling(ticker=ticker, reporting_year=year, reporting_quarter=quarter) for ticker in companies
        ]
        questions.append(
            Question(
                id=f"broad-top-revenue-{year}q{quarter}",
                question=f"Among {sector} companies, which one had the largest revenue in {slot}?",
                answer=top[0]["ticker"],
                answer_type="text",
                tier="broad",
                source="sql",
                gold_sql=render_sql(TOP_COMPANY_SQL, **parameters),
                gold_rows=top,
                expected_tools=["query_database", "table_rag"],
                expected_filings=filings,
                tags=["generated", "ranking"],
            )
        )
        questions.append(
            Question(
                id=f"broad-sum-revenue-{year}q{quarter}",
                question=f"What was the combined revenue of the {sector} companies in {slot}?",
                answer=f"{total[0]['revenue']:,.0f} USD",
                answer_type="number",
                tier="broad",
                source="sql",
                gold_value=total[0]["revenue"],
                gold_sql=render_sql(SECTOR_REVENUE_SQL, **parameters),
                gold_rows=total,
                expected_tools=["query_database", "table_rag"],
                expected_filings=filings,
                tags=["generated", "aggregate"],
            )
        )
    return questions


def draft_very_broad(session: Session, chat_model: BaseChatModel, year: int) -> Question:
    """Ask a model to draft one trend question and rubric for a year; the result needs manual review.

    Args:
        session: Database session.
        chat_model: The drafting model.
        year: Reporting year the question is about.

    Returns:
        A very broad question tagged `draft`.

    Raises:
        ValueError: If the model does not reply with the expected JSON.
    """
    rows = run_gold_sql(
        session,
        "SELECT c.ticker, d.reporting_quarter AS quarter, m.revenue, m.net_income "
        "FROM documents d JOIN companies c ON c.id = d.company_id JOIN financial_metrics m ON m.document_id = d.id "
        "WHERE d.reporting_year = :year AND d.period_type = 'quarterly' ORDER BY c.ticker, d.reporting_quarter",
        year=year,
    )
    figures = "\n".join(
        f"{row['ticker']} Q{row['quarter']}: revenue {row['revenue']}, net income {row['net_income']}" for row in rows
    )
    reply = chat_model.invoke([HumanMessage(VERY_BROAD_PROMPT.format(year=year, figures=figures))]).text
    match = FENCED_JSON_PATTERN.search(reply) or BARE_JSON_PATTERN.search(reply)
    if match is None:
        raise ValueError(f"No JSON object in draft reply: {reply!r}")
    draft = json.loads(match.group(1))
    return Question(
        id=f"very-broad-{year}",
        question=draft["question"],
        answer=draft["rubric"],
        answer_type="text",
        tier="very_broad",
        source="both",
        rubric=draft["rubric"],
        expected_tools=["table_rag", "naive_rag", "query_database"],
        tags=["draft", "trend"],
    )


def write_dataset(path: Path, questions: list[Question]) -> None:
    """Write questions as JSONL.

    Args:
        path: Output file; parent directories are created.
        questions: The questions to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(question.model_dump_json() + "\n" for question in questions), encoding="utf-8")
