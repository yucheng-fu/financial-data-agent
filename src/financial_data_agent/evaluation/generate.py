from __future__ import annotations

import random
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from financial_data_agent.db.models.company import Company
from financial_data_agent.db.models.document import Document
from financial_data_agent.db.models.financial_metric import FinancialMetric
from financial_data_agent.evaluation.corpus import Corpus
from financial_data_agent.evaluation.dataset import ExpectedFiling, Question

CLOSED_METRICS: dict[str, str] = {
    "revenue": "revenue",
    "net_income": "net income",
    "operating_income": "operating income",
    "total_assets": "total assets",
}
GROUP_SLOT_SQL = """SELECT c.ticker, m.revenue
FROM documents d JOIN companies c ON c.id = d.company_id JOIN financial_metrics m ON m.document_id = d.id
WHERE c.ticker IN ({tickers}) AND d.reporting_year = :year AND d.reporting_quarter = :quarter
AND d.period_type = 'quarterly' AND m.revenue IS NOT NULL
ORDER BY m.revenue DESC, c.ticker"""
TOP_COMPANY_SQL = GROUP_SLOT_SQL + " LIMIT 1"
GROUP_REVENUE_SQL = """SELECT SUM(m.revenue) AS revenue
FROM documents d JOIN companies c ON c.id = d.company_id JOIN financial_metrics m ON m.document_id = d.id
WHERE c.ticker IN ({tickers}) AND d.reporting_year = :year AND d.reporting_quarter = :quarter
AND d.period_type = 'quarterly' AND m.revenue IS NOT NULL"""
MIN_GROUP_COMPANIES = 2
BILLION = 1e9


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


def with_tickers(sql: str, tickers: list[str]) -> str:
    """Put a quoted ticker list into a gold query.

    Args:
        sql: A query with a `{tickers}` placeholder.
        tickers: Corpus tickers, which `Corpus` restricts to safe characters.

    Returns:
        The query with the tickers inlined.
    """
    return sql.replace("{tickers}", ", ".join(f"'{ticker}'" for ticker in tickers))


def group_slots(session: Session, corpus: Corpus, tickers: list[str]) -> dict[int, list[dict[str, Any]]]:
    """Rank a group's companies by revenue in each quarter that has enough quarterly filings.

    Args:
        session: Database session.
        corpus: The corpus, which sets the year and quarters.
        tickers: The companies of one group.

    Returns:
        For each reporting quarter with at least two companies, their (ticker, revenue) rows, largest first.
    """
    slots: dict[int, list[dict[str, Any]]] = {}
    for quarter in corpus.quarters:
        rows = run_gold_sql(session, with_tickers(GROUP_SLOT_SQL, tickers), year=corpus.reporting_year, quarter=quarter)
        if len(rows) >= MIN_GROUP_COMPANIES:
            slots[quarter] = rows
    return slots


def long_date(value: date) -> str:
    """Write a date the way filings name a period end.

    Args:
        value: The date.

    Returns:
        The date as, for example, "September 28, 2019".
    """
    return f"{value:%B} {value.day}, {value.year}"


