from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from fastembed import TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from tokenizers import Tokenizer
from tqdm import tqdm

from financial_data_agent.agent.tablerag.constants import RERANK_TOP_K, RETRIEVE_TOP_K
from financial_data_agent.agent.tablerag.rerank import bm25_scores, reciprocal_rank_fusion
from financial_data_agent.constants import NAIVE_RAG_TOP_K
from financial_data_agent.db.models.company import Company
from financial_data_agent.db.models.document import Document
from financial_data_agent.db.models.financial_metric import FinancialMetric
from financial_data_agent.evaluation.generate import long_date
from financial_data_agent.ingestion.markdown_chunking import MarkdownChunk, chunk_with_strategy
from financial_data_agent.ingestion.storage import DataStorage

BATCH_SIZE = 16
NDCG_K = 10
MIN_ANSWER_DIGITS = 4
BOOTSTRAP_SAMPLES = 2000
MIN_CLUSTERS = 8
CROSS_ENCODER = "Xenova/ms-marco-MiniLM-L-6-v2"
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
PRODUCTION_RETRIEVER = "dense+bm25"

METRIC_QUERIES: dict[str, tuple[str, str]] = {
    "revenue": ("revenue", "How much money did {name} bring in from customers in {period}?"),
    "operating_income": ("operating income", "How much did {name} earn from its core business in {period}?"),
    "net_income": ("net income", "How much profit did {name} make in {period}?"),
    "total_assets": ("total assets", "What was everything {name} owned worth at the end of {period}?"),
    "total_liabilities": ("total liabilities", "How much did {name} owe altogether at the end of {period}?"),
    "stockholders_equity": (
        "stockholders' equity",
        "What was the book value of the owners' stake in {name} at the end of {period}?",
    ),
    "current_assets": (
        "current assets",
        "How much did {name} hold that it expected to turn into cash within a year, at the end of {period}?",
    ),
    "operating_cash_flow": (
        "net cash provided by operating activities",
        "How much cash did {name}'s day-to-day business bring in during {period}?",
    ),
    "capital_expenditures": (
        "capital expenditures",
        "How much did {name} spend on new buildings and equipment during {period}?",
    ),
}


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """An embedding model configuration: the model, how queries are prefixed and whether headings are embedded."""

    label: str
    model: str
    query_prefix: str = ""
    contextual: bool = False


DEFAULT_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("bge-small-en-v1.5", "BAAI/bge-small-en-v1.5"),
    ModelSpec("bge-small-en-v1.5 + query instruction", "BAAI/bge-small-en-v1.5", QUERY_INSTRUCTION),
    ModelSpec("bge-small-en-v1.5 + headings", "BAAI/bge-small-en-v1.5", contextual=True),
    ModelSpec("snowflake-arctic-embed-xs", "snowflake/snowflake-arctic-embed-xs", QUERY_INSTRUCTION),
    ModelSpec("all-MiniLM-L6-v2", "sentence-transformers/all-MiniLM-L6-v2"),
)
OPTIONAL_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("jina-embeddings-v2-small-en", "jinaai/jina-embeddings-v2-small-en"),
    ModelSpec("bge-base-en-v1.5", "BAAI/bge-base-en-v1.5"),
)


@dataclass(frozen=True, slots=True)
class Filing:
    """A stored filing with the printed metrics its queries ask about."""

    label: str
    name: str
    period: str
    path: str
    metrics: dict[str, float]


@dataclass(frozen=True, slots=True)
class Query:
    """A question about one filing, the printed forms of its answer, the chunks holding one, and its filing's range."""

    filing: str
    metric: str
    phrasing: str
    text: str
    forms: frozenset[str]
    relevant: frozenset[int]
    scope: range

    @property
    def key(self) -> tuple[str, str, str]:
        """Identify the query across chunking strategies.

        Returns:
            The filing, metric and phrasing.
        """
        return (self.filing, self.metric, self.phrasing)


@dataclass(frozen=True, slots=True)
class Sample:
    """The chunks of the sampled filings under one strategy, and the queries labelled against them."""

    strategy: str
    chunks: list[MarkdownChunk]
    queries: list[Query]
    dropped: int


@dataclass(slots=True)
class Row:
    """Per-query scores of one retriever configuration under one chunking strategy."""

    strategy: str
    config: str
    hit_at_recall: np.ndarray
    hit_at_context: np.ndarray
    reciprocal_ranks: np.ndarray
    ndcg: np.ndarray
    unfiltered_hit: np.ndarray | None = None


