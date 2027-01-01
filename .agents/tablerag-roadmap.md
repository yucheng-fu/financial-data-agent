# TableRAG Implementation Roadmap

Build order and settled design decisions for the agent layer described in `docs/architecture.md`, adapted from TableRAG (arXiv 2506.10380, `papers/TableRAG.pdf`).

This is a working document, not a design document. It records *what is left to do and why the decisions went the way they did*, so that each phase can be picked up independently without re-deriving the reasoning. Once a phase lands, its rationale moves into `docs/agent.md` and its entry here is reduced to a line.

## 1. How the design differs from the paper

TableRAG has an offline database-construction phase and an online four-step iterative reasoning loop: context-sensitive query decomposition, text retrieval, selective SQL execution, and compositional intermediate answer generation. Four deliberate deviations:

1. **No table-schema extraction, and no chunk→schema mapping.** The paper derives a relational schema per document because it cannot know what tables exist. Here the schema is fixed and permanent — `financial_metrics` joined to `documents` and `companies` — and fits in a prompt. The paper's mapping `f: chunk → S(D)` collapses into chunk metadata carrying `(ticker, year, quarter)`, which supplies the SQL tool's **filters** rather than its schema.
2. **An SEC acquisition tool the paper has no equivalent for.** TableRAG assumes a closed corpus. Here a question can discover its data is missing, fetch the filing, ingest it, and retry — a write path into the store at query time (see deviation 4 for where that decision sits).
3. **Query decomposition and retry are kept in full.** This is the part of the paper that earns its keep for questions like "compare AAPL and MSFT operating margin over three years", which a single routing decision cannot serve.
4. **Acquisition lives in the chat agent, not in the TableRAG loop.** TableRAG runs as a LangGraph subgraph behind the `table_rag` tool, and a chat graph above it decides when to call `acquire_filing`. When retrieval and SQL both come back empty for a `(ticker, year, quarter)`, the subgraph reports the gap; the chat agent acquires and retries. This deletes the per-subquery `acquired` latch — the global acquisition budget becomes a counter in chat state, checked by the tool wrapper.

Consequently `route_sql` replaces the paper's "are there table chunks in the top-N?" test with the equivalent for a fixed schema: run SQL if any reranked chunk has `is_table = true`, **or** the subquery names a metric in `METRIC_FIELDS`.

## 2. Settled decisions

