# PDA; Personal Digital Affection
## More than an assistant, a companion.

A single-user personal AI companion: a Live2D avatar with a persistent personality and memory, served from your own hardware.

한국어: [README-KR.md](README-KR.md)

## Overview

AI Companion is a monorepo for a personal assistant that keeps one active character across every device. A character is a fixed bundle of a Live2D model, a personality profile, and a speech configuration, bound 1:1:1 and versioned together. The server is the only component that talks to LLM, STT, and TTS providers; the browser is the interface.

The project serves one owner with one active character server-wide. It targets a homelab deployment (DietPi ARM64, Ubuntu AMD64, Docker Compose) and a Windows 11 Pro client with a PWA. Requirements and decisions live in the [SRS](docs/SRS.md) and the [ADR index](docs/ADR.md).

Status: active development. The repository holds a working vertical slice (authentication, chat, Live2D avatar, voice, memory, knowledge, notifications, mail, providers) and a design record for later phases. No phase is declared complete; exit criteria are in [ROADMAP.md](docs/ROADMAP.md).

## Features

- **Chat with a single LLM slot.** Every provider request goes through one server-side gateway with a durable slot, so concurrent requests stay at the configured limit. Streaming, cancellation, and usage accounting are part of the turn lifecycle.
- **Live2D avatar.** `packages/live2d-adapter` is a TypeScript facade over the LangCore player, with motion, expression, and reduced-motion policy. Three user-provided models are bundled under `apps/web/public/models/`.
- **Passkey authentication.** WebAuthn registration and login for one owner, optional OIDC RP, recovery codes, server-side sessions, and CSRF/origin checks. Authentication defaults to `enforce` and fails closed.
- **Memory and knowledge.** Conversation memory, hybrid PostgreSQL full-text and pgvector search, knowledge indexing, retention settings, and an ephemeral (non-persisted) conversation mode.
- **Emotion and personality.** A deterministic emotion engine with validated state transitions, an editable character card (`system_prompt`), and personality tone. A neutral calibration path fills tone from the card. Speaking style is disabled until provider-specific research completes (ADR-020).
- **Providers.** OpenAI-compatible LLM, STT, TTS, and embedding adapters, a provider registry with capability and quota settings, and mock adapters for tests.
- **Notifications and mail.** Web Push (VAPID) dispatch, notification policy and quiet hours, a read-only mail MCP path with per-account policy, and an inbox.
- **Operations endpoints.** Liveness and readiness probes, authenticated diagnostics, and low-cardinality Prometheus metrics that exclude user text, URLs, secrets, and IDs.
- **PostgreSQL persistence.** SQLAlchemy models with async Alembic migrations (ADR-023) and AES-GCM envelope encryption for conversation content.

## Quick Start

### Requirements

| Component | Version | Notes |
| --- | --- | --- |
| Python | 3.15 | `uv` manages the workspace; see `.python-version` |
| Node.js | ^20.19 or >=22.12 | `npm` for `apps/web`, `packages/live2d-adapter`, and `tests` |
| PostgreSQL | 17 with `pgvector` | Required for the API server and integration tests |
| Redis | 7.4 | Optional wakeup accelerator; the API does not fail readiness without it |
| Docker Compose | current | Optional, for the isolated Mock stack |

`pytest` runs against PGlite (an in-process PostgreSQL build) and `fakeredis`, so no external database is needed.

### Install and run the test suite

```bash
uv sync --locked
npm ci --prefix tests
uv run --locked pytest -v
```

Lint and type-check the Python workspace:

```bash
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ruff format --check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy
```

### Run the API server

The server reads `PDA_*` settings from the repository `.env`, creates local TLS certificates and key rings on first start, and applies pending migrations. When no owner exists yet, it writes a one-time setup token to `deploy/.smoke-secrets/setup-token.txt`. `PDA_POSTGRES_DSN` is required; `PDA_ORIGIN` must be an HTTPS origin.

```bash
uv run --locked python -m pda_api.server
```

`PDA_DEBUG=1` enables reload and debug logging. `dev.sh` and `dev.ps1` build the web client and start the server in debug mode.

### Run the web client

```bash
cd apps/web
npm ci
npm run dev
```

Vite proxies `/api` to `PDA_API_ORIGIN` (default `http://127.0.0.1:8000`).

## Configuration

The API server loads settings from the repository `.env` through `ServerEnvConfig` in `packages/persistence/src/pda_persistence/env_config.py`. Environment variables override `.env` values.

