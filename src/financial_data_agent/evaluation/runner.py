from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
from langchain_core.language_models import BaseChatModel

from financial_data_agent.agent.chat_graph import (
    ACQUIRE_TWO_ROW,
    PROMPT_INTRO,
    PROMPT_OUTRO,
    SCHEMA_LEAD,
    TOOL_GUIDES,
    TWO_ROW_RULE,
)
from financial_data_agent.agent.schema import SCHEMA_NOTES
from financial_data_agent.agent.tablerag.constants import (
    BM25_B,
    BM25_K1,
    MAX_ITERATIONS,
    RERANK_TOP_K,
    RETRIEVE_TOP_K,
    RRF_K,
)
from financial_data_agent.agent.tablerag.prompts import DECOMPOSE_PROMPT, INTERMEDIATE_ANSWER_PROMPT, LIMIT_NOTE
from financial_data_agent.api.tools.naive_rag import NAIVE_RAG_PROMPT
from financial_data_agent.constants import AGENT_TEMPERATURE, CHAT_RECURSION_LIMIT, JUDGE_TEMPERATURE, NAIVE_RAG_TOP_K
from financial_data_agent.evaluation.dataset import Question
from financial_data_agent.evaluation.judge import (
    JUDGE_PROMPT,
    NUMERIC_CRITERIA,
    RUBRIC_CRITERIA,
    Judge,
    JudgeParseError,
)
from financial_data_agent.evaluation.metrics import needs_judge, score_question
from financial_data_agent.evaluation.report import render_report
from financial_data_agent.evaluation.results import (
    REPORT_FILE,
    QuestionResult,
    RunMeta,
    StepRecord,
    append_result,
    load_results,
    write_meta,
)
from financial_data_agent.evaluation.usage import UsageCounter
from financial_data_agent.services.chat import ChatStep, ChatStepLimitError, answer_question

TRANSIENT_ERRORS: tuple[type[Exception], ...] = (ModelRateLimitError, ModelAPIError, httpx.TransportError)


class TransientFailureError(Exception):
    """Raised when the provider cannot serve further requests, so the run stops and resumes later."""


def is_transient_error(error: Exception) -> bool:
    """Tell whether a provider error is worth retrying rather than recording against the question.

    The provider-neutral `langchain_core` classes cover a 429 (`ModelRateLimitError`) and a 5xx
    (`ModelAPIError`); a dropped connection arrives as a bare `httpx` transport error.

    Args:
        error: The exception raised by a model call.

    Returns:
        Whether the failure is transient.
    """
    return isinstance(error, TRANSIENT_ERRORS)


