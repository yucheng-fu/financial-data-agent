# Frontend

A static TypeScript page that asks `POST /api/v1/chat` questions and shows each answer with the tool calls behind it.

## Prerequisites

- Node.js 22 or later
- The API running on `localhost:8000` (`uv run fastapi dev src/financial_data_agent/api/main.py` from the repo root)

## Run locally

From `frontend/`; the dev server proxies `/api` to `localhost:8000`.

```bash
npm install
npm run dev
```

## Build

The page is written to `../public/`, which Vercel serves on the same origin as the API.

```bash
npm run build
```

## Further reading

- [Deployment](../docs/deployment.md#8-deployment-pipeline)
