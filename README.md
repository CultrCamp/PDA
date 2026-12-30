<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/design/brand/pda-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/design/brand/pda-logo-light.svg" />
    <img alt="PDA; More than an assistant, a companion." src="docs/design/brand/pda-logo-light.svg" width="420" />
  </picture><br />
  <strong>Personal Digital Affection</strong>
</div>

A single-user personal AI companion: a Live2D avatar with a persistent personality and memory, served from your own hardware.

한국어: [README-KR.md](README-KR.md)

## Overview

PDA is a monorepo for a personal assistant that keeps one active character across every device. A character is a fixed bundle of a Live2D model, a personality profile, and a speech configuration, bound 1:1:1 and versioned together. The server is the only component that talks to LLM, STT, and TTS providers; the browser is the interface.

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

`ty check` baseline with the locked toolchain (`ty 1.5.0`): `uv run --locked ty check apps packages` reports 0 production diagnostics, while `uv run --locked ty check apps packages tests` currently reports 133 test-only diagnostics in existing tests. Production code must stay at 0 diagnostics, and new or changed tests must not increase the test-only count; reduce the existing test baseline separately instead of weakening production types.

### Run the API server

The server reads its configuration from the versioned install YAML (`deploy/config.yaml` by default). Select another file with `--config <path>` or the `PDA_CONFIG_FILE` environment variable; this is the only environment variable the service reads. The server does not load `.env` files or apply other environment overrides. When the YAML is missing, the server starts in initial setup mode and serves `/setup`, where the Setup Token, PostgreSQL/Redis individual connection fields, server origin, and timezone are entered before the server saves the install YAML and restarts automatically. When the YAML exists, first start creates local TLS certificates and key rings and applies pending migrations. When no owner exists yet, it prints a one-time setup token to standard output as `setup_token=<token>` and does not write a token file. PostgreSQL and Redis connections use individual fields (host/port/database/username/password); DSN/URL strings are not accepted. `server.postgres_host`, `server.postgres_database`, and `server.postgres_username` are required in the YAML and `server.origin` must be a canonical HTTPS origin. The initial setup page is `https://localhost:9444/setup` for the default origin.

```bash
uv run --locked python -m pda_api.server --config deploy/config.yaml
PDA_CONFIG_FILE=deploy/config.yaml uv run --locked python -m pda_api.server
```

Set `server.debug: true` in the YAML for reload and debug logging. `dev.sh` and `dev.ps1` build the web client and start the server from the selected YAML.

### Run the web client

```bash
cd apps/web
npm ci
npm run dev
```

Vite proxies `/api` to `https://localhost:9444`.

### Run the container image

The `Containerfile` builds one image with the API server and the web client. Published images support `linux/amd64` and `linux/arm64`.

| Tag | Created on | Description |
| --- | --- | --- |
| `dev-latest` | push or merge to `develop` | Follows the latest `develop` image |
| `latest` | published release | Follows the latest release |
| release tag (for example `v0.3.0`) | published release | Fixed image for that release |

| Path | Purpose |
| --- | --- |
| `/app/deploy` | Persistent volume for the install YAML (`/app/deploy/config.yaml`), key rings, local TLS files, logs, and schedule data |
| `/app/apps/web/dist`, `/app/apps/web/public` | Built web client and static assets in the image |
| `/app/migrations` | Alembic migrations applied at startup |
| `/app/.venv` | Python environment in the image |

`PDA_CONFIG_FILE` defaults to `/app/deploy/config.yaml`. Pass `--config <path>` or set `PDA_CONFIG_FILE` to use another file. The service reads no other environment variables for configuration. The container runs as UID/GID `10001`, so `/app/deploy` must be writable by that user.

The server binds to the port in `server.origin` and uses `0.0.0.0` for non-localhost origins. The image exposes `9444`, the default origin port. With a non-localhost origin such as `https://pda.example.test:9444` in `/app/deploy/config.yaml`, publish the same port:

```bash
docker run -d --name pda \
  -p 9444:9444 \
  -v pda-deploy:/app/deploy \
  ghcr.io/cultrcamp/pda:latest
```

With the default origin (`https://localhost:9444`), the server binds to `127.0.0.1` inside the container, including the first-boot setup page, so published ports do not reach it. For first-boot setup in a container, mount an install YAML with a non-localhost origin, or run with `--network host` on Linux and open `https://localhost:9444/setup`.

