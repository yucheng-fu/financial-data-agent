from __future__ import annotations

import argparse
import os
import pickle
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from financial_data_agent.config import get_embedding_cache_dir, get_embedding_model
from financial_data_agent.constants import CHUNKING_STRATEGIES, DEFAULT_CHUNKING_STRATEGY, JUDGE_TEMPERATURE
from financial_data_agent.db.database import get_session_factory
from financial_data_agent.evaluation.approaches import APPROACHES, Dependencies
from financial_data_agent.evaluation.compare import ComparisonError, compare_runs, load_run
from financial_data_agent.evaluation.corpus import load_corpus
from financial_data_agent.evaluation.dataset import (
    CorpusViolationError,
    load_dataset,
    select_questions,
    validate_against_corpus,
)
from financial_data_agent.evaluation.experiment import Experiment, load_experiment, with_overrides
from financial_data_agent.evaluation.generate import generate_dataset, write_dataset
from financial_data_agent.evaluation.ingest import ensure_chunks, import_corpus, render_outcomes, track_progress
from financial_data_agent.evaluation.judge import Judge
from financial_data_agent.evaluation.results import META_FILE, RunMeta, load_meta, load_results
from financial_data_agent.evaluation.retrieval_benchmark import DEFAULT_MODELS, OPTIONAL_MODELS, run_benchmark
from financial_data_agent.evaluation.retrieval_benchmark import render_report as render_retrieval_report
from financial_data_agent.evaluation.runner import TransientFailureError, run_experiment, run_fingerprint
from financial_data_agent.ingestion.embeddings import get_embedder
from financial_data_agent.ingestion.llm import build_chat_model
from financial_data_agent.ingestion.storage import build_data_storage

DEFAULT_CORPUS = Path("evals/corpus.toml")
DEFAULT_DATASET = Path("evals/dataset.jsonl")
DEFAULT_RESULTS = Path("evals/results")
TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"
RATE_LIMITED_EXIT_CODE = 2
BENCHMARK_DIR = DEFAULT_RESULTS / "retrieval-benchmark"
BENCHMARK_FILINGS = 12
BENCHMARK_STRATEGIES = ("table_aware", "table_aware_small")
SNAPSHOT_FILE = "result.pkl"


def find_run_dir(
    results_root: Path, experiment: Experiment, dataset_sha256: str, corpus_sha256: str, fingerprint: str, total: int
) -> Path:
    """Pick the run directory: the newest unfinished run of the same experiment, data and code, otherwise a new one.

    Args:
        results_root: Directory holding one subdirectory per experiment name.
        experiment: The resolved experiment.
        dataset_sha256: Hash of the dataset file.
        corpus_sha256: Hash of the corpus file.
        fingerprint: `run_fingerprint` of the prompts and settings; a run on other prompts is never resumed.
        total: How many questions the experiment covers.

    Returns:
        A directory to resume in, or a new timestamped one.
    """
    experiment_dir = results_root / experiment.name
    existing = sorted(path for path in experiment_dir.glob("*") if (path / META_FILE).exists())
    for path in reversed(existing):
        meta = load_meta(path)
        if (
            meta.experiment == experiment
            and meta.dataset_sha256 == dataset_sha256
            and meta.corpus_sha256 == corpus_sha256
            and meta.fingerprint == fingerprint
        ):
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
    loaded_corpus = load_corpus(arguments.corpus)
    dataset = load_dataset(arguments.dataset)
    questions = select_questions(dataset, experiment)
    try:
        validate_against_corpus(questions, loaded_corpus.corpus)
    except CorpusViolationError as error:
        print(error, file=sys.stderr)
        return 1
    embedder = get_embedder()
    if experiment.approach != "sql_only":
        with get_session_factory()() as session:
            outcomes = track_progress(
                ensure_chunks(session, embedder, loaded_corpus.corpus, experiment.chunking),
                len(loaded_corpus.corpus.slots()),
                f"Chunking ({experiment.chunking})",
            )
        print(render_outcomes(outcomes))
        if any(outcome.status == "failed" for outcome in outcomes) or all(o.status == "no_filing" for o in outcomes):
            print("The corpus is not fully stored; run the `import` command first.", file=sys.stderr)
            return 1
    chat_model = build_chat_model(experiment.model)
    tools = APPROACHES[experiment.approach](experiment, Dependencies(chat_model, embedder))
    fingerprint = run_fingerprint()
    run_dir = find_run_dir(
        arguments.results, experiment, dataset.sha256, loaded_corpus.sha256, fingerprint, len(questions)
    )
    meta = RunMeta(
        experiment=experiment,
        dataset_sha256=dataset.sha256,
        corpus_sha256=loaded_corpus.sha256,
        embedding_model=get_embedding_model(),
        tools=[tool.__name__ for tool in tools],
        started_at=datetime.now().isoformat(timespec="seconds"),
        fingerprint=fingerprint,
    )
    try:
        run_experiment(
            meta,
            questions,
            run_dir,
            chat_model,
            tools,
            Judge(build_chat_model(experiment.judge_model, JUDGE_TEMPERATURE)),
        )
    except TransientFailureError as error:
        print(f"Provider unavailable ({error}); progress saved. Run the same command again to resume: {run_dir}")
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


