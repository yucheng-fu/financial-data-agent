from __future__ import annotations

import math
from collections.abc import Sequence

from financial_data_agent.evaluation.experiment import TIERS
from financial_data_agent.evaluation.results import QuestionResult, RunMeta

PERCENT_PRECISION = 0


def percent(numerator: int, denominator: int) -> str:
    """Format a share as a percentage.

    Args:
        numerator: The count of successes.
        denominator: The count of attempts.

    Returns:
        E.g. "67% (2/3)", or "n/a" without attempts.
    """
    if denominator == 0:
        return "n/a"
    return f"{100 * numerator / denominator:.{PERCENT_PRECISION}f}% ({numerator}/{denominator})"


def percentile(values: Sequence[float], fraction: float) -> float:
    """Return the nearest-rank percentile of a list.

    Args:
        values: The samples.
        fraction: The quantile between 0 and 1.

    Returns:
        The percentile, or 0 for no samples.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def correctness(results: Sequence[QuestionResult]) -> str:
    """Summarise how many answers were correct.

    Args:
        results: The results to summarise.

    Returns:
        The correct share among the graded results. An unanswered question is graded wrong; only a result the
        judge could not grade is left out.
    """
    graded = [result for result in results if result.correct is not None]
    return percent(sum(bool(result.correct) for result in graded), len(graded))


def tool_selection(results: Sequence[QuestionResult]) -> str:
    """Summarise how often the model chose a suitable tool.

    Args:
        results: The results to summarise.

    Returns:
        The share among the results where the score applies.
    """
    applicable = [r for r in results if r.scores is not None and r.scores.tool_selection_correct is not None]
    return percent(sum(bool(r.scores.tool_selection_correct) for r in applicable if r.scores), len(applicable))


def failed_call_rate(results: Sequence[QuestionResult]) -> str:
    """Summarise how many answers involved a failed tool call.

    Args:
        results: The results to summarise.

    Returns:
        The share of answered questions with at least one failed call.
    """
    answered = [r for r in results if r.scores is not None]
    return percent(sum(not r.scores.no_failed_calls for r in answered if r.scores), len(answered))


def verdict_label(result: QuestionResult) -> str:
    """Label a result for a table.

    Args:
        result: One question's result.

    Returns:
        PASS, FAIL, or ERROR/UNGRADED when there is no verdict.
    """
    if result.correct is None:
        return "ERROR" if result.error else "UNGRADED"
    return "PASS" if result.correct else "FAIL"


def render_report(meta: RunMeta, results: Sequence[QuestionResult], total_questions: int) -> str:
    """Render the markdown report of a run.

    Args:
        meta: The run's metadata.
        results: The results recorded so far.
        total_questions: How many questions the experiment covers, to show progress.

    Returns:
        The report text.
    """
    experiment = meta.experiment
    lines = [
        f"# Evaluation report - {experiment.name}",
        "",
        f"Started {meta.started_at}. {len(results)} of {total_questions} questions answered, "
        f"{sum(result.correct is None for result in results)} left ungraded by the judge.",
        "",
        "## 1. Experiment",
        "",
        "| Field | Value |",
        "| --- | --- |",
        *(f"| {key} | {value} |" for key, value in experiment.model_dump().items()),
        f"| embedding_model | {meta.embedding_model} |",
        f"| tools | {', '.join(meta.tools)} |",
        f"| dataset_sha256 | {meta.dataset_sha256[:12]} |",
        f"| fingerprint | {meta.fingerprint[:12]} |",
        "",
        "## 2. Scores",
        "",
        "| Tier | Correct | Tool selection | Failed-call rate |",
        "| --- | --- | --- | --- |",
        f"| all | {correctness(results)} | {tool_selection(results)} | {failed_call_rate(results)} |",
    ]
    for tier in TIERS:
        subset = [result for result in results if result.tier == tier]
        if subset:
            lines.append(f"| {tier} | {correctness(subset)} | {tool_selection(subset)} | {failed_call_rate(subset)} |")
    lines += ["", "## 3. Cost", "", *render_cost(results), "", "## 4. Questions", ""]
    lines += ["| Id | Tier | Result | Tools | Tokens | Seconds |", "| --- | --- | --- | --- | --- | --- |"]
    lines += [
        f"| {r.id} | {r.tier} | {verdict_label(r)} | {' > '.join(s.tool for s in r.steps) or '-'} "
        f"| {r.input_tokens + r.output_tokens} | {r.seconds:.1f} |"
        for r in results
    ]
    lines += ["", "## 5. Answers", ""]
    ordered = sorted(results, key=lambda r: verdict_label(r) == "PASS")
    for result in ordered:
        lines += render_answer(result)
    return "\n".join(lines) + "\n"


def render_cost(results: Sequence[QuestionResult]) -> list[str]:
    """Render the token, time and request totals.

    Args:
        results: The results to total.

    Returns:
        Markdown table lines.
    """
    seconds = [result.seconds for result in results]
    return [
        "| Measure | Value |",
        "| --- | --- |",
        f"| model requests | {sum(r.requests for r in results)} |",
        f"| model tokens in / out | {sum(r.input_tokens for r in results)} / {sum(r.output_tokens for r in results)} |",
        f"| judge requests | {sum(r.judge_requests for r in results)} |",
        f"| judge tokens in / out | {sum(r.judge_input_tokens for r in results)} / "
        f"{sum(r.judge_output_tokens for r in results)} |",
        f"| total time | {sum(seconds):.1f} s |",
        f"| mean / p95 per question | {sum(seconds) / len(seconds) if seconds else 0:.1f} s / "
        f"{percentile(seconds, 0.95):.1f} s |",
        f"| step limit reached | {sum(r.terminated for r in results)} |",
    ]


def render_answer(result: QuestionResult) -> list[str]:
    """Render one question with its gold answer, the model's answer and the judge's reasoning.

    Args:
        result: One question's result.

    Returns:
        Markdown lines.
    """
    lines = [
        f"### {result.id} - {verdict_label(result)}",
        "",
        f"**Question:** {result.question}",
        "",
        f"**Gold:** {result.gold}",
        "",
        f"**Answer:** {result.answer if result.answer is not None else '(none)'}",
    ]
    if result.judge is not None:
        lines += ["", f"**Judge:** {result.judge.verdict} (score {result.judge.score}) - {result.judge.reasoning}"]
    if result.error:
        lines += ["", f"**Error:** {result.error}"]
    return [*lines, ""]