def closed_questions(session: Session, corpus: Corpus, per_metric: int, seed: int) -> list[Question]:
    """Build single-metric lookup questions whose gold answer is read from the database.

    Args:
        session: Database session.
        corpus: The corpus the questions are drawn from.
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
            select(
                Company.ticker,
                Company.name,
                Document.reporting_year,
                Document.reporting_quarter,
                Document.period_of_report,
                column,
            )
            .join(Document, Document.company_id == Company.id)
            .join(FinancialMetric, FinancialMetric.document_id == Document.id)
            .where(
                Document.period_type == "quarterly",
                column.is_not(None),
                Company.ticker.in_(corpus.tickers),
                Document.reporting_year == corpus.reporting_year,
                Document.reporting_quarter.in_(corpus.quarters),
            )
            .order_by(Company.ticker, Document.reporting_year, Document.reporting_quarter)
        )
        rows = list(session.execute(statement))
        for ticker, name, year, quarter, period_end, value in sorted(rng.sample(rows, min(per_metric, len(rows)))):
            questions.append(
                Question(
                    id=f"closed-{field}-{ticker}-{year}q{quarter}",
                    question=f"What was {name}'s {label} for the quarter ended {long_date(period_end)}?",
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


def broad_questions(session: Session, corpus: Corpus) -> list[Question]:
    """Build two cross-company questions per group: the largest company and the combined revenue.

    Each group is asked about the quarter in which most of its companies have a quarterly filing (the earliest
    on a tie). The question text names those companies, so the answer is unambiguous even when the database
    holds other filings.

    Args:
        session: Database session.
        corpus: The corpus whose groups are compared.

    Returns:
        The questions in group order; a group without a quarter of at least two companies is skipped.
    """
    questions: list[Question] = []
    year = corpus.reporting_year
    for group, tickers in corpus.groups.items():
        slots = group_slots(session, corpus, tickers)
        if not slots:
            continue
        quarter = min((-len(rows), quarter) for quarter, rows in slots.items())[1]
        ranked = slots[quarter]
        label = group.replace("_", " ")
        parameters = {"year": year, "quarter": quarter}
        top_sql = with_tickers(TOP_COMPANY_SQL, tickers)
        sum_sql = with_tickers(GROUP_REVENUE_SQL, tickers)
        total = run_gold_sql(session, sum_sql, **parameters)
        names = ", ".join(sorted(row["ticker"] for row in ranked))
        filings = [
            ExpectedFiling(ticker=row["ticker"], reporting_year=year, reporting_quarter=quarter) for row in ranked
        ]
        questions.append(
            Question(
                id=f"broad-top-revenue-{group}-{year}q{quarter}",
                question=(
                    f"Among the {label} companies {names}, which one had the largest revenue in the quarterly filings "
                    f"they filed in Q{quarter} {year}?"
                ),
                answer=ranked[0]["ticker"],
                answer_type="text",
                tier="broad",
                source="sql",
                gold_sql=render_sql(top_sql, **parameters),
                gold_rows=ranked[:1],
                expected_tools=["query_database", "table_rag"],
                expected_filings=filings,
                tags=["generated", "ranking", group],
            )
        )
        questions.append(
            Question(
                id=f"broad-sum-revenue-{group}-{year}q{quarter}",
                question=(
                    f"What was the combined revenue of the {label} companies {names} in the quarterly filings "
                    f"they filed in Q{quarter} {year}?"
                ),
                answer=f"{total[0]['revenue']:,.0f} USD",
                answer_type="number",
                tier="broad",
                source="sql",
                gold_value=total[0]["revenue"],
                gold_sql=render_sql(sum_sql, **parameters),
                gold_rows=total,
                expected_tools=["query_database", "table_rag"],
                expected_filings=filings,
                tags=["generated", "aggregate", group],
            )
        )
    return questions


def trend_rubric(first: int, last: int, year: int, before: dict[str, float], after: dict[str, float]) -> str:
    """Describe how a group's revenue moved between two reporting quarters, as a three-point rubric.

    Args:
        first: The earlier reporting quarter.
        last: The later reporting quarter.
        year: The reporting year.
        before: Revenue per ticker in the earlier quarter.
        after: Revenue per ticker in the later quarter, for the same tickers.

    Returns:
        A numbered rubric with the counts, totals, largest company and fastest and steepest movers.
    """
    growth = {ticker: 100 * (after[ticker] - before[ticker]) / before[ticker] for ticker in before}
    higher = sum(after[ticker] > before[ticker] for ticker in before)
    total_before, total_after = sum(before.values()), sum(after.values())
    change = 100 * (total_after - total_before) / total_before
    largest = max(sorted(after), key=after.__getitem__)
    fastest = max(sorted(growth), key=growth.__getitem__)
    slowest = min(sorted(growth), key=growth.__getitem__)
    points = [
        f"Comparing the filings reported in Q{first} and Q{last} {year}, {higher} of {len(before)} companies reported "
        f"higher revenue, and their combined revenue went from ${total_before / BILLION:,.2f} billion to "
        f"${total_after / BILLION:,.2f} billion ({change:+.1f}%).",
        f"The largest company by revenue in the Q{last} filings was {largest} "
        f"(${after[largest] / BILLION:,.2f} billion).",
        f"The fastest revenue growth was {fastest} ({growth[fastest]:+.1f}%)"
        + (f" and the steepest decline was {slowest} ({growth[slowest]:+.1f}%)." if growth[slowest] < 0 else "."),
    ]
    return " ".join(f"{number}. {point}" for number, point in enumerate(points, start=1))


def very_broad_questions(session: Session, corpus: Corpus) -> list[Question]:
    """Build one tendency question per group, graded against a rubric computed from the stored revenue.

    A group is asked about only if it has quarterly filings in two reporting quarters, for at least two of the
    same companies. The rubric compares the filings reported in the first and the last such quarter.

    Args:
        session: Database session.
        corpus: The corpus whose groups are compared.

    Returns:
        The questions in group order.
    """
    questions: list[Question] = []
    year = corpus.reporting_year
    for group, tickers in corpus.groups.items():
        slots = group_slots(session, corpus, tickers)
        if len(slots) < 2:
            continue
        first, last = min(slots), max(slots)
        before = {row["ticker"]: row["revenue"] for row in slots[first]}
        after = {row["ticker"]: row["revenue"] for row in slots[last]}
        shared = sorted(ticker for ticker in before if ticker in after and before[ticker] > 0)
        if len(shared) < MIN_GROUP_COMPANIES:
            continue
        rubric = trend_rubric(
            first,
            last,
            year,
            {ticker: before[ticker] for ticker in shared},
            {ticker: after[ticker] for ticker in shared},
        )
        questions.append(
            Question(
                id=f"very-broad-revenue-trend-{group}-{year}",
                question=(
                    f"What were the general tendencies in revenue among the {group.replace('_', ' ')} companies "
                    f"{', '.join(shared)} across the quarterly filings they filed in {year}?"
                ),
                answer=rubric,
                answer_type="text",
                tier="very_broad",
                source="sql",
                rubric=rubric,
                expected_tools=["table_rag", "naive_rag", "query_database"],
                expected_filings=[
                    ExpectedFiling(ticker=ticker, reporting_year=year, reporting_quarter=quarter)
                    for ticker in shared
                    for quarter in (first, last)
                ],
                tags=["generated", "trend", group],
            )
        )
    return questions


def generate_dataset(session: Session, corpus: Corpus, per_metric: int, seed: int) -> list[Question]:
    """Build the whole eval set from the stored filings; the same data and seed give the same questions.

    Args:
        session: Database session.
        corpus: The corpus the questions are drawn from.
        per_metric: How many closed questions to draw for each metric.
        seed: Seed of the closed-question sampling.

    Returns:
        The closed, broad and very broad questions, in that order.
    """
    return [
        *closed_questions(session, corpus, per_metric, seed),
        *broad_questions(session, corpus),
        *very_broad_questions(session, corpus),
    ]


def write_dataset(path: Path, questions: list[Question]) -> None:
    """Write questions as JSONL.

    Args:
        path: Output file; parent directories are created.
        questions: The questions to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(question.model_dump_json() + "\n" for question in questions), encoding="utf-8")
