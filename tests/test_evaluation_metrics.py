from __future__ import annotations

import json

import pytest

from financial_data_agent.evaluation.dataset import ExpectedFiling, Question
from financial_data_agent.evaluation.metrics import (
    extract_numbers,
    needs_judge,
    numeric_match,
    retrieval_hit_rate,
    score_question,
    sql_execution_match,
    step_errored,
    tool_selection_correct,
)
from financial_data_agent.services.chat import ChatStep


def query_step(rows: list[dict[str, object]], error: str | None = None) -> ChatStep:
    result = json.dumps({"rows": rows, "truncated": False, "error": error})
    return ChatStep("query_database", {"sql": "SELECT 1"}, result, False)


def closed_question(**changes: object) -> Question:
    fields: dict[str, object] = {
        "id": "q1",
        "question": "NVDA revenue Q2 2020?",
        "answer": "3.87 billion",
        "answer_type": "number",
        "tier": "closed",
        "source": "sql",
        "gold_value": 3.87e9,
        "expected_tools": ["query_database"],
    }
    return Question.model_validate({**fields, **changes})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Revenue was $94.93 billion.", [94.93e9]),
        ("Revenue was 94,930 million USD", [94.93e9]),
        ("It was 3,870,000,000.", [3.87e9]),
        ("12.5M and 3k", [12.5e6, 3e3]),
    ],
)
def test_extract_numbers_applies_scale_words(text: str, expected: list[float]) -> None:
    assert extract_numbers(text) == pytest.approx(expected)


def test_numeric_match_accepts_equal_values_in_different_units() -> None:
    assert numeric_match("Revenue was 3,870 million.", 3.87e9) is True
    assert numeric_match("Revenue was 4.5 billion.", 3.87e9) is False


def test_numeric_match_accepts_a_negative_gold_written_with_a_minus_or_in_parentheses() -> None:
    assert numeric_match("Operating loss was -$167,458,000", -167_458_000) is True
    assert numeric_match("an operating loss of $(167.5) million", -167_458_000) is True
    assert numeric_match("operating income of $167.5 million", -167_458_000) is False


def test_extract_numbers_reads_bn_and_mn_as_scale_words() -> None:
    assert extract_numbers("$1.801bn and $250mn") == [1.801e9, 250e6]


def test_numeric_match_is_not_applicable_without_gold_or_numbers() -> None:
    assert numeric_match("Revenue was 3 billion", None) is None
    assert numeric_match("I do not know.", 3.87e9) is None


def test_sql_execution_match_requires_every_gold_value_in_the_retrieved_rows() -> None:
    gold = [{"ticker": "NVDA", "revenue": 3870000000}]

    assert sql_execution_match([query_step([{"t": "nvda", "r": 3870000000.0, "extra": 1}])], gold) is True
    assert sql_execution_match([query_step([{"t": "AMD", "r": 1}])], gold) is False
    assert sql_execution_match([query_step([])], []) is None


def test_retrieval_hit_rate_counts_expected_filings_seen_in_any_tool_output() -> None:
    steps = [query_step([{"ticker": "NVDA", "reporting_year": 2020, "reporting_quarter": 2}])]
    expected = [ExpectedFiling(ticker="NVDA", reporting_year=2020, reporting_quarter=2)]
    expected.append(ExpectedFiling(ticker="MSFT", reporting_year=2020, reporting_quarter=2))

    assert retrieval_hit_rate(steps, expected) == 0.5
    assert retrieval_hit_rate(steps, []) is None


def test_tool_selection_is_judged_only_against_the_tools_available() -> None:
    steps = [query_step([])]

    assert tool_selection_correct(steps, ["query_database"], ["query_database", "table_rag"]) is True
    assert tool_selection_correct([], ["query_database"], ["query_database"]) is False
    assert tool_selection_correct(steps, ["query_database"], ["naive_rag"]) is None


def test_step_errored_covers_failed_calls_and_tool_errors() -> None:
    assert step_errored(ChatStep("x", {}, "bad arguments", True)) is True
    assert step_errored(query_step([], error="permission denied")) is True
    assert step_errored(query_step([])) is False


def test_a_tool_reporting_absent_data_is_not_a_failed_call() -> None:
    unavailable = json.dumps({"fourth_quarter": None, "unavailable": "No 10-K of AMD reported in 2019 Q4 is stored"})
    missing = json.dumps({"answer": None, "missing": [{"ticker": "AMD", "year": 2019, "quarter": 4}], "error": None})

    assert step_errored(ChatStep("get_fourth_quarter", {"ticker": "AMD"}, unavailable, False)) is False
    assert step_errored(ChatStep("table_rag", {"question": "q"}, missing, False)) is False


def test_score_question_combines_the_scores_and_decides_on_the_judge() -> None:
    question = closed_question()
    steps = [query_step([{"revenue": 3.87e9}])]

    scores = score_question(question, "NVDA revenue was 3.87 billion", steps, {"query_database"})

    assert scores.numeric_match is True
    assert scores.tool_selection_correct is True
    assert scores.no_failed_calls is True
    assert scores.tool_calls == 1
    assert needs_judge(question, scores) is False
    assert needs_judge(closed_question(tier="broad"), scores) is True
    assert needs_judge(question, score_question(question, "no idea", steps, {"query_database"})) is True
