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

## Appearance and themes

The Appearance settings screen (`/settings/appearance`) selects a layout pack (`Affection`) and a color scheme, stored locally in the browser under the `pda:appearance` key (schema v2).

- **Built-in presets.** 20 presets across 6 schemes: Day of Seoul (Dawn, Daylight, Sunset, Midnight), Catppuccin (4), Rosé Pine (3), Flexoki (2), Tokyo Night (4), and Kanagawa (3), plus the project-defined `Affection/Dark`.
- **Custom schemes.** A custom scheme defines the 15 required semantic tokens and can override any of the 25 derived color tokens. `stage-bg` is a composite token and cannot be overridden. Schema errors block saving.
- **Contrast warnings.** WCAG 2.2 AA contrast warnings are shown for the editor preview and for saved custom schemes. They do not block saving or selection.
- **License notices.** Appearance settings show the source and license notice for all 6 schemes: Day of Seoul, Catppuccin, Rosé Pine, Flexoki, and Kanagawa under MIT; Tokyo Night under Apache-2.0 with attribution and the full license text.

See [docs/COLOR_SCHEME.md](docs/COLOR_SCHEME.md) for the token model, schema, and preset provenance.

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

`pytest` runs in parallel by default through pytest-xdist (`-n 4 --dist worksteal`, configured in `pyproject.toml`). Override the worker count per run with `-n 0` for serial or `-n <count>` for more workers. Do not use `-n auto` as the default: on 8-core machines it makes subprocess- and timeout-sensitive tests (MCP stdio, bundled seeding, s3 provider, mail MCP transport, chat postgres restart) flaky under CPU contention. The full suite takes about 12 minutes with 4 workers instead of about 34 minutes serially.

Lint and type-check the Python workspace:

```bash
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ruff format --check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy
```

`ty check` baseline with the locked toolchain (`ty 1.5.0`): `uv run --locked ty check apps packages` reports 0 production diagnostics, while `uv run --locked ty check apps packages tests` currently reports 133 test-only diagnostics in existing tests. Production code must stay at 0 diagnostics, and new or changed tests must not increase the test-only count; reduce the existing test baseline separately instead of weakening production types.

### Run the API server

The server reads its configuration from the versioned install YAML (`deploy/config.yaml` by default). Select another file with `--config <path>` or the `PDA_CONFIG_FILE` environment variable; this is the only environment variable the service reads. The server does not load `.env` files or apply other environment overrides. When the YAML is missing, the server starts in initial setup mode and serves `/setup`, where the Setup Token, PostgreSQL/Redis individual connection fields, server origin, timezone, and `file_storage` (`system_file_io` root or `s3_compatible` settings) are entered before the server saves the install YAML and restarts automatically. When the YAML exists, first start creates local TLS certificates and key rings and applies pending migrations. When no owner exists yet, it prints a one-time setup token to standard output as `setup_token=<token>` and does not write a token file. PostgreSQL and Redis connections use individual fields (host/port/database/username/password); DSN/URL strings are not accepted. `server.postgres_host`, `server.postgres_database`, and `server.postgres_username` are required in the YAML and `server.origin` must be a canonical HTTPS origin. The initial setup page is `https://localhost:9444/setup` for the default origin.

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

The server listens on the port in `server.origin` and binds to `127.0.0.1` for localhost origins and `0.0.0.0` otherwise. The image starts the server with `--host 0.0.0.0`, so the published port reaches the server, including the first-boot setup page, for the default origin (`https://localhost:9444`) and any other origin. The image exposes `9444`, the default origin port. With a non-localhost origin such as `https://pda.example.test:9444` in `/app/deploy/config.yaml`, publish the same port:

```bash
docker run -d --name pda \
  -p 9444:9444 \
  -v pda-deploy:/app/deploy \
  ghcr.io/cultrcamp/pda:latest
```

PostgreSQL and Redis are not included in the image. Set their connection fields in the install YAML to hosts reachable from the container.

The notification worker uses the same image and volume:

```bash
docker run --rm -v pda-deploy:/app/deploy ghcr.io/cultrcamp/pda:latest python -m pda_worker.notify
```

## Configuration

