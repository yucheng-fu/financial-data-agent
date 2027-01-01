# Financial Data Agent - Deployment

How `test` and `prod` run on Vercel and Supabase. The commands live in [iac/vercel-supabase/README.md](../iac/vercel-supabase/README.md). The Azure stack is retired and kept for reference only; see [infrastructure.md](infrastructure.md).

## 1. Overview

| Concern | Service | Owned by |
| --- | --- | --- |
| API (FastAPI, whole app) | Vercel Function, Hobby plan, projects `fda-test` and `fda-prod` | Terraform (`modules/vercel-app`) creates the project and its env vars; `vercel.json` sets framework and region; the pipeline uploads the code |
| Frontend (static page) | Vercel CDN, same project and origin as the API | The pipeline builds `frontend/` into `public/` before uploading |
| Postgres + pgvector | Supabase projects `fda-test` and `fda-prod` | Terraform (`modules/supabase-postgres`) for the project and connection strings; `migrations/versions/` for the schema |
| Filings (markdown, S&P 500 parquet) | Supabase Storage, **public** bucket `bucket-fda-<env>` | Created and kept public by the pipeline's iac job; written by `SupabaseDataStorage` in `ingestion/storage.py` |
| Terraform state | `<env>/terraform.tfstate` in the private bucket `terraform-state`, through its S3 API | Created **by hand**; written by Terraform's `s3` backend |

Source links in the frontend go to `GET /api/v1/filings/{ticker}/{year}/{quarter}/{period_type}`, which looks up the filing's `raw_document_path` and redirects to its public object URL. The file never passes through the function, so Vercel's 4.5 MB response limit does not apply. `SupabaseDataStorage.save_text` uploads as `text/plain; charset=utf-8`, so browsers display the markdown instead of downloading it. Locally there is no bucket, and the route serves the file itself.

`iac/vercel-supabase/<env>` is one Terraform root per environment. It reuses `modules/supabase-postgres` unchanged from the Azure stack, so the database URLs are composed by Terraform as before, and adds `modules/vercel-app`.

```mermaid
flowchart LR
    gh["GitHub Actions"]
    subgraph Vercel
        cdn["CDN\n(public/, frontend)"]
        fn["Vercel Function\n(FastAPI, arn1)"]
    end
    subgraph Supabase["Supabase project (eu-north-1)"]
        pooler["Session pooler :5432"]
        pg[("Postgres + pgvector")]
        bucket[("Storage\nbucket-fda-env\n(public)")]
        state[("Storage\nterraform-state\n(private)")]
    end
    sec["SEC EDGAR"]
    gemini["Gemini API"]

    gh -->|terraform state, S3 API| state
    gh -->|alembic upgrade head| pooler
    gh -->|vercel deploy --prod| fn
    gh -->|vercel deploy --prod| cdn
    cdn -->|/api/v1/chat, same origin| fn
    fn --> pooler --> pg
    fn -->|REST, secret key| bucket
    fn --> sec
    fn --> gemini
```

## 2. Manual setup

Neither the Supabase nor the Vercel Terraform provider can create Storage buckets. The filings bucket `bucket-fda-<env>`, named by `filings_bucket` in `terraform.tfvars`, is created by the pipeline, see section 8. The rest is made by hand, once per environment:

- **The bucket `terraform-state`**, **private**. It holds the Terraform state, so it must exist before the first `terraform init`, and nothing Terraform runs can create it.
- **An S3 access key** under *Project Settings* → *Storage* → *S3 Connection*, for the state backend.
- **A secret API key** (`sb_secret_...`), which the app uses for Storage.
- **A Vercel token**, shared by both environments.
- **The GitHub secrets and variable** in section 3.
- **The project ref** in each root's `terraform.tfvars`, see section 5.

The steps are listed in order in [iac/vercel-supabase/README.md](../iac/vercel-supabase/README.md).

The Vercel region is pinned in `vercel.json` to `arn1` (Stockholm), next to the Supabase region `eu-north-1`. Every request makes several pooler round trips, so the default `iad1` would add transatlantic latency to each.

## 3. Configuration

GitHub environment secrets and variables, per environment:

