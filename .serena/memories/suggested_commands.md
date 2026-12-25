# Suggested Commands

Run from repo root unless noted. All Python commands use `uv run --locked`.

## Bootstrap
- `uv sync --locked`
- `npm ci --prefix tests`   (installs PGlite/pgvector for DB tests)
- `cd packages/live2d-adapter && npm ci`
- `cd apps/web && npm ci`

## Dev server (real API server, not a mock)
- `./dev.ps1` (Windows PowerShell) — builds `apps/web`, then `uv run --locked python -m pda_api.server` (uses `deploy/config.yaml`; pass `--config <path>` to override; if the YAML is missing, the server starts in `/setup` mode and writes it after DB/Redis settings are entered)
- `./dev.sh` (bash equivalent)
- API module entry: `python -m pda_api.server --config deploy/config.yaml` (only `PDA_CONFIG_FILE` env var is allowed for config file location)

## Python checks
- `uv run --locked ruff check apps/api apps/worker packages tests deploy`
- `uv run --locked ruff format --check apps/api apps/worker packages tests deploy`
- `uv run --locked ty check apps/api apps/worker packages tests deploy`
- `uv run --locked pytest -v`
- Single DB test: `uv run --locked pytest -v tests/test_chat_postgres.py`

## Live2D adapter (`packages/live2d-adapter`)
- `npm run lint` · `npm run typecheck` · `npm test`

## Web (`apps/web`)
- `npm run lint` · `npm run build` (runs `typecheck` + `vite build`) · `npm test`
- E2E: `npm run test:e2e` and per-feature `test:e2e:avatar|auth|providers|voice|pwa|inbox`
- `npx playwright install --with-deps chromium` before first E2E

## Mock Compose E2E
- `uv run --locked python deploy/prepare_chat_smoke.py`
- `docker compose -f deploy/chat-smoke.compose.yml up --build --wait`
- `(cd apps/web && npx playwright install --with-deps chromium && npm run test:e2e)`
- `docker compose -f deploy/chat-smoke.compose.yml down --volumes`

## Migrations
- `uv run --locked python -c "import asyncio, os; from pathlib import Path; from pda_persistence.migrations import apply_migrations; print(asyncio.run(apply_migrations(os.environ['DATABASE_URL'], Path('migrations'))))"`
- Compose `bootstrap` service runs `apply_migrations` on start.

## Serena
- `serena memories check` — validate memory references/staleness.

## Windows notes
- Shell is PowerShell (`pwsh`); `./dev.ps1` is the native dev entrypoint. Use `$env:VAR = "value"` instead of `VAR=value cmd` for one-off env vars.
- Prefer `Get-ChildItem` / `Select-String` when piping in pwsh; `git` and `gh` behave as usual.
