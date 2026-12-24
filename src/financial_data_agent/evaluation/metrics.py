from __future__ import annotations

import json
import re
from collections.abc import Collection, Sequence
from typing import Any

from pydantic import BaseModel

from financial_data_agent.evaluation.dataset import ExpectedFiling, Question
from financial_data_agent.services.chat import ChatStep

NUMBER_PATTERN = re.compile(
    r"(?<![\w.])(-)?\$?\s?(\()?(\d[\d,]*(?:\.\d+)?)(\))?\s*(trillion|billion|million|thousand|bn|mn|[tbmk])?\b",
    re.I,
)
SCALES: dict[str, float] = {
    "trillion": 1e12,
    "t": 1e12,
    "billion": 1e9,
    "bn": 1e9,
    "b": 1e9,
    "million": 1e6,
    "mn": 1e6,
    "m": 1e6,
    "thousand": 1e3,
    "k": 1e3,
}
CITING_TOOLS = ("table_rag", "naive_rag")
CITATION_KEYS = ("ticker", "reporting_year", "reporting_quarter")


class QuestionScores(BaseModel):
    """The deterministic scores of one answered question; None means the score does not apply."""

    numeric_match: bool | None = None
    exact_match: bool | None = None
    sql_execution_match: bool | None = None
    retrieval_hit_rate: float | None = None
    tool_selection_correct: bool | None = None
    no_failed_calls: bool = True
    tool_calls: int = 0


def extract_numbers(text: str) -> list[float]:
    """Find the numbers in a text, scaled to units, so "94.9 billion" and "94,930 million" compare equal.

    A leading minus or accounting parentheses, as in "$(167.5) million", make the number negative.

    Args:
        text: An answer.

    Returns:
        Every number found, signed, with a trailing scale word applied.
    """
    return [signed_number(match) for match in NUMBER_PATTERN.finditer(text)]


def signed_number(match: re.Match[str]) -> float:
    """Convert one `NUMBER_PATTERN` match to a signed, scaled number.

    Args:
        match: A match of `NUMBER_PATTERN`.

    Returns:
        The number, negative when it carries a minus or is wrapped in parentheses.
    """
    minus, opening, digits, closing, scale = match.groups()
    value = float(digits.replace(",", "")) * SCALES.get((scale or "").lower(), 1.0)
    return -value if minus or (opening and closing) else value


def numeric_match(answer: str, gold: float | None, rel_tol: float = 0.005) -> bool | None:
    """Check whether the answer states the gold number.

    Args:
        answer: The model's answer.
        gold: The gold value in USD, or None when the question has no numeric gold.
        rel_tol: Allowed relative error.

    Returns:
        None if there is no gold or the answer contains no number; otherwise whether any number is within tolerance.
    """
    numbers = extract_numbers(answer)
    if gold is None or not numbers:
        return None
    return any(abs(number - gold) <= rel_tol * abs(gold) for number in numbers)


def exact_match(answer: str, gold: str) -> bool:
    """Compare two strings ignoring case and surrounding whitespace.

    Args:
        answer: The model's answer.
        gold: The gold answer.

    Returns:
        Whether they are equal after normalisation.
    """
    return answer.strip().casefold() == gold.strip().casefold()


def normalise_cell(value: Any) -> str:
    """Render a result cell so equal values compare equal across int, float, Decimal and string forms.

    Args:
        value: A cell of a result row.

    Returns:
        A comparable string.
    """
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return str(value).strip().casefold()


def query_rows(steps: Sequence[ChatStep]) -> list[dict[str, Any]]:
    """Collect the rows returned by `query_database` calls.

    Args:
        steps: The tool calls of one answer.

    Returns:
        Every row of every successful call.
    """
    rows: list[dict[str, Any]] = []
    for step in steps:
        if step.tool == "query_database" and not step.failed:
            rows.extend(json.loads(step.result).get("rows", []))
    return rows


