from __future__ import annotations

import pickle
from datetime import date
from pathlib import Path

import numpy as np

from financial_data_agent.evaluation.__main__ import SNAPSHOT_FILE, build_parser, command_benchmark_retrieval
from financial_data_agent.evaluation.retrieval_benchmark import (
    PRODUCTION_RETRIEVER,
    BenchmarkResult,
    Filing,
    ModelRun,
    Query,
    Row,
    Sample,
    align_samples,
    answer_forms,
    answer_pattern,
    build_sample,
    cluster_bootstrap,
    hit_at_k,
    ndcg_at_k,
    period_phrase,
    reciprocal_rank,
    render_report,
    rerank_with_bm25,
    truncation_shares,
)
from financial_data_agent.ingestion.markdown_chunking import MarkdownChunk

FILING_TEXT = """# Company

## CONSOLIDATED STATEMENTS OF OPERATIONS

| Item | Three Months Ended September 28, 2019 |
|---|---|
| Net revenue | $ 1,801 |
| Cost of sales | 1,113 |

## Risk Factors

Competition in our markets is intense and could reduce our margins.
"""


class FakeStorage:
    def read_text(self, blob_name: str) -> str:
        return FILING_TEXT


def filing(metrics: dict[str, float]) -> Filing:
    return Filing(
        "AMD 2019 Q4 quarterly", "Advanced Micro Devices", "the quarter ended September 28, 2019", "p", metrics
    )


def chunk(content: str, heading: str | None = None) -> MarkdownChunk:
    return MarkdownChunk(index=0, content=content, is_table=False, heading_path=heading, token_count=5)


def test_answer_forms_cover_units_thousands_and_millions_and_drop_short_numbers() -> None:
    assert answer_forms(1_801_000_000) == {"1,801", "1,801,000", "1,801,000,000"}
    assert answer_forms(421_000_000) == {"421,000", "421,000,000"}
    assert answer_forms(772_052_000) == {"772,052", "772,052,000"}


def test_answer_forms_ignore_the_sign_because_filings_print_negatives_in_parentheses() -> None:
    assert answer_forms(-167_458_000) == {"167,458", "167,458,000"}


def test_answer_pattern_matches_whole_numbers_only() -> None:
    pattern = answer_pattern(answer_forms(1_801_000_000))

    assert pattern.search("Net revenue was $1,801 million.")
    assert pattern.search("Operating loss (1,801)")
    assert not pattern.search("Revenue of 11,801 thousand")
    assert not pattern.search("Revenue of 1,801,500")
    assert not pattern.search("A ratio of 1,801.5")


def test_period_phrase_names_the_quarter_or_fiscal_year_end() -> None:
    assert period_phrase("quarterly", date(2019, 9, 28)) == "the quarter ended September 28, 2019"
    assert period_phrase("annual", date(2019, 12, 31)) == "the fiscal year ended December 31, 2019"


def test_build_sample_labels_chunks_that_print_the_value_and_drops_unprinted_metrics() -> None:
    sample = build_sample(
        FakeStorage(), [filing({"revenue": 1_801_000_000, "net_income": 9_999_000_000})], "table_aware"
    )

    assert sample.dropped == 1
    assert {query.phrasing for query in sample.queries} == {"literal", "paraphrase"}
    literal, paraphrase = sample.queries
    assert literal.relevant == paraphrase.relevant
    assert all("1,801" in sample.chunks[index].content for index in literal.relevant)
    assert "revenue" in literal.text and "September 28, 2019" in literal.text
    assert "revenue" not in paraphrase.text


def test_align_samples_keeps_only_queries_answerable_under_every_strategy() -> None:
    shared = Query("F", "revenue", "literal", "q", frozenset(), frozenset({0}), range(1))
    only_first = Query("F", "net_income", "literal", "q", frozenset(), frozenset({0}), range(1))
    first = Sample("a", [], [shared, only_first], 0)
    second = Sample("b", [], [shared], 1)

    aligned = align_samples([first, second])

    assert [query.key for sample in aligned for query in sample.queries] == [shared.key, shared.key]


