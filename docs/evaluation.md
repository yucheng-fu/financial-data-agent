# Financial Data Agent - Evaluation

## 1. Two layers
Evaluation runs at two levels that answer different questions and cost different things. The retrieval benchmark scores retrievers in isolation, with no language model, on hundreds of labelled queries. The agent harness scores whole approaches end to end on Gemini, on a small question set, at 5 requests per minute. A retrieval result never needs the agent, and an agent result cannot isolate retrieval.

```mermaid
flowchart LR
    subgraph Retrieval["Retrieval benchmark (no LLM, CPU)"]
        metrics[("financial_metrics\ngold values")] --> labels["answer-bearing\nchunk labels"]
        filings[("stored filings")] --> chunks["chunks per strategy"]
        chunks --> labels
        labels --> retrievers["bm25 · dense · dense+bm25\nhybrid · dense+cross-encoder"]
        retrievers --> rreport["quality · input limit · speed"]
    end
    subgraph Agent["Agent harness (Gemini, 5 req/min)"]
        dataset[("dataset.jsonl\n43 questions")] --> arms["sql_only · naive_rag · tablerag"]
        arms --> scoring["numeric match · SQL match · judge"]
        scoring --> areport["correctness · tool use · cost"]
    end
```

## 2. Retrieval benchmark
Code in `evaluation/retrieval_benchmark.py`, run by the `benchmark-retrieval` command.

**Labels come from the answer, not the query.** A chunk is relevant when it prints the gold value from `financial_metrics`, at scale 1, 10³ or 10⁶, with thousands separators, as a whole number of at least four digits. This is the answer-bearing passage approach. The benchmark it replaced built each query from the same keywords that decided relevance, so any lexical matcher won by construction: BM25 scored hit@10 0.93 there and about 0.4 hit@20 on realistic questions.

**Queries.** Each printed metric of each sampled filing yields two questions with identical labels: a literal one ("What was Apple Inc.'s total assets for the quarter ended December 29, 2018?") and a paraphrase that avoids statement vocabulary ("What was everything Apple Inc. owned worth at the end of …?"). The gap between the two is the honest measure of lexical against semantic matching. Ratios and derived figures are never printed verbatim, so only nine metrics are asked about. Every strategy is scored on the same query set: a query is kept only if each strategy has an answer-bearing chunk for it.

**Retrievers.**

| Configuration | Mirrors |
| --- | --- |
| `bm25` | lexical baseline over `heading_path` and content |
| `dense` | cosine over the model's vectors |
| `dense+bm25` | production TableRAG: dense top 20 fused with BM25 over those 20 by reciprocal rank fusion |
| `hybrid` | lexical recall at stage 1: BM25 and dense over the whole filing, fused |
| `dense+cross-encoder` | the TableRAG paper: dense top 20 reranked by `ms-marco-MiniLM-L-6-v2` |

Two variants of the production model are scored too: a query instruction prefix, which production omits, and embedding the heading path with the chunk, which production omits although its BM25 reranker reads it.

**Scope.** Ranking within the query's own filing reproduces TableRAG after its ticker, year and quarter filter; Postgres runs that query as an exact search, as the benchmark does. Ranking across the whole sample stands in for unfiltered `naive_rag` and is optimistic, because production searches every stored filing.

**Metrics.** Hit@20 is the ceiling no reranker can exceed; Hit@3 is what the answering model sees; Hit@5 unfiltered matches `naive_rag`; MRR and nDCG@10 measure ranking. Per model and strategy it also reports, from the real tokenizer, the share of chunks truncated, of tokens lost and of answers that fall past the input limit, and embedding throughput with a projection over the whole corpus.

**Statistics.** Queries about one filing are correlated, so differences from production get a 95% interval resampled by filing, not by query. A difference is marked significant only with at least eight filings.

**Caches.** Vectors are cached by model and embedded text, and the scored result is saved, so a report can be rewritten without re-running. Both live in the gitignored `evals/results/retrieval-benchmark/cache/`.