PostgreSQL and Redis are not included in the image. Set their connection fields in the install YAML to hosts reachable from the container.

The notification worker uses the same image and volume:

```bash
docker run --rm -v pda-deploy:/app/deploy ghcr.io/cultrcamp/pda:latest python -m pda_worker.notify
```

## Configuration

The server reads a versioned install YAML (`schema_version: 1`) validated by `packages/persistence/src/pda_persistence/install_config.py`. `deploy/config.yaml` is gitignored because it contains connection passwords and Provider API keys. For first-time setup, start the server without the YAML and enter the server connection settings on `/setup`; the server writes the file, restarts, and later updates it with Provider settings after owner registration. Startup, error codes, transition, and rollback are documented in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

`server` fields (defaults shown; `postgres_host`, `postgres_database`, and `postgres_username` are required):

| Field | Default | Required | Description |
| --- | --- | --- | --- |
| `postgres_host` | — | Yes | PostgreSQL host |
| `postgres_port` | `5432` | No | PostgreSQL port (1–65535) |
| `postgres_database` | — | Yes | PostgreSQL database |
| `postgres_username` | — | Yes | PostgreSQL user |
| `postgres_password` | — | No | PostgreSQL password |
| `postgres_sslmode` | — | No | PostgreSQL SSL mode (`disable`/`allow`/`prefer`/`require`/`verify-ca`/`verify-full`) |
| `origin` | `https://localhost:9444` | No | Canonical HTTPS origin for cookies and WebAuthn |
| `auth_mode` | `enforce` | No | `enforce` or `disabled`; `disabled` must be set explicitly |
| `redis_host` | — | No | Redis host; empty disables Redis |
| `redis_port` | `6379` | No | Redis port (1–65535) |
| `redis_db` | `0` | No | Redis database number |
| `redis_username` / `redis_password` | — / — | No | Redis authentication |
| `redis_tls` | `false` | No | Enable Redis TLS |
| `timezone` | `Asia/Seoul` | No | Display timezone (IANA) |
| `chat_keys_ref` | `./deploy/.smoke-secrets/chat-keys.json` | No | AEAD key ring path for chat content |
| `provider_keys_ref` | `./deploy/.smoke-secrets/provider-keys.json` | No | Key ring path for provider credentials |
| `provider_slot_root` | `./deploy/.smoke-secrets/provider-slots` | No | Durable single-request slot directory |
| `mcp_schedule_data_dir` | `./deploy/.smoke-secrets/schedule` | No | Local storage directory for the bundled schedule MCP (writable persistent path) |
| `vapid_keys_ref` | `./deploy/.smoke-secrets/vapid-keys.json` | No | Web Push key pair path |
| `vapid_subject` | `mailto:owner@example.invalid` | No | VAPID contact subject |
| `debug` | `false` | No | Reload and debug logging |
| `log_file` | — | No | Log file path; when set, logs are appended to this file with size-based rotation |
| `log_max_bytes` | `10485760` (10 MiB) | No | Maximum log file size in bytes before rotation (1024–1073741824) |
| `log_backup_count` | `5` | No | Number of rotated files kept as `<log_file>.1` … `<log_file>.N` (0–100) |
| `chat_logging` | `false` | No | Log raw chat request/response data (including tool-call attempts, voice, and widget parts) |
| `llm_timeout_seconds` | `60` | No | LLM request timeout |
| `llm_connect_timeout_seconds` | `10` | No | LLM connection timeout |
| `tool_call_ttl` | `300` | No | Tool call authorization lifetime |
| `tool_timeout_seconds` | `10` | No | Tool execution timeout |
| `ephemeral_ttl_seconds` | `1800` | No | Ephemeral conversation TTL |
| `allow_private_network` | `false` | No | Allow private/LAN/loopback endpoints for decision-provider requests (weakens SSRF protection); MCP HTTP no longer depends on this setting |

Additional `server` fields: `redis_key_prefix`, `redis_channel_prefix`, `auth_idle_seconds`, `auth_absolute_seconds`, `auth_challenge_seconds`, `auth_reauth_seconds`, `auth_recovery_seconds`, `active_key_version`, `provider_active_key_version`, `llm_include_stream_usage`, `mcp_command_allowlist`, `mcp_timeout_seconds`, `mcp_max_concurrency`, `mcp_schedules_ref`.

