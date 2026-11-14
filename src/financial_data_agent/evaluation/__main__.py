from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from financial_data_agent.config import get_embedding_model
from financial_data_agent.db.database import get_session_factory
from financial_data_agent.evaluation.approaches import APPROACHES, Dependencies
from financial_data_agent.evaluation.compare import ComparisonError, compare_runs, load_run
from financial_data_agent.evaluation.dataset import load_dataset, select_questions
from financial_data_agent.evaluation.experiment import Experiment, load_experiment, with_overrides
from financial_data_agent.evaluation.generate import (
    DEFAULT_SECTOR,
    broad_questions,
    closed_questions,
    draft_very_broad,
    write_dataset,
)
from financial_data_agent.evaluation.judge import Judge
from financial_data_agent.evaluation.results import META_FILE, RunMeta, load_meta, load_results
from financial_data_agent.evaluation.runner import RateLimitExhaustedError, run_experiment
from financial_data_agent.ingestion.embeddings import get_embedder
from financial_data_agent.ingestion.llm import build_chat_model

DEFAULT_DATASET = Path("evals/dataset.jsonl")
DEFAULT_RESULTS = Path("evals/results")
TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"
RATE_LIMITED_EXIT_CODE = 2


def find_run_dir(results_root: Path, experiment: Experiment, dataset_sha256: str, total: int) -> Path:
    """Pick the run directory: the newest unfinished run of the same experiment and data, otherwise a new one.

    Args:
        results_root: Directory holding one subdirectory per experiment name.
        experiment: The resolved experiment.
        dataset_sha256: Hash of the dataset file.
        total: How many questions the experiment covers.

    Returns:
        A directory to resume in, or a new timestamped one.
    """
    experiment_dir = results_root / experiment.name
    existing = sorted(path for path in experiment_dir.glob("*") if (path / META_FILE).exists())
    for path in reversed(existing):
        meta = load_meta(path)
        if meta.experiment == experiment and meta.dataset_sha256 == dataset_sha256:
            return (
                path if len(load_results(path)) < total else experiment_dir / datetime.now().strftime(TIMESTAMP_FORMAT)
            )
    return experiment_dir / datetime.now().strftime(TIMESTAMP_FORMAT)


def command_run(arguments: argparse.Namespace) -> int:
    """Run an experiment and write its report.

    Args:
        arguments: The parsed command line.

    Returns:
        The process exit code; 2 when the provider's quota ended the run early.
    """
    overrides = {
        "model": arguments.model,
        "judge_model": arguments.judge_model,
        "chunking": arguments.chunking,
        "reranker": arguments.reranker,
    }
    experiment = with_overrides(load_experiment(arguments.experiment), overrides)
    dataset = load_dataset(arguments.dataset)
    questions = select_questions(dataset, experiment)
    chat_model = build_chat_model(experiment.model)
    tools = APPROACHES[experiment.approach](experiment, Dependencies(chat_model, get_embedder()))
    run_dir = find_run_dir(arguments.results, experiment, dataset.sha256, len(questions))
    meta = RunMeta(
        experiment=experiment,
        dataset_sha256=dataset.sha256,
        embedding_model=get_embedding_model(),
        tools=[tool.__name__ for tool in tools],
        started_at=datetime.now().isoformat(timespec="seconds"),
    )
    try:
        run_experiment(meta, questions, run_dir, chat_model, tools, Judge(build_chat_model(experiment.judge_model)))
    except RateLimitExhaustedError as error:
        print(f"Rate limit reached ({error}); progress saved. Run the same command again to resume: {run_dir}")
        return RATE_LIMITED_EXIT_CODE
    print(f"Report: {run_dir / 'report.md'}")
    return 0


def command_compare(arguments: argparse.Namespace) -> int:
    """Print a comparison table of stored runs.

    Args:
        arguments: The parsed command line.

    Returns:
        The process exit code; 1 when the runs are not comparable.
    """
    try:
        print(compare_runs([load_run(path) for path in arguments.runs], arguments.group_by))
    except ComparisonError as error:
        print(f"Cannot compare: {error}", file=sys.stderr)
        return 1
    return 0


def command_generate(arguments: argparse.Namespace) -> int:
    """Generate dataset questions from the database and write them as JSONL.

    Closed and broad questions have gold answers read from the database. Very broad questions are model-drafted
    from `--draft-years` and need manual review before being kept.

    Args:
        arguments: The parsed command line.

    Returns:
        The process exit code.
    """
    with get_session_factory()() as session:
        questions = closed_questions(session, arguments.per_metric, arguments.seed)
        questions += broad_questions(session, arguments.sector)
        if arguments.draft_years:
            drafter = build_chat_model(arguments.draft_model)
            questions += [draft_very_broad(session, drafter, year) for year in arguments.draft_years]
    write_dataset(arguments.out, questions)
    print(f"Wrote {len(questions)} questions to {arguments.out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser with the `run` and `compare` subcommands.
    """
    parser = argparse.ArgumentParser(prog="python -m financial_data_agent.evaluation")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run one experiment file")
    run.add_argument("--experiment", type=Path, required=True)
    run.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    run.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    run.add_argument("--model")
    run.add_argument("--judge-model")
    run.add_argument("--chunking")
    run.add_argument("--reranker", choices=["bm25", "none"])
    run.set_defaults(handler=command_run)

    generate = commands.add_parser("generate", help="generate dataset questions from the database")
    generate.add_argument("--out", type=Path, default=Path("evals/dataset.draft.jsonl"))
    generate.add_argument("--per-metric", type=int, default=3)
    generate.add_argument("--seed", type=int, default=0)
    generate.add_argument("--sector", default=DEFAULT_SECTOR)
    generate.add_argument("--draft-years", type=int, nargs="*", default=[])
    generate.add_argument("--draft-model")
    generate.set_defaults(handler=command_generate)

    compare = commands.add_parser("compare", help="compare stored runs")
    compare.add_argument("runs", type=Path, nargs="+")
    compare.add_argument("--group-by", nargs="+", default=["name", "approach", "chunking", "model"])
    compare.set_defaults(handler=command_compare)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line.

    Args:
        argv: Arguments, or None for `sys.argv`.

    Returns:
        The process exit code.
    """
    load_dotenv()
    arguments = build_parser().parse_args(argv)
    return arguments.handler(arguments)


if __name__ == "__main__":
    sys.exit(main())
