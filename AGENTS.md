# Agents.md

## Overview
This markdown file defines the overall project structure and code style used in the project.

### Code repository
When asked to update the code repository structure, only include the folders, do not include individual files. Next to the folder name, give a short summary of its contents.

```text
.
├── .agents/ - Agent-specific project resources.
├── .github/
│   └── workflows/ - CI and the Vercel deployment pipeline.
├── data/ - Generated datasets organized by ticker, year, and quarter.
├── docs/ - Project documentation and reference material.
├── evals/ - Evaluation experiments (TOML), datasets and run reports.
├── frontend/ - TypeScript demo page for the chat API, served by Vercel alongside it.
│   └── src/ - Entry point, API client, DOM helpers and styles.
│       └── components/ - Renderers for the answer, the tool trace and SQL result tables.
├── iac/ - Infrastructure as code.
│   ├── bootstrap/ - Retired: Bicep templates for the Azure resource group and Terraform state backend.
│   ├── environments/ - Retired: Azure Terraform root modules, kept for reference.
│   ├── modules/ - Reusable Terraform modules.
│   └── vercel-supabase/ - Terraform root modules for Supabase and Vercel, one per environment.
├── papers/ - Reference papers (TableRAG, TAG).
├── src/ - Python source code for the application package.
│   └── financial_data_agent/ - Main application package.
│       ├── agent/ - LangGraph chat graph and schema prompt.
│       │   └── tablerag/ - TableRAG subgraph: decomposition, retrieval, reranking and SQL.
│       │       └── nodes/ - TableRAG graph nodes.
│       ├── api/ - API endpoints, request models, and response models.
│       │   ├── requests/ - API request schemas.
│       │   ├── responses/ - API response schemas.
│       │   ├── tools/ - Agent tools.
│       │   └── v1/ - Version 1 API routes.
│       ├── db/ - Database access, models, repositories, and schemas.
│       │   ├── DTO/ - Data-transfer objects.
│       │   ├── models/ - Database models.
│       │   ├── repositories/ - Data persistence operations.
│       │   └── schemas/ - Database-related schemas.
│       ├── evaluation/ - Evaluation harness: experiments, dataset, metrics, judge, runner, report.
│       ├── ingestion/ - Data ingestion and acquisition workflows.
│       ├── migrations/ - Database migration definitions.
│       │   └── versions/ - Individual migration revisions.
│       └── services/ - Application business services.
└── tests/ - Unit tests.
```

### Documentation
A README answers *how do I run this*. A design document in `docs/` answers *why is it built this way*. Keep the two separate.

**READMEs** contain only a one-sentence statement of purpose, prerequisites, copy-pasteable commands, and a link to the relevant design document. Command blocks may take up most of the length, but the prose around them should be readable in under a minute — if a README grows past roughly 50 lines, something in it belongs in `docs/`. `src/financial_data_agent/api/README.md` is the reference example.

Move to `docs/` rather than writing it in a README:
- The rationale for a design decision, and the failure mode you hit if you get it wrong.
- Ownership matrices, naming-convention tables and secret-provenance tables.
- Comparisons of alternatives that were considered and rejected.
- Pipeline and workflow walkthroughs.

The command itself always stays in the README even when the reason for a flag moves out. `docker compose --env-file ../../../.env up -d` belongs in `db/README.md`; the explanation of why `--env-file` is mandatory belongs in `docs/database.md`.

Heading levels descend without skipping: `#` for the title, then `##` for sections.

State each fact in exactly one place. If it lives in `docs/`, link to it instead of restating it.

**Design documents** in `docs/` follow the style of `docs/architecture.md`: a `# Financial Data Agent - <Topic>` title, numbered `##` sections, terse declarative prose, and Mermaid for diagrams. Number sections consecutively — `architecture.md` currently skips from 1 to 3, which is a mistake rather than a convention.

### Code style 
Follow the standards defined in the `pyproject.toml` file.
- Avoid writing unnecessary comments inline.
- Avoid defining functions within functions.
- Avoid implementing "fallbacks" unless explicitly prompted.
- Every function should include type hints for inputs and outputs.
- Docstring format: Follow the autoDocstring extension format.

### Project
AI assistant for analysing S&P 500 earnings reports. `docs/architecture.md` describes the target design: a FastAPI backend, an agent orchestrator choosing between a SQL tool (structured metrics), a RAG tool (pgvector embeddings) and an SEC acquisition tool, all on one PostgreSQL+pgvector instance. Currently the ingestion/import side (companies, filings, metrics, document chunks) is implemented; the agent layer is not.

