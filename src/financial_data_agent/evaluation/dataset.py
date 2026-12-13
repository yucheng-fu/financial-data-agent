from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from financial_data_agent.evaluation.corpus import Corpus
from financial_data_agent.evaluation.experiment import Experiment, Tier


class ExpectedFiling(BaseModel):
    """A filing a good answer should be based on."""

    model_config = ConfigDict(frozen=True)

    ticker: str
    reporting_year: int
    reporting_quarter: int


class Question(BaseModel):
    """One evaluation question with its gold answer.

    `gold_value` is the number a closed question must state, in USD. `gold_rows` are the rows the gold SQL returns;
    a good SQL answer retrieves all their values. `rubric` is what a judge checks a narrative answer against.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    question: str
    answer: str
    answer_type: Literal["number", "text"]
    tier: Tier
    source: Literal["sql", "text", "both"]
    gold_value: float | None = None
    gold_sql: str | None = None
    gold_rows: list[dict[str, Any]] = []
    rubric: str | None = None
    expected_tools: list[str] = []
    expected_filings: list[ExpectedFiling] = []
    tags: list[str] = []


@dataclass(frozen=True, slots=True)
class Dataset:
    """The questions of a JSONL file and a hash of its bytes, so runs on different data are not compared."""

    questions: list[Question]
    sha256: str


def load_dataset(path: Path) -> Dataset:
    """Read a JSONL dataset.

    Args:
        path: Path of the JSONL file, one question per line.

    Returns:
        The questions in file order and the file's SHA-256.
    """
    raw = path.read_bytes()
    lines = [line for line in raw.decode("utf-8").splitlines() if line.strip()]
    return Dataset([Question.model_validate_json(line) for line in lines], hashlib.sha256(raw).hexdigest())


def select_questions(dataset: Dataset, experiment: Experiment) -> list[Question]:
    """Pick the questions an experiment covers.

    Args:
        dataset: The loaded dataset.
        experiment: The experiment, whose `tiers` and optional `question_ids` filter the questions.

    Returns:
        The selected questions in file order.
    """
    selected = [question for question in dataset.questions if question.tier in experiment.tiers]
    if experiment.question_ids is not None:
        selected = [question for question in selected if question.id in experiment.question_ids]
    return selected


class CorpusViolationError(Exception):
    """Raised when questions expect filings outside the evaluation corpus."""


def validate_against_corpus(questions: list[Question], corpus: Corpus) -> None:
    """Require every filing the questions expect to belong to the corpus.

    Args:
        questions: The questions to check.
        corpus: The evaluation corpus.

    Raises:
        CorpusViolationError: Naming the questions that expect a filing outside the corpus.
    """
    offenders = sorted(
        {
            question.id
            for question in questions
            for filing in question.expected_filings
            if not corpus.covers(filing.ticker, filing.reporting_year, filing.reporting_quarter)
        }
    )
    if offenders:
        raise CorpusViolationError(f"Questions expect filings outside the corpus: {', '.join(offenders)}")
