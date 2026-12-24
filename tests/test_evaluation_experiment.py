from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from financial_data_agent.evaluation.approaches import APPROACHES
from financial_data_agent.evaluation.dataset import load_dataset, select_questions
from financial_data_agent.evaluation.experiment import load_experiment, with_overrides

EXPERIMENT_TOML = """
name = "tablerag-fixed"
approach = "tablerag"
model = "model-a"
judge_model = "judge-a"
chunking = "fixed"
tiers = ["closed", "broad"]
"""

QUESTIONS = (
    '{"id": "c1", "question": "q", "answer": "1", "answer_type": "number", "tier": "closed", "source": "sql"}\n'
    '{"id": "b1", "question": "q", "answer": "x", "answer_type": "text", "tier": "broad", "source": "sql"}\n'
    '{"id": "v1", "question": "q", "answer": "x", "answer_type": "text", "tier": "very_broad", "source": "both"}\n'
)


def write(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_load_experiment_reads_toml_and_applies_defaults(tmp_path: Path) -> None:
    experiment = load_experiment(write(tmp_path, "e.toml", EXPERIMENT_TOML))

    assert experiment.approach == "tablerag"
    assert experiment.chunking == "fixed"
    assert experiment.reranker == "bm25"
    assert experiment.use_sql is True


def test_with_overrides_replaces_given_fields_and_ignores_none(tmp_path: Path) -> None:
    experiment = load_experiment(write(tmp_path, "e.toml", EXPERIMENT_TOML))

    changed = with_overrides(experiment, {"model": "model-b", "chunking": None, "reranker": "none"})

    assert (changed.model, changed.chunking, changed.reranker) == ("model-b", "fixed", "none")


def test_experiment_rejects_unknown_chunking_and_unknown_fields(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="unknown chunking strategy"):
        load_experiment(write(tmp_path, "a.toml", EXPERIMENT_TOML.replace('"fixed"', '"nope"')))
    with pytest.raises(ValidationError):
        load_experiment(write(tmp_path, "b.toml", EXPERIMENT_TOML + "typo = 1\n"))


def test_every_approach_in_the_experiment_schema_has_a_tool_factory() -> None:
    assert set(APPROACHES) == {"sql_only", "naive_rag", "tablerag"}


def test_select_questions_filters_by_tier_and_ids(tmp_path: Path) -> None:
    dataset = load_dataset(write(tmp_path, "d.jsonl", QUESTIONS))
    experiment = load_experiment(write(tmp_path, "e.toml", EXPERIMENT_TOML))

    assert [q.id for q in select_questions(dataset, experiment)] == ["c1", "b1"]
    assert [q.id for q in select_questions(dataset, with_overrides(experiment, {"question_ids": ["b1"]}))] == ["b1"]


def test_dataset_hash_changes_with_the_file(tmp_path: Path) -> None:
    first = load_dataset(write(tmp_path, "a.jsonl", QUESTIONS))
    second = load_dataset(write(tmp_path, "b.jsonl", QUESTIONS + QUESTIONS.splitlines()[0] + "\n"))

    assert first.sha256 != second.sha256
