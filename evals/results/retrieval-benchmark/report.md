# Retrieval benchmark

Scores retrievers on whether they surface a chunk that holds the answer, with relevance labels taken from the gold value rather than the query's wording. It also measures each model's speed and how much of each chunk its input limit cuts off. It recommends no configuration: weigh quality against speed below.

## 1. Setup

- Filings: 12, chosen evenly across the stored ones, every chunk of each kept.
- Queries: 166 (83 metric questions, each asked literally and as a paraphrase), shared by every strategy. Metrics whose value no chunk prints were dropped: 19 under `table_aware`.
- Labels: a chunk is relevant when it prints the gold value from `financial_metrics` in units, thousands or millions. Median 2 relevant chunks per query under `table_aware`, 96% of them tables.
- Production configuration: `bge-small-en-v1.5 · dense+bm25` on `table_aware`, ranking within the query's own filing as TableRAG does after its ticker, year and quarter filter. Hit@20 is the recall ceiling no reranker can exceed; Hit@3 is what the answering model sees.
- 8 ONNX threads. ✓ marks a difference whose 95% interval, resampled by filing, excludes zero; it needs at least 8 filings, since fewer clusters give no usable interval.

## 2. Quality within the query's filing

### table_aware

| Configuration | Hit@20 | Hit@3 | MRR | nDCG@10 | Hit@3 literal | Hit@3 paraphrase | Hit@20 vs production (95% CI) | Hit@3 vs production (95% CI) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bm25 | 25% | 11% | 0.090 | 0.059 | 16% | 6% | -1 pp (-11, +10) | +3 pp (-2, +8) |
| bge-small-en-v1.5 · dense | 25% | 5% | 0.066 | 0.028 | 6% | 5% | +0 pp (+0, +0) | -2 pp (-9, +3) |
| bge-small-en-v1.5 · dense+bm25 | 25% | 8% | 0.067 | 0.038 | 8% | 7% | production | production |
| bge-small-en-v1.5 · hybrid | 31% | 9% | 0.104 | 0.051 | 12% | 6% | +5 pp (-2, +14) | +1 pp (-1, +3) |
| bge-small-en-v1.5 · dense+cross-encoder | 25% | 11% | 0.094 | 0.051 | 13% | 8% | +0 pp (+0, +0) | +3 pp (+1, +5) ✓ |
| bge-small-en-v1.5 + query instruction · dense | 25% | 5% | 0.069 | 0.032 | 6% | 4% | +0 pp (-5, +5) | -3 pp (-8, +2) |
| bge-small-en-v1.5 + query instruction · dense+bm25 | 25% | 8% | 0.078 | 0.041 | 10% | 7% | +0 pp (-5, +5) | +1 pp (-3, +3) |
| bge-small-en-v1.5 + query instruction · hybrid | 29% | 9% | 0.109 | 0.055 | 12% | 6% | +4 pp (-3, +12) | +1 pp (-1, +4) |
| bge-small-en-v1.5 + headings · dense | 42% | 13% | 0.132 | 0.080 | 16% | 11% | +17 pp (+1, +37) ✓ | +5 pp (-2, +14) |
| bge-small-en-v1.5 + headings · dense+bm25 | 42% | 13% | 0.101 | 0.072 | 14% | 12% | +17 pp (+1, +37) ✓ | +5 pp (-1, +16) |
| bge-small-en-v1.5 + headings · hybrid | 40% | 10% | 0.099 | 0.054 | 13% | 6% | +15 pp (+4, +28) ✓ | +2 pp (-1, +6) |
| snowflake-arctic-embed-xs · dense | 19% | 2% | 0.043 | 0.023 | 5% | 0% | -7 pp (-16, +3) | -5 pp (-12, +0) |
| snowflake-arctic-embed-xs · dense+bm25 | 19% | 4% | 0.033 | 0.024 | 5% | 2% | -7 pp (-16, +3) | -4 pp (-10, +1) |
| snowflake-arctic-embed-xs · hybrid | 22% | 5% | 0.065 | 0.033 | 7% | 4% | -4 pp (-13, +6) | -2 pp (-6, +1) |
| all-MiniLM-L6-v2 · dense | 20% | 2% | 0.039 | 0.018 | 5% | 0% | -5 pp (-14, +5) | -5 pp (-12, +0) |
| all-MiniLM-L6-v2 · dense+bm25 | 20% | 4% | 0.039 | 0.024 | 6% | 1% | -5 pp (-14, +5) | -4 pp (-10, +0) |
| all-MiniLM-L6-v2 · hybrid | 22% | 4% | 0.057 | 0.031 | 6% | 1% | -3 pp (-14, +7) | -4 pp (-9, +0) |