| Decision | Choice | Reason |
| --- | --- | --- |
| Vector store | Own `DocumentChunk` model and a hand-written migration | `docs/database.md` makes `migrations/versions/` the single source of truth. `langchain-postgres` creates its own tables outside Alembic and filters through a JSONB blob instead of real columns and foreign keys |
| Embedding backend | `fastembed` running `BAAI/bge-small-en-v1.5` on onnxruntime, in process, as a core dependency | Free, no API key, no rate limit, ~150MB added to the image. The same weights serve the offline import and online queries, so corpus and query vectors cannot drift apart. Deliberately not sentence-transformers, which pulls in torch. One backend means no provider registry and no optional extras |
| Embedding dimension | Fixed at 384 in the DDL; model name configurable | pgvector needs a literal dimension for HNSW to be creatable at all, and a migration that reads `os.getenv` at apply time is schema drift by construction. Raising it later is a migration plus a full re-embed, and the eval harness should be what decides it |
| Index | HNSW, `vector_cosine_ops` | IVFFlat's lists are k-means centroids over current contents, so building it on an empty table yields a degenerate index that must be rebuilt after ingestion. HNSW is correct on an empty table and stays correct as the acquisition tool appends |
| Chat backend | Gemini API free tier through `langchain-google-genai`, behind the langchain-core `BaseChatModel` seam; the model (`gemini-3.5-flash-lite`, `gemini-3-flash`) is the eval axis | Free tier only. `gemini-2.5-flash-lite` is retired. 3 Flash: 5 RPM, 250K TPM, **20 RPD** (AI Studio, 2026-10-03); record 3.5 Flash-Lite's limits once checked. Requests per day are the binding limit, so every design choice minimises model calls per question; tokens are comparatively plentiful. Free-tier content is used to improve Google's products. `BaseChatModel` is what LangGraph's `bind_tools` needs, and the provider must support tool calling. No Azure AI Foundry or Azure OpenAI: neither is free |
| Deployment split | Embeddings in process everywhere; a hosted API for the chat model only | A 33M-parameter embedding model fits the Container App's 0.5 CPU / 1Gi profile. A 7–8B chat model does not, at any Consumption size, and generates autoregressively over five-plus calls per question — that is the part that has to be hosted |
| Orchestration | LangGraph: a chat graph (`MessagesState`, `agent` ↔ `ToolNode`) over a TableRAG subgraph | Reverses the earlier hand-rolled dispatch loop. The chat layer needs tool calling, multi-turn history and a step bound, which `bind_tools`, `ToolNode`, `tools_condition` and `recursion_limit` provide directly; re-implementing them on top of the TableRAG loop would be the larger codebase. Nodes stay module-level callables because AGENTS.md forbids nested functions |
| Tool location | `api/tools/`, thin wrappers over services, like `api/v1` routes | Tools are an API surface (in-process and MCP), so they sit beside the routes and keep `agent/` free of `api/` imports. Services stay the only home of business logic |
| Conversation state | Stateless; the client sends history | The demo is a public GitHub Pages site with no login, so a stored conversation resumes nothing and would only add tables, RLS and retained user messages. Each request carries the prior turns as `{role, content}` pairs — user messages and final answers only, no tool calls, keeping replayed context bounded. No conversation tables and no LangGraph checkpointer |
| Reranking | BM25 + reciprocal rank fusion with the vector ranking, a plain function; no `Reranker` Protocol | LLM listwise reranking costs one extra model call per subquery, spending the 20 RPD that bounds the whole design. The paper's BGE cross-encoder needs torch. fastembed's ONNX cross-encoders are the upgrade path if the eval shows BM25 is too weak |
| MCP | Built: `FastMCP` with `stateless_http=True`, mounted at `/mcp` in `api/main.py`, same image and Container App | The same `api/tools` functions are registered on the MCP server and bound in process via `StructuredTool.from_function`, so the app's own agent takes no MCP hop. Tools wrap **services**, not the app's own HTTP routes. A separate MCP Container App was rejected: a second deployment, a network hop and inter-app auth, with no scaling benefit at `max_replicas = 1` |
| Demo front end | GitHub Pages | A static CDN never sleeps, so the portfolio link is always instant, and it adds no platform the project does not already use. A Gradio Space sleeps; a model-hosting Space sleeps *and* is CPU-only |

### The provider seam

No module in `agent/`, `services/` or `evaluation/` may import a provider package. They accept the `Embedder` Protocol and a langchain-core `BaseChatModel`, and nothing more.

- **`Embedder`** lives in `ingestion/embeddings.py` and is implemented once, by `OnnxEmbedder`. Two methods, `embed_documents` and `embed_query`.
- **`BaseChatModel`** replaces the planned `TextGenerator` Protocol. `ingestion/llm.py` `build_chat_model()` constructs `ChatGoogleGenerativeAI` from `LLM_MODEL` (the key comes from `GOOGLE_API_KEY`), importing `langchain-google-genai` inside the function — the pattern `build_data_storage()` already uses for the Azure SDK. Construction belongs in `ingestion/`, which AGENTS.md defines as "External I/O only". There is no `LLM_PROVIDER` while there is one provider.
- **Structured output is parsed, not delegated.** The TableRAG decompose contract is plain JSON, and `agent/parsing.py` extracts it from a fenced or bare response. Providers that can constrain decoding should, but the parser must not assume it. The chat graph uses native tool calling, so the provider must support it.
- **`LLM_MODEL` and `EMBEDDING_MODEL` use `require_env` with no default.** For a project whose point is benchmarking, silently defaulting to some model is worse than a `RuntimeError`.
- **Treat an embedding model change as a re-embed.** The same model at different quantizations produces different vectors, so embedding the corpus with one and querying with another silently degrades retrieval — nothing errors, results just get worse. Running the same in-process model on both sides avoids this entirely, which is the main reason it is not configurable per environment.

### Deployment note for the embedding model

`fastembed` downloads the model to a cache directory on first use, defaulting to a temporary directory. That is fine locally but wrong in a container, which would re-download on every cold start and take a network dependency at startup. Phase 14 should bake the model into the image at build time and set `EMBEDDING_CACHE_DIR` to that path.

## 3. Traps in the existing code

Each turns an obvious implementation into a wrong one. Verified by inspection.

