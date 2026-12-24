from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata

from financial_data_agent.evaluation.compare import ComparisonError, Run, compare_runs
from financial_data_agent.evaluation.dataset import Question
from financial_data_agent.evaluation.experiment import Experiment
from financial_data_agent.evaluation.judge import Judge, JudgeParseError, parse_verdict
from financial_data_agent.evaluation.report import correctness, render_report
from financial_data_agent.evaluation.results import REPORT_FILE, QuestionResult, RunMeta, load_results
from financial_data_agent.evaluation.runner import (
    TransientFailureError,
    is_transient_error,
    run_experiment,
)

ROWS = {"rows": [{"revenue": 3.87e9}], "truncated": False, "error": None}
EXPERIMENT = Experiment(name="unit", approach="sql_only", model="m", judge_model="j")


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools: Sequence[Callable[..., Any]], **kwargs: Any) -> ScriptedModel:
        return self


class FailingModel(ScriptedModel):
    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        raise ModelRateLimitError("429 RESOURCE_EXHAUSTED: quota")


def query_database(sql: str) -> str:
    """Run one read-only SQL query.

    Args:
        sql: The SQL to run.

    Returns:
        The rows.
    """
    return json.dumps(ROWS)


def usage(tokens_in: int, tokens_out: int) -> UsageMetadata:
    return UsageMetadata(input_tokens=tokens_in, output_tokens=tokens_out, total_tokens=tokens_in + tokens_out)


def call(call_id: str = "c1") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "query_database", "args": {"sql": "SELECT 1"}, "id": call_id}],
        usage_metadata=usage(100, 10),
    )


def answer(text: str) -> AIMessage:
    return AIMessage(content=text, usage_metadata=usage(120, 20))


def verdict(value: int) -> AIMessage:
    body = json.dumps({"verdict": value, "score": 4, "reasoning": "ok"})
    return AIMessage(content=body, usage_metadata=usage(50, 5))


def closed(question_id: str = "c1") -> Question:
    return Question.model_validate(
        {
            "id": question_id,
            "question": "NVDA revenue?",
            "answer": "3.87 billion",
            "answer_type": "number",
            "tier": "closed",
            "source": "sql",
            "gold_value": 3.87e9,
            "expected_tools": ["query_database"],
        }
    )


def broad() -> Question:
    return Question.model_validate(
        {"id": "b1", "question": "Largest?", "answer": "NVDA", "answer_type": "text", "tier": "broad", "source": "sql"}
    )


def meta() -> RunMeta:
    return RunMeta(
        experiment=EXPERIMENT,
        dataset_sha256="abc",
        corpus_sha256="corp",
        embedding_model="emb",
        tools=["query_database"],
        started_at="t",
    )


def test_closed_numeric_answer_is_graded_without_calling_the_judge(tmp_path: Path) -> None:
    model = ScriptedModel(messages=iter([call(), answer("Revenue was 3.87 billion USD.")]))
    judge = Judge(ScriptedModel(messages=iter([])))

    results = run_experiment(meta(), [closed()], tmp_path, model, [query_database], judge)

    result = results[0]
    assert result.correct is True and result.judge is None
    assert (result.requests, result.input_tokens, result.output_tokens) == (2, 220, 30)
    assert result.scores is not None and result.scores.tool_selection_correct is True
    report = (tmp_path / REPORT_FILE).read_text(encoding="utf-8")
    assert "| all | 100% (1/1) |" in report and "Revenue was 3.87 billion USD." in report


def test_broad_answer_is_graded_by_the_judge_and_its_tokens_are_counted_separately(tmp_path: Path) -> None:
    model = ScriptedModel(messages=iter([call(), answer("NVDA had the largest revenue.")]))
    judge = Judge(ScriptedModel(messages=iter([verdict(1)])))

    result = run_experiment(meta(), [broad()], tmp_path, model, [query_database], judge)[0]

    assert result.correct is True
    assert result.judge is not None and result.judge.score == 4
    assert (result.judge_requests, result.judge_input_tokens, result.judge_output_tokens) == (1, 50, 5)


def test_run_resumes_by_skipping_questions_already_recorded(tmp_path: Path) -> None:
    first = ScriptedModel(messages=iter([call(), answer("3.87 billion")]))
    run_experiment(meta(), [closed("c1")], tmp_path, first, [query_database], Judge(ScriptedModel(messages=iter([]))))
    second = ScriptedModel(messages=iter([call(), answer("3.87 billion")]))

    results = run_experiment(
        meta(),
        [closed("c1"), closed("c2")],
        tmp_path,
        second,
        [query_database],
        Judge(ScriptedModel(messages=iter([]))),
    )

    assert [r.id for r in results] == ["c1", "c2"]
    assert [r.id for r in load_results(tmp_path)] == ["c1", "c2"]


