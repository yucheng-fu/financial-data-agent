from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from financial_data_agent.evaluation.experiment import Experiment, Tier
from financial_data_agent.evaluation.judge import JudgeVerdict
from financial_data_agent.evaluation.metrics import QuestionScores
from financial_data_agent.services.chat import ChatStep

META_FILE = "meta.json"
RESULTS_FILE = "results.jsonl"
REPORT_FILE = "report.md"


class StepRecord(BaseModel):
    """A tool call as stored in a result."""

    tool: str
    arguments: dict[str, Any]
    result: str
    failed: bool

    def to_step(self) -> ChatStep:
        """Convert back to the service-level step the metrics work on.

        Returns:
            The equivalent `ChatStep`.
        """
        return ChatStep(tool=self.tool, arguments=self.arguments, result=self.result, failed=self.failed)

    @classmethod
    def from_step(cls, step: ChatStep) -> StepRecord:
        """Convert a service-level step for storage.

        Args:
            step: The tool call to store.

        Returns:
            The stored form.
        """
        return cls(tool=step.tool, arguments=step.arguments, result=step.result, failed=step.failed)


class QuestionResult(BaseModel):
    """Everything recorded about one answered question."""

    id: str
    tier: Tier
    question: str
    gold: str
    answer: str | None = None
    steps: list[StepRecord] = []
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    terminated: bool = False
    error: str | None = None
    scores: QuestionScores | None = None
    judge: JudgeVerdict | None = None
    judge_requests: int = 0
    judge_input_tokens: int = 0
    judge_output_tokens: int = 0
    correct: bool | None = None


class RunMeta(BaseModel):
    """What identifies a run, so that only comparable runs are compared."""

    experiment: Experiment
    dataset_sha256: str
    corpus_sha256: str
    embedding_model: str
    tools: list[str]
    started_at: str
    fingerprint: str = ""


def load_results(run_dir: Path) -> list[QuestionResult]:
    """Read the results recorded so far in a run directory.

    Args:
        run_dir: The run directory.

    Returns:
        The stored results in the order they were recorded; empty if none were.
    """
    path = run_dir / RESULTS_FILE
    if not path.exists():
        return []
    return [QuestionResult.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def append_result(run_dir: Path, result: QuestionResult) -> None:
    """Append one result to the run's JSONL file.

    Args:
        run_dir: The run directory.
        result: The result to record.
    """
    with (run_dir / RESULTS_FILE).open("a", encoding="utf-8") as file:
        file.write(result.model_dump_json() + "\n")


def load_meta(run_dir: Path) -> RunMeta:
    """Read a run's metadata.

    Args:
        run_dir: The run directory.

    Returns:
        The stored metadata.
    """
    return RunMeta.model_validate(json.loads((run_dir / META_FILE).read_text(encoding="utf-8")))


def write_meta(run_dir: Path, meta: RunMeta) -> None:
    """Store a run's metadata.

    Args:
        run_dir: The run directory, created if missing.
        meta: The metadata to store.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / META_FILE).write_text(meta.model_dump_json(indent=2), encoding="utf-8")
