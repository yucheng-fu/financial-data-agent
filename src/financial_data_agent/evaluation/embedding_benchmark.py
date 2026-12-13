from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from fastembed import TextEmbedding
from tqdm import tqdm

from financial_data_agent.agent.tablerag.rerank import bm25_scores
from financial_data_agent.ingestion.markdown_chunking import MarkdownChunk, chunk_with_strategy

SAMPLE_FILINGS = 24
MAX_CHUNKS_PER_FILING = 100
MAX_RELEVANT_PER_TOPIC = 8
TOP_K = 10
EMBED_SLICE = 64
BATCH_SIZE = 16
CORPUS_CHUNKS = 131_728
MIN_SPEEDUP = 1.8
MAX_HIT_DROP = 0.03
SNOWFLAKE_PREFIX = "Represent this sentence for searching relevant passages: "

QUERY_TEMPLATES: dict[str, str] = {
    "income_statement": "{name} ({ticker}) consolidated statements of operations: total revenue and net income",
    "balance_sheet": "{name} ({ticker}) consolidated balance sheet: total assets, total liabilities and equity",
    "cash_flow": "{name} ({ticker}) statements of cash flows: operating, investing and financing activities",
    "risk_factors": "{name} ({ticker}) risk factors that could affect its business and results",
}

CASH_FLOW_HEADINGS: tuple[str, ...] = ("statement of cash flows", "statements of cash flows", "cash flow statement")
INCOME_HEADINGS: tuple[str, ...] = (
    "statements of income",
    "statement of income",
    "statements of operations",
    "statement of operations",
    "income statement",
    "statements of earnings",
    "statement of earnings",
)


def has_all(text: str, *groups: tuple[str, ...]) -> bool:
    """Check that a text contains at least one phrase of every group.

    Args:
        text: Lower-case text to search.
        *groups: Groups of alternative phrases; each group must match at least once.

    Returns:
        Whether every group matches.
    """
    return all(any(phrase in text for phrase in group) for group in groups)


def is_income_statement(chunk: MarkdownChunk) -> bool:
    """Tell whether a chunk holds rows of a consolidated statement of operations.

    Keys on the heading, as `is_cash_flow` does: revenue and net income alone also match segment, significant-item
    and FX-translation tables. The cash flow exclusion drops the statement of cash flows of filings that nest it
    under the income statement heading.

    Args:
        chunk: A chunk of a filing.

    Returns:
        Whether it looks like an income statement table.
    """
    text = chunk.content.lower()
    return (
        has_all((chunk.heading_path or "").lower(), INCOME_HEADINGS)
        and "|" in chunk.content
        and "operating activities" not in text
        and has_all(text, ("net income", "net earnings", "net revenue"), ("revenue", "net sales", "total revenues"))
    )


def is_balance_sheet(chunk: MarkdownChunk) -> bool:
    """Tell whether a chunk is a table holding total assets and total liabilities.

    Args:
        chunk: A chunk of a filing.

    Returns:
        Whether it looks like a balance sheet table.
    """
    return chunk.is_table and has_all(chunk.content.lower(), ("total assets",), ("total liabilities",))


def is_cash_flow(chunk: MarkdownChunk) -> bool:
    """Tell whether a chunk holds rows of a consolidated statement of cash flows.

    Keyed on the heading path, because MD&A liquidity tables carry the same activity captions as the
    statement itself. `is_table` is not required: many filings render the statement as pipe rows with no
    divider line, so the chunker flags it as prose.

    Args:
        chunk: A chunk of a filing.

    Returns:
        Whether it looks like part of a cash flow statement.
    """
    return (
        has_all((chunk.heading_path or "").lower(), CASH_FLOW_HEADINGS)
        and "|" in chunk.content
        and has_all(
            chunk.content.lower(), ("operating activities",), ("investing activities",), ("financing activities",)
        )
    )


def is_risk_factor(chunk: MarkdownChunk) -> bool:
    """Tell whether a chunk sits under a risk factors heading.

    Args:
        chunk: A chunk of a filing.

    Returns:
        Whether its heading path mentions risk factors.
    """
    return "risk factors" in (chunk.heading_path or "").lower()