| Name | Kind | Used for |
| --- | --- | --- |
| `SUPABASE_ACCESS_TOKEN` | secret | Supabase provider. Classic account token, see [infrastructure.md](infrastructure.md#2-prerequisites-and-secrets) |
| `SUPABASE_DB_PASSWORD` | secret | `database_password`, composed into `DATABASE_URL` |
| `LLM_READER_DB_PASSWORD` | secret | composed into `LLM_READER_DATABASE_URL` |
| `SUPABASE_SECRET` | secret | Vercel env var `SUPABASE_SECRET` |
| `GOOGLE_API_KEY` | secret | Vercel env var `GOOGLE_API_KEY` |
| `VERCEL_TOKEN` | secret | Vercel provider (`VERCEL_API_TOKEN`) and CLI |
| `TF_STATE_ACCESS_KEY_ID`, `TF_STATE_SECRET_ACCESS_KEY` | secret | State backend (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`) |
| `TF_STATE_S3_ENDPOINT` | variable | State backend (`AWS_ENDPOINT_URL_S3`), `https://<project_ref>.storage.supabase.co/storage/v1/s3` |

The `AZURE_*` secrets are no longer read by any workflow.

Terraform sets the Vercel project's production environment variables:

| Variable | Source |
| --- | --- |
| `DATABASE_URL`, `LLM_READER_DATABASE_URL` | Composed by `modules/supabase-postgres`, sensitive |
| `SUPABASE_URL` | `https://<project_ref>.supabase.co`, from the project |
| `SUPABASE_SECRET`, `GOOGLE_API_KEY` | GitHub secrets above, sensitive |
| `ENVIRONMENT`, `EMBEDDING_MODEL`, `LLM_MODEL`, `FILINGS_BUCKET` | `terraform.tfvars` |
| `EMBEDDING_CACHE_DIR`, `EDGAR_LOCAL_DATA_DIR` | `/tmp/fastembed`, `/tmp/edgar` |
| `VERCEL_SUPPORT_LARGE_FUNCTIONS` | `1`, see section 6 |

The function's filesystem is read-only except `/tmp`, which is why the embedding model and the edgartools cache are pointed there. The model is downloaded on the first embedding call of each new instance.

Passwords stay restricted to `A-Z a-z 0-9 - _ . ~`, because the module substitutes them into the URL without percent-encoding. See [infrastructure.md](infrastructure.md#2-prerequisites-and-secrets).

## 4. Terraform state in Supabase Storage

The `s3` backend talks to Supabase Storage's S3-compatible endpoint. Each environment's state lives in that environment's own project. The backend block cannot read variables, so the endpoint and keys come from `AWS_ENDPOINT_URL_S3`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. Supabase Storage is not AWS, so the block sets `use_path_style` and skips AWS's credential, account and checksum checks.

- **No lock.** Supabase Storage is not known to support the conditional writes behind `use_lockfile`. The workflow's per-environment concurrency group is what keeps two applies from overlapping. Do not run `apply` locally while a deploy is running.
- **The state holds every secret Terraform touches**: database passwords, connection strings and the API keys passed to Vercel. That is why it has its own private bucket and the S3 keys exist only in GitHub. Storage S3 keys bypass row level security across all buckets in the project.
- **The filings bucket is public.** Anyone with an object's name can read it, so never put anything private in it, and never move the state back into it.
- **The state lives inside the project it describes**, one `terraform-state` bucket per project rather than one shared bucket. A shared bucket would hand the test job, which runs without the prod approval, S3 keys that can write the prod state. Deleting a project deletes its state, which is acceptable because there would be nothing left to manage.
- **Never empty or delete `terraform-state`.** The import block would re-adopt the Supabase project, but the Vercel project would have to be deleted by hand before Terraform could create it again.

## 5. Adopting the existing projects

`fda-test` and `fda-prod` were created by the Azure-era Terraform, whose state was deleted with the Azure subscription. Each root therefore declares an `import` block for `module.supabase_postgres.supabase_project.this`, keyed by `supabase_project_ref` in `terraform.tfvars`:

- **First apply:** Terraform imports the project instead of creating it, so the database and its data are kept.
- **Later applies:** the block is a no-op once the project is in state. It stays in the code, so a lost state re-adopts the project rather than failing on a duplicate name.

The provider reads every attribute back from the API except `database_password`, which the API never returns. The first plan after an import therefore shows an in-place update of the password. Applying it sets the database password to `SUPABASE_DB_PASSWORD`, the same value the module builds `DATABASE_URL` from, so the two can never disagree. If they already match, the update changes nothing. None of the project's attributes force replacement in provider v1.11.0, so an import never recreates the project.

The same mechanism makes the GitHub secret the source of truth for the password. To rotate it, change `SUPABASE_DB_PASSWORD` and deploy: Terraform updates the database and the Vercel `DATABASE_URL` together. `LLM_READER_DB_PASSWORD` is different, because a migration sets it on the role, see [database.md](database.md).

`modules/supabase-postgres` also sets `prevent_destroy` on the project, so a plan that would delete it, e.g. after the module is removed from a root by mistake, fails instead.

## 6. Bundle size

Python functions are limited to 500 MB uncompressed. Measured from the Linux wheels in `uv.lock`:

| Set | Compressed wheels | Unpacked (approx.) |
| --- | --- | --- |
| All runtime dependencies | ~200 MB | ~600–700 MB |
| Chat path only (no ingestion) | ~67 MB | ~200 MB, plus ~67 MB model in `/tmp` |

The largest packages are `pyarrow` (50 MB, via `edgartools`) and `onnxruntime` (24 MB). Only the ingestion routes need pyarrow.

The whole app is deployed anyway, using Vercel's **Large Functions** beta, which allows bundles up to 5 GB on Fluid compute. Terraform sets `VERCEL_SUPPORT_LARGE_FUNCTIONS=1` on the project to opt in explicitly. `.vercelignore` keeps `data/`, `docs/`, `papers/`, `graphify-out/`, `iac/` and `tests/` out of the upload.

If Large Functions is withdrawn or refused on Hobby:

1. Move `edgartools` and `langchain-text-splitters` into a uv dependency group. Vercel installs only `[project].dependencies`.
2. Point `[tool.vercel] entrypoint` at an app that registers only the chat and health routers.
3. Run imports locally with `uv run fastapi dev` against the deployed environment's variables.

The chat route imports none of the ingestion-only packages, so this split needs no other changes.

## 7. Known limits

- **300 s per request** on Hobby. A single filing import fits; the bulk backfill in `ingestion/filings.py` stays a local command.
- **Cold starts** import pandas, pyarrow and edgartools, because `api/main.py` registers every router, and they download the embedding model. Expect several seconds on the first request to a new instance.
- **Pooler connections.** Each function instance keeps its own SQLAlchemy pool on the session pooler, whose pool size is small on the free tier. If concurrent instances exhaust it, move the app's URL to the transaction pooler (port 6543) with psycopg's `prepare_threshold=None`; Alembic must stay on the session pooler.
- **Hobby is for non-commercial use** under Vercel's terms.
- **Free Supabase projects pause** after 7 days of inactivity, which fails both the migration job and the app.

## 8. Deployment pipeline

`.github/workflows/deployment-pipeline.yml`:

The structure follows the retired Azure pipeline: per environment, an iac job, a migration job and an app job.

```text
checks ─┬─ iac (test) ── migrate (test) ── app (test)
        └─ iac (prod) ── migrate (prod) ── app (prod)
```

**checks** runs on every pull request, with Python 3.12, the oldest version Vercel supports. Its Terraform steps run `init -backend=false`, so they need no state or secrets.

**Deploy iac** runs `terraform init`, `plan` and `apply` on `iac/vercel-supabase/<env>`. It publishes the Vercel project name as a job output for the app job.

It then makes sure the filings bucket exists and is public, through the Storage REST API with the project's secret key. A `PUT /bucket/<name>` sets `public: true`; if that fails because the bucket is missing, a `POST /bucket` creates it. Running this on every deploy keeps a bucket that was flipped private by hand from staying private. Before either call, the step lists the bucket's `terraform` folder and fails if anything is there, so a bucket still holding old state (section 10) is never made public.

**Migrate database** runs `terraform init` and `terraform output -raw database_url` itself rather than reading a job output. Job outputs are not masked and are readable from the Actions API, so the connection strings stay inside the one job that needs them. It masks them with `::add-mask::` before writing them to `$GITHUB_ENV`, then runs `alembic upgrade head`. `terraform_wrapper` is off in this job, because the wrapper would publish Terraform's stdout as an unmasked step output.

**Deploy app** has three steps:
1. `npm ci && npm run build` in `frontend/`. Vite writes the page to `public/` at the repo root, which Vercel's FastAPI preset serves from the CDN at `/`. The page calls `/api/v1/chat` on its own origin, so the API needs no CORS configuration and the build needs no API URL. `public/` is gitignored but not vercelignored, so the CLI uploads it; `frontend/` itself is vercelignored.
2. `vercel link` to the project from the iac job, then `vercel deploy --prod`. This uploads the source and builds on Vercel from `pyproject.toml` and `uv.lock`; the runtime configuration comes from the project's env vars, which Terraform set.
3. A smoke check, `vercel curl` on `<deployment-url>/api/v1/cow` and `<deployment-url>/`. Vercel's standard deployment protection puts per-deployment URLs behind a login, and `vercel curl` adds a bypass token, which the CLI creates in the project's settings on first use.

**checks** also builds the frontend, so a TypeScript error fails the pull request.

The app deploy is gated on its migration, so new code never reaches a database that is behind it. What holds prod back is the `prod` GitHub environment's approval, not the test smoke check: the two branches are independent once `checks` passes.

The Vercel project is not connected to Git, and `vercel.json` sets `git.deploymentEnabled: false`, so only this pipeline deploys. The retired Azure workflow is kept, unexecuted, at `iac/azure-deployment-pipelines.yml`.

## 9. Moving existing filings from Azure

The bucket uses the same object names as the old `filings` blob container, so `documents.raw_document_path` stays valid once the objects are copied. This is a one-off and is only needed if the Azure container still holds filings worth keeping; otherwise re-run the imports.

```bash
az storage blob download-batch --account-name stfda<env> --source filings --destination filings-export --auth-mode login

ENVIRONMENT=<env> SUPABASE_URL=... SUPABASE_SECRET=... FILINGS_BUCKET=bucket-fda-<env> uv run python -c "
from pathlib import Path
from financial_data_agent.ingestion.storage import build_data_storage
storage = build_data_storage()
for path in Path('filings-export').rglob('*'):
    if path.is_file():
        storage.save_bytes(path.relative_to('filings-export').as_posix(), path.read_bytes())
"
```

## 10. Moving the state out of the filings bucket

Until the filings bucket was made public, each environment's state lived in it at `terraform/<env>.tfstate`. The move is a one-off per environment, test first, done locally **before** the backend change is merged. The commands are in [iac/vercel-supabase/README.md](../iac/vercel-supabase/README.md#move-the-state-to-its-own-bucket).

1. Create the private bucket `terraform-state`.
2. `terraform init -migrate-state` copies the state to `<env>/terraform.tfstate`.
3. `terraform plan` must show the usual no-op, not a plan to create everything. A full create means the state did not move.
4. Delete `terraform/<env>.tfstate` from `bucket-fda-<env>`.
5. Merge. The iac job makes `bucket-fda-<env>` public.

The order matters because a public bucket serves every object in it, and the state holds every secret. The iac job refuses to make the bucket public while its `terraform` folder is non-empty. Merging before step 2 would also break the pipeline: the plain `terraform init` in CI refuses a changed backend. Between step 2 and the merge, `main` still points at the old key, so do not let it deploy.

Objects uploaded before `save_text` set a content type may be served as `application/octet-stream`, which browsers download. If `curl -sI` on a public URL shows that, re-upload the filings with `read_text` followed by `save_text` over `documents.raw_document_path`, as in section 9.

## 11. Dependency quarantine
`[tool.uv] exclude-newer = "14 days"` in `pyproject.toml` stops uv from resolving any release, direct or transitive, uploaded in the last 14 days. Malicious uploads to PyPI are usually caught and yanked within days, so a release that has survived two weeks is far less likely to be one. uv records the window in `uv.lock` as a rolling span (`exclude-newer-span = "P14D"`), so it moves forward on every re-lock instead of freezing at a date.

The quarantine acts only when a lock is created. `uv sync --locked` in the pipeline installs exactly what `uv.lock` names and never re-resolves. Dependencies are declared as lower bounds (`>=`); `uv.lock` provides reproducibility. An urgent security fix younger than 14 days can be let through for one package with `exclude-newer-package`, leaving the rest quarantined.