## 3. Agent harness
Approaches are tool subsets of one chat graph (`evaluation/approaches.py`). Closed questions are scored by `numeric_match` against the gold value; broad questions by `sql_execution_match` and the judge; very broad questions by the judge against a rubric.

- An unanswered question, from an error or the step limit, counts as wrong. Only a result the judge cannot parse is left ungraded, and the report shows how many.
- Numbers are read with their sign, including accounting parentheses, and with `bn` and `mn` as scales.
- The judge runs at temperature 0. The agent runs at its production temperature, 0.7, because the harness evaluates what ships.
- `RunMeta.fingerprint` hashes every prompt and the iteration, top-k, recursion and temperature settings. A run resumes, and runs compare, only when fingerprints match.
- Questions name the period their figures cover ("the quarter ended September 28, 2019"), because `reporting_quarter` is the quarter a filing was filed in, not the period it reports.

## 4. Audit findings
Measured before this design; they motivate sections 2, 3 and 5.

- **Evaluation set.** All 43 questions are `source="sql"`; every gold value is a `financial_metrics` cell or an aggregate of one. No question needs filing text, so the set cannot show what retrieval adds. Gold depends on which filings were imported, and the very broad rubric compares two filing quarters the question never names.
- **Metrics.** `retrieval_hit_rate` credits `query_database` rows as citations, so it measures SQL style as much as retrieval. `tool_selection_correct` is undefined for `naive_rag` on 34 of 43 questions. With 43 questions, a difference under about 20 percentage points between two approaches is noise.
- **System design.** `tablerag` binds every `sql_only` tool plus `table_rag`, so comparing them measures adding a tool. `naive_rag` searches unfiltered while TableRAG filters by ticker, year and quarter, which confounds the two. The judge sees raw SQL rows for SQL arms but only answer strings for RAG arms. TableRAG runs 2 iterations, recalls 20 and reranks with BM25; the paper uses 5, 30 and a neural reranker.
- **Prompts.** The intermediate-answer prompt tells the model to prefer SQL results, and gold answers are SQL over the same table. Tool guides name the question shapes the dataset uses. Schema notes instruct tool calls inside prompts that have no tools. RAG arms get no unit guidance, though filing tables are in millions.
- **Gold values.** `financial_metrics` is filled by edgartools' documented accessors (`get_financial_metrics()`). In edgartools 5.43.0 they matched statement labels in presentation order and mis-extracted some filings: AMT's 2019 Q2 revenue was stored as $27.4M against $1,813.4M printed, and 120 of 400 rows store total liabilities equal to total assets. The project trusts the library's interface rather than maintaining its own extraction, and edgartools 6.5.0 returns AMT's figures correctly. The stored rows still hold the 5.43.0 values until `import --force` re-extracts them; until then SQL arms, which read the same table as the gold, are not penalised for those errors, while RAG arms that quote the filing can be.
- **Filing markdown.** edgartools 6.5.0 renders filings with less column padding than 5.43.0: AMT's 2019 Q2 10-Q is 26% shorter and chunks into 224 chunks instead of 283, with every figure intact. Stored filings keep the old rendering, so the corpus mixes both formats once new filings are imported.
- **Input limit.** bge-small reads 512 tokens. On `table_aware`, 19.6% of chunk tokens and 26.7% of table tokens are never embedded, and smaller strategies do not help because tables are never split.

## 5. Decided next steps
In order of what they unblock.

1. Text-sourced questions with chunk-level gold, so the agent harness can measure retrieval at all.
2. Judge evidence parity: RAG tools return their chunk text and SQL rows to the judge.
3. A filtered `naive_rag` baseline and a `tablerag`-only arm, to remove the two confounds above.
4. TableRAG fidelity: `max_iterations` on `Experiment`, recall 30, and the reranker the retrieval benchmark favours.
5. Pace the runner to 5 requests per minute, honouring the provider's retry delay.
6. Redesign `tool_selection_correct` and `retrieval_hit_rate`, the latter to stop crediting SQL rows.
7. Repeat runs to cut judge and sampling noise, which matters at 43 questions.
8. Remove the prompt biases listed in section 4.
