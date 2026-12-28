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

`VITE_API_URL` is the deployed API origin, without a trailing slash.

```bash
VITE_API_URL=https://api.example.com npm run build
```

The site is written to `dist/`.

## Further reading

- [TableRAG roadmap, Phase 14](../.agents/tablerag-roadmap.md)