The server reads a versioned install YAML (`schema_version: 1`) validated by `packages/persistence/src/pda_persistence/install_config.py`. `deploy/config.yaml` is gitignored because it contains connection passwords and Provider API keys. The configuration file path resolves in this order: the `--config <path>` CLI flag, then the `PDA_CONFIG_FILE` environment variable, then the default `deploy/config.yaml`. `PDA_CONFIG_FILE` is the only environment variable the service reads; there is no `.env` loading and no separate runtime environment variables for logging or other settings, so the YAML is the single source of truth. For first-time setup, start the server without the YAML and enter the server connection settings and `file_storage` (`system_file_io` root or `s3_compatible` settings) on `/setup`; the server writes the file, restarts, and later updates it with Provider settings after owner registration. Startup, error codes, transition, and rollback are documented in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

### Bootstrap setup and logging

When `config.yaml` is missing, the server starts in first-boot bootstrap setup mode. Operational logging is forced on so every setup and startup event is observable: `level: trace`, `debug: true`, `sampling: "off"`, the allowlisted third-party loggers `aiosqlite`, `httpx`, and `uvicorn` at `trace`, console output only (`file: null`), with the standard log redaction and the stdout-only `setup_token=<token>` announcement unchanged. The token is printed to standard output and never written to a file. Once setup saves `config.yaml` and the server restarts, logging is reloaded from `server.logging` in `config.yaml`.

### `config.yaml` structure

Top-level keys are `schema_version` (`1`), `server`, `providers`, and the optional `file_storage`; unknown top-level keys are rejected. The optional `server.notifications` block (notification channel seeds, routing, and network policy) is part of `server` and is preserved when the server reads and rewrites the YAML. The example below uses synthetic placeholders only; replace them with your deployment values and never commit real credentials or personal data.

```yaml
schema_version: 1
server:
  origin: https://localhost:9444
  timezone: Asia/Seoul
  postgres_host: 127.0.0.1
  postgres_port: 5432
  postgres_database: pda
  postgres_username: pda
  postgres_password: change-me
  redis_host: 127.0.0.1
  redis_port: 6379
  redis_db: 0
  logging:
    level: info
    format: console
    file: ./deploy/logs/server.log
    max_bytes: 10485760
    backup_count: 5
    sampling: "off"
    chat_logging: false
    content_file: ./deploy/logs/content.log
providers: []
file_storage:
  adapter_type: system_file_io
  root_dir: ./deploy/.smoke-secrets/files
```

`server` fields (defaults shown; `postgres_host`, `postgres_database`, and `postgres_username` are required):