def command_import(arguments: argparse.Namespace) -> int:
    """Import the companies, filings and financial metrics of the corpus.

    Args:
        arguments: The parsed command line.

    Returns:
        The process exit code; 1 when any slot failed.
    """
    corpus = load_corpus(arguments.corpus).corpus
    with get_session_factory()() as session:
        outcomes = track_progress(
            import_corpus(session, corpus, force=arguments.force), len(corpus.slots()), "Importing"
        )
    print(render_outcomes(outcomes))
    return 1 if any(outcome.status == "failed" for outcome in outcomes) else 0


def command_generate(arguments: argparse.Namespace) -> int:
    """Generate the eval set from the stored corpus filings and write it as JSONL.

    Every question and gold answer is derived from the database by rule, so the same data and seed give the
    same file and nothing needs reviewing.

    Args:
        arguments: The parsed command line.

    Returns:
        The process exit code.
    """
    corpus = load_corpus(arguments.corpus).corpus
    with get_session_factory()() as session:
        questions = generate_dataset(session, corpus, arguments.per_metric, arguments.seed)
    write_dataset(arguments.out, questions)
    print(f"Wrote {len(questions)} questions to {arguments.out}")
    return 0


def command_benchmark_retrieval(arguments: argparse.Namespace) -> int:
    """Score retrievers on retrieval quality, speed and truncation, and write a markdown report.

    The production model and chunking strategy are always included, first, as the baseline. The scored result is
    saved in the cache directory, so `--render-only` can rewrite the report without re-running anything.

    Args:
        arguments: The parsed command line.

    Returns:
        The process exit code.
    """
    catalogue = {spec.label: spec for spec in (*DEFAULT_MODELS, *OPTIONAL_MODELS)}
    unknown = [label for label in arguments.models if label not in catalogue]
    if unknown:
        print(f"unknown model label {unknown[0]!r}; expected one of {sorted(catalogue)}", file=sys.stderr)
        return 1
    snapshot = arguments.cache_dir / SNAPSHOT_FILE
    if arguments.render_only:
        if not snapshot.exists():
            print(f"No saved scores at {snapshot}; run the benchmark first.", file=sys.stderr)
            return 1
        result = pickle.loads(snapshot.read_bytes())
    else:
        production = DEFAULT_MODELS[0]
        chosen = dict.fromkeys(arguments.models or [spec.label for spec in DEFAULT_MODELS])
        specs = [production, *(catalogue[label] for label in chosen if label != production.label)]
        strategies = list(dict.fromkeys([DEFAULT_CHUNKING_STRATEGY, *arguments.strategies]))
        with get_session_factory()() as session:
            result = run_benchmark(
                session,
                build_data_storage(),
                arguments.filings,
                strategies,
                specs,
                arguments.threads,
                arguments.cache_dir,
                get_embedding_cache_dir(),
            )
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(pickle.dumps(result))
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(render_retrieval_report(result), encoding="utf-8")
    print(f"Report: {arguments.out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser with the `import`, `run`, `generate` and `compare` subcommands.
    """
    parser = argparse.ArgumentParser(prog="python -m financial_data_agent.evaluation")
    commands = parser.add_subparsers(dest="command", required=True)

    import_command = commands.add_parser("import", help="import the filings and metrics of the corpus")
    import_command.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    import_command.add_argument(
        "--force", action="store_true", help="re-extract and overwrite the metrics of stored corpus filings"
    )
    import_command.set_defaults(handler=command_import)

    run = commands.add_parser("run", help="run one experiment file")
    run.add_argument("--experiment", type=Path, required=True)
    run.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    run.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    run.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    run.add_argument("--model")
    run.add_argument("--judge-model")
    run.add_argument("--chunking")
    run.add_argument("--reranker", choices=["bm25", "none"])
    run.set_defaults(handler=command_run)

    generate = commands.add_parser("generate", help="generate dataset questions from the database")
    generate.add_argument("--out", type=Path, default=DEFAULT_DATASET)
    generate.add_argument("--per-metric", type=int, default=3)
    generate.add_argument("--seed", type=int, default=0)
    generate.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    generate.set_defaults(handler=command_generate)

    benchmark = commands.add_parser("benchmark-retrieval", help="score retrievers on quality, speed and truncation")
    benchmark.add_argument("--models", nargs="*", default=[], help="model labels; the production model is always run")
    benchmark.add_argument(
        "--strategies", nargs="+", choices=sorted(CHUNKING_STRATEGIES), default=list(BENCHMARK_STRATEGIES)
    )
    benchmark.add_argument("--filings", type=int, default=BENCHMARK_FILINGS)
    benchmark.add_argument("--threads", type=int, default=os.cpu_count() or 4)
    benchmark.add_argument("--cache-dir", type=Path, default=BENCHMARK_DIR / "cache")
    benchmark.add_argument("--out", type=Path, default=BENCHMARK_DIR / "report.md")
    benchmark.add_argument("--render-only", action="store_true", help="rewrite the report from saved scores")
    benchmark.set_defaults(handler=command_benchmark_retrieval)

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