def sql_execution_match(steps: Sequence[ChatStep], gold_rows: Sequence[dict[str, Any]]) -> bool | None:
    """Check that the queries the model ran returned every value of the gold rows.

    Lenient on purpose: column names, extra columns and extra rows are ignored.

    Args:
        steps: The tool calls of one answer.
        gold_rows: The rows the gold SQL returns.

    Returns:
        None when the question has no gold rows, otherwise whether all gold values were retrieved.
    """
    if not gold_rows:
        return None
    retrieved = {normalise_cell(value) for row in query_rows(steps) for value in row.values()}
    return all(normalise_cell(value) in retrieved for row in gold_rows for value in row.values())


def cited_filings(steps: Sequence[ChatStep]) -> set[tuple[str, int, int]]:
    """Collect the (ticker, reporting year, reporting quarter) of every filing the tools returned.

    Args:
        steps: The tool calls of one answer.

    Returns:
        The filings seen in citations, query rows and fourth-quarter sources.
    """
    filings: set[tuple[str, int, int]] = set()
    for step in steps:
        if step.failed:
            continue
        result = json.loads(step.result)
        if step.tool in CITING_TOOLS:
            items = result.get("citations", [])
        elif step.tool == "query_database":
            items = result.get("rows", [])
        elif step.tool == "get_fourth_quarter":
            items = result.get("sources", [])
        else:
            continue
        filings.update(
            tuple(item[key] for key in CITATION_KEYS) for item in items if all(k in item for k in CITATION_KEYS)
        )
    return filings


def retrieval_hit_rate(steps: Sequence[ChatStep], expected: Sequence[ExpectedFiling]) -> float | None:
    """Measure which expected filings the tools surfaced.

    Args:
        steps: The tool calls of one answer.
        expected: The filings a good answer is based on.

    Returns:
        None without expectations, otherwise the fraction of expected filings that were retrieved.
    """
    if not expected:
        return None
    seen = cited_filings(steps)
    hits = sum((item.ticker, item.reporting_year, item.reporting_quarter) in seen for item in expected)
    return hits / len(expected)


def tool_selection_correct(
    steps: Sequence[ChatStep], expected_tools: Collection[str], available_tools: Collection[str]
) -> bool | None:
    """Check that the model called a tool suited to the question, among the tools it was given.

    Args:
        steps: The tool calls of one answer.
        expected_tools: Tools that are a good fit; calling any one is enough.
        available_tools: The tools bound in this experiment.

    Returns:
        None when none of the expected tools was available, otherwise whether one of them was called.
    """
    relevant = set(expected_tools) & set(available_tools)
    if not relevant:
        return None
    return any(step.tool in relevant for step in steps)


def step_errored(step: ChatStep) -> bool:
    """Tell whether a tool call failed, either before reaching the tool or by the tool's own error.

    A tool that ran and reported absent data has not failed: that is an answer the model can act on, so
    `unavailable` and `missing` do not count here.

    Args:
        step: One tool call.

    Returns:
        Whether the call ended in an error.
    """
    return step.failed or bool(json.loads(step.result).get("error"))


def score_question(
    question: Question, answer: str, steps: Sequence[ChatStep], available_tools: Collection[str]
) -> QuestionScores:
    """Compute every deterministic score of an answer.

    Args:
        question: The gold question.
        answer: The model's answer.
        steps: The tool calls behind the answer.
        available_tools: The tools bound in this experiment.

    Returns:
        The scores.
    """
    return QuestionScores(
        numeric_match=numeric_match(answer, question.gold_value),
        exact_match=exact_match(answer, question.answer) if question.answer_type == "text" else None,
        sql_execution_match=sql_execution_match(steps, question.gold_rows),
        retrieval_hit_rate=retrieval_hit_rate(steps, question.expected_filings),
        tool_selection_correct=tool_selection_correct(steps, question.expected_tools, available_tools),
        no_failed_calls=not any(step_errored(step) for step in steps),
        tool_calls=len(steps),
    )


def needs_judge(question: Question, scores: QuestionScores) -> bool:
    """Decide whether an answer needs the LLM judge or is settled by the numbers.

    Args:
        question: The gold question.
        scores: The deterministic scores.

    Returns:
        True for broad and very broad questions, and for closed ones whose answer states no number to check.
    """
    return question.tier != "closed" or scores.numeric_match is None