TOPIC_CHECKS: dict[str, Callable[[MarkdownChunk], bool]] = {
    "income_statement": is_income_statement,
    "balance_sheet": is_balance_sheet,
    "cash_flow": is_cash_flow,
    "risk_factors": is_risk_factor,
}


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """An embedding model configuration to benchmark."""

    label: str
    model: str
    layers: int
    query_prefix: str = ""
    max_tokens: int | None = None
    lexical: bool = False


DEFAULT_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("bge-small-en-v1.5", "BAAI/bge-small-en-v1.5", 12),
    ModelSpec("bge-small-en-v1.5 (256 tokens)", "BAAI/bge-small-en-v1.5", 12, max_tokens=256),
    ModelSpec("snowflake-arctic-embed-xs", "snowflake/snowflake-arctic-embed-xs", 6, SNOWFLAKE_PREFIX),
    ModelSpec("snowflake-arctic-embed-s", "snowflake/snowflake-arctic-embed-s", 12, SNOWFLAKE_PREFIX),
    ModelSpec("all-MiniLM-L6-v2", "sentence-transformers/all-MiniLM-L6-v2", 6),
)

LEXICAL_SPEC = ModelSpec("BM25 (no embeddings)", "", 0, lexical=True)


@dataclass(frozen=True, slots=True)
class SampleQuery:
    """A search query, the chunks that answer it and the chunks it is ranked against, as indices into the sample."""

    filing: str
    topic: str
    text: str
    relevant: frozenset[int]
    scope: range


@dataclass(frozen=True, slots=True)
class Sample:
    """The chunks of the sampled filings and the queries run against them."""

    chunks: list[str]
    queries: list[SampleQuery]
    filings: list[str]


def latest_filings(data_dir: Path) -> dict[str, tuple[str, Path]]:
    """Find the most recent stored filing of every ticker.

    Args:
        data_dir: Directory laid out as `ticker=<T>/year=<Y>/quarter=Q<q>/<file>.md`.

    Returns:
        For each ticker, a label such as "AAPL 2019 Q4" and the path of its latest filing.
    """
    latest: dict[str, tuple[tuple[int, int, str], Path]] = {}
    for path in data_dir.glob("ticker=*/year=*/quarter=*/*.md"):
        ticker = path.parents[2].name.removeprefix("ticker=")
        key = (
            int(path.parents[1].name.removeprefix("year=")),
            int(path.parent.name.removeprefix("quarter=Q")),
            path.name,
        )
        if ticker not in latest or key > latest[ticker][0]:
            latest[ticker] = (key, path)
    return {ticker: (f"{ticker} {key[0]} Q{key[1]}", path) for ticker, (key, path) in latest.items()}


def select_chunks(chunks: Sequence[MarkdownChunk]) -> tuple[list[MarkdownChunk], dict[str, set[int]]]:
    """Reduce a filing to a capped sample that keeps the chunks that answer the query topics.

    Labelled chunks beyond `MAX_RELEVANT_PER_TOPIC` per topic are dropped, so they are neither relevant nor
    distractors; the rest of the budget is filled with evenly spaced unlabelled chunks.

    Args:
        chunks: Every chunk of one filing, in document order.

    Returns:
        The kept chunks in document order and, for each topic, the indices of its relevant chunks among them.
    """
    labelled = {topic: [i for i, chunk in enumerate(chunks) if check(chunk)] for topic, check in TOPIC_CHECKS.items()}
    every_label = {i for indices in labelled.values() for i in indices}
    kept_labelled = {i for indices in labelled.values() for i in indices[:MAX_RELEVANT_PER_TOPIC]}
    unlabelled = [i for i in range(len(chunks)) if i not in every_label]
    room = max(0, MAX_CHUNKS_PER_FILING - len(kept_labelled))
    step = max(1, len(unlabelled) / room) if room else 0
    fillers = {unlabelled[int(n * step)] for n in range(room) if int(n * step) < len(unlabelled)} if room else set()
    kept = sorted(kept_labelled | fillers)
    position = {original: new for new, original in enumerate(kept)}
    relevant = {
        topic: {position[i] for i in indices[:MAX_RELEVANT_PER_TOPIC]} for topic, indices in labelled.items() if indices
    }
    return [chunks[i] for i in kept], relevant


