from __future__ import annotations

from pathlib import Path

import numpy as np

from financial_data_agent.evaluation.embedding_benchmark import (
    MAX_CHUNKS_PER_FILING,
    MAX_RELEVANT_PER_TOPIC,
    ModelResult,
    ModelSpec,
    SampleQuery,
    build_sample,
    decide,
    finish_results,
    hit_at_k,
    latest_filings,
    overlap_at_k,
    rank_chunks,
    reciprocal_rank,
    render_report,
    select_chunks,
)
from financial_data_agent.ingestion.markdown_chunking import MarkdownChunk

INCOME = "| Item | 2019 |\n|---|---|\n| Total revenue | 100 |\n| Net income | 20 |"
BALANCE = "| Item | 2019 |\n|---|---|\n| Total assets | 500 |\n| Total liabilities | 300 |"
FILING = f"""# Company

## Item 1A. Risk Factors

Our business is exposed to many risks.

## Item 1. Financial Statements

{INCOME}

{BALANCE}

## Item 2. MD&A

Revenue increased.
"""


def chunk(content: str, is_table: bool = False, heading: str | None = None) -> MarkdownChunk:
    return MarkdownChunk(index=0, content=content, is_table=is_table, heading_path=heading, token_count=10)


def write_filing(root: Path, ticker: str, year: int, quarter: int, text: str = FILING) -> None:
    folder = root / f"ticker={ticker}" / f"year={year}" / f"quarter=Q{quarter}"
    folder.mkdir(parents=True)
    (folder / f"{ticker}_{year}_Q{quarter}_quarterly.md").write_text(text, encoding="utf-8")


def test_latest_filings_picks_the_most_recent_filing_of_each_ticker(tmp_path: Path) -> None:
    write_filing(tmp_path, "AAPL", 2019, 1)
    write_filing(tmp_path, "AAPL", 2019, 3)
    write_filing(tmp_path, "MSFT", 2018, 4)

    found = latest_filings(tmp_path)

    assert found["AAPL"][0] == "AAPL 2019 Q3"
    assert found["MSFT"][0] == "MSFT 2018 Q4"


def test_select_chunks_keeps_relevant_chunks_and_caps_the_sample() -> None:
    chunks = [chunk(f"filler {number}") for number in range(300)]
    chunks[10] = chunk(INCOME, is_table=True)
    chunks[20] = chunk(BALANCE, is_table=True)
    chunks[30] = chunk("Our risks", heading="Item 1A. Risk Factors")

    kept, relevant = select_chunks(chunks)

    assert len(kept) <= MAX_CHUNKS_PER_FILING
    assert set(relevant) == {"income_statement", "balance_sheet", "risk_factors"}
    assert kept[next(iter(relevant["income_statement"]))].content == INCOME
    assert kept[next(iter(relevant["balance_sheet"]))].content == BALANCE


def test_select_chunks_drops_labelled_chunks_beyond_the_per_topic_limit() -> None:
    tables = [chunk(INCOME, is_table=True) for _ in range(MAX_RELEVANT_PER_TOPIC + 5)]

    kept, relevant = select_chunks(tables)

    assert len(relevant["income_statement"]) == MAX_RELEVANT_PER_TOPIC
    assert len(kept) == MAX_RELEVANT_PER_TOPIC


def test_build_sample_labels_queries_with_the_chunks_of_the_right_filing(tmp_path: Path) -> None:
    write_filing(tmp_path, "AAPL", 2019, 2)
    write_filing(tmp_path, "MSFT", 2019, 2)

    sample = build_sample(tmp_path, {"AAPL": "Apple Inc.", "MSFT": "Microsoft"}, count=2)

    assert sample.filings == ["AAPL 2019 Q2", "MSFT 2019 Q2"]
    income = [query for query in sample.queries if query.topic == "income_statement"]
    assert {query.filing for query in income} == {"AAPL 2019 Q2", "MSFT 2019 Q2"}
    assert all("Apple Inc." in q.text or "Microsoft" in q.text for q in income)
    for query in income:
        assert all("Net income" in sample.chunks[index] for index in query.relevant)
    assert income[0].relevant.isdisjoint(income[1].relevant)


def test_ranking_metrics_on_a_hand_made_ranking() -> None:
    ranking = [4, 2, 7, 1]

    assert hit_at_k(ranking, frozenset({7}), 2) is False
    assert hit_at_k(ranking, frozenset({7}), 3) is True
    assert reciprocal_rank(ranking, frozenset({7, 1})) == 1 / 3
    assert reciprocal_rank(ranking, frozenset({9})) == 0.0
    assert overlap_at_k(ranking, [4, 2, 9, 8], 2) == 1.0
    assert overlap_at_k(ranking, [9, 8, 7, 6], 4) == 0.25


def test_rank_chunks_orders_by_cosine_similarity() -> None:
    chunks = np.array([[1.0, 0.0], [0.0, 1.0], [0.7, 0.7]])
    queries = np.array([[1.0, 0.1], [0.1, 1.0]])

    assert rank_chunks(queries, chunks).tolist() == [[0, 2, 1], [1, 2, 0]]


def result(label: str, seconds: float, ranking: list[int]) -> ModelResult:
    queries = [SampleQuery("A 2019 Q1", "income_statement", "q", frozenset({0}))] * 10
    return ModelResult(
        spec=ModelSpec(label, label, 6),
        max_tokens=512,
        seconds=seconds,
        chunks=100,
        rankings=np.array([ranking] * 10),
        queries=queries,
    )


def test_decision_requires_speed_and_equal_quality() -> None:
    baseline = result("base", 100.0, [0, 1, 2])
    fast_same = result("fast-same", 40.0, [0, 1, 2])
    fast_worse = result("fast-worse", 40.0, [1, 2, 0] + [0] * 0)
    slow_same = result("slow-same", 90.0, [0, 1, 2])

    text = "\n".join(decide([baseline, fast_same, fast_worse, slow_same]))

    assert "fast-same: 2.50x speed" in text and "passes" in text
    assert "slow-same: 1.11x speed" in text
    assert "Recommendation: switch to fast-same" in text
    assert "Recommendation: keep base" in "\n".join(decide([baseline, slow_same]))


def test_report_lists_every_model_with_speed_quality_and_the_decision() -> None:
    baseline = result("base", 100.0, [0, 1, 2])
    fast = result("fast", 40.0, [0, 1, 2])
    finish_results([baseline, fast])
    from financial_data_agent.evaluation.embedding_benchmark import Sample

    sample = Sample(chunks=["a", "b", "c"], queries=baseline.queries, filings=["A 2019 Q1"])

    report = render_report([baseline, fast], sample, threads=4)

    assert "| base | 6 | 512 |" in report and "| fast | 6 | 512 |" in report
    assert "## 3. Decision" in report and "Recommendation: switch to fast" in report
    assert "1.00" in report