1. **`raw_document_path` is not a portable storage key.** `LocalDataStorage.save_text` returns an absolute path (`storage.py:84`); `AzureBlobDataStorage` returns the bare blob name (`storage.py:148`). Reading it back through `read_text()` works in one environment and breaks in the other. Re-derive with `filing_blob_name(company.ticker, document.year, document.quarter)`, deterministic because `FilingImportService` passes the same triple to both `fetch_filing` and the `Document`.
2. **`Company.CIK` is a quoted, case-sensitive Postgres column** (`"CIK" VARCHAR(255)`). NL2SQL emitting `SELECT cik FROM companies` fails. The schema prompt must show it quoted, and a test must assert the quoting survives prompt edits.
3. **A 10-K and a 10-Q share a reporting quarter.** `documents.reporting_*` is when the filing was reported and `documents.period_type` says whether it covers a quarter or a full year. Without an explicit instruction the model sums annual and quarterly rows. The schema prompt states the difference, and for a quarter slot that holds only a 10-K it tells the model to answer with the 10-K and the latest earlier 10-Q, and for change or fiscal Q4 questions to call `get_fourth_quarter` (`services/fourth_quarter.py`), which derives Q4 as the 10-K minus the three 10-Qs; see [docs/database.md](../docs/database.md) section 8.
4. **The autouse `stub_db_session` fixture in `tests/conftest.py` replaces `get_session` with `MagicMock(spec=Session)`.** A MagicMock returns Mock objects from `session.execute(...)`, so an agent route test would pass while asserting nothing. Agent route tests must override it with a real SQLite session.
5. **Both graphs need a hard step bound, and acquisition needs its own budget.** A routing bug can cycle between nodes, and a model can keep calling `acquire_filing`. Pass `recursion_limit` on every invoke of the chat graph and the TableRAG subgraph, derived from the configured bounds, so a run raises rather than spins. The per-request acquisition counter lives in chat state and the `acquire_filing` wrapper refuses once it is spent — `recursion_limit` alone would allow several SEC round-trips before tripping.
6. **`alembic revision --autogenerate` produces a broken migration for `Vector` columns** — it emits the type without the import, never emits `CREATE EXTENSION`, and on later autogenerates tries to drop the HNSW index it cannot model. Write vector migrations by hand and add an `include_object` hook to `migrations/env.py`.
7. **A mounted FastMCP app needs its session manager running.** Mounting `mcp.streamable_http_app()` in `api/main.py` is not enough: the FastAPI `lifespan` must enter `mcp.session_manager.run()`, or the first `/mcp` request fails. `TestClient` only runs the lifespan when used as a context manager, so the MCP test must use `with TestClient(app) as client`.
8. **Model-generated SQL must not run as the main user.** A read-only transaction blocks writes but not reads, so the model could read every table, including any added later. It runs as the `llm_reader` role instead, with `SELECT` on `companies`, `documents` and `financial_metrics` only — a separate login, hence a separate small engine. `SET LOCAL ROLE` on the main connection was rejected: a query can switch back from inside a `SELECT`.
9. **`/mcp` is on public ingress.** The Container App exposes one ingress, so mounting `/mcp` publishes every tool — including `acquire_filing`, a write path into blob storage and Supabase. Require a bearer token matching `MCP_API_KEY` before the mount ships, and test that a request without it is rejected.

## 4. Phases

Each phase leaves the repo green under `uv run ruff check . && uv run ruff format --check . && uv run pyrefly check && uv run pytest`, and each is independently mergeable.

| # | Phase | Status | Adds dependencies |
| --- | --- | --- | --- |
| 1 | Storage read path | done | no |
| 2 | Chunk schema and migration | done | no |
| 3 | Table-aware markdown chunking | done | `langchain-text-splitters` |
| 4 | Chunk import service and route | done | `fastembed` |
| 5 | Read-only SQL execution | done | no |
| 6 | Chat-to-SQL slice (PoC) | done | `langgraph`, `langchain-google-genai` |
| 7 | TableRAG scaffolding | done | no |
| 8 | TableRAG nodes and subgraph | done | no |
| 9 | Tools and MCP mount | tools done, MCP mount pending | `mcp` |
| 10 | Conversation store | dropped | no |
| 11 | TableRAG tool in chat | done | no |
| 12 | Evaluation harness (12a–12d) | code done; dataset and first runs pending | no |
| 13 | Client-sent history | not started | no |
| 14 | Deployed inference and front end | not started | no |
| 15 | Documentation | not started | no |

Phases 1–8 and 11 are done. Phases 9 (MCP mount only) and 12–15 follow.

