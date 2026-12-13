# Embedding model benchmark

## 1. Setup

- Sample: 24 filings (one per ticker, the latest stored), 2400 chunks (`table_aware`, at most 100 per filing), 71 queries.
- Machine: 8 logical CPUs, 4 ONNX threads, batch size 16.
- Search: cosine similarity over the chunks of the filing the query targets, mirroring production, which filters on ticker, reporting year and quarter before the nearest-neighbour ordering. The `(no filters)` columns rank the same query against all sampled chunks instead, the `naive_rag` case the product does not run. The BM25 row ranks lexically with no embedding model, as the floor the dense models must clear; every other column and the decision use the filtered ranking.
- Projection: hours to embed 131,728 chunks, the estimated `table_aware` size of the corpus.
- Queries name the company and a topic. A hit means a relevant chunk is in the top 10: an income statement, balance sheet or cash flow table, or a chunk under a risk factors heading.

## 2. Results

| Model | Layers | Max tokens | Chunks/s | Hours for corpus | Hit@1 | Hit@10 | MRR | Top-10 overlap with baseline | Hit@1 (no filters) | Hit@10 (no filters) | MRR (no filters) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bge-small-en-v1.5 | 12 | 512 | 5.9 | 6.2 | 0.04 | 0.18 (13/71) | 0.112 | 1.00 | 0.04 | 0.13 | 0.073 |
| bge-small-en-v1.5 (256 tokens) | 12 | 256 | 14.5 | 2.5 | 0.03 | 0.20 (14/71) | 0.101 | 0.90 | 0.03 | 0.13 | 0.062 |
| snowflake-arctic-embed-xs | 6 | 512 | 12.8 | 2.9 | 0.08 | 0.21 (15/71) | 0.156 | 0.54 | 0.07 | 0.15 | 0.102 |
| snowflake-arctic-embed-s | 12 | 512 | 7.1 | 5.2 | 0.08 | 0.21 (15/71) | 0.150 | 0.64 | 0.07 | 0.15 | 0.103 |
| all-MiniLM-L6-v2 | 6 | 256 | 38.7 | 0.9 | 0.03 | 0.21 (15/71) | 0.101 | 0.56 | 0.01 | 0.11 | 0.051 |
| BM25 (no embeddings) | 0 | 0 | 208.4 | 0.2 | 0.51 | 0.93 (66/71) | 0.647 | 0.27 | 0.07 | 0.39 | 0.178 |

Hit@10 by query topic:

| Model | income_statement | balance_sheet | cash_flow | risk_factors |
| --- | --- | --- | --- | --- |
| bge-small-en-v1.5 | 2/17 | 2/21 | 1/17 | 8/16 |
| bge-small-en-v1.5 (256 tokens) | 2/17 | 4/21 | 1/17 | 7/16 |
| snowflake-arctic-embed-xs | 2/17 | 0/21 | 0/17 | 13/16 |
| snowflake-arctic-embed-s | 3/17 | 2/21 | 0/17 | 10/16 |
| all-MiniLM-L6-v2 | 2/17 | 3/21 | 1/17 | 9/16 |
| BM25 (no embeddings) | 12/17 | 21/21 | 17/17 | 16/16 |

## 3. Decision

Rule, fixed before the run: switch only if a model is at least 1.8x faster than the baseline and its hit@10 is at most 0.03 below the baseline's.

- bge-small-en-v1.5 (256 tokens): 2.44x speed, hit@10 change +0.014: passes.
- snowflake-arctic-embed-xs: 2.15x speed, hit@10 change +0.028: passes.
- snowflake-arctic-embed-s: 1.19x speed, hit@10 change +0.028: fails.
- all-MiniLM-L6-v2: 6.51x speed, hit@10 change +0.028: passes.

Recommendation: switch to all-MiniLM-L6-v2; the corpus would embed in about 0.9 hours.

Lexical floor: BM25 (no embeddings) scores hit@10 0.93 against 0.21 for the best embedding model (snowflake-arctic-embed-xs): no embedding model clears the lexical floor.

## 4. Limitations

- About 71 queries: differences of a few points are within noise.
- Relevance labels are keyword heuristics, not human judgements, and the filtered ranking holds one filing, so the test checks finding the right table, not the right company or quarter.
- The dense rows derive the filtered ranking by dropping the other filings' chunks from the pooled score order, which is identical to searching the filing alone; the BM25 row is rescored per filing, because its inverse document frequencies are corpus-wide.
- `is_cash_flow` keys on the heading, so 10 of 24 sampled filings whose conversion lost or misattributed it yield no cash flow query at all; the topic is scored on the filings that keep it.
- `is_income_statement` still matches significant-item, segment and FX tables, which inflates its row.
- BM25's chunks/s is scoring, not embedding, and it re-tokenises the sample once per query: the speed columns of that row are not comparable with the embedding rows.
- The Snowflake models get their recommended query prefix; the production embedder adds no prefix, so adopting one of them also means adding it to `embed_query`.
- Vectors of different models must never be mixed in `document_chunks`: switching needs a re-embed.