def build_sample(data_dir: Path, names: dict[str, str], count: int = SAMPLE_FILINGS) -> Sample:
    """Build the benchmark sample: chunks of evenly spread tickers' latest filings and a query per topic.

    Args:
        data_dir: Directory of stored filings.
        names: Company names by ticker, used in the query text. A stored ticker absent from it is skipped.
        count: How many filings (one per ticker) to sample.

    Returns:
        The sample; the same data always gives the same sample.
    """
    filings = latest_filings(data_dir)
    tickers = sorted(ticker for ticker in filings if ticker in names)
    chosen = tickers[:: max(1, len(tickers) // count)][:count]
    texts: list[str] = []
    queries: list[SampleQuery] = []
    for ticker in chosen:
        label, path = filings[ticker]
        kept, relevant = select_chunks(chunk_with_strategy(path.read_text(encoding="utf-8"), "table_aware"))
        offset = len(texts)
        texts.extend(chunk.content for chunk in kept)
        scope = range(offset, len(texts))
        queries.extend(
            SampleQuery(
                filing=label,
                topic=topic,
                text=QUERY_TEMPLATES[topic].format(name=names[ticker], ticker=ticker),
                relevant=frozenset(offset + index for index in indices),
                scope=scope,
            )
            for topic, indices in relevant.items()
        )
    return Sample(texts, queries, [filings[ticker][0] for ticker in chosen])


class BenchmarkEmbedder:
    """An in-process fastembed model, optionally truncating inputs and prefixing queries."""

    def __init__(self, spec: ModelSpec, threads: int, cache_dir: str | None = None) -> None:
        """Load the model.

        Args:
            spec: The model configuration.
            threads: ONNX runtime threads.
            cache_dir: Directory holding downloaded models, or None for the default.
        """
        self.spec = spec
        self.model = TextEmbedding(model_name=spec.model, cache_dir=cache_dir, threads=threads)
        self.tokenizer = getattr(self.model.model, "tokenizer")  # noqa: B009
        if spec.max_tokens is not None:
            self.tokenizer.enable_truncation(max_length=spec.max_tokens)

    @property
    def max_tokens(self) -> int:
        """The number of tokens the model reads per input.

        Returns:
            The truncation length of the tokenizer.
        """
        return int(self.tokenizer.truncation["max_length"])

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed documents.

        Args:
            texts: Documents to embed.

        Returns:
            One embedding per document.
        """
        return [vector.tolist() for vector in self.model.embed(texts, batch_size=BATCH_SIZE)]

    def embed_query(self, text: str) -> list[float]:
        """Embed a query, with the model's query prefix.

        Args:
            text: The query.

        Returns:
            The query embedding.
        """
        return self.embed_documents([self.spec.query_prefix + text])[0]


def rank_chunks(query_vectors: np.ndarray, chunk_vectors: np.ndarray) -> np.ndarray:
    """Order every chunk by cosine similarity to each query.

    Args:
        query_vectors: Query embeddings, one row per query.
        chunk_vectors: Chunk embeddings, one row per chunk.

    Returns:
        For each query, the chunk indices from most to least similar.
    """
    queries = query_vectors / np.linalg.norm(query_vectors, axis=1, keepdims=True)
    chunks = chunk_vectors / np.linalg.norm(chunk_vectors, axis=1, keepdims=True)
    return np.argsort(-(queries @ chunks.T), axis=1, kind="stable")


def scope_ranking(ranking: Sequence[int], scope: range) -> list[int]:
    """Restrict a ranking to the chunks of the filing a query targets.

    Filtering a ranking leaves what remains in score order, so this is the ranking a search that filtered on ticker,
    year and quarter before the nearest-neighbour ordering would have returned, as production does.

    Args:
        ranking: Chunk indices over the whole sample, best first.
        scope: The sample indices of the targeted filing's chunks.

    Returns:
        The targeted filing's chunk indices, best first.
    """
    return [index for index in map(int, ranking) if index in scope]


def hit_at_k(ranking: Sequence[int], relevant: frozenset[int], k: int) -> bool:
    """Tell whether any relevant chunk is among the top k.

    Args:
        ranking: Chunk indices, best first.
        relevant: The indices that answer the query.
        k: How many top results count.

    Returns:
        Whether a relevant chunk is in the top k.
    """
    return any(index in relevant for index in ranking[:k])


def reciprocal_rank(ranking: Sequence[int], relevant: frozenset[int]) -> float:
    """Score the rank of the first relevant chunk.

    Args:
        ranking: Chunk indices, best first.
        relevant: The indices that answer the query.

    Returns:
        1 divided by the 1-based rank of the first relevant chunk, or 0 if there is none.
    """
    for rank, index in enumerate(ranking, start=1):
        if index in relevant:
            return 1 / rank
    return 0.0


def overlap_at_k(ranking: Sequence[int], baseline: Sequence[int], k: int) -> float:
    """Measure how much of the baseline's top k a ranking also returns.

    Args:
        ranking: Chunk indices, best first.
        baseline: The baseline model's chunk indices, best first.
        k: How many top results count.

    Returns:
        The share of the baseline's top k found in this ranking's top k.
    """
    return len(set(ranking[:k]) & set(baseline[:k])) / k


@dataclass(slots=True)
class ModelResult:
    """Speed and quality of one model on the sample."""

    spec: ModelSpec
    max_tokens: int
    seconds: float
    chunks: int
    rankings: np.ndarray
    queries: list[SampleQuery]
    overlap: float = 1.0
    topic_hits: dict[str, tuple[int, int]] = field(default_factory=dict)
    scoped: list[list[int]] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        """Derive the per-filing rankings production would have returned from the pooled ones."""
        self.scoped = [scope_ranking(row, query.scope) for row, query in zip(self.rankings, self.queries, strict=True)]

    @property
    def chunks_per_second(self) -> float:
        """Report the embedding speed.

        Returns:
            Chunks embedded per second.
        """
        return self.chunks / self.seconds

    @property
    def corpus_hours(self) -> float:
        """Project the time to embed the whole corpus.

        Returns:
            Hours to embed `CORPUS_CHUNKS` chunks at this speed.
        """
        return CORPUS_CHUNKS / self.chunks_per_second / 3600

    def hits(self, k: int, pooled: bool = False) -> int:
        """Count the queries whose top k holds a relevant chunk.

        Args:
            k: How many top results count.
            pooled: Score against every sampled chunk instead of the targeted filing's chunks.

        Returns:
            The number of hits.
        """
        rankings = self.rankings if pooled else self.scoped
        return sum(hit_at_k(row, query.relevant, k) for row, query in zip(rankings, self.queries, strict=True))

    def mrr(self, pooled: bool = False) -> float:
        """Average the reciprocal rank over the queries.

        Args:
            pooled: Score against every sampled chunk instead of the targeted filing's chunks.

        Returns:
            The mean reciprocal rank.
        """
        rankings = self.rankings if pooled else self.scoped
        ranks = [reciprocal_rank(row, query.relevant) for row, query in zip(rankings, self.queries, strict=True)]
        return sum(ranks) / len(ranks)


def benchmark_model(spec: ModelSpec, sample: Sample, threads: int, cache_dir: str | None = None) -> ModelResult:
    """Embed the sample with one model, timing it, and rank the chunks for every query.

    Args:
        spec: The model configuration.
        sample: The chunks and queries.
        threads: ONNX runtime threads.
        cache_dir: Directory holding downloaded models, or None for the default.

    Returns:
        The model's speed and rankings.
    """
    embedder = BenchmarkEmbedder(spec, threads, cache_dir)
    embedder.embed_documents(sample.chunks[:BATCH_SIZE])
    vectors: list[list[float]] = []
    started = time.perf_counter()
    with tqdm(total=len(sample.chunks), desc=spec.label, unit="chunk") as bar:
        for start in range(0, len(sample.chunks), EMBED_SLICE):
            vectors += embedder.embed_documents(sample.chunks[start : start + EMBED_SLICE])
            bar.update(min(EMBED_SLICE, len(sample.chunks) - start))
    seconds = time.perf_counter() - started
    query_vectors = np.array([embedder.embed_query(query.text) for query in sample.queries])
    return ModelResult(
        spec=spec,
        max_tokens=embedder.max_tokens,
        seconds=seconds,
        chunks=len(sample.chunks),
        rankings=rank_chunks(query_vectors, np.array(vectors)),
        queries=sample.queries,
    )


def benchmark_lexical(sample: Sample) -> ModelResult:
    """Rank the sample with BM25 alone, as the no-embedding reference.

    Uses the same scorer the TableRAG reranker fuses with the vector ranking, so the row shows what retrieval
    scores without any embedding model.

    Unlike a cosine ranking, a BM25 order cannot be restricted to one filing after the fact: the inverse document
    frequencies are corpus-wide, and terms common across filings are discounted even where they discriminate inside
    one. The filtered ranking is therefore rescored within each query's filing, as production's post-filter rerank
    does, rather than derived from the pooled order.

    Args:
        sample: The chunks and queries.

    Returns:
        The lexical ranker's pooled and per-filing rankings, under `LEXICAL_SPEC`.
    """
    started = time.perf_counter()
    rankings = [
        np.argsort(-np.array(bm25_scores(query.text, sample.chunks)), kind="stable")
        for query in tqdm(sample.queries, desc=LEXICAL_SPEC.label, unit="query")
    ]
    result = ModelResult(
        spec=LEXICAL_SPEC,
        max_tokens=0,
        seconds=time.perf_counter() - started,
        chunks=len(sample.chunks),
        rankings=np.array(rankings),
        queries=sample.queries,
    )
    result.scoped = [rescore_within_scope(query, sample.chunks) for query in sample.queries]
    return result


def rescore_within_scope(query: SampleQuery, chunks: Sequence[str]) -> list[int]:
    """Rank a query's own filing with BM25 statistics taken from that filing alone.

    Args:
        query: The query, whose `scope` gives the filing's chunk indices.
        chunks: Every sampled chunk.

    Returns:
        The filing's chunk indices, best first, as indices into `chunks`.
    """
    local = list(query.scope)
    scores = bm25_scores(query.text, [chunks[index] for index in local])
    return [local[index] for index in np.argsort(-np.array(scores), kind="stable")]


def finish_results(results: list[ModelResult]) -> None:
    """Fill in the overlap with the baseline and the per-topic hits.

    Args:
        results: The model results; the first is the baseline.
    """
    baseline = results[0].scoped
    for result in results:
        overlaps = [overlap_at_k(row, base, TOP_K) for row, base in zip(result.scoped, baseline, strict=True)]
        result.overlap = sum(overlaps) / len(overlaps)
        for topic in QUERY_TEMPLATES:
            rows = [
                hit_at_k(row, query.relevant, TOP_K)
                for row, query in zip(result.scoped, result.queries, strict=True)
                if query.topic == topic
            ]
            result.topic_hits[topic] = (sum(rows), len(rows))


def decide(results: Sequence[ModelResult]) -> list[str]:
    """Apply the decision rule: at least `MIN_SPEEDUP` times faster and hit@10 within `MAX_HIT_DROP` of the baseline.

    Args:
        results: The model results; the first is the baseline.

    Returns:
        Report lines, one per challenger, and a closing recommendation.
    """
    baseline = results[0]
    total = len(baseline.queries)
    lines: list[str] = []
    passing: list[ModelResult] = []
    for result in results[1:]:
        if result.spec.lexical:
            continue
        speedup = result.chunks_per_second / baseline.chunks_per_second
        drop = (baseline.hits(TOP_K) - result.hits(TOP_K)) / total
        verdict = "passes" if speedup >= MIN_SPEEDUP and drop <= MAX_HIT_DROP else "fails"
        if verdict == "passes":
            passing.append(result)
        lines.append(f"- {result.spec.label}: {speedup:.2f}x speed, hit@{TOP_K} change {-drop:+.3f}: {verdict}.")
    if passing:
        best = max(passing, key=lambda result: result.chunks_per_second)
        lines.append(
            f"\nRecommendation: switch to {best.spec.label}; "
            f"the corpus would embed in about {best.corpus_hours:.1f} hours."
        )
    else:
        lines.append(f"\nRecommendation: keep {baseline.spec.label}; no challenger met both conditions.")
    lexical = next((result for result in results if result.spec.lexical), None)
    if lexical is not None:
        best = max((result for result in results if not result.spec.lexical), key=lambda result: result.hits(TOP_K))
        verdict = "no embedding model clears the lexical floor" if lexical.hits(TOP_K) > best.hits(TOP_K) else "cleared"
        lines.append(
            f"\nLexical floor: {lexical.spec.label} scores hit@{TOP_K} {lexical.hits(TOP_K) / total:.2f} against "
            f"{best.hits(TOP_K) / total:.2f} for the best embedding model ({best.spec.label}): {verdict}."
        )
    return lines


def render_report(results: Sequence[ModelResult], sample: Sample, threads: int) -> str:
    """Render the benchmark as a markdown report.

    Args:
        results: The model results, baseline first, after `finish_results`.
        sample: The sample the models were run on.
        threads: ONNX runtime threads used.

    Returns:
        The report text.
    """
    total = len(sample.queries)
    rows = [
        f"| {r.spec.label} | {r.spec.layers} | {r.max_tokens} | {r.chunks_per_second:.1f} | {r.corpus_hours:.1f} "
        f"| {r.hits(1) / total:.2f} | {r.hits(TOP_K) / total:.2f} ({r.hits(TOP_K)}/{total}) | {r.mrr():.3f} "
        f"| {r.overlap:.2f} | {r.hits(1, pooled=True) / total:.2f} | {r.hits(TOP_K, pooled=True) / total:.2f} "
        f"| {r.mrr(pooled=True):.3f} |"
        for r in results
    ]
    topic_rows = [
        f"| {r.spec.label} | " + " | ".join(f"{hit}/{count}" for hit, count in r.topic_hits.values()) + " |"
        for r in results
    ]
    return "\n".join(
        [
            "# Embedding model benchmark",
            "",
            "## 1. Setup",
            "",
            f"- Sample: {len(sample.filings)} filings (one per ticker, the latest stored), {len(sample.chunks)} chunks "
            f"(`table_aware`, at most {MAX_CHUNKS_PER_FILING} per filing), {total} queries.",
            f"- Machine: {os.cpu_count()} logical CPUs, {threads} ONNX threads, batch size {BATCH_SIZE}.",
            "- Search: cosine similarity over the chunks of the filing the query targets, mirroring production, "
            "which filters on ticker, reporting year and quarter before the nearest-neighbour ordering. The "
            "`(no filters)` columns rank the same query against all sampled chunks instead, the `naive_rag` case "
            "the product does not run. The BM25 row ranks lexically with no embedding model, as the floor the dense "
            "models must clear; every other column and the decision use the filtered ranking.",
            f"- Projection: hours to embed {CORPUS_CHUNKS:,} chunks, the estimated `table_aware` size of the corpus.",
            "- Queries name the company and a topic. A hit means a relevant chunk is in the top "
            f"{TOP_K}: an income statement, balance sheet or cash flow table, or a chunk under a risk factors heading.",
            "",
            "## 2. Results",
            "",
            "| Model | Layers | Max tokens | Chunks/s | Hours for corpus | Hit@1 "
            f"| Hit@{TOP_K} | MRR | Top-{TOP_K} overlap with baseline "
            f"| Hit@1 (no filters) | Hit@{TOP_K} (no filters) | MRR (no filters) |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            *rows,
            "",
            f"Hit@{TOP_K} by query topic:",
            "",
            "| Model | " + " | ".join(QUERY_TEMPLATES) + " |",
            "| --- |" + " --- |" * len(QUERY_TEMPLATES),
            *topic_rows,
            "",
            "## 3. Decision",
            "",
            f"Rule, fixed before the run: switch only if a model is at least {MIN_SPEEDUP}x faster than the baseline "
            f"and its hit@{TOP_K} is at most {MAX_HIT_DROP} below the baseline's.",
            "",
            *decide(results),
            "",
            "## 4. Limitations",
            "",
            f"- About {total} queries: differences of a few points are within noise.",
            "- Relevance labels are keyword heuristics, not human judgements, and the filtered ranking holds one "
            "filing, so the test checks finding the right table, not the right company or quarter.",
            "- The dense rows derive the filtered ranking by dropping the other filings' chunks from the pooled score "
            "order, which is identical to searching the filing alone; the BM25 row is rescored per filing, because "
            "its inverse document frequencies are corpus-wide.",
            "- `is_cash_flow` keys on the heading, so 10 of 24 sampled filings whose conversion lost or misattributed "
            "it yield no cash flow query at all; the topic is scored on the filings that keep it.",
            "- `is_income_statement` still matches significant-item, segment and FX tables, which inflates its row.",
            "- BM25's chunks/s is scoring, not embedding, and it re-tokenises the sample once per query: the speed "
            "columns of that row are not comparable with the embedding rows.",
            "- The Snowflake models get their recommended query prefix; the production embedder adds no prefix, so "
            "adopting one of them also means adding it to `embed_query`.",
            "- Vectors of different models must never be mixed in `document_chunks`: switching needs a re-embed.",
            "",
        ]
    )
