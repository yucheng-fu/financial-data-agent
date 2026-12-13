# Evaluation

Runs the agent's retrieval approaches (`sql_only`, `naive_rag`, `tablerag`) against a question set and writes a scored markdown report for each run.

The eval set is explicit: [corpus.toml](corpus.toml) lists the S&P 500 tickers and the reporting year (2019, Q1 to Q4). Questions about any other company or period are rejected when an experiment starts.

## Prerequisites

- A PostgreSQL instance with migrations applied (`alembic upgrade head`).
- A `.env` file defining `DATABASE_URL`, `LLM_READER_DATABASE_URL`, `GOOGLE_API_KEY`, `LLM_MODEL` and `EMBEDDING_MODEL`.
- Network access to SEC EDGAR for the import.

All commands are run from the repository root.

## 1. Import the corpus

Downloads the companies, filings and financial metrics named in `corpus.toml`. A progress bar shows each slot as it finishes, then it prints a ticker by quarter table (`new`, `ok` for already stored, `-` for no filing, `FAILED`). Rerun it to resume; stored filings are skipped.

```bash
uv run python -m financial_data_agent.evaluation import
```

## 2. Generate the dataset

Writes `evals/dataset.jsonl`. Every question and gold answer is derived from the stored filings by rule, so nothing needs reviewing, and the same data and seed always give the same file. It uses no model or API key. Commit the file so that every run is graded against the same set.

```bash
uv run python -m financial_data_agent.evaluation generate
```

## 3. Run an experiment

Each experiment is a TOML file in `evals/experiments/`; flags override single fields. For `naive_rag` and `tablerag`, the corpus is chunked with the experiment's `chunking` strategy before the first question; chunks that already exist are reused.

```bash
uv run python -m financial_data_agent.evaluation run --experiment evals/experiments/tablerag-table-aware.toml
uv run python -m financial_data_agent.evaluation run --experiment evals/experiments/sql-only.toml --model <model>
```

Results are written to `evals/results/<experiment>/<timestamp>/`, including `report.md`. If the model provider ends the run — an exhausted quota, a 5xx or a dropped connection that outlived the client's own retries — the command exits with code 2; rerun it to resume where it stopped.

## 4. Compare runs

Runs are comparable only if they share the dataset, corpus, embedding model and judge model:

```bash
uv run python -m financial_data_agent.evaluation compare evals/results/sql-only evals/results/tablerag-table-aware
```

## Compare embedding models

Times several 384-dimension embedding models on a sample of the stored filings and writes `evals/results/embedding-benchmark/report.md`. It downloads the models on first use and takes about 20 minutes.

```bash
uv run python -m financial_data_agent.evaluation benchmark-embeddings
```

## Further reading

- [Architecture](../docs/architecture.md)