def test_a_rate_limit_stops_the_run_but_still_writes_the_report(tmp_path: Path) -> None:
    judge = Judge(ScriptedModel(messages=iter([])))

    with pytest.raises(TransientFailureError):
        run_experiment(meta(), [closed()], tmp_path, FailingModel(messages=iter([])), [query_database], judge)

    assert (tmp_path / REPORT_FILE).exists()
    assert load_results(tmp_path) == []


def test_other_model_errors_are_recorded_as_wrong_and_the_run_continues(tmp_path: Path) -> None:
    class Broken(ScriptedModel):
        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            raise ValueError("boom")

    judge = Judge(ScriptedModel(messages=iter([])))

    result = run_experiment(meta(), [closed()], tmp_path, Broken(messages=iter([])), [query_database], judge)[0]

    assert result.answer is None and result.correct is False
    assert result.error == "ValueError: boom"


def test_step_limit_is_recorded_as_terminated_and_wrong(tmp_path: Path) -> None:
    model = ScriptedModel(messages=iter([call(f"c{index}") for index in range(20)]))
    judge = Judge(ScriptedModel(messages=iter([])))

    result = run_experiment(meta(), [closed()], tmp_path, model, [query_database], judge)[0]

    assert result.terminated is True and result.answer is None
    assert result.correct is False
    assert len(result.steps) > 0


def test_parse_verdict_accepts_fenced_and_bare_json_and_rejects_garbage() -> None:
    assert parse_verdict('```json\n{"verdict": 1, "reasoning": "r"}\n```').verdict == 1
    assert parse_verdict('Sure: {"verdict": 0, "score": 2, "reasoning": "r"}').score == 2
    with pytest.raises(JudgeParseError):
        parse_verdict("looks right to me")
    with pytest.raises(JudgeParseError):
        parse_verdict('{"verdict": 7, "reasoning": "r"}')


def test_is_transient_error_recognises_rate_limits_server_errors_and_dropped_connections() -> None:
    assert is_transient_error(ModelRateLimitError("429 Too Many Requests"))
    assert is_transient_error(ModelAPIError("503 model overloaded"))
    assert is_transient_error(httpx.ConnectError("connection reset"))
    assert not is_transient_error(ValueError("bad sql"))
    assert not is_transient_error(RuntimeError("429 Too Many Requests"))


def test_a_server_error_stops_the_run_instead_of_recording_a_result_that_resume_would_skip(tmp_path: Path) -> None:
    class Overloaded(ScriptedModel):
        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            raise ModelAPIError("503 model overloaded")

    judge = Judge(ScriptedModel(messages=iter([])))

    with pytest.raises(TransientFailureError):
        run_experiment(meta(), [closed()], tmp_path, Overloaded(messages=iter([])), [query_database], judge)

    assert load_results(tmp_path) == []


def test_compare_refuses_runs_on_different_datasets_and_tabulates_matching_ones(tmp_path: Path) -> None:
    model = ScriptedModel(messages=iter([call(), answer("3.87 billion")]))
    results = run_experiment(
        meta(), [closed()], tmp_path, model, [query_database], Judge(ScriptedModel(messages=iter([])))
    )
    run = Run(meta(), results)
    other = Run(meta().model_copy(update={"dataset_sha256": "different"}), results)

    table = compare_runs([run, run], ["approach", "chunking"])

    assert "| sql_only | table_aware | 1 | 100% (1/1) |" in table
    different_corpus = Run(meta().model_copy(update={"corpus_sha256": "other-corpus"}), results)
    with pytest.raises(ComparisonError, match="dataset_sha256"):
        compare_runs([run, other], ["approach"])
    with pytest.raises(ComparisonError, match="corpus_sha256"):
        compare_runs([run, different_corpus], ["approach"])


def test_compare_names_the_valid_fields_when_group_by_is_not_an_experiment_field(tmp_path: Path) -> None:
    model = ScriptedModel(messages=iter([call(), answer("3.87 billion")]))
    results = run_experiment(
        meta(), [closed()], tmp_path, model, [query_database], Judge(ScriptedModel(messages=iter([])))
    )
    run = Run(meta(), results)

    with pytest.raises(ComparisonError, match="unknown group-by field 'nonsense'"):
        compare_runs([run], ["approach", "nonsense"])


def test_report_counts_an_unanswered_question_as_wrong_and_shows_ungraded_ones() -> None:
    answered = QuestionResult(id="a", tier="closed", question="q", gold="1", answer="1", correct=True)
    failed = QuestionResult(id="b", tier="closed", question="q", gold="1", answer=None, correct=False)
    ungraded = QuestionResult(id="c", tier="broad", question="q", gold="1", answer="x", correct=None)

    assert correctness([answered, failed, ungraded]) == "50% (1/2)"
    assert "1 left ungraded by the judge" in render_report(meta(), [answered, failed, ungraded], 3)
