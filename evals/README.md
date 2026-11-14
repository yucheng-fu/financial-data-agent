# Evaluation

Runs the agent's retrieval approaches (`sql_only`, `naive_rag`, `tablerag`) against a question set and writes a scored markdown report for each run.

## Prerequisites

- A PostgreSQL instance with migrations applied (`alembic upgrade head`) and the filings imported.
- A `.env` file defining `DATABASE_URL`, `LLM_READER_DATABASE_URL`, `GOOGLE_API_KEY`, `LLM_MODEL` and `EMBEDDING_MODEL`.
- The API running locally for the chunking step: `uv run fastapi dev src/financial_data_agent/api/main.py`.

All commands are run from the repository root.

## 1. Chunk the filings

Repeat for every filing and for every chunking strategy to compare (`table_aware`, `table_aware_small`, `fixed`, `fixed_small`):

```bash
curl -X POST http://localhost:8000/api/v1/document-chunks/import \
  -H "Content-Type: application/json" \
  -d '{"ticker": "NVDA", "reporting_year": 2020, "reporting_quarter": 2, "chunking_strategy": "fixed"}'
```

## 2. Build the dataset

Generate questions from the database, review the draft by hand, then save it as `evals/dataset.jsonl`:

```bash
uv run python -m financial_data_agent.evaluation generate --draft-years 2020 --draft-model <model>
```

## 3. Run an experiment

Each experiment is a TOML file in `evals/experiments/`. Flags override single fields:

```bash
uv run python -m financial_data_agent.evaluation run --experiment evals/experiments/tablerag-table-aware.toml
uv run python -m financial_data_agent.evaluation run --experiment evals/experiments/sql-only.toml --model <model>
```

Results are written to `evals/results/<experiment>/<timestamp>/`, including `report.md`. If the model provider's quota ends the run, the command exits with code 2; rerun it to resume where it stopped.

## 4. Compare runs

Runs are comparable only if they share the dataset, embedding model and judge model:

```bash
uv run python -m financial_data_agent.evaluation compare evals/results/sql-only evals/results/tablerag-table-aware
```

## Further reading

- [Architecture](../docs/architecture.md)
