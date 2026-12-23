# Tech Stack

- **Python**: `>=3.15,<3.16` (`.python-version`), managed by `uv` (workspace root `pyproject.toml`, `uv.lock`, `uv sync --locked`).
- **Python workspace members**: `apps/api`, `apps/worker`, `packages/agent-runtime`, `packages/emotion`, `packages/memory`, `packages/notifications`, `packages/persistence`, `packages/providers`, `packages/security` (all `{ workspace = true }` sources; `[tool.uv] package = false`).
- **Python dev deps**: pytest 9, ruff 0.15, ty 1.5, fakeredis 2.42, httpx2.
- **Backend runtime**: FastAPI + asyncio; PostgreSQL 17 + pgvector, Redis 7.4 (wakeup/cache only), APScheduler; REST/WS/SSE. No mandatory agent framework.
- **Web (`apps/web`)**: React 19, TypeScript 7, Vite 8, oxlint, `@playwright/test` 1.66; Node `^20.19.0 || >=22.12.0`.
- **Live2D adapter (`packages/live2d-adapter`)**: TS facade, `banana-live2d-player` 0.8.0, oxlint, tsc.
- **Test DB**: PGlite + pgvector installed via `npm ci --prefix tests` (no external DB env needed). `tests` also has `node_modules`.
- **Containers/targets**: Docker Compose AMD64 + ARM64; dev on Windows 11 Pro; SBC DietPi / Ubuntu server.
- **CI/automation**: GitHub repo `CultrCamp/PDA` (issues via `gh --repo CultrCamp/PDA`).