@dataclass(frozen=True, slots=True)
class ModelRun:
    """Speed and truncation of one model configuration under one chunking strategy."""

    label: str
    strategy: str
    dimensions: int
    max_length: int
    seconds: float
    chunks: int
    tokens: int
    query_ms: float
    truncated_share: float
    tokens_lost_share: float
    answers_cut_share: float


@dataclass(slots=True)
class BenchmarkResult:
    """Everything the report shows."""

    samples: list[Sample]
    filings: list[Filing]
    rows: list[Row] = field(default_factory=list)
    runs: list[ModelRun] = field(default_factory=list)
    cross_encoder_ms: dict[str, float] = field(default_factory=dict)
    corpus_chunks: dict[str, int] = field(default_factory=dict)
    threads: int = 1


def select_filings(session: Session, count: int) -> list[Filing]:
    """Pick filings evenly across the stored ones, with their printed metrics.

    Args:
        session: Database session.
        count: How many filings to pick.

    Returns:
        The filings, the same ones for the same data.
    """
    columns = [getattr(FinancialMetric, metric) for metric in METRIC_QUERIES]
    statement = (
        select(
            Company.ticker,
            Company.name,
            Document.reporting_year,
            Document.reporting_quarter,
            Document.period_type,
            Document.period_of_report,
            Document.raw_document_path,
            *columns,
        )
        .join(Document, Document.company_id == Company.id)
        .join(FinancialMetric, FinancialMetric.document_id == Document.id)
        .order_by(Company.ticker, Document.reporting_year, Document.reporting_quarter, Document.period_type)
    )
    rows = list(session.execute(statement))
    chosen = rows[:: max(1, len(rows) // count)][:count]
    return [filing_from_row(tuple(row)) for row in chosen]


def filing_from_row(row: tuple[Any, ...]) -> Filing:
    """Build a filing from a `select_filings` row.

    Args:
        row: Ticker, name, year, quarter, period type, period end, path, then one value per metric.

    Returns:
        The filing.
    """
    ticker, name, year, quarter, period_type, period_end, path, *values = row
    return Filing(
        label=f"{ticker} {year} Q{quarter} {period_type}",
        name=name,
        period=period_phrase(period_type, period_end),
        path=path,
        metrics={metric: float(value) for metric, value in zip(METRIC_QUERIES, values, strict=True) if value},
    )


def period_phrase(period_type: str, period_end: date) -> str:
    """Name the period a filing covers the way the filing does.

    Args:
        period_type: `quarterly` or `annual`.
        period_end: The last day of the period.

    Returns:
        For example "the quarter ended September 28, 2019".
    """
    unit = "fiscal year" if period_type == "annual" else "quarter"
    return f"the {unit} ended {long_date(period_end)}"


def answer_forms(value: float) -> frozenset[str]:
    """List how a filing may print a value: in units, thousands or millions, with thousands separators.

    Forms with fewer than `MIN_ANSWER_DIGITS` digits are left out, because short numbers match unrelated text.

    Args:
        value: The metric value in USD; its sign is ignored, since filings show negatives in parentheses.

    Returns:
        The printed forms.
    """
    forms: set[str] = set()
    for scale in (1, 1_000, 1_000_000):
        scaled = abs(value) / scale
        if scaled >= 1 and abs(scaled - round(scaled)) < 1e-6:
            printed = f"{round(scaled):,}"
            if sum(character.isdigit() for character in printed) >= MIN_ANSWER_DIGITS:
                forms.add(printed)
    return frozenset(forms)


def answer_pattern(forms: frozenset[str]) -> re.Pattern[str]:
    """Match any printed form as a whole number, not as part of a longer one.

    Args:
        forms: Printed forms from `answer_forms`; must not be empty.

    Returns:
        The compiled pattern.
    """
    alternatives = "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
    return re.compile(rf"(?<![\d,.])(?:{alternatives})(?![\d,]|\.\d)")


def build_sample(storage: DataStorage, filings: Sequence[Filing], strategy: str) -> Sample:
    """Chunk the filings and label two queries per printed metric with the chunks that contain its value.

    Args:
        storage: Where the filing markdown is stored.
        filings: The filings to sample.
        strategy: Chunking strategy, from `CHUNKING_STRATEGIES`.

    Returns:
        The sample; a metric whose value is printed in no chunk yields no query and counts as dropped.
    """
    chunks: list[MarkdownChunk] = []
    queries: list[Query] = []
    dropped = 0
    for filing in filings:
        kept = chunk_with_strategy(storage.read_text(filing.path), strategy)
        offset = len(chunks)
        chunks.extend(kept)
        scope = range(offset, len(chunks))
        for metric, value in filing.metrics.items():
            forms = answer_forms(value)
            pattern = answer_pattern(forms) if forms else None
            relevant = frozenset(
                offset + index for index, chunk in enumerate(kept) if pattern and pattern.search(chunk.content)
            )
            if relevant:
                queries.extend(metric_queries(filing, metric, forms, relevant, scope))
            else:
                dropped += 1
    return Sample(strategy, chunks, queries, dropped)


def metric_queries(
    filing: Filing, metric: str, forms: frozenset[str], relevant: frozenset[int], scope: range
) -> list[Query]:
    """Phrase one metric question literally and as a paraphrase, with the same labels.

    Args:
        filing: The filing asked about.
        metric: Key of `METRIC_QUERIES`.
        forms: The printed forms of the answer.
        relevant: The answer-bearing chunks.
        scope: The filing's chunk range.

    Returns:
        The literal and the paraphrased query.
    """
    label, paraphrase = METRIC_QUERIES[metric]
    texts = {
        "literal": f"What was {filing.name}'s {label} for {filing.period}?",
        "paraphrase": paraphrase.format(name=filing.name, period=filing.period),
    }
    return [Query(filing.label, metric, phrasing, text, forms, relevant, scope) for phrasing, text in texts.items()]


def align_samples(samples: Sequence[Sample]) -> list[Sample]:
    """Keep only the queries answerable under every strategy, so all configurations are scored on one query set.

    Args:
        samples: One sample per strategy.

    Returns:
        The samples with their queries restricted to the shared keys.
    """
    shared = set.intersection(*({query.key for query in sample.queries} for sample in samples))
    return [
        Sample(sample.strategy, sample.chunks, [q for q in sample.queries if q.key in shared], sample.dropped)
        for sample in samples
    ]


def search_text(chunk: MarkdownChunk) -> str:
    """Return the text a lexical scorer or a reranker reads, as production's `rerank` builds it.

    Args:
        chunk: A chunk.

    Returns:
        Its heading path followed by its content.
    """
    return f"{chunk.heading_path or ''} {chunk.content}"


def embedded_text(chunk: MarkdownChunk, contextual: bool) -> str:
    """Return the text an embedding model reads.

    Args:
        chunk: A chunk.
        contextual: Whether to prepend the heading path, which production does not do.

    Returns:
        The text to embed.
    """
    return f"{chunk.heading_path}\n{chunk.content}" if contextual and chunk.heading_path else chunk.content


def bm25_ranking(query: str, chunks: Sequence[MarkdownChunk], candidates: Sequence[int]) -> list[int]:
    """Rank candidate chunks by BM25, with term statistics taken from the candidates.

    Args:
        query: The query text.
        chunks: Every sampled chunk.
        candidates: Indices into `chunks` to rank.

    Returns:
        The candidates, best first.
    """
    scores = bm25_scores(query, [search_text(chunks[index]) for index in candidates])
    return [candidates[position] for position in np.argsort(-np.array(scores), kind="stable")]


def dense_ranking(similarities: np.ndarray, candidates: Sequence[int]) -> list[int]:
    """Rank candidate chunks by cosine similarity.

    Args:
        similarities: One query's similarity to every sampled chunk.
        candidates: Indices to rank.

    Returns:
        The candidates, best first.
    """
    order = np.argsort(-similarities[list(candidates)], kind="stable")
    return [candidates[position] for position in order]


def rerank_with_bm25(query: str, chunks: Sequence[MarkdownChunk], dense: Sequence[int]) -> list[int]:
    """Fuse the dense top `RETRIEVE_TOP_K` with BM25 over those candidates, as production TableRAG does.

    Args:
        query: The query text.
        chunks: Every sampled chunk.
        dense: The dense ranking of the query's filing.

    Returns:
        The fused ranking of the recalled candidates.
    """
    recalled = list(dense[:RETRIEVE_TOP_K])
    return reciprocal_rank_fusion([recalled, bm25_ranking(query, chunks, recalled)])


def rerank_with_cross_encoder(
    encoder: TextCrossEncoder, query: str, chunks: Sequence[MarkdownChunk], dense: Sequence[int]
) -> list[int]:
    """Rerank the dense top `RETRIEVE_TOP_K` with a cross-encoder, as the TableRAG paper does.

    Args:
        encoder: The cross-encoder.
        query: The query text.
        chunks: Every sampled chunk.
        dense: The dense ranking of the query's filing.

    Returns:
        The reranked candidates.
    """
    recalled = list(dense[:RETRIEVE_TOP_K])
    scores = list(encoder.rerank(query, [search_text(chunks[index]) for index in recalled]))
    return [recalled[position] for position in np.argsort(-np.array(scores), kind="stable")]


def hit_at_k(ranking: Sequence[int], relevant: frozenset[int], k: int) -> float:
    """Score whether an answer-bearing chunk is among the top k.

    Args:
        ranking: Chunk indices, best first.
        relevant: The answer-bearing indices.
        k: How many top results count.

    Returns:
        1.0 for a hit, otherwise 0.0.
    """
    return float(any(index in relevant for index in ranking[:k]))


def reciprocal_rank(ranking: Sequence[int], relevant: frozenset[int]) -> float:
    """Score the rank of the first answer-bearing chunk.

    Args:
        ranking: Chunk indices, best first.
        relevant: The answer-bearing indices.

    Returns:
        1 over its 1-based rank, or 0 if there is none.
    """
    return next((1 / rank for rank, index in enumerate(ranking, start=1) if index in relevant), 0.0)


def ndcg_at_k(ranking: Sequence[int], relevant: frozenset[int], k: int) -> float:
    """Score the top k with binary relevance, discounted by rank and normalised by the ideal ranking.

    Args:
        ranking: Chunk indices, best first.
        relevant: The answer-bearing indices.
        k: How many top results count.

    Returns:
        nDCG@k between 0 and 1.
    """
    gain = sum(1 / np.log2(rank + 2) for rank, index in enumerate(ranking[:k]) if index in relevant)
    ideal = sum(1 / np.log2(rank + 2) for rank in range(min(k, len(relevant))))
    return float(gain / ideal) if ideal else 0.0


def score_rankings(strategy: str, config: str, queries: Sequence[Query], rankings: Sequence[Sequence[int]]) -> Row:
    """Score one configuration's ranking of every query.

    Args:
        strategy: The chunking strategy.
        config: The configuration label.
        queries: The queries.
        rankings: One ranking per query, best first.

    Returns:
        The per-query scores.
    """
    pairs = list(zip(rankings, queries, strict=True))
    return Row(
        strategy=strategy,
        config=config,
        hit_at_recall=np.array([hit_at_k(r, q.relevant, RETRIEVE_TOP_K) for r, q in pairs]),
        hit_at_context=np.array([hit_at_k(r, q.relevant, RERANK_TOP_K) for r, q in pairs]),
        reciprocal_ranks=np.array([reciprocal_rank(r, q.relevant) for r, q in pairs]),
        ndcg=np.array([ndcg_at_k(r, q.relevant, NDCG_K) for r, q in pairs]),
    )


def cluster_bootstrap(
    differences: np.ndarray, clusters: Sequence[str], samples: int = BOOTSTRAP_SAMPLES, seed: int = 0
) -> tuple[float, float]:
    """Give a 95% interval for a mean paired difference, resampling whole filings rather than single queries.

    Queries about one filing, and the two phrasings of one metric, are not independent; resampling filings keeps
    that correlation, so the interval is not too narrow.

    Args:
        differences: Per-query score differences.
        clusters: The filing of each query.
        samples: Bootstrap resamples.
        seed: Random seed, for reproducible intervals.

    Returns:
        The 2.5th and 97.5th percentiles of the mean difference.
    """
    labels = np.array(clusters)
    groups = np.unique(labels)
    sums = np.array([differences[labels == group].sum() for group in groups])
    counts = np.array([(labels == group).sum() for group in groups])
    picks = np.random.default_rng(seed).integers(0, len(groups), size=(samples, len(groups)))
    means = sums[picks].sum(axis=1) / counts[picks].sum(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def truncation_shares(
    token_counts: Sequence[int], answer_offsets: Sequence[int], max_length: int
) -> tuple[float, float, float]:
    """Measure what a model's input limit cuts off.

    Args:
        token_counts: Tokens in each embedded chunk, special tokens included.
        answer_offsets: For each answer-bearing chunk, the tokens up to its answer, special tokens included.
        max_length: The model's input limit.

    Returns:
        The share of chunks truncated, of tokens lost, and of answers that fall past the limit.
    """
    counts = np.array(token_counts)
    lost = np.clip(counts - max_length, 0, None).sum()
    answers_cut = float(np.mean([offset >= max_length for offset in answer_offsets])) if answer_offsets else 0.0
    return float(np.mean(counts > max_length)), float(lost / counts.sum()), answers_cut


def measure_truncation(
    tokenizer: Tokenizer, texts: Sequence[str], sample: Sample, max_length: int
) -> tuple[float, float, float]:
    """Count real tokens with the model's tokenizer, untruncated, and locate each answer in the embedded text.

    Args:
        tokenizer: The model's tokenizer.
        texts: The embedded text of every chunk.
        sample: The sample, for its answer-bearing chunks.
        max_length: The model's input limit.

    Returns:
        The shares from `truncation_shares`.
    """
    counter = Tokenizer.from_str(tokenizer.to_str())
    counter.no_truncation()
    counter.no_padding()
    counts = [len(encoding.ids) for encoding in counter.encode_batch(list(texts))]
    prefixes: dict[int, str] = {}
    for query in sample.queries:
        pattern = answer_pattern(query.forms)
        for index in query.relevant:
            match = pattern.search(texts[index])
            if match and index not in prefixes:
                prefixes[index] = texts[index][: match.start()]
    offsets = [len(encoding.ids) for encoding in counter.encode_batch(list(prefixes.values()))] if prefixes else []
    return truncation_shares(counts, offsets, max_length)


def cache_paths(cache_dir: Path, spec: ModelSpec, texts: Sequence[str]) -> tuple[Path, Path]:
    """Name the cached vectors and timing of a model over a list of texts.

    Args:
        cache_dir: Directory holding the cache.
        spec: The model configuration.
        texts: The texts embedded, which key the cache together with the model.

    Returns:
        The `.npy` vector path and the `.json` timing path.
    """
    digest = hashlib.sha256("\x1e".join(texts).encode("utf-8")).hexdigest()[:16]
    stem = f"{spec.model.replace('/', '__')}-{digest}"
    return cache_dir / f"{stem}.npy", cache_dir / f"{stem}.json"


def embed_with_cache(
    model: TextEmbedding, spec: ModelSpec, texts: list[str], cache_dir: Path
) -> tuple[np.ndarray, float]:
    """Embed texts, or load the vectors and their original timing from the cache.

    Args:
        model: The loaded model.
        spec: Its configuration.
        texts: The texts to embed.
        cache_dir: Directory holding the cache.

    Returns:
        One unit-length vector per text, and the seconds embedding took when it was measured, after one warm-up
        batch so that session start-up is not counted.
    """
    vectors_path, timing_path = cache_paths(cache_dir, spec, texts)
    if vectors_path.exists() and timing_path.exists():
        return np.load(vectors_path), float(json.loads(timing_path.read_text())["seconds"])
    list(model.embed(texts[:BATCH_SIZE], batch_size=BATCH_SIZE))
    started = time.perf_counter()
    vectors = normalise(
        np.array(list(tqdm(model.embed(texts, batch_size=BATCH_SIZE), total=len(texts), desc=spec.label)))
    )
    seconds = time.perf_counter() - started
    cache_dir.mkdir(parents=True, exist_ok=True)
    np.save(vectors_path, vectors)
    timing_path.write_text(json.dumps({"seconds": seconds}))
    return vectors, seconds


def normalise(vectors: np.ndarray) -> np.ndarray:
    """Scale each row to unit length, so dot products are cosine similarities.

    Args:
        vectors: One vector per row.

    Returns:
        The normalised vectors.
    """
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def corpus_chunk_counts(
    storage: DataStorage, paths: Sequence[str], strategies: Sequence[str], cache_dir: Path
) -> dict[str, int]:
    """Count how many chunks each strategy makes of the whole stored corpus, to project embedding time.

    Chunking every stored filing takes minutes, so the counts are cached per strategy and set of filings.

    Args:
        storage: Where the filing markdown is stored.
        paths: The stored filing paths.
        strategies: The strategies to count.
        cache_dir: Directory holding the cache.

    Returns:
        Chunks per strategy.
    """
    digest = hashlib.sha256("\x1e".join(sorted(paths)).encode("utf-8")).hexdigest()[:16]
    cached = cache_dir / f"corpus-{digest}.json"
    counts: dict[str, int] = json.loads(cached.read_text()) if cached.exists() else {}
    missing = [strategy for strategy in strategies if strategy not in counts]
    if missing:
        texts = [storage.read_text(path) for path in tqdm(paths, desc="Reading corpus")]
        counts |= {strategy: sum(len(chunk_with_strategy(text, strategy)) for text in texts) for strategy in missing}
        cache_dir.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(counts))
    return {strategy: counts[strategy] for strategy in strategies}


def run_model(
    spec: ModelSpec,
    model: TextEmbedding,
    sample: Sample,
    bm25_rankings: Sequence[list[int]],
    cache_dir: Path,
    encoder: TextCrossEncoder | None,
) -> tuple[list[Row], ModelRun, float | None]:
    """Embed one strategy's sample with one model and score every retriever built on it.

    Args:
        spec: The model configuration.
        model: The loaded model.
        sample: The sample.
        bm25_rankings: BM25 ranking of each query over its filing, shared by the hybrid retriever.
        cache_dir: Directory holding the embedding cache.
        encoder: A cross-encoder to rerank with, or None to skip it.

    Returns:
        The scored rows, the model's speed and truncation, and the cross-encoder's milliseconds per query.
    """
    texts = [embedded_text(chunk, spec.contextual) for chunk in sample.chunks]
    vectors, seconds = embed_with_cache(model, spec, texts, cache_dir)
    started = time.perf_counter()
    query_vectors = normalise(np.array(list(model.embed([spec.query_prefix + q.text for q in sample.queries]))))
    query_ms = (time.perf_counter() - started) * 1000 / len(sample.queries)
    similarities = query_vectors @ vectors.T
    dense = [dense_ranking(similarities[i], list(q.scope)) for i, q in enumerate(sample.queries)]
    rows = [
        score_rankings(sample.strategy, f"{spec.label} · dense", sample.queries, dense),
        score_rankings(
            sample.strategy,
            f"{spec.label} · {PRODUCTION_RETRIEVER}",
            sample.queries,
            [rerank_with_bm25(q.text, sample.chunks, d) for q, d in zip(sample.queries, dense, strict=True)],
        ),
        score_rankings(
            sample.strategy,
            f"{spec.label} · hybrid",
            sample.queries,
            [reciprocal_rank_fusion([d, b]) for d, b in zip(dense, bm25_rankings, strict=True)],
        ),
    ]
    pooled = np.argsort(-similarities, axis=1, kind="stable")[:, :NAIVE_RAG_TOP_K]
    rows[0].unfiltered_hit = np.array(
        [hit_at_k(list(pooled[i]), q.relevant, NAIVE_RAG_TOP_K) for i, q in enumerate(sample.queries)]
    )
    cross_encoder_ms = None
    if encoder is not None:
        started = time.perf_counter()
        reranked = [
            rerank_with_cross_encoder(encoder, q.text, sample.chunks, d)
            for q, d in tqdm(list(zip(sample.queries, dense, strict=True)), desc="Cross-encoder")
        ]
        cross_encoder_ms = (time.perf_counter() - started) * 1000 / len(sample.queries)
        rows.append(score_rankings(sample.strategy, f"{spec.label} · dense+cross-encoder", sample.queries, reranked))
    tokenizer = getattr(model.model, "tokenizer")  # noqa: B009
    max_length = int(tokenizer.truncation["max_length"])
    truncated, lost, cut = measure_truncation(tokenizer, texts, sample, max_length)
    tokens = sum(len(encoding.ids) for encoding in tokenizer.encode_batch(texts))
    run = ModelRun(
        label=spec.label,
        strategy=sample.strategy,
        dimensions=int(vectors.shape[1]),
        max_length=max_length,
        seconds=seconds,
        chunks=len(texts),
        tokens=tokens,
        query_ms=query_ms,
        truncated_share=truncated,
        tokens_lost_share=lost,
        answers_cut_share=cut,
    )
    return rows, run, cross_encoder_ms


def run_benchmark(
    session: Session,
    storage: DataStorage,
    filing_count: int,
    strategies: Sequence[str],
    specs: Sequence[ModelSpec],
    threads: int,
    cache_dir: Path,
    model_cache_dir: str | None = None,
) -> BenchmarkResult:
    """Score every retriever configuration on every strategy, with speed and truncation per model.

    The first spec is the production model; the cross-encoder reranks only its dense candidates.

    Args:
        session: Database session.
        storage: Where the filing markdown is stored.
        filing_count: How many filings to sample.
        strategies: Chunking strategies to compare.
        specs: Embedding model configurations; the first is production's.
        threads: ONNX runtime threads.
        cache_dir: Directory holding the embedding cache.
        model_cache_dir: Directory holding downloaded models, or None for the default.

    Returns:
        The scores, runs and counts the report needs.
    """
    filings = select_filings(session, filing_count)
    samples = align_samples([build_sample(storage, filings, strategy) for strategy in strategies])
    result = BenchmarkResult(samples=samples, filings=filings, threads=threads)
    bm25 = {
        sample.strategy: [
            bm25_ranking(q.text, sample.chunks, list(q.scope))
            for q in tqdm(sample.queries, desc=f"BM25 {sample.strategy}")
        ]
        for sample in samples
    }
    for sample in samples:
        result.rows.append(score_rankings(sample.strategy, "bm25", sample.queries, bm25[sample.strategy]))
    encoder = TextCrossEncoder(model_name=CROSS_ENCODER, cache_dir=model_cache_dir, threads=threads)
    models: dict[str, TextEmbedding] = {}
    for index, spec in enumerate(specs):
        if spec.model not in models:
            models[spec.model] = TextEmbedding(model_name=spec.model, cache_dir=model_cache_dir, threads=threads)
        for sample in samples:
            rows, run, cross_encoder_ms = run_model(
                spec, models[spec.model], sample, bm25[sample.strategy], cache_dir, encoder if index == 0 else None
            )
            result.rows.extend(rows)
            result.runs.append(run)
            if cross_encoder_ms is not None:
                result.cross_encoder_ms[sample.strategy] = cross_encoder_ms
    paths = [path for (path,) in session.execute(select(Document.raw_document_path))]
    result.corpus_chunks = corpus_chunk_counts(storage, paths, strategies, cache_dir)
    return result


def percent(values: np.ndarray) -> str:
    """Format a mean of 0/1 scores as a percentage.

    Args:
        values: Per-query scores.

    Returns:
        For example "71%".
    """
    return f"{100 * float(values.mean()):.0f}%"


def phrasing_mask(queries: Sequence[Query], phrasing: str) -> np.ndarray:
    """Select the queries of one phrasing.

    Args:
        queries: The queries.
        phrasing: `literal` or `paraphrase`.

    Returns:
        A boolean mask over the queries.
    """
    return np.array([query.phrasing == phrasing for query in queries])


def compare_to_production(values: np.ndarray, baseline: np.ndarray, clusters: Sequence[str]) -> str:
    """Format a configuration's mean difference from production with its interval resampled by filing.

    Args:
        values: The configuration's per-query scores.
        baseline: Production's per-query scores on the same queries.
        clusters: The filing of each query.

    Returns:
        For example "+17 pp (+1, +37) ✓"; the mark needs `MIN_CLUSTERS` filings and an interval excluding zero.
    """
    low, high = cluster_bootstrap(values - baseline, clusters)
    significant = len(set(clusters)) >= MIN_CLUSTERS and (low > 0 or high < 0)
    mark = " ✓" if significant else ""
    return f"{100 * float((values - baseline).mean()):+.0f} pp ({100 * low:+.0f}, {100 * high:+.0f}){mark}"


def quality_lines(result: BenchmarkResult, baseline: Row) -> list[str]:
    """Render the quality table of every strategy, each row compared with the production configuration.

    Args:
        result: The benchmark result.
        baseline: The production configuration's row.

    Returns:
        Markdown lines.
    """
    lines: list[str] = []
    for sample in result.samples:
        clusters = [query.filing for query in sample.queries]
        literal = phrasing_mask(sample.queries, "literal")
        lines += [
            f"### {sample.strategy}",
            "",
            f"| Configuration | Hit@{RETRIEVE_TOP_K} | Hit@{RERANK_TOP_K} | MRR | nDCG@{NDCG_K} "
            f"| Hit@{RERANK_TOP_K} literal | Hit@{RERANK_TOP_K} paraphrase "
            f"| Hit@{RETRIEVE_TOP_K} vs production (95% CI) | Hit@{RERANK_TOP_K} vs production (95% CI) |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in (row for row in result.rows if row.strategy == sample.strategy):
            recall, context = (
                ("production", "production")
                if row is baseline
                else (
                    compare_to_production(row.hit_at_recall, baseline.hit_at_recall, clusters),
                    compare_to_production(row.hit_at_context, baseline.hit_at_context, clusters),
                )
            )
            lines.append(
                f"| {row.config} | {percent(row.hit_at_recall)} | {percent(row.hit_at_context)} "
                f"| {row.reciprocal_ranks.mean():.3f} | {row.ndcg.mean():.3f} | {percent(row.hit_at_context[literal])} "
                f"| {percent(row.hit_at_context[~literal])} | {recall} | {context} |"
            )
        lines.append("")
    return lines


def render_report(result: BenchmarkResult) -> str:
    """Render the benchmark as a markdown report.

    Args:
        result: The benchmark result.

    Returns:
        The report text.
    """
    production = result.samples[0].strategy
    baseline = next(
        row for row in result.rows if row.strategy == production and row.config.endswith(PRODUCTION_RETRIEVER)
    )
    first = result.samples[0]
    relevant_counts = [len(query.relevant) for query in first.queries]
    table_share = np.mean([first.chunks[index].is_table for query in first.queries for index in query.relevant])
    unfiltered = [row for row in result.rows if row.unfiltered_hit is not None]
    return "\n".join(
        [
            "# Retrieval benchmark",
            "",
            "Scores retrievers on whether they surface a chunk that holds the answer, with relevance labels taken from "
            "the gold value rather than the query's wording. It also measures each model's speed and how much of each "
            "chunk its input limit cuts off. It recommends no configuration: weigh quality against speed below.",
            "",
            "## 1. Setup",
            "",
            f"- Filings: {len(result.filings)}, chosen evenly across the stored ones, every chunk of each kept.",
            f"- Queries: {len(first.queries)} ({len(first.queries) // 2} metric questions, each asked literally "
            "and as a paraphrase), shared by every strategy. Metrics whose value no chunk prints were dropped: "
            + ", ".join(f"{sample.dropped} under `{sample.strategy}`" for sample in result.samples)
            + ".",
            f"- Labels: a chunk is relevant when it prints the gold value from `financial_metrics` in units, thousands "
            f"or millions. Median {int(np.median(relevant_counts))} relevant chunks per query under `{production}`, "
            f"{100 * table_share:.0f}% of them tables.",
            f"- Production configuration: `{baseline.config}` on `{production}`, ranking within the query's own filing "
            f"as TableRAG does after its ticker, year and quarter filter. Hit@{RETRIEVE_TOP_K} is the recall ceiling "
            f"no reranker can exceed; Hit@{RERANK_TOP_K} is what the answering model sees.",
            f"- {result.threads} ONNX threads. ✓ marks a difference whose 95% interval, resampled by filing, "
            f"excludes zero; it needs at least {MIN_CLUSTERS} filings, since fewer clusters give no usable interval.",
            "",
            "## 2. Quality within the query's filing",
            "",
            *quality_lines(result, baseline),
            "## 3. Quality across all sampled filings",
            "",
            f"Dense search with no filter, as `naive_rag` runs it, scored by Hit@{NAIVE_RAG_TOP_K}. The real pool is "
            "every stored filing, not this sample, so these numbers are optimistic.",
            "",
            f"| Configuration | Strategy | Hit@{NAIVE_RAG_TOP_K} | Hit@{NAIVE_RAG_TOP_K} paraphrase |",
            "| --- | --- | --- | --- |",
            *(
                f"| {row.config} | {row.strategy} | {percent(row.unfiltered_hit)} "
                f"| {percent(row.unfiltered_hit[~phrasing_mask(first.queries, 'literal')])} |"
                for row in unfiltered
                if row.unfiltered_hit is not None
            ),
            "",
            "## 4. Input limit",
            "",
            "Real tokenizer counts. *Answers cut* is the share of answer-bearing chunks whose answer lies past the "
            "model's limit, so the vector never encodes it.",
            "",
            "| Model | Strategy | Max tokens | Chunks truncated | Tokens lost | Answers cut |",
            "| --- | --- | --- | --- | --- | --- |",
            *(
                f"| {run.label} | {run.strategy} | {run.max_length} | {100 * run.truncated_share:.1f}% "
                f"| {100 * run.tokens_lost_share:.1f}% | {100 * run.answers_cut_share:.1f}% |"
                for run in result.runs
            ),
            "",
            "## 5. Speed",
            "",
            "| Model | Strategy | Dimensions | Chunks/s | Tokens/s | Query ms | Hours for the corpus |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            *(
                f"| {run.label} | {run.strategy} | {run.dimensions} | {run.chunks / run.seconds:.1f} "
                f"| {run.tokens / run.seconds:.0f} | {run.query_ms:.1f} "
                f"| {result.corpus_chunks.get(run.strategy, 0) / (run.chunks / run.seconds) / 3600:.1f} |"
                for run in result.runs
            ),
            "",
            "Cross-encoder reranking of the top "
            f"{RETRIEVE_TOP_K}: "
            + ", ".join(f"{ms:.0f} ms per query under `{strategy}`" for strategy, ms in result.cross_encoder_ms.items())
            + ". Corpus size: "
            + ", ".join(f"{count:,} chunks under `{strategy}`" for strategy, count in result.corpus_chunks.items())
            + ".",
            "",
            "## 6. Limitations",
            "",
            "- A chunk that prints the value for another reason (a prior-period column, a footnote) counts as "
            "relevant, and a value the filing rounds differently from `financial_metrics` yields no label. Both "
            "errors affect every retriever alike.",
            "- Only metrics a filing prints are asked about, so this measures finding figures, not prose answers.",
            "- Ranking within one filing assumes TableRAG extracted the right ticker and period; a wrong filter is "
            "not measured here.",
            "- Literal questions share vocabulary with statement headings, which favours lexical matching; the "
            "paraphrase column shows the same questions without it.",
            f"- {len(result.filings)} filings: intervals are resampled by filing and are wide; small differences are "
            "within noise.",
            "- The cross-encoder reranks only the production model's candidates.",
            "",
        ]
    )
