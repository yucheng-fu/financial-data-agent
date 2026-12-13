# Embedding model benchmark

## 1. Setup

- Sample: 24 filings (one per ticker, the latest stored), 2400 chunks (`table_aware`, at most 100 per filing), 50 queries.
- Machine: 8 logical CPUs, 4 ONNX threads, batch size 16.
- Search: cosine similarity over all sampled chunks, no filters (the `naive_rag` case).
- Projection: hours to embed 84,000 chunks, the estimated `table_aware` size of the corpus.
- Queries name the company and a topic. A hit means a relevant chunk of the right filing is in the top 10: an income statement, balance sheet or cash flow table, or a chunk under a risk factors heading.

## 2. Results

| Model | Layers | Max tokens | Chunks/s | Hours for corpus | Hit@1 | Hit@10 | MRR | Top-10 overlap with baseline |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bge-small-en-v1.5 | 12 | 512 | 5.8 | 4.0 | 0.06 | 0.16 (8/50) | 0.092 | 1.00 |
| bge-small-en-v1.5 (256 tokens) | 12 | 256 | 13.0 | 1.8 | 0.02 | 0.16 (8/50) | 0.060 | 0.80 |
| snowflake-arctic-embed-xs | 6 | 512 | 12.7 | 1.8 | 0.10 | 0.26 (13/50) | 0.152 | 0.27 |
| snowflake-arctic-embed-s | 12 | 512 | 6.2 | 3.8 | 0.10 | 0.26 (13/50) | 0.164 | 0.44 |
| all-MiniLM-L6-v2 | 6 | 256 | 29.4 | 0.8 | 0.02 | 0.18 (9/50) | 0.086 | 0.34 |

Hit@10 by query topic:

| Model | income_statement | balance_sheet | cash_flow | risk_factors |
| --- | --- | --- | --- | --- |
| bge-small-en-v1.5 | 2/16 | 1/8 | 0/10 | 5/16 |
| bge-small-en-v1.5 (256 tokens) | 2/16 | 1/8 | 0/10 | 5/16 |
| snowflake-arctic-embed-xs | 2/16 | 0/8 | 0/10 | 11/16 |
| snowflake-arctic-embed-s | 3/16 | 1/8 | 0/10 | 9/16 |
| all-MiniLM-L6-v2 | 1/16 | 1/8 | 0/10 | 7/16 |

## 3. Decision

Rule, fixed before the run: switch only if a model is at least 1.8x faster than the baseline and its hit@10 is at most 0.03 below the baseline's.

- bge-small-en-v1.5 (256 tokens): 2.23x speed, hit@10 change -0.000: passes.
- snowflake-arctic-embed-xs: 2.17x speed, hit@10 change +0.100: passes.
- snowflake-arctic-embed-s: 1.05x speed, hit@10 change +0.100: fails.
- all-MiniLM-L6-v2: 5.03x speed, hit@10 change +0.020: passes.

Recommendation: switch to all-MiniLM-L6-v2; the corpus would embed in about 0.8 hours.

## 4. Limitations

- About 50 queries: differences of a few points are within noise.
- Relevance labels are keyword heuristics, not human judgements, and each filing is in the index once, so the test checks finding the right company's statement, not the right quarter.
- The Snowflake models get their recommended query prefix; the production embedder adds no prefix, so adopting one of them also means adding it to `embed_query`.
- Vectors of different models must never be mixed in `document_chunks`: switching needs a re-embed.