### Phase 5 — Read-only SQL execution

Done. Migration `4f1a9c3e7b2d` creates the `llm_reader` role (trap 8); `get_llm_reader_engine()` in `db/database.py` logs in as it from `LLM_READER_DATABASE_URL`; `services/sql_query.py` `execute_llm_sql` runs the SQL with `SET LOCAL statement_timeout`, `fetchmany(row_limit + 1)` and `finally: session.rollback()`. No regex guard: the role's grants are the enforcement, and Postgres' `permission denied` is the error the model sees. The permission tests in `tests/test_sql_query.py` need a reachable `LLM_READER_DATABASE_URL` and skip without one, including in CI.

Known gap: the SQL is sent without parameters, so psycopg allows several statements, and `SET statement_timeout = 0; SELECT pg_sleep(...)` overrides the timeout. The pool is capped at two connections, so the damage is bounded; close it in Phase 14 before the endpoint goes public.

### Phase 6 — Chat-to-SQL slice (PoC)

Done. The thinnest path from a chat message to a database row, built before TableRAG so the end-to-end tunnel is proven first. `POST /api/v1/chat` (`{message}` → `{answer, steps}`, stateless) calls `services/chat.py` `answer_question`, which runs `agent/chat_graph.py` — `agent` ↔ `ToolNode` with `tools_condition`, the agent node a `functools.partial` over the module-level `call_model`, invoked with `recursion_limit` (trap 5). The single tool, `api/tools/query_database.py`, runs `execute_llm_sql` as `llm_reader`, caps output at `CHAT_SQL_ROW_LIMIT = 50` rows and returns database errors as text so the model can correct itself. `agent/schema.py` `build_schema_prompt()` compiles the granted tables' DDL from the models with the postgres dialect — so `"CIK"` comes out quoted (trap 2) — and appends the reporting-period and `period_type` rules (trap 3). Tools are injected by the route, since services may not import `api/`. `create_react_agent` was not used: it is deprecated in favour of `langchain`, which §5 forbids. Gemini 429s are not mapped to an HTTP status yet; that needs care in Phase 14 because importing the provider SDK in a route breaks the seam.

### Phase 7 — TableRAG scaffolding

Done. `agent/tablerag/{constants,errors,state,parsing,rerank,routing}.py` and `services/chunk_retrieval.py`, all pure or thin. `build_search_statement` in `db/repositories/document_chunk.py` orders by the `<=>` operator (tested on the compiled SQL) and `search_similar` returns `RetrievedChunk` read models. `rerank.py` is stdlib BM25 plus reciprocal rank fusion with the vector order. `route_sql` runs SQL only when the model wrote some **and** a reranked chunk is a table or the subquery names a metric.

### Phase 8 — TableRAG nodes and subgraph

Done. `agent/tablerag/prompts.py` (Appendix G, adapted), `nodes/{decompose,retrieve,rerank,sql,intermediate_answer}.py` bound with `functools.partial`, and `graph.py` `build_tablerag_graph(session, reader_session, chat_model, embedder)` plus `recursion_limit_for(max_iterations)` = `5 * max_iterations + 2`. Deviations from the original plan:

- **Decompose writes the SQL.** The paper's NL2SQL is a separate call per subquery; folding it into decompose keeps a question at five calls. The contract is `{"action": "subquery", "subquery", "tickers", "years", "quarters", "sql": "..." | null}` or `{"action": "answer", "answer": "..."}`.
- **No `finalize` node.** `citations` and `missing` use a dedup `union` reducer and the answer comes from the last decompose, so `decompose` routes to `END`. A subquery returned past `max_iterations` ends the graph with `answer=None` — Phase 12's `terminated_at_max`.
- **Two sessions.** Chunks are searched on the main session (not granted to `llm_reader`); SQL runs on the reader session (trap 8).
- **`missing`** is every fully named `(ticker, year, quarter)` absent from the retrieved candidates when SQL returned no rows. It only checks the top `RETRIEVE_TOP_K` candidates (marked `ponytail:` in `intermediate_answer.py`).

Phase 9's `table_rag` wrapper must catch `GraphRecursionError` and `DecompositionParseError`, and pass `recursion_limit_for` on every invoke.

### Phase 9 — Tools and MCP mount

