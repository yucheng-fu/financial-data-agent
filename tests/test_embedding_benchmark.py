from __future__ import annotations

from pathlib import Path

import numpy as np

from financial_data_agent.evaluation.embedding_benchmark import (
    MAX_CHUNKS_PER_FILING,
    MAX_RELEVANT_PER_TOPIC,
    ModelResult,
    ModelSpec,
    Sample,
    SampleQuery,
    benchmark_lexical,
    build_sample,
    decide,
    finish_results,
    hit_at_k,
    is_cash_flow,
    is_income_statement,
    latest_filings,
    overlap_at_k,
    rank_chunks,
    reciprocal_rank,
    render_report,
    rescore_within_scope,
    scope_ranking,
    select_chunks,
)
from financial_data_agent.ingestion.markdown_chunking import MarkdownChunk

INCOME = "| Item | 2019 |\n|---|---|\n| Total revenue | 100 |\n| Net income | 20 |"
BALANCE = "| Item | 2019 |\n|---|---|\n| Total assets | 500 |\n| Total liabilities | 300 |"
INCOME_HEADING = "Item 1. Financial Statements > CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS"
CASH_FLOW_STATEMENT = """|                                                     |     | 2019 |   |     | 2018 |   |
|:----------------------------------------------------|:----|-----:|:--|:----|-----:|:--|
| Net income                                          |     |  582 |   |     |  466 |   |
| Depreciation and amortization                       |     |  125 |   |     |  118 |   |
| Net cash provided by operating activities           |     |  737 |   |     |  631 |   |
| Investing activities:                               |     |      |   |     |      |   |
| Payments for acquisition of property and equipment  |     | (203 | ) |     | (187 | ) |
| Net cash used in investing activities               |     | (411 | ) |     | (352 | ) |
| Financing activities:                               |     |      |   |     |      |   |
| Repayments of term debt                             |     | (100 | ) |     |  (75 | ) |
| Net cash used in financing activities               |     | (268 | ) |     | (301 | ) |
| Increase in cash and cash equivalents               |     |   58 |   |     |  (22 | ) |"""
LIQUIDITY_TABLE = """| Operating activities:                               |     | 2019 |   |     | 2018 |   |
|:----------------------------------------------------|:----|-----:|:--|:----|-----:|:--|
| Cash, cash equivalents and marketable securities    |     |  205 |   |     |  237 |   |
| Property, plant and equipment, net                  |     |   37 |   |     |   41 |   |
| Commercial paper                                    |     |    5 |   |     |   11 |   |
| Cash provided by operating activities               |     |  737 |   |     |  631 |   |
| Cash used in investing activities                   |     | (411 | ) |     | (352 | ) |
| Cash used in financing activities                   |     | (268 | ) |     | (301 | ) |"""
LIQUIDITY_PROSE = (
    "Cash provided by operating activities was $8.6 billion in the first nine months of 2019. "
    "Cash used in investing activities was $1.9 billion, driven by acquisitions. "
    "Cash used in financing activities was $6.9 billion, reflecting dividends paid."
)
FILING = f"""# Company

## Item 1A. Risk Factors

Our business is exposed to many risks.

## Item 1. Financial Statements

### CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS

{INCOME}

### CONDENSED CONSOLIDATED BALANCE SHEETS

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


def test_mda_liquidity_table_is_not_labelled_a_cash_flow_statement() -> None:
    liquidity = chunk(LIQUIDITY_TABLE, is_table=True, heading="PART II > Liquidity and Capital Resources")

    assert is_cash_flow(liquidity) is False


def test_statement_of_cash_flows_rows_are_labelled_even_when_not_flagged_as_a_table() -> None:
    statement = chunk(
        CASH_FLOW_STATEMENT, heading="ITEM 1. Financial Statements > CONSOLIDATED STATEMENTS OF CASH FLOWS"
    )

    assert is_cash_flow(statement) is True


def test_cash_flow_prose_under_a_statement_heading_is_not_labelled() -> None:
    prose = chunk(LIQUIDITY_PROSE, heading="CONDENSED CONSOLIDATED STATEMENT OF CASH FLOWS > Liquidity")

    assert is_cash_flow(prose) is False


def test_segment_table_outside_a_statement_heading_is_not_labelled_an_income_statement() -> None:
    segment = chunk(INCOME, is_table=True, heading="Note 11 > Segment Information and Geographic Data")

    assert is_income_statement(segment) is False
    assert is_income_statement(chunk(INCOME, is_table=True, heading=INCOME_HEADING)) is True


def test_cash_flow_statement_nested_under_an_income_heading_is_not_labelled_an_income_statement() -> None:
    nested = chunk(CASH_FLOW_STATEMENT, is_table=True, heading=f"{INCOME_HEADING} > Statements of Cash Flows")

    assert is_income_statement(nested) is False


def test_select_chunks_keeps_relevant_chunks_and_caps_the_sample() -> None:
    chunks = [chunk(f"filler {number}") for number in range(300)]
    chunks[10] = chunk(INCOME, is_table=True, heading=INCOME_HEADING)
    chunks[20] = chunk(BALANCE, is_table=True)
    chunks[30] = chunk("Our risks", heading="Item 1A. Risk Factors")

    kept, relevant = select_chunks(chunks)

    assert len(kept) <= MAX_CHUNKS_PER_FILING
    assert set(relevant) == {"income_statement", "balance_sheet", "risk_factors"}
    assert kept[next(iter(relevant["income_statement"]))].content == INCOME
    assert kept[next(iter(relevant["balance_sheet"]))].content == BALANCE


def test_select_chunks_drops_labelled_chunks_beyond_the_per_topic_limit() -> None:
    tables = [chunk(INCOME, is_table=True, heading=INCOME_HEADING) for _ in range(MAX_RELEVANT_PER_TOPIC + 5)]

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
    assert all(query.relevant <= set(query.scope) for query in sample.queries)
    assert set(income[0].scope).isdisjoint(income[1].scope)


def test_ranking_metrics_on_a_hand_made_ranking() -> None:
    ranking = [4, 2, 7, 1]

    assert hit_at_k(ranking, frozenset({7}), 2) is False
    assert hit_at_k(ranking, frozenset({7}), 3) is True
    assert reciprocal_rank(ranking, frozenset({7, 1})) == 1 / 3
    assert reciprocal_rank(ranking, frozenset({9})) == 0.0
    assert overlap_at_k(ranking, [4, 2, 9, 8], 2) == 1.0
    assert overlap_at_k(ranking, [9, 8, 7, 6], 4) == 0.25


def test_scope_ranking_keeps_the_targeted_filings_chunks_in_score_order() -> None:
    assert scope_ranking([5, 2, 7, 0, 3], range(2, 5)) == [2, 3]


def test_metrics_score_each_query_within_its_own_filing_and_pooled_separately() -> None:
    query = SampleQuery("A 2019 Q1", "balance_sheet", "q", frozenset({1}), range(0, 2))
    outcome = ModelResult(
        spec=ModelSpec("m", "m", 6),
        max_tokens=512,
        seconds=1.0,
        chunks=4,
        rankings=np.array([[2, 3, 1, 0]]),
        queries=[query],
    )

    assert outcome.scoped == [[1, 0]]
    assert outcome.hits(1) == 1 and outcome.mrr() == 1.0
    assert outcome.hits(1, pooled=True) == 0 and outcome.mrr(pooled=True) == 1 / 3


def test_bm25_filtered_ranking_uses_its_own_filings_term_statistics() -> None:
    chunks = ["total assets 10", "total assets 20", "total assets 30", "total assets 40 and net cash 50"]
    query = SampleQuery("B 2019 Q1", "cash_flow", "net cash", frozenset({3}), range(3, 4))
    sample = Sample(chunks=chunks, queries=[query], filings=["B 2019 Q1"])

    outcome = benchmark_lexical(sample)

    assert rescore_within_scope(query, chunks) == [3]
    assert outcome.scoped == [[3]] and outcome.hits(1) == 1


def test_rank_chunks_orders_by_cosine_similarity() -> None:
    chunks = np.array([[1.0, 0.0], [0.0, 1.0], [0.7, 0.7]])
    queries = np.array([[1.0, 0.1], [0.1, 1.0]])

    assert rank_chunks(queries, chunks).tolist() == [[0, 2, 1], [1, 2, 0]]


def result(label: str, seconds: float, ranking: list[int]) -> ModelResult:
    queries = [SampleQuery("A 2019 Q1", "income_statement", "q", frozenset({0}), range(3))] * 10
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


def test_bm25_row_is_not_a_speed_challenger_and_reports_the_lexical_floor() -> None:
    baseline = result("base", 100.0, [0, 1, 2])
    lexical = result("bm25", 1.0, [0, 1, 2])
    lexical.spec = ModelSpec("bm25", "", 0, lexical=True)

    text = "\n".join(decide([baseline, lexical]))

    assert "bm25: " not in text
    assert "Recommendation: keep base" in text
    assert "Lexical floor: bm25 scores hit@10 1.00 against 1.00" in text and "cleared" in text


def test_bm25_floor_flags_a_dense_model_it_beats() -> None:
    baseline = result("base", 100.0, [1, 2, 3])
    lexical = result("bm25", 1.0, [0, 1, 2])
    lexical.spec = ModelSpec("bm25", "", 0, lexical=True)

    assert "no embedding model clears the lexical floor" in "\n".join(decide([baseline, lexical]))


def test_benchmark_lexical_ranks_the_chunk_sharing_the_query_terms() -> None:
    queries = [
        SampleQuery("A 2019 Q1", "cash_flow", "net cash provided by operating activities", frozenset({1}), range(3))
    ]
    sample = Sample(
        chunks=["risk factors about competition", "net cash provided by operating activities 1,234", "exhibit index"],
        queries=queries,
        filings=["A 2019 Q1"],
    )

    outcome = benchmark_lexical(sample)

    assert outcome.spec.lexical and outcome.rankings[0][0] == 1
    assert outcome.hits(1) == 1


def test_report_lists_every_model_with_speed_quality_and_the_decision() -> None:
    baseline = result("base", 100.0, [0, 1, 2])
    fast = result("fast", 40.0, [0, 1, 2])
    finish_results([baseline, fast])
    sample = Sample(chunks=["a", "b", "c"], queries=baseline.queries, filings=["A 2019 Q1"])

    report = render_report([baseline, fast], sample, threads=4)

    assert "| base | 6 | 512 |" in report and "| fast | 6 | 512 |" in report
    assert "## 3. Decision" in report and "Recommendation: switch to fast" in report
    assert "1.00" in report
    assert "| Hit@10 (no filters) | MRR (no filters) |" in report