| Variable | Default | Required | Description |
| --- | --- | --- | --- |
| `PDA_POSTGRES_DSN` | — | Yes | PostgreSQL connection string |
| `PDA_ORIGIN` | `https://localhost:9444` | No | Canonical HTTPS origin for cookies and WebAuthn |
| `PDA_AUTH_MODE` | `enforce` | No | `enforce` or `disabled`; `disabled` must be set explicitly |
| `PDA_REDIS_URL` | — | No | Redis URL; falls back to `REDIS_HOST`/`REDIS_PORT` |
| `PDA_TIMEZONE` | `Asia/Seoul` | No | Display timezone |
| `PDA_CHAT_KEYS_REF` | `./deploy/.smoke-secrets/chat-keys.json` | No | AEAD key ring path for chat content |
| `PDA_PROVIDER_KEYS_REF` | `./deploy/.smoke-secrets/provider-keys.json` | No | Key ring path for provider credentials |
| `PDA_VAPID_KEYS_REF` | `./deploy/.smoke-secrets/vapid-keys.json` | No | Web Push key pair path |
| `PDA_VAPID_SUBJECT` | `mailto:owner@example.invalid` | No | VAPID contact subject |
| `PDA_DEBUG` | — | No | `1`/`true` enables reload and debug logging |
| `PDA_LLM_TIMEOUT_SECONDS` | `60` | No | LLM request timeout |
| `PDA_LLM_CONNECT_TIMEOUT_SECONDS` | `10` | No | LLM connection timeout |
| `PDA_TOOL_CALL_TTL` | `300` | No | Tool call authorization lifetime |
| `PDA_TOOL_TIMEOUT_SECONDS` | `10` | No | Tool execution timeout |
| `PDA_EPHEMERAL_TTL_SECONDS` | `1800` | No | Ephemeral conversation TTL |

Key ring, VAPID, and provider key files are created on first start with `0600` permissions and excluded from git. Never commit real credentials or personal data.

## Architecture

```mermaid
flowchart LR
    Web[React web client / PWA] --> API[FastAPI BFF]
    API --> Worker[Chat worker / LLM gateway]
    Worker --> Providers[LLM / STT / TTS / embedding adapters]
    API --> PG[(PostgreSQL + pgvector)]
    Worker --> PG
    API --> Redis[(Redis wakeup)]
    Web --> Avatar[live2d-adapter]
```

- `apps/api` is the FastAPI BFF: authentication, REST and WebSocket routes, health and diagnostics endpoints.
- `apps/worker` owns the chat worker and the single LLM gateway slot.
- `apps/web` is the React + TypeScript + Vite client, PWA manifest, service worker, and Playwright E2E suites.
- `packages/` holds the Python workspace packages (`agent-runtime`, `decision-providers`, `emotion`, `mail`, `mcp`, `memory`, `notifications`, `persistence`, `providers`, `security`) and the TypeScript `live2d-adapter`.
- `migrations/` contains async Alembic revisions, applied at API startup by `apply_migrations`.
- `vendor/langcore-live2d-studio` is a pinned upstream submodule; patches and the asset manifest are under `vendor/`.

## API and Operations

The API is versioned under `/api/v1`. Health endpoints are unauthenticated and contain no sensitive data:

- `GET /health/live` returns `200` while the process is alive.
- `GET /health/ready` returns `200` when PostgreSQL is reachable and a worker heartbeat is fresher than 15 seconds; otherwise `503`. Redis is a wakeup accelerator and does not fail readiness by itself.
- `GET /api/v1/ops/diagnostics` and `GET /api/v1/ops/metrics` require an authenticated owner session.

## Development

```bash
# Python workspace
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy

# Live2D adapter
cd packages/live2d-adapter
npm run lint && npm run typecheck && npm test

# Web client
cd apps/web
npm run lint
npm run build
```

### Testing

Python tests use PGlite and `fakeredis`. PGlite shares one backend session per connection, so the test results do not prove real PostgreSQL session isolation or advisory lock concurrency.

```bash
uv run --locked pytest -v
uv run --locked pytest -v tests/test_chat_postgres.py
```

Browser tests use Playwright. The avatar suite runs against the bundled user models:

```bash
cd apps/web
npm run test:e2e:avatar
```

The isolated Mock Compose stack runs the chat fixture against PostgreSQL and Redis:

```bash
uv run --locked python deploy/prepare_chat_smoke.py
docker compose -f deploy/chat-smoke.compose.yml up --build --wait
(cd apps/web && npx playwright install --with-deps chromium && npm run test:e2e)
docker compose -f deploy/chat-smoke.compose.yml down --volumes
```

## Documentation

- [SRS](docs/SRS.md) and per-requirement files under [docs/srs/](docs/srs/README.md)
- [ADR index](docs/ADR.md) and per-decision files under [docs/adrs/](docs/adrs/README.md)
- [Roadmap and exit criteria](docs/ROADMAP.md)
- [Security model and threat model](docs/SECURITY.md)
- [Deployment and disaster recovery](docs/DEPLOYMENT.md)
- [Data model](docs/DATA_MODEL.md), [Agent spec](docs/AGENT_SPEC.md), [IA](docs/IA.md)
- [CSI research specification](docs/PDA_CSI_Research_Specification.md)
- [Handoff records](docs/handoffs/)

## Contributing and Security

Contributing guidelines are in [CONTRIBUTING.md](CONTRIBUTING.md). Security reporting and secret handling policy are in [SECURITY.md](SECURITY.md).

## License

License terms are in [LICENSE](LICENSE).