def test_ranking_metrics_on_a_known_ranking() -> None:
    ranking, relevant = [7, 3, 5, 1], frozenset({5, 1})

    assert hit_at_k(ranking, relevant, 2) == 0.0
    assert hit_at_k(ranking, relevant, 3) == 1.0
    assert reciprocal_rank(ranking, relevant) == 1 / 3
    ideal = 1 / np.log2(2) + 1 / np.log2(3)
    assert abs(ndcg_at_k(ranking, relevant, 4) - (1 / np.log2(4) + 1 / np.log2(5)) / ideal) < 1e-9


def test_cluster_bootstrap_separates_a_real_difference_from_noise() -> None:
    clusters = ["a", "a", "b", "b", "c", "c", "d", "d"]

    low, high = cluster_bootstrap(np.ones(8), clusters)
    assert low > 0 and high > 0
    low, high = cluster_bootstrap(np.array([1, -1, -1, 1, 1, -1, -1, 1], dtype=float), clusters)
    assert low <= 0 <= high


def test_truncation_shares_count_cut_chunks_lost_tokens_and_answers_past_the_limit() -> None:
    truncated, lost, answers_cut = truncation_shares([100, 600], [10, 520], max_length=512)

    assert truncated == 0.5
    assert abs(lost - 88 / 700) < 1e-9
    assert answers_cut == 0.5


def test_bm25_rerank_lifts_a_recalled_chunk_that_shares_the_query_terms_above_one_that_does_not() -> None:
    chunks = [chunk("unrelated text about weather"), chunk("unrelated text about sport"), chunk("net revenue 1,801")]

    assert rerank_with_bm25("net revenue", chunks, [0, 1, 2]) == [0, 2, 1]


def small_result() -> BenchmarkResult:
    queries = [
        Query("F", "revenue", "literal", "q", frozenset(), frozenset({0}), range(2)),
        Query("F", "revenue", "paraphrase", "q", frozenset(), frozenset({0}), range(2)),
    ]
    sample = Sample("table_aware", [chunk("1,801"), chunk("x")], queries, 0)
    ones, zeros = np.ones(2), np.zeros(2)
    production = Row("table_aware", f"bge · {PRODUCTION_RETRIEVER}", ones, zeros, zeros, zeros)
    dense = Row("table_aware", "bge · dense", ones, ones, ones, ones, unfiltered_hit=ones)
    run = ModelRun("bge", "table_aware", 384, 512, 2.0, 2, 10, 1.0, 0.5, 0.2, 0.0)
    return BenchmarkResult(
        samples=[sample],
        filings=[filing({})],
        rows=[production, dense],
        runs=[run],
        cross_encoder_ms={"table_aware": 12.0},
        corpus_chunks={"table_aware": 7200},
    )


def test_report_compares_every_row_with_the_production_configuration() -> None:
    report = render_report(small_result())

    assert "| bge · dense+bm25 |" in report and "| production |" in report
    assert "+100 pp" in report
    assert "Answers cut" in report and "| 1.0 |" in report
    assert "recommends no configuration" in report


def test_report_flags_no_difference_as_significant_with_too_few_filings() -> None:
    quality = render_report(small_result()).split("## 2.")[1].split("## 3.")[0]

    assert "+100 pp" in quality and "✓" not in quality


def test_render_only_rewrites_the_report_from_saved_scores(tmp_path: Path) -> None:
    (tmp_path / SNAPSHOT_FILE).write_bytes(pickle.dumps(small_result()))
    out = tmp_path / "report.md"
    arguments = build_parser().parse_args(
        ["benchmark-retrieval", "--render-only", "--cache-dir", str(tmp_path), "--out", str(out)]
    )

    assert command_benchmark_retrieval(arguments) == 0
    assert "# Retrieval benchmark" in out.read_text(encoding="utf-8")


def test_render_only_without_saved_scores_fails_cleanly(tmp_path: Path) -> None:
    arguments = build_parser().parse_args(["benchmark-retrieval", "--render-only", "--cache-dir", str(tmp_path)])

    assert command_benchmark_retrieval(arguments) == 1


def test_benchmark_retrieval_rejects_an_unknown_model_before_touching_the_database() -> None:
    arguments = build_parser().parse_args(["benchmark-retrieval", "--models", "nonsense"])

    assert command_benchmark_retrieval(arguments) == 1


def test_benchmark_retrieval_defaults_to_both_table_aware_strategies() -> None:
    arguments = build_parser().parse_args(["benchmark-retrieval"])

    assert arguments.strategies == ["table_aware", "table_aware_small"]
    assert arguments.filings == 12