## 3. Quality across all sampled filings

Dense search with no filter, as `naive_rag` runs it, scored by Hit@5. The real pool is every stored filing, not this sample, so these numbers are optimistic.

| Configuration | Strategy | Hit@5 | Hit@5 paraphrase |
| --- | --- | --- | --- |
| bge-small-en-v1.5 · dense | table_aware | 8% | 7% |
| bge-small-en-v1.5 + query instruction · dense | table_aware | 8% | 7% |
| bge-small-en-v1.5 + headings · dense | table_aware | 21% | 20% |
| snowflake-arctic-embed-xs · dense | table_aware | 5% | 4% |
| all-MiniLM-L6-v2 · dense | table_aware | 4% | 2% |

## 4. Input limit

Real tokenizer counts. *Answers cut* is the share of answer-bearing chunks whose answer lies past the model's limit, so the vector never encodes it.

| Model | Strategy | Max tokens | Chunks truncated | Tokens lost | Answers cut |
| --- | --- | --- | --- | --- | --- |
| bge-small-en-v1.5 | table_aware | 512 | 20.6% | 23.2% | 28.3% |
| bge-small-en-v1.5 + query instruction | table_aware | 512 | 20.6% | 23.2% | 28.3% |
| bge-small-en-v1.5 + headings | table_aware | 512 | 24.3% | 26.3% | 28.3% |
| snowflake-arctic-embed-xs | table_aware | 512 | 20.6% | 23.2% | 28.3% |
| all-MiniLM-L6-v2 | table_aware | 256 | 38.4% | 48.2% | 60.9% |

## 5. Speed

| Model | Strategy | Dimensions | Chunks/s | Tokens/s | Query ms | Hours for the corpus |
| --- | --- | --- | --- | --- | --- | --- |
| bge-small-en-v1.5 | table_aware | 384 | 5.2 | 2685 | 11.5 | 7.0 |
| bge-small-en-v1.5 + query instruction | table_aware | 384 | 5.2 | 2685 | 10.9 | 7.0 |
| bge-small-en-v1.5 + headings | table_aware | 384 | 6.3 | 3202 | 10.8 | 5.9 |
| snowflake-arctic-embed-xs | table_aware | 384 | 12.9 | 6630 | 5.2 | 2.8 |
| all-MiniLM-L6-v2 | table_aware | 384 | 23.6 | 6042 | 5.4 | 1.6 |

Cross-encoder reranking of the top 20: 1724 ms per query under `table_aware`. Corpus size: 131,728 chunks under `table_aware`.

## 6. Limitations

- A chunk that prints the value for another reason (a prior-period column, a footnote) counts as relevant, and a value the filing rounds differently from `financial_metrics` yields no label. Both errors affect every retriever alike.
- Only metrics a filing prints are asked about, so this measures finding figures, not prose answers.
- Ranking within one filing assumes TableRAG extracted the right ticker and period; a wrong filter is not measured here.
- Literal questions share vocabulary with statement headings, which favours lexical matching; the paraphrase column shows the same questions without it.
- 12 filings: intervals are resampled by filing and are wide; small differences are within noise.
- The cross-encoder reranks only the production model's candidates.
