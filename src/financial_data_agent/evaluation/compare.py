from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from financial_data_agent.evaluation.experiment import TIERS, Experiment
from financial_data_agent.evaluation.report import correctness, tool_selection
from financial_data_agent.evaluation.results import META_FILE, QuestionResult, RunMeta, load_meta, load_results

COMPARED_FIELDS = ("dataset_sha256", "corpus_sha256", "embedding_model", "fingerprint")


class ComparisonError(Exception):
    """Raised when runs differ in something that makes their scores incomparable."""


@dataclass(frozen=True, slots=True)
class Run:
    """A stored run: its metadata and recorded results."""

    meta: RunMeta
    results: list[QuestionResult]


def latest_run_dir(path: Path) -> Path:
    """Resolve a run directory, or the newest run inside an experiment directory.

    Args:
        path: A run directory, or a directory of timestamped runs.

    Returns:
        The run directory.

    Raises:
        FileNotFoundError: If no run is found.
    """
    if (path / META_FILE).exists():
        return path
    candidates = sorted(child for child in path.iterdir() if (child / META_FILE).exists()) if path.is_dir() else []
    if not candidates:
        raise FileNotFoundError(f"No run found in {path}")
    return candidates[-1]


def load_run(path: Path) -> Run:
    """Load a stored run.

    Args:
        path: A run directory, or a directory of timestamped runs (the newest is used).

    Returns:
        The run.
    """
    run_dir = latest_run_dir(path)
    return Run(load_meta(run_dir), load_results(run_dir))


def check_comparable(runs: Sequence[Run]) -> None:
    """Refuse to compare runs that used different data, corpora, embeddings or judges.

    Args:
        runs: The runs to compare.

    Raises:
        ComparisonError: If the dataset hash, corpus hash, embedding model or judge model differ.
    """
    first = runs[0].meta
    for run in runs[1:]:
        for field in COMPARED_FIELDS:
            if getattr(run.meta, field) != getattr(first, field):
                raise ComparisonError(f"Runs differ in {field}: {getattr(first, field)} vs {getattr(run.meta, field)}")
        if run.meta.experiment.judge_model != first.experiment.judge_model:
            raise ComparisonError(
                f"Runs differ in judge_model: {first.experiment.judge_model} vs {run.meta.experiment.judge_model}"
            )


def compare_runs(runs: Sequence[Run], group_by: Sequence[str]) -> str:
    """Render a markdown table with one row per run.

    Args:
        runs: The runs to compare.
        group_by: Experiment fields that label each row, e.g. approach and chunking.

    Returns:
        The table.

    Raises:
        ComparisonError: If the runs are not comparable, or a group-by field is not an experiment field.
    """
    check_comparable(runs)
    unknown = [field for field in group_by if field not in Experiment.model_fields]
    if unknown:
        raise ComparisonError(
            f"unknown group-by field {unknown[0]!r}; expected one of {sorted(Experiment.model_fields)}"
        )
    header = [*group_by, "n", "correct", *TIERS, "tool selection", "tokens", "seconds"]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for run in runs:
        experiment = run.meta.experiment.model_dump()
        cells = [str(experiment[field]) for field in group_by]
        cells += [str(len(run.results)), correctness(run.results)]
        cells += [correctness([r for r in run.results if r.tier == tier]) for tier in TIERS]
        cells += [
            tool_selection(run.results),
            str(sum(r.input_tokens + r.output_tokens for r in run.results)),
            f"{sum(r.seconds for r in run.results):.0f}",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
