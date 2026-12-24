from __future__ import annotations

from pathlib import Path

import pytest

from financial_data_agent.evaluation import runner as runner_module
from financial_data_agent.evaluation.__main__ import DEFAULT_CORPUS, DEFAULT_DATASET, build_parser, find_run_dir
from financial_data_agent.evaluation.corpus import load_corpus
from financial_data_agent.evaluation.experiment import Experiment
from financial_data_agent.evaluation.results import RunMeta, load_meta, write_meta
from financial_data_agent.evaluation.runner import run_fingerprint

EXPERIMENT = Experiment(name="unit", approach="sql_only", model="m", judge_model="j")
REPO_ROOT = Path(__file__).resolve().parents[1]


def test_import_run_and_generate_take_the_corpus_and_default_to_the_repository_file() -> None:
    parser = build_parser()

    assert parser.parse_args(["import"]).corpus == DEFAULT_CORPUS
    assert parser.parse_args(["generate"]).out == DEFAULT_DATASET
    assert parser.parse_args(["run", "--experiment", "e.toml", "--corpus", "c.toml"]).corpus == Path("c.toml")


def test_the_repository_corpus_is_valid_and_limited_to_2019() -> None:
    corpus = load_corpus(REPO_ROOT / DEFAULT_CORPUS).corpus

    assert corpus.reporting_year == 2019
    assert corpus.quarters == [1, 2, 3, 4]
    assert len(corpus.tickers) == 100
    assert len(corpus.slots()) == 400


def test_find_run_dir_resumes_only_an_unfinished_run_of_the_same_data_and_prompts(tmp_path: Path) -> None:
    run_dir = tmp_path / EXPERIMENT.name / "20260101-000000"
    meta = RunMeta(
        experiment=EXPERIMENT,
        dataset_sha256="d",
        corpus_sha256="c",
        embedding_model="e",
        tools=[],
        started_at="t",
        fingerprint="f",
    )
    write_meta(run_dir, meta)

    assert find_run_dir(tmp_path, EXPERIMENT, "d", "c", "f", total=2) == run_dir
    assert find_run_dir(tmp_path, EXPERIMENT, "d", "other-corpus", "f", total=2) != run_dir
    assert find_run_dir(tmp_path, EXPERIMENT, "other-dataset", "c", "f", total=2) != run_dir
    assert find_run_dir(tmp_path, EXPERIMENT, "d", "c", "edited-prompts", total=2) != run_dir


def test_run_fingerprint_changes_when_a_prompt_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    before = run_fingerprint()
    monkeypatch.setattr(runner_module, "JUDGE_PROMPT", "a different judge prompt")

    assert run_fingerprint() != before


def test_meta_written_before_fingerprints_still_loads(tmp_path: Path) -> None:
    run_dir = tmp_path / "old"
    write_meta(
        run_dir,
        RunMeta(
            experiment=EXPERIMENT, dataset_sha256="d", corpus_sha256="c", embedding_model="e", tools=[], started_at="t"
        ),
    )

    assert load_meta(run_dir).fingerprint == ""


def test_generate_has_no_draft_option() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["generate", "--draft"])
