# AGENTS.md

Provena checks a factual claim by counting independent origins, not links.
Read `PROJECT.md` (scope, verdict rules, architecture, data model, API) and
`docs/decisions/` before changing anything. They are the source of truth.

## Layout

- `apps/api/` FastAPI app and worker (Python 3.12, uv). Run Python commands from here.
- `apps/web/` React + TypeScript + Vite app (not started yet).
- `apps/api/migrations/` numbered SQL files applied by `app/migrate.py`.
- `eval/` labelled datasets and benchmark scripts.
- `docs/decisions/` one short note per major design decision.

## Commands (PowerShell, from `apps/api`)

- Install: `uv sync`
- Tests: `uv run pytest`
- Lint and format check: `uv run ruff check .` and `uv run ruff format --check .`
- API (Windows needs the selector loop): `uv run uvicorn app.main:app --reload --loop asyncio:SelectorEventLoop`
- Worker: `uv run python -m app.worker`
- Migrations: `uv run python -m app.migrate`

Production runs on Linux, so do not add Windows-only code paths outside local-dev commands.

## Rules that must not be broken

1. **The LLM never decides the verdict.** It extracts stances; plain, tested code applies the verdict rules in `PROJECT.md` and records which rule fired (ADR 0001).
2. **SQL uses `%s` placeholders.** Never put user or web-derived text into an f-string that becomes SQL.
3. **Migrations are append-only.** Schema changes are a new numbered file. Never edit one that has been applied.
4. **Events are ordered by `seq`,** never by timestamp. `UNIQUE (job_id, seq)` is the contract.
5. **Fetched web text is untrusted input.** Keep it separate from instructions in any LLM prompt. The page fetcher must block private and internal addresses (SSRF).
6. **No heavy local ML** (no torch, no sentence-transformers). Models are hosted APIs.
7. **Secrets:** never read, print, log or commit `.env`. Add new variables to `.env.example` with fake values.

## How to work

- One task per change. Keep diffs small and do not touch unrelated files.
- Every change needs tests. Tests must not need the network or the real database unless the task says so.
- Before finishing, run the test, lint and format commands above and report the results.
- Prefer plain async Python. Do not add a new dependency or framework without saying why in your summary.
- Do **not** commit or push. Leave changes in the working tree for human review.
- Do **not** run migrations or write to the hosted database unless the task explicitly asks.
- If a requirement is ambiguous or conflicts with `PROJECT.md`, stop and ask instead of guessing.

## When you finish a task

Summarise: what changed and why, files touched, how you verified it, and anything you were unsure about or deliberately left out.