def run_fingerprint() -> str:
    """Hash every prompt and setting that changes what a run measures.

    Two runs with the same experiment, dataset and corpus still measure different systems when a prompt, a top-k or
    a temperature differs, so resuming and comparing require this to match too.

    Returns:
        A SHA-256 hex digest.
    """
    parts = [
        PROMPT_INTRO,
        TOOL_GUIDES,
        TWO_ROW_RULE,
        ACQUIRE_TWO_ROW,
        PROMPT_OUTRO,
        SCHEMA_LEAD,
        SCHEMA_NOTES,
        DECOMPOSE_PROMPT,
        LIMIT_NOTE,
        INTERMEDIATE_ANSWER_PROMPT,
        NAIVE_RAG_PROMPT,
        JUDGE_PROMPT,
        NUMERIC_CRITERIA,
        RUBRIC_CRITERIA,
        [MAX_ITERATIONS, RETRIEVE_TOP_K, RERANK_TOP_K, RRF_K, BM25_K1, BM25_B],
        [NAIVE_RAG_TOP_K, CHAT_RECURSION_LIMIT, AGENT_TEMPERATURE, JUDGE_TEMPERATURE],
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


def gold_text(question: Question) -> str:
    """Return the reference a question is graded against, for the report.

    Args:
        question: The gold question.

    Returns:
        The rubric if there is one, otherwise the gold answer.
    """
    return question.rubric or question.answer


def run_question(
    question: Question,
    tools: Sequence[Callable[..., Any]],
    chat_model: BaseChatModel,
    judge: Judge,
) -> QuestionResult:
    """Answer and grade one question.

    Args:
        question: The question to answer.
        tools: The tools the model may call.
        chat_model: The model under test; its token counter is replaced for this question.
        judge: The grader.

    Returns:
        The recorded result. Failures other than rate limits are recorded in `error` rather than raised.

    Raises:
        TransientFailureError: If the provider refuses a request.
    """
    counter = UsageCounter()
    chat_model.callbacks = [counter]
    judge_counter = UsageCounter()
    judge.chat_model.callbacks = [judge_counter]
    steps: list[ChatStep] = []
    answer: str | None = None
    error: str | None = None
    terminated = False
    started = time.perf_counter()
    try:
        outcome = answer_question(question.question, tools, chat_model)
        steps, answer = outcome.steps, outcome.answer
    except ChatStepLimitError as limit:
        steps, terminated, error = limit.steps, True, str(limit)
    except Exception as failure:
        if is_transient_error(failure):
            raise TransientFailureError(str(failure)) from failure
        error = f"{type(failure).__name__}: {failure}"
    seconds = time.perf_counter() - started

    result = QuestionResult(
        id=question.id,
        tier=question.tier,
        question=question.question,
        gold=gold_text(question),
        answer=answer,
        steps=[StepRecord.from_step(step) for step in steps],
        requests=counter.requests,
        input_tokens=counter.input_tokens,
        output_tokens=counter.output_tokens,
        seconds=seconds,
        terminated=terminated,
        error=error,
    )
    if answer is None:
        result.correct = False
        return result

    result.scores = score_question(question, answer, steps, {tool.__name__ for tool in tools})
    if needs_judge(question, result.scores):
        try:
            result.judge = judge.judge(question, answer, steps)
        except JudgeParseError as failure:
            result.error = f"Judge: {failure}"
        except Exception as failure:
            if is_transient_error(failure):
                raise TransientFailureError(str(failure)) from failure
            raise
        result.judge_requests = judge_counter.requests
        result.judge_input_tokens = judge_counter.input_tokens
        result.judge_output_tokens = judge_counter.output_tokens
        result.correct = None if result.judge is None else result.judge.verdict == 1
    else:
        result.correct = result.scores.numeric_match
    return result


def write_report(run_dir: Path, meta: RunMeta, results: Sequence[QuestionResult], total_questions: int) -> None:
    """Write the markdown report of a run.

    Args:
        run_dir: The run directory.
        meta: The run's metadata.
        results: The results recorded so far.
        total_questions: How many questions the experiment covers.
    """
    (run_dir / REPORT_FILE).write_text(render_report(meta, results, total_questions), encoding="utf-8")


def run_experiment(
    meta: RunMeta,
    questions: Sequence[Question],
    run_dir: Path,
    chat_model: BaseChatModel,
    tools: Sequence[Callable[..., Any]],
    judge: Judge,
) -> list[QuestionResult]:
    """Answer the questions one by one, skipping those already recorded, and write the report.

    The report is rewritten even when the run stops on a rate limit, so partial progress is readable.

    Args:
        meta: The run's metadata; stored in the run directory.
        questions: The questions to answer.
        run_dir: The run directory; results are appended to it as they complete.
        chat_model: The model under test.
        tools: The tools the model may call.
        judge: The grader.

    Returns:
        Every result of the run, including those recorded by earlier invocations.

    Raises:
        TransientFailureError: If the provider refuses a request; call again later to resume.
    """
    write_meta(run_dir, meta)
    results = load_results(run_dir)
    done = {result.id for result in results}
    try:
        for question in questions:
            if question.id in done:
                continue
            result = run_question(question, tools, chat_model, judge)
            append_result(run_dir, result)
            results.append(result)
    finally:
        write_report(run_dir, meta, results, len(questions))
    return results