| Field | Default | Required | Description |
| --- | --- | --- | --- |
| `postgres_host` | — | Yes | PostgreSQL host (no spaces or `/`, `@`, `?`, `#`) |
| `postgres_port` | `5432` | No | PostgreSQL port (1–65535) |
| `postgres_database` | — | Yes | PostgreSQL database |
| `postgres_username` | — | Yes | PostgreSQL user |
| `postgres_password` | `null` | No | PostgreSQL password (max 1024 characters; empty becomes `null`) |
| `postgres_sslmode` | `null` | No | PostgreSQL SSL mode (`disable`/`allow`/`prefer`/`require`/`verify-ca`/`verify-full`) |
| `redis_host` | `null` | No | Redis host; empty disables Redis |
| `redis_port` | `6379` | No | Redis port (1–65535) |
| `redis_username` | `null` | No | Redis username; requires `redis_host` |
| `redis_password` | `null` | No | Redis password; requires `redis_host` |
| `redis_db` | `0` | No | Redis database number (0–65535) |
| `redis_tls` | `false` | No | Enable Redis TLS; requires `redis_host` |
| `redis_key_prefix` | `""` | No | Redis key prefix |
| `redis_channel_prefix` | `""` | No | Redis channel prefix |
| `origin` | `https://localhost:9444` | No | Canonical HTTPS origin for cookies and WebAuthn |
| `auth_mode` | `enforce` | No | `enforce` or `disabled`; `disabled` must be set explicitly |
| `timezone` | `Asia/Seoul` | No | Display timezone (valid IANA name, max 64 characters) |
| `auth_idle_seconds` | `1800` | No | Idle session timeout in seconds |
| `auth_absolute_seconds` | `86400` | No | Absolute session lifetime in seconds |
| `auth_challenge_seconds` | `120` | No | WebAuthn challenge lifetime in seconds |
| `auth_reauth_seconds` | `300` | No | Recent re-authentication window in seconds |
| `auth_recovery_seconds` | `2592000` | No | Recovery code lifetime in seconds |
| `chat_keys_ref` | `./deploy/.smoke-secrets/chat-keys.json` | No | AEAD key ring path for chat content |
| `active_key_version` | `1` | No | Active chat key version |
| `provider_keys_ref` | `./deploy/.smoke-secrets/provider-keys.json` | No | Key ring path for provider credentials |
| `provider_active_key_version` | `1` | No | Active provider key version |
| `provider_slot_root` | `./deploy/.smoke-secrets/provider-slots` | No | Durable single-request slot directory |
| `llm_timeout_seconds` | `60` | No | LLM request timeout |
| `llm_connect_timeout_seconds` | `10` | No | LLM connection timeout |
| `llm_include_stream_usage` | `true` | No | Request stream usage data from LLM providers |
| `allow_private_network` | `false` | No | Allow private/LAN/loopback endpoints for decision-provider requests (weakens SSRF protection); MCP HTTP no longer depends on this setting |
| `tool_call_ttl` | `300` | No | Tool call authorization lifetime in seconds |
| `tool_timeout_seconds` | `10` | No | Tool execution timeout in seconds |
| `ephemeral_ttl_seconds` | `1800` | No | Ephemeral conversation TTL in seconds |
| `mcp_command_allowlist` | `[]` | No | Allowed STDIO MCP commands (sandbox allowlist) |
| `mcp_cwd_allowlist` | `[]` | No | Allowed STDIO MCP working directories (sandbox allowlist) |
| `mcp_timeout_seconds` | `10` | No | MCP request timeout in seconds |
| `mcp_max_concurrency` | `4` | No | Maximum concurrent MCP calls |
| `mcp_schedules_ref` | `null` | No | Optional source schedule definitions file |
| `mcp_schedule_data_dir` | `./deploy/.smoke-secrets/schedule` | No | Local storage directory for the bundled schedule MCP (writable persistent path) |
| `vapid_keys_ref` | `./deploy/.smoke-secrets/vapid-keys.json` | No | Web Push key pair path |
| `vapid_subject` | `mailto:owner@example.invalid` | No | VAPID contact subject |
| `notifications` | `null` | No | Optional notification channel seeds, routing, and network policy block (`server.notifications`); preserved when the YAML is rewritten |
| `capture_retention_default_days` | `7` | No | Default context capture retention in days |
| `capture_retention_min_days` | `1` | No | Minimum context capture retention in days |
| `capture_retention_max_days` | `30` | No | Maximum context capture retention in days (must satisfy min <= default <= max) |
| `context_capture_step_max_bytes` | `262144` | No | Maximum captured payload bytes per step (64–2147483647) |
| `context_capture_total_max_bytes` | `52428800` | No | Maximum total captured bytes (64–2147483647; must be at least the step limit) |
| `debug` | `false` | No | Reload and debug logging; derives `server.logging.level: debug` only when no explicit `server.logging.level` is set |
| `logging` | `null` | No | Nested logging configuration; see [`server.logging` settings](#serverlogging-settings). Missing values are filled by the boot backfill |
| `chat_logging` | `false` | No | Legacy top-level key; migrated at boot to `server.logging.chat_logging` and removed |
| `log_file` | `null` | No | Legacy top-level key; migrated at boot to `server.logging.file` and removed |
| `log_max_bytes` | `10485760` | No | Legacy top-level key; migrated at boot to `server.logging.max_bytes` and removed |
| `log_backup_count` | `5` | No | Legacy top-level key; migrated at boot to `server.logging.backup_count` and removed |

`mcp_schedule_data_dir` is the local directory where the bundled schedule MCP stores events, VTODOs, and reminders as one JSON file per resource (`<resource>.json`). Relative paths resolve from the server working directory, and the directory must be a writable persistent volume. Schedule contents are stored without application encryption, so restrict directory permissions and include the directory in backups.

`allow_private_network` defaults to `false`: decision-provider endpoints (including decision providers applied from the install YAML) reject loopback, private, link-local, and other non-public destinations. Set it to `true` only when the owner explicitly trusts private/LAN endpoints. Enabling it disables private-address blocking for those server-side requests and weakens SSRF protection, so register only trusted endpoints. MCP HTTP endpoints and OAuth2 token URLs allow owner-entered private and loopback destinations without this setting while keeping HTTPS, TLS certificate validation, redirect blocking, DNS pinning, and metadata/link-local blocking (ADR-043). Web Push and notification channel destination validation keep their own per-channel settings.

MCP HTTP endpoints and OAuth2 token URLs must use HTTPS and pass SSRF destination validation. Public HTTPS hosts can be registered without a separate hostname allowlist; the former `mcp_http_allowlist` server field was removed (ADR-039) and any remaining key in an existing install YAML is ignored on load and dropped on the next save. STDIO `mcp_command_allowlist` and `mcp_cwd_allowlist` remain as sandbox allowlists.

MCP clients and servers speak MCP 2026-07-28 and fall back automatically to the legacy `initialize` handshake for older servers. The client sends per-request `_meta` and Streamable HTTP headers, accepts JSON or SSE responses, and uses newline-delimited JSON-RPC over a persistent STDIO process. No install YAML or database migration is required (ADR-044).

The optional `providers` list holds Provider sources (`provider_key`, `adapter_type`, `endpoint`, `capabilities`, `capability_models`, `api_key`, `timeout_seconds`, `is_default`, `enabled`, `allow_fallback`, `fallback_order`, `speech_options`, `queue`, `usage_policy`, `decision_options`, `capability_settings`). On startup the server creates or updates them for the registered owner.

The optional `file_storage` section selects the single server-wide persistent file store (`FileStorageProvider`). Only the fields of the selected `adapter_type` are accepted; fields of the other adapter are rejected. A YAML without `file_storage` runs with `system_file_io` and the default root; `schema_version` stays `1`, and the next YAML save records the defaults explicitly. Supported `adapter_type` values are `system_file_io` and `s3_compatible`. In bootstrap step 1, the `파일 저장소` section lets the operator select either `system_file_io` or `s3_compatible`, enters only the selected adapter's fields (with `secret_access_key` as a write-only input and no allowlist/private-network controls), probes the store, and atomically saves it with the server settings; step 2 preserves the saved `file_storage` settings and S3 secrets without exposing them.

`adapter_type` is the discriminator for both adapters: `system_file_io` (default) or `s3_compatible`. Only the selected adapter's fields are accepted.

`system_file_io` fields:

| Field | Default | Required | Description |
| --- | --- | --- | --- |
| `root_dir` | `./deploy/.smoke-secrets/files` | No | Root directory; relative paths resolve from the server working directory |

`s3_compatible` fields:

| Field | Default | Required | Description |
| --- | --- | --- | --- |
| `endpoint` | — | Yes | HTTP/HTTPS endpoint URL. Only scheme, host, and port are validated; userinfo, query, and fragment are rejected, and the path must be empty or `/` |
| `region` | `us-east-1` | No | S3 region (`A-Z`, `a-z`, `0-9`, `-`) |
| `bucket` | — | Yes | Bucket name |
| `prefix` | `pda` | No | Prefix prepended to every object key; leading/trailing `/` are stripped, and an empty value means no prefix |
| `access_key_id` | — | Yes | Access key ID |
| `secret_access_key` | — | Yes | Secret access key; stored only in the install YAML and never returned, displayed, or logged again |
| `path_style` | `false` | No | `false` uses virtual-hosted-style (`https://<bucket>.<host>/<key>`); `true` uses path-style (`<endpoint>/<bucket>/<key>`) |
| `timeout_seconds` | `30` | No | Request timeout in seconds (positive) |
| `connect_timeout_seconds` | `5` | No | Connection timeout in seconds (positive) |

The S3-compatible `endpoint` is trusted as entered without an allowlist or `allow_private_network` setting: loopback, private, link-local, and plain HTTP endpoints are all accepted. HTTPS endpoints require a valid certificate; expired certificates, hostname mismatches, and untrusted chains are rejected, and there is no option to disable TLS certificate verification.

Large-object multipart streaming upload: objects up to 5 MiB are written with a single PUT; larger objects stream via multipart upload with a 5 MiB part size. An in-progress multipart object is not visible in the bucket until completion. On upload failure or cancellation the server automatically aborts the multipart upload and retries the abort if it fails. As an operational backstop, configure an S3 bucket lifecycle rule to expire incomplete multipart uploads.

### `server.logging` settings

`server.logging` is validated by `ServerLoggingConfig` with unknown keys rejected. All keys are optional; missing values are filled with defaults by the boot backfill. Use quoted `"off"` for `sampling`, because an unquoted YAML `off` is parsed as a boolean and rejected.

Core runtime settings:

| Key | Default | Allowed values / notes |
| --- | --- | --- |
| `level` | `info` | `trace`, `debug`, `info`, `warning`, or `error` |
| `component_levels` | `{}` | Map of component logger name to level. Allowed names are predefined component loggers (for example `api`, `worker`, `gateway`, `tool`, `provider`, `speech`, `memory`, `emotion`, `personality`, `notification`, `audit`, `config`, the `pda_*` package loggers, and `uvicorn`, `uvicorn.error`, `uvicorn.access`) or any dotted `pda_*` logger name up to 128 characters |
| `third_party_levels` | `{}` | Map of allowlisted third-party logger name to level. Allowed keys: `aiosqlite`, `httpx`, `httpcore`, `uvicorn`, `uvicorn.error`, `uvicorn.access`, `asyncio`, `sqlalchemy`, `psycopg`, `redis`, `mcp`, `watchfiles`, `websockets`. `aiosqlite` defaults to `warning` unless overridden |
| `format` | `console` | `console` (one-line layout with shortened IDs) or `json` (JSON Lines with full IDs) |
| `timestamp_format` | `iso8601` | Only `iso8601` is accepted; envelope timestamps are always UTC |
| `timezone` | `null` | IANA timezone for console display only; `null` uses `server.timezone` |
| `file` | `null` | Operational log file path. Relative paths resolve from the server working directory; must be non-empty, at most 4096 characters, and free of control characters. `null` means console only |
| `max_bytes` | `10485760` (10 MiB) | 1024–1073741824 |
| `backup_count` | `5` | 0–100 |
| `retention_days` | `null` | 1–3650; applies only to rotated content sink backups, not the operational log file |
| `max_field_length` | `2048` | 64–65536 |
| `max_line_bytes` | `16384` | 256–1048576 |
| `sampling` | `"off"` | `"off"` or a number from `0.0` to `1.0`; booleans are rejected. Error, `audit`/`audit.*`, and terminal events are never sampled out |

`file` resolves relative to the server working directory. On POSIX, the server sets parent directories it newly creates to `0700`, leaves pre-existing parent directories' permissions unchanged, and creates or tightens the log file to `0600`, including rotated files (`<file>.1` … `<file>.N`). Logs are appended across restarts and rotate when a file reaches `max_bytes`; `backup_count` older files are kept before the oldest is discarded, bounding retained log storage to roughly `(backup_count + 1) × max_bytes`. On Windows, POSIX mode bits are not applied and access follows the inherited NTFS ACLs of the target directory. Use a dedicated log directory owned by the service user rather than a shared location such as `/tmp`; pre-existing parent directories are never chmodded, so restrict their permissions separately. If the file cannot be opened, the server continues with console logging only; sink write failures are isolated by the safe sink (`logging_sink_failed`) without failing requests. `retention_days` is not applied to the operational log file.

Independent content capture toggles (all default off and are independent of one another):

| Key | Default | Description |
| --- | --- | --- |
| `chat_logging` | `false` | FR-23 user-selected raw conversation logging; preserves full user request text and unfiltered LLM response text in the content sink regardless of the granular toggles below |
| `log_user_messages` | `false` | Capture user message content (content sink only) |
| `log_assistant_responses` | `false` | Capture assistant response content (content sink only) |
| `log_tool_io` | `false` | Capture tool input/output content (content sink only); scope is controlled by `tool_io_scope` |
| `tool_io_scope` | `off` | `off`, `args`, `result`, or `both`; selects which tool I/O parts are captured |
| `log_raw_model_jsonc` | `false` | Capture raw model JSONC output (content sink only) |
| `log_stream_frames` | `false` | Capture raw streaming frames (content sink only) |
| `log_network_metadata` | `false` | Capture network metadata (content sink only) |
| `content_file` | `null` | Isolated content sink path; when `null`, uses `<file>.content` if `file` is set, otherwise `./deploy/logs/content.log` |

Content-grade records go only to a physically separate content sink, never to operational logs, console/JSON output, audit records, or metrics. `chat_logging: true` preserves full user request text and unfiltered LLM response text in the content sink regardless of the granular toggles; ephemeral conversations are never persisted. The content sink path is `content_file` when set, otherwise `<server.logging.file>.content` when `file` is set, otherwise `./deploy/logs/content.log`. Records are JSON Lines; on POSIX the active file and rotated backups are `0600` and newly created parent directories are `0700`; Windows uses inherited NTFS ACLs. Rotation reuses `max_bytes` and `backup_count`, and `retention_days` deletes rotated backups older than the configured days (operational log files are never deleted). Writes use a bounded asynchronous queue; queue saturation and write failures are counted and never fall back to operational logs (`logging_content_sink_unavailable`, `logging.content_sink_failed`).

Operational boot wiring for the content sink is currently pending (ADR-046): the API server and worker pass only the `chat_logging` boolean, and `open_content_file_sink`, the granular content toggles, `content_file`, and `retention_days` are not yet injected into the production boot path. The content policy, sink, and isolated routing are implemented and covered by unit tests, but production boot content capture is not wired or verified yet.

`server.debug: true` enables reload and debug logging and derives `server.logging.level: debug` only when no explicit `server.logging.level` is set; the boot backfill records `level: debug` before filling defaults so debug is not silently downgraded to `info`. An explicit `server.logging.level` always wins.

Legacy top-level `server.chat_logging`, `server.log_file`, `server.log_max_bytes`, and `server.log_backup_count` are accepted and automatically migrated to `server.logging.chat_logging`, `file`, `max_bytes`, and `backup_count` at boot by `load_install_config_for_boot` (used by `python -m pda_api.server` and `python -m pda_worker.notify`). Migrated legacy keys are removed; a new nested key wins on conflict, and a blank `server.log_file` becomes `null`. The boot backfill fills missing `server.logging` defaults under an advisory `<config>.lock` lock and atomically replaces the YAML with `0600` permissions. If the write is not possible (read-only file system, permission, lock, or write failure), the server logs `logging_config_backfill_skipped` with a safe reason code and filename only and continues with the normalized in-memory config. Because the standard-library `PyYAML` does not preserve YAML comments, backfill and config saves can drop comments; keep operator notes outside the file. A YAML already migrated to nested `server.logging` is rejected by older binaries, so keep a pre-migration copy for rollback.

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for operational procedures and rollback, [docs/SECURITY.md](docs/SECURITY.md) for logging privacy and redaction contracts, and [docs/adrs/ADR-046.md](docs/adrs/ADR-046.md) for the logging architecture decision and verification record.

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
- `packages/` holds the Python workspace packages (`agent-runtime`, `decision-providers`, `emotion`, `file-storage`, `mail`, `mcp`, `memory`, `notifications`, `persistence`, `providers`, `security`) and the TypeScript `live2d-adapter`.
- `migrations/` contains async Alembic revisions, applied at API startup by `apply_migrations`.
- `vendor/langcore-live2d-studio` is a pinned upstream submodule; patches and the asset manifest are under `vendor/`.

## API and Operations

The API is versioned under `/api/v1`. Health endpoints are unauthenticated and contain no sensitive data:

- `GET /health/live` returns `200` while the process is alive.
- `GET /health/ready` returns `200` when PostgreSQL is reachable and a worker heartbeat is fresher than 15 seconds; otherwise `503`. Redis is a wakeup accelerator and does not fail readiness by itself.
- `GET /api/v1/ops/diagnostics` and `GET /api/v1/ops/metrics` require an authenticated owner session.

Operations that change credentials or other sensitive settings (for example MCP integration changes, manifest refresh, or deletion) require recent user verification. When the last WebAuthn verification is older than `auth_reauth_seconds` (default 300 seconds), the server rejects them with `403 step_up_required`. To run these operations, register this browser as a trusted device or re-authenticate with your Passkey. The web client requests the Passkey re-authentication automatically and retries the operation once.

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
uv run --locked pytest -v -n 0 tests/test_chat_postgres.py
```

The default `addopts` (`-n 4 --dist worksteal`) applies to single-file runs too; pass `-n 0` when a serial run is needed.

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
- [Data model](docs/DATA_MODEL.md), [Agent spec](docs/specs/AGENT_SPEC.md), [IA](docs/IA.md)
- [CSI research specification](docs/specs/PDA_CSI_Research_Specification.md)
- [Handoff records](docs/handoffs/)

## Contributing and Security

Contributing guidelines are in [CONTRIBUTING.md](CONTRIBUTING.md). Security reporting and secret handling policy are in [SECURITY.md](SECURITY.md).

## License

PDA is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0). The full license text is in [LICENSE](LICENSE).

Third-party and vendored components keep their own licenses; see [vendor/ASSET_MANIFEST.md](vendor/ASSET_MANIFEST.md) and [docs/srs/references.md](docs/srs/references.md).

AGPL-3.0 §13 requires a modified version offered over a network to provide users the Corresponding Source. The Corresponding Source is provided through the repository or the distribution channel confirmed at deployment or public release.