### Architecture
Layered, with strict one-way dependencies: **api/v1 route → services → repositories → models**, plus **ingestion** for external data sources.

- `api/v1/*` - Thin FastAPI routes. They take a `Session` via `Depends(get_session)`, call a service, and translate service exceptions (e.g. `CompanyNotFoundError`, `FilingNotFoundError`) into `HTTPException`. Request/response pydantic models live in `api/requests/` and `api/responses/`. New routers must be registered in `api/router.py`.
- `services/` - Business logic (`company_import`, `filing_import`, `financial_metrics_import`). Services build their own repositories from the session and take an optional injected fetcher (`SP500Fetcher`, `FilingsFetcher`) for testability. Each service defines its own domain exceptions.
- `ingestion/` - External I/O only: `sp500.py` scrapes the S&P 500 list from Wikipedia (pandas DataFrame, cached as `s&p500.parquet`); `filings.py` uses `edgartools` to download 10-Q/10-K filings as markdown under `ticker=<T>/year=<Y>/quarter=Q<q>/<T>_<Y>_Q<q>_<quarterly|annual>.md` and also has a CLI-style bulk backfill (threaded, by the calendar quarter the filings were reported in); `storage.py` decides where both land — local disk under `data/` when `ENVIRONMENT=local`, otherwise the Supabase Storage bucket named by `FILINGS_BUCKET`, via its REST API (`SupabaseDataStorage`). Both fetchers take an optional injected `DataStorage` (`save_text` / `save_bytes`), and `fetch_filings` returns every filing reported in a calendar quarter with its period type and location as a string (disk path locally, object name in the bucket) which is stored in `documents.raw_document_path`.
- `db/` - SQLAlchemy 2.0 models (`Company`, `Document`, `FinancialMetric`, with `TimestampMixin`), repositories (session-based CRUD; they `commit()` per operation), pydantic `schemas/` for API payloads, and **DTOs** (`db/DTO/`) that sit between schemas/services and models. DTOs carry a `supplied_fields` frozenset so updates only touch fields that were explicitly provided (partial-update semantics); `to_model_kwargs()` produces the model constructor args. When building a DTO in a service, set `supplied_fields` to every field you want written.
- `migrations/` - Alembic; `env.py` imports `financial_data_agent.db.models` so autogenerate sees all models. Add new models to `db/models/__init__.py`.

### Tests
Unit tests are placed in `tests/` and the name convention is to use `test_` prefix.

They use `TestClient(app)` and `monkeypatch` to replace repositories/fetchers with fakes on the `services.*` modules, so no DB or network is needed. Follow that pattern (patch the name in the service module, not the origin module).

### Common commands
Uses `uv` (Python >=3.11).
- Install: `uv sync`
- Run all tests: `uv run pytest`; a single test: `uv run pytest tests/test_import_filings.py::test_import_filings_downloads_filing`
- Lint and format (ruff): `uv run ruff check .` and `uv run ruff format .`
- Type check (pyrefly): `uv run pyrefly check`
- Postgres (pgvector): from `src/financial_data_agent/db/`, `docker compose --env-file ../../../.env up -d` (reads `POSTGRES_USER/PASSWORD/DB` from `.env`; `--env-file` is required)
- Migrations (run from `src/financial_data_agent/`, where the working `alembic.ini` and `migrations/` live): `alembic revision --autogenerate -m "name"` then `alembic upgrade head`
- API: `uv run fastapi dev src/financial_data_agent/api/main.py`

`.env` must define `DATABASE_URL` (used by both `db/database.py` and `migrations/env.py`). `ENVIRONMENT` selects the filings storage backend and defaults to `local`; Terraform sets it on the Vercel project to `test`/`prod` alongside `SUPABASE_URL`, `SUPABASE_SECRET` and `FILINGS_BUCKET`, which `storage.py` requires in those environments. See `docs/deployment.md`.

### Knowledge graph
This project has a knowledge graph at `graphify-out/` with god nodes, community structure, and cross-file relationships.
- For codebase questions, first run `graphify query "<question>"` when `graphify-out/graph.json` exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than `GRAPH_REPORT.md` or raw grep output.
- If `graphify-out/wiki/index.md` exists, use it for broad navigation instead of raw source browsing.
- Read `graphify-out/GRAPH_REPORT.md` only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

### Agent guardrails
- Keep test updates close to behavior changes and use explicit test names describing what is validated.
- Avoid broad refactors unless requested; prioritize minimal, verifiable changes.