The three tools are done (built with Phase 11): `api/tools/{table_rag,list_available_filings,acquire_filing}.py`. `acquire_filing` is a bound method of a per-request `FilingAcquirer`, which holds the budget (`CHAT_ACQUISITION_LIMIT`); `table_rag` takes only `question`, since decompose already extracts tickers, years and quarters. Still to do: `mcp_server.py`, the `/mcp` mount with its lifespan and the `MCP_API_KEY` check, and their tests.

`api/tools/` with one module per tool, each a thin wrapper that calls services and translates service exceptions into tool errors. `query_database` exists from Phase 6; add:

- `table_rag(question, tickers?, years?, quarters?)` — builds and invokes the TableRAG subgraph; returns answer, citations, `steps` and `missing`.
- `list_available_filings(ticker?)` — a new read on `DocumentRepository` returning `(ticker, year, quarter)` with chunk counts, so the agent knows coverage before answering.
- `acquire_filing(ticker, year, quarter)` — runs `FilingImportService`, `FinancialMetricsImportService` and `DocumentChunkImportService` in order. When the filing is already stored but has no chunks, it only re-chunks from the blob. Checks the acquisition budget (trap 5).

`api/tools/mcp_server.py` registers the same functions, including `query_database`, on a `FastMCP` server with `stateless_http=True`; `api/main.py` mounts `streamable_http_app()` at `/mcp` and runs the session manager in `lifespan` (trap 7), behind the `MCP_API_KEY` bearer check (trap 9). Over MCP each call opens its own session from `get_session_factory()`; in process the chat graph passes the request's session.

Tests call each tool function directly with fakes patched on the service modules, plus one `/mcp` test for the lifespan and one for the missing-token rejection.

### Phase 10 — Conversation store

Dropped: the demo has no login, so history lives in the browser (see Phase 13).

### Phase 11 — TableRAG tool in chat

Done. `POST /api/v1/chat` passes `query_database`, `table_rag`, `list_available_filings` and `FilingAcquirer().acquire_filing` to the chat graph and returns `{answer, citations, steps, usage}`; `ChatStepResponse.result` is now the tool's raw JSON object, and `citations` are collected from the `table_rag` steps plus any `query_database` row that selects the filing columns (`ticker`, `reporting_year`, `reporting_quarter`, `period_type`; `accession_number` is kept when selected; the prompt asks for them, so it is best-effort). The system prompt tells the model to call `table_rag` once per question and to acquire only after a result reports a missing filing. `DocumentRepository.list_coverage` backs `list_available_filings`. The concurrency ceiling (a 30–120s run holds one of anyio's 40 threadpool workers against `max_replicas = 1`; the later answer is `202 Accepted` plus a job table, not async/await) goes into `docs/` in Phase 15.

### Phase 12 — Evaluation harness

Compares RAG **approaches** over a mixed question set, scoring answer correctness and tool-call correctness. Code in `src/financial_data_agent/evaluation/` so ruff, pyrefly and the import path treat it like the rest of the package; data, experiments and results in `evals/` at the repo root. Add `evals` to `.dockerignore`.

Approaches are tool subsets of the one chat graph, so tool selection is comparable across them:

| Approach | Tools |
| --- | --- |
| `sql_only` | `query_database`, `get_fourth_quarter` |
| `naive_rag` | new `naive_rag(question)`: vector top-k via `retrieve_chunks`, one answer call, no decomposition, SQL or rerank |
| `tablerag` | `query_database`, `table_rag`, `list_available_filings`, `get_fourth_quarter`, crossed with a chunking strategy |

`acquire_filing` is excluded: it is a network and database write.

#### 12a — Plumbing

Done. `TableRAG` and `NaiveRAG` are classes whose bound methods are the tools; `TableRAGOptions` carries `use_sql`, `use_retrieval`, `reranker`, `chunking_strategy` and `max_iterations`; `table_rag` reports `iterations` and `terminated_at_max`; the system prompt is built from the bound tools; migration `c4a8e2b6d0f1` adds `document_chunks.chunking_strategy`; `POST /api/v1/document-chunks/import` takes `chunking_strategy`. The decomposition ablation was dropped: it needs a second graph for no current question. `list_available_filings` is a bound method of `ListAvailableFilings`, so it counts the chunks of the experiment's own strategy. The eval corpus is explicit (`evals/corpus.toml`: 100 S&P 500 tickers in 11 sector groups, reporting year 2019, Q1 to Q4). `evaluation import` loads its companies, filings and metrics; `evaluation run` chunks the corpus with the experiment's `chunking` strategy before the first question, so no chunking step is run by hand.