`mcp_schedule_data_dir` is the local directory where the bundled schedule MCP stores events, VTODOs, and reminders as one JSON file per resource (`<resource>.json`). Relative paths resolve from the server working directory, and the directory must be a writable persistent volume. Schedule contents are stored without application encryption, so restrict directory permissions and include the directory in backups.

`log_file` resolves relative to the server working directory. On POSIX, the server sets parent directories it newly creates to `0700`, leaves pre-existing parent directories' permissions unchanged, and creates or tightens the log file to `0600`, including rotated files (`<log_file>.1` … `<log_file>.N`). Logs are appended across restarts and rotate when a file reaches `log_max_bytes`; `log_backup_count` older files are kept before the oldest is discarded, bounding retained log storage to roughly `(log_backup_count + 1) × log_max_bytes`. On Windows, POSIX mode bits are not applied and access follows the inherited NTFS ACLs of the target directory. Use a dedicated log directory owned by the service user rather than a shared location such as `/tmp`; pre-existing parent directories are never chmodded, so restrict their permissions separately. If the path cannot be opened, the server emits a `log_file_unavailable` warning on the standard log stream and continues without the file handler.

`allow_private_network` defaults to `false`: decision-provider endpoints (including decision providers applied from the install YAML) reject loopback, private, link-local, and other non-public destinations. Set it to `true` only when the owner explicitly trusts private/LAN endpoints. Enabling it disables private-address blocking for those server-side requests and weakens SSRF protection, so register only trusted endpoints. MCP HTTP endpoints and OAuth2 token URLs allow owner-entered private and loopback destinations without this setting while keeping HTTPS, TLS certificate validation, redirect blocking, DNS pinning, and metadata/link-local blocking (ADR-043). Web Push and notification channel destination validation keep their own per-channel settings.

MCP HTTP endpoints and OAuth2 token URLs must use HTTPS and pass SSRF destination validation. Public HTTPS hosts can be registered without a separate hostname allowlist; the former `mcp_http_allowlist` server field was removed (ADR-039) and any remaining key in an existing install YAML is ignored on load and dropped on the next save. STDIO `mcp_command_allowlist` and `mcp_cwd_allowlist` remain as sandbox allowlists.

MCP clients and servers speak MCP 2026-07-28 and fall back automatically to the legacy `initialize` handshake for older servers. The client sends per-request `_meta` and Streamable HTTP headers, accepts JSON or SSE responses, and uses newline-delimited JSON-RPC over a persistent STDIO process. No install YAML or database migration is required (ADR-044).

The optional `providers` list holds Provider sources (`provider_key`, `adapter_type`, `endpoint`, `capabilities`, `capability_models`, `api_key`, `timeout_seconds`, `is_default`, `enabled`, `allow_fallback`, `fallback_order`, `speech_options`, `queue`, `usage_policy`, `decision_options`, `capability_settings`). On startup the server creates or updates them for the registered owner.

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
- [User Story index](docs/USER_STORY.md) and per-group files under [docs/user_story/](docs/user_story/README.md)
- [Roadmap and exit criteria](docs/ROADMAP.md)
- [Security model and threat model](docs/SECURITY.md)
- [Deployment and disaster recovery](docs/DEPLOYMENT.md)
- [Data model](docs/DATA_MODEL.md), [Agent spec](docs/AGENT_SPEC.md), [IA](docs/IA.md)
- [CSI research specification](docs/PDA_CSI_Research_Specification.md)
- [Handoff records](docs/handoffs/)

## Contributing and Security

Contributing guidelines are in [CONTRIBUTING.md](CONTRIBUTING.md). Security reporting and secret handling policy are in [SECURITY.md](SECURITY.md).

## License

PDA is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0). The full license text is in [LICENSE](LICENSE).

Third-party and vendored components keep their own licenses; see [vendor/ASSET_MANIFEST.md](vendor/ASSET_MANIFEST.md) and [docs/srs/references.md](docs/srs/references.md).

AGPL-3.0 §13 requires a modified version offered over a network to provide users the Corresponding Source. The Corresponding Source is provided through the repository or the distribution channel confirmed at deployment or public release.