Findings that force changes: tools open their own sessions and `table_rag` calls the `lru_cache`d `get_chat_model()`, so the model is fixed per process; `table_rag` discards `history`, `iteration` and `errors`; `SYSTEM_PROMPT` is a constant naming every tool; `build_tablerag_graph` has no ablation flags; `document_chunks` is unique on `(document_id, chunk_index)`, so two strategies collide.

- A tool factory in `api/tools/` closes over sessions, chat model and embedder; `table_rag` stops calling `get_chat_model()`.
- `SYSTEM_PROMPT` is built from the bound tool list.
- `build_tablerag_graph` takes `use_sql`, `use_retrieval` and `reranker` (`bm25|none`); the run returns `iteration` and `terminated_at_max` to the harness.
- `document_chunks.chunking_strategy`, unique on `(document_id, chunking_strategy, chunk_index)`, by a hand-written migration (trap 6). `search_similar` and `retrieve_chunks` take a strategy. `chunk_markdown` takes a strategy (`table_aware` is today's behaviour, `fixed` is the plain recursive splitter, plus size variants) and `DocumentChunkImportService.import_chunks` passes it through.
- Ingest several more Information Technology tickers first: `data/` holds only MSFT and NVDA (2019–2020), too few for cross-company questions.

#### 12b — Dataset

`generate.py` and the `generate` command build the whole set from the database by rule, with no model and no human review: the same data and seed give a byte-identical `evals/dataset.jsonl`, which is committed. Questions are limited to the corpus: broad questions compare the corpus groups and name their tickers, and `run` rejects a dataset that expects filings outside the corpus. Broad questions use, per group, the quarter with the most quarterly filings. Very broad questions ask for the revenue tendencies of a group between its first and last such quarter, and their rubric is computed from the stored revenue. `evals/dataset.jsonl` does not exist until the corpus is imported.

`dataset.py`, JSONL in `evals/`: `{id, question, answer, answer_type, tier, source, gold_sql, expected_tools, expected_filings, hops, tags}`, where `source ∈ {sql, text, both}` mirrors the paper's split.

| Tier | Example | Gold | Scored by |
| --- | --- | --- | --- |
| `closed` | "NVDA revenue, Q2 2020" | read from `financial_metrics` by templates in `generate.py` | `numeric_match`, no judge |
| `broad` | "Which tech company had the largest revenue in Q3?" | `gold_sql` result set | `sql_execution_match` plus judge |
| `very_broad` | "What were the general tendencies in revenue among the technology companies across 2019?" | a rubric of figures computed from the stored revenue | judge only |

Include the edge cases the schema prompt already handles (a 10-K in the quarter slot, fiscal Q4 change). Deterministic gold answers are where the project beats the paper, which needed two annotators per answer. Free-tier sizing: 10–15 questions, mostly closed and broad.

#### 12c — Metrics

`metrics.py`:

- Answer: `numeric_match` (tolerance, unit-normalised), `exact_match`, `sql_execution_match`, `retrieval_hit_rate`.
- Tool calls: `tool_selection_correct` (the trace against an allowed set per question, so another valid route is not penalised), `no_failed_calls`, `tool_calls_count`.
- Cost: `iterations`, `terminated_at_max` (the paper's refusal-or-max-iteration bucket), tokens, per-question latency.

#### 12d — Judge, runner, experiments, report

- `judge.py` — binary 0/1 per the paper's Appendix G prompt, plus a rubric score for `very_broad`. The judge sees the question, gold or rubric, the answer and the tool outputs (groundedness). Its model is pinned independently of the model under test; Gemini limits are per model, so it spends its own quota. Validate it on about five hand-labelled answers before trusting it.
- **Experiments are declarative.** One TOML file per experiment in `evals/experiments/`, read with stdlib `tomllib` and validated by a pydantic `Experiment` model, so no new dependency:

  ```toml
  name = "tablerag-table-aware-flash"
  approach = "tablerag"          # sql_only | naive_rag | tablerag
  chunking = "table_aware"
  model = "gemini-3-flash-preview"
  judge_model = "gemini-3-flash-preview"
  reranker = "bm25"              # bm25 | none
  tiers = ["closed", "broad", "very_broad"]
  ```

  A registry maps `approach` to its tool subset, so a new approach is one registry entry and switching what is evaluated is editing or copying a file. The `--no-decomposition`, `--no-sql` and `--no-retrieval` ablations (the paper's Figure 4) are further fields. The resolved experiment is stored with every result.
- `run.py --experiment <file>` — CLI flags override single fields. Free-tier sizing: 20 RPD per model allows about four questions a day at five calls each. Runs are sequential, honour `retry-after` on 429, and are resumable (completed question ids are skipped), so one configuration spans several days. Check in AI Studio whether Gemma 4, listed as free, has higher limits and tool calling; if so it widens the model axis.
- **Every run writes a report.** `evals/results/<experiment>/<timestamp>/` holds `results.jsonl` (one record per question) and `report.md`, rendered by `report.py` at the end of the run and refreshed on resume. It contains:
  - the resolved experiment;
  - headline scores, overall and per tier: correctness, tool-selection accuracy, failed-call rate;
  - total input and output tokens (model under test and judge separately), wall-clock time, mean and p95 latency, model requests used against the daily budget;
  - a per-question table: id, tier, pass or fail, tool trace, tokens, seconds;
  - each question with its gold answer, the model's answer and the judge's verdict and reasoning, failures first.
- `compare.py` — a markdown table across runs, groupable by any experiment field, refusing to compare runs whose judge model, embedding model or dataset hash differ.

### Phase 13 — Client-sent history

Makes chat multi-turn. `ChatRequest` becomes `{messages: [{role: "user" | "assistant", content}]}`. Pydantic enforces that the last message is from the user, at most `CHAT_HISTORY_LIMIT` messages and a per-message length cap; anything else is a 422.

`services/chat.py` — `answer_question(messages, tools)` converts the pairs to `HumanMessage` / `AIMessage` and invokes the graph. It loads and persists nothing.

The client can forge assistant turns. That is acceptable: what the model can do is bounded by `llm_reader`, the acquisition budget and `recursion_limit`, not by trusting history.

Tests reuse the Phase 11 fake model. Assert a follow-up question is answered from history with no tool call, and that an over-limit or assistant-last history returns 422.

### Phase 14 — Deployed inference and the front end

The chat model is Gemini on the model chosen in Phase 12 — no Azure AI Foundry, no Azure OpenAI, no self-hosting. Wire it into the deployed path: `GOOGLE_API_KEY` and `MCP_API_KEY` as Terraform secrets alongside `database-url` in `iac/environments/{test,prod}/main.tf`, following the existing `secrets` / `secret_env_vars` pattern, plus `LLM_MODEL` as a plain `env_var`. The container-app module needs no changes — it already iterates secret names generically. `LLM_READER_DATABASE_URL` is already wired: the `LLM_READER_DB_PASSWORD` environment secret becomes `TF_VAR_llm_reader_db_password`, the Supabase module composes the URL with the pooler username `llm_reader.<project-ref>`, and both the container app and the migrate jobs receive it.

The front end is **GitHub Pages**: a static page calling `POST /api/v1/chat` from the visitor's browser and rendering the conversation plus the `steps` trace. The page keeps the conversation in memory and sends it with every request; a refresh starts over. Source in `frontend/` (Vite, vanilla TypeScript; done), published by a new job in the existing workflow. **Do not use the "deploy from `/docs`" Pages option** — `docs/` holds the design documents and Pages would publish those. Until Phase 13 lands the page sends only `{message}` and tells the visitor follow-ups don't see earlier answers.

This means the app needs CORS, which it has never had: `CORSMiddleware` in `api/main.py` allowing the Pages origin specifically, never `*`, with the origin read from config so local development can allow `localhost`.

Confirm before closing the phase: the Container App scales to zero, so the first request after idle pays a *container* cold start even though the inference API does not — decide whether that is acceptable or whether `min_replicas` should be 1. The demo endpoint is public and every request spends the shared 20 RPD, so add a strict per-IP rate limit and map Gemini's 429 to a clear "daily quota used" response. And `/docs` is public too, which is fine but worth a deliberate look before the link goes on a CV.

### Phase 15 — Documentation

- `docs/architecture.md` is already rewritten for this design; update it only where implementation diverged.
- `docs/RAG.md` — why schema retrieval was dropped, how `route_sql` replaces the table-chunk trigger, why acquisition moved to the chat agent and how its budget works, HNSW versus IVFFlat, the read-only SQL threat model and the least-privilege-role recommendation, the `BaseChatModel` seam and how to add a provider, why LangGraph replaced the hand-rolled loop, why the server is stateless and history comes from the client, why embeddings run in process while the chat model is hosted, and the MCP mount with the separate-app alternative stated and rejected.
- `docs/evaluation.md` — dataset format, metric definitions, how to add a model or provider, and what invalidates a cross-run comparison.
- `docs/infrastructure.md` — the inference API key and `MCP_API_KEY` joining `database-url` in the secret-provenance table, the Pages front end as a component Terraform does not own, and the Pages deploy job in the pipeline walkthrough. While here, fix the stale line at `infrastructure.md:85` claiming `az acr build` builds the image; the workflow uses `docker/build-push-action` with buildx.
- `README.md`, `agent/README.md`, `evals/README.md` — commands only, under 50 lines, each ending in a `## Further reading` link.
- `AGENTS.md` — the folder tree with `agent/`, `agent/tablerag/` and `api/tools/`, the `api → agent → services` layering line, and one new rule: read-model dataclasses returned by repositories may be imported by the layers above.

## 5. Dependency rules

Pin exactly rather than by range: this is a benchmarking harness, and a silent minor bump that changes prompt formatting or structured-output behaviour invalidates recorded numbers.

Chunking uses `langchain-text-splitters`, which brings `langchain-core` and `langsmith`. Orchestration uses `langgraph` (Phase 6) and MCP uses `mcp` (Phase 9). Embeddings are `fastembed` on onnxruntime. The chat backend is `langchain-google-genai` behind `BaseChatModel`, imported only inside `build_chat_model()`.

Do not add:

- `langchain`, `langchain-community`, `langgraph-checkpoint-postgres` — the first two are framework dependency trees nothing here needs; the checkpointer creates tables outside Alembic, and nothing is persisted per conversation.
- `sentence-transformers`, `transformers`, `FlagEmbedding` — each drags in roughly 2.5GB of torch, past the 1Gi container limit. This is why the reranker is BM25.
- `tiktoken` — downloads encoding files from a CDN on first use, a runtime network call in a container with no egress guarantee. `len(text) // 4` is sufficient for chunk sizing.
- `rank-bm25` — present only transitively through `edgartools` and unmaintained since 2022; the stdlib BM25 in `rerank.py` is about thirty lines.

Check what telemetry `langchain-google-genai` ships with and disable it explicitly in the Dockerfile `ENV` block — including LangSmith tracing, which `langchain-core` enables from environment variables. Filing text should not leave the container by default.

The Gemini free tier uses prompts to improve Google's products. Filings are public, but user messages are not, so the demo must say so before Phase 14 puts the endpoint in front of other people.

## 6. Testing notes

Follow the three patterns already in `tests/`: monkeypatch the imported name in the *service* module; a real in-memory SQLite session plus `app.dependency_overrides` for repository round-trips; hand-written fakes for external I/O.

No test may import `langchain_google_genai`; `uv run pytest` must pass without it — that is what proves the seam holds.

A `GenericFakeChatModel` subclass with scripted responses (overriding `bind_tools` to return `self`) and a `FakeEmbedder` returning deterministic vectors keep graph tests free of network and of any provider. Derive the fake's vector index with `zlib.crc32`, **not** `hash()`: Python's string hash is salted per process, giving a test that passes locally and fails one CI run in three.

## 7. Chunking

`MarkdownHeaderTextSplitter` cuts sections on headings, `RecursiveCharacterTextSplitter` splits the prose inside them, and table blocks are routed around the recursive splitter entirely.

That last part is not optional. `RecursiveCharacterTextSplitter` separates on `["

", "
", " ", ""]`, so a table longer than `chunk_size` is cut between rows: measured on a 60-row table at `chunk_size=400`, it produced five pieces of which one retained the header row. The other four are columns of numbers with nothing naming them. This is the failure the paper opens with, and `is_table` is what `route_sql` keys on in Phase 7, so a chunk that is half a table is wrong twice over.

`char_start` / `char_end` were dropped when chunking moved to these splitters. `MarkdownHeaderTextSplitter` rejoins lines with `"  
"` and both splitters strip, so chunk content is not a verbatim substring of the source and the offsets could not be recovered honestly. Citations use `accession_number`, `chunk_index` and `heading_path` instead.

Token counts remain a `len(text) // 4` heuristic, and `RecursiveCharacterTextSplitter` is given `max_tokens * 4` characters. Both are approximate, and dense numeric tables tokenize worse than the heuristic suggests.
