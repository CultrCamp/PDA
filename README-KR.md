<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/design/brand/pda-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/design/brand/pda-logo-light.svg" />
    <img alt="PDA; More than an assistant, a companion." src="docs/design/brand/pda-logo-light.svg" width="420" />
  </picture><br />
  <strong>Personal Digital Affection</strong>
</div>

PDA는 Live2D 아바타와 지속적인 인격 및 기억을 기반으로 사용자와 상호작용하는 자체 호스팅형 개인 AI 컴패니언입니다.

English: [README.md](README.md)

## 개요

PDA는 여러 기기에서 동일한 캐릭터와 상호작용할 수 있도록 설계된 단일 사용자용 AI 컴패니언입니다. 캐릭터는 Live2D 모델, 성격 프로파일, 음성 구성을 1:1:1로 결합하고 하나의 버전으로 관리하는 단위입니다. LLM, STT, TTS 등 외부 AI 서비스와의 통신은 서버에서 전담하며, 웹 클라이언트는 사용자 인터페이스를 제공합니다.

서버 전체에서 활성 캐릭터는 하나이며, 모든 기기에 동일하게 동기화됩니다. DietPi ARM64, Ubuntu AMD64 기반의 Docker Compose 환경과 Windows 11 Pro 클라이언트·PWA를 대상으로 합니다. 요구사항과 설계 결정은 [SRS](docs/SRS.md)와 [ADR 색인](docs/ADR.md)에서 관리합니다.

현재 인증, 대화, Live2D 아바타, 음성 인터페이스, 기억 및 지식 관리, 알림, 메일 연동, AI 서비스 연동 등 주요 기능의 초기 엔드투엔드 구현이 이루어졌습니다. 후속 개발 단계의 요구사항과 설계 결정은 별도의 기술 문서에서 관리합니다. 완료된 단계는 없으며, 단계별 종료 기준은 [ROADMAP.md](docs/ROADMAP.md)에 있습니다.

## 기능

- **단일 LLM 요청 슬롯 기반 대화.** 모든 프로바이더 요청은 서버 측 게이트웨이 하나를 거치며, 영속적으로 관리되는 요청 슬롯을 사용합니다. 따라서 동시 요청 수가 설정된 한도를 넘지 않습니다. 스트리밍, 요청 취소, 사용량 집계는 대화 턴의 수명 주기에 포함됩니다.
- **Live2D 아바타.** `packages/live2d-adapter`는 LangCore 플레이어를 추상화한 TypeScript 파사드로, 모션과 표정 제어 및 모션 감소(reduced motion) 설정을 처리합니다. 사용자가 제공한 모델 3종이 `apps/web/public/models/`에 포함되어 있습니다.
- **Passkey 인증.** 단일 소유자용 WebAuthn 등록과 로그인, 선택적 OIDC RP, 복구 코드, 서버 세션, CSRF 및 Origin 검사를 제공합니다. 인증은 기본적으로 `enforce` 모드로 동작하며, 인증 저장소에 문제가 생기면 요청을 거부하는 fail closed 방식을 따릅니다.
- **기억 및 지식 관리.** 대화 기억, PostgreSQL 전문 검색과 pgvector 벡터 검색을 결합한 하이브리드 검색, 지식 인덱싱, 보존 기간 설정, 저장하지 않는 임시 대화 모드를 지원합니다.
- **감정 및 인격.** 검증된 상태 전이를 수행하는 결정론적 감정 엔진, 편집 가능한 캐릭터 카드(`system_prompt`), 성격 말투를 제공합니다. 캐릭터 카드에서 성격 말투를 채우는 중립 컨텍스트 보정 경로가 있으며, 말하기 스타일 자동 채우기는 프로바이더별 지원 방식 연구가 완료될 때까지 비활성화되어 있습니다(ADR-020).
- **프로바이더 연동.** OpenAI-compatible LLM, STT, TTS, 임베딩 어댑터와 기능·할당량 설정을 갖춘 프로바이더 레지스트리, 테스트용 Mock 어댑터를 제공합니다.
- **알림 및 메일.** Web Push(VAPID) 발송, 알림 정책과 방해 금지 시간, 계정별 정책을 적용하는 읽기 전용 메일 MCP 경로, 수신함을 제공합니다.
- **운영 엔드포인트.** liveness 및 readiness 프로브, 인증된 진단 정보, 사용자 원문·URL·비밀 정보·ID를 포함하지 않는 저카디널리티 Prometheus 메트릭을 제공합니다.
- **PostgreSQL 영속화.** SQLAlchemy 모델과 비동기 Alembic 마이그레이션(ADR-023), 대화 내용에 대한 AES-GCM envelope 암호화를 사용합니다.

## 빠른 시작

### 요구사항

| 구성 요소 | 버전 | 비고 |
| --- | --- | --- |
| Python | 3.15 | `uv`가 워크스페이스를 관리합니다. `.python-version`을 참고합니다 |
| Node.js | ^20.19 또는 >=22.12 | `apps/web`, `packages/live2d-adapter`, `tests`에서 `npm`을 사용합니다 |
| PostgreSQL | 17 + `pgvector` | API 서버와 통합 테스트에 필요합니다 |
| Redis | 7.4 | 선택적 구성 요소입니다. 워커 깨우기(wakeup) 신호에 사용하며, 없어도 서비스 준비 상태(Readiness)는 유지됩니다 |
| Docker Compose | 최신 | 선택 사항입니다. 격리된 Mock 스택 실행에 사용합니다 |

`pytest`는 프로세스 내에서 PostgreSQL을 구동하는 PGlite와 `fakeredis`를 사용하므로 외부 데이터베이스 없이 실행할 수 있습니다.

### 설치 및 테스트

```bash
uv sync --locked
npm ci --prefix tests
uv run --locked pytest -v
```

Python 워크스페이스 린트와 타입 검사:

```bash
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ruff format --check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy
```

### API 서버 실행

서버는 버전이 있는 설치용 YAML(기본 `deploy/config.yaml`)에서 설정을 읽습니다. 다른 파일은 `--config <경로>` 인자 또는 `PDA_CONFIG_FILE` 환경변수로 지정합니다. 서비스가 읽는 환경변수는 이 설정 파일 위치 하나뿐이며 `.env` 파일이나 다른 환경변수 override는 적용하지 않습니다. YAML이 없으면 서버는 초기 설정 모드로 기동해 `/setup`에서 Setup Token과 PostgreSQL·Redis 연결(개별 필드), 서버 주소, 시간대를 입력받고 설치용 YAML을 저장한 뒤 자동으로 다시 시작합니다. YAML이 있으면 첫 시작 시 로컬 TLS 인증서와 키 링을 생성하고 대기 중인 마이그레이션을 적용합니다. 소유자가 등록되지 않았으면 일회용 Setup Token을 표준 출력(STDOUT)에 `setup_token=<token>`으로 출력하며 파일로 저장하지 않습니다. PostgreSQL·Redis 연결은 host/port/database/username/password 등 개별 필드로 입력·기록하며 DSN/URL 문자열은 사용하지 않습니다. `server.postgres_host`, `server.postgres_database`, `server.postgres_username`은 YAML에 필수이며 `server.origin`은 canonical HTTPS origin이어야 합니다. 초기 설정 화면은 기본 origin 기준 `https://localhost:9444/setup`입니다.

```bash
uv run --locked python -m pda_api.server --config deploy/config.yaml
PDA_CONFIG_FILE=deploy/config.yaml uv run --locked python -m pda_api.server
```

YAML에 `server.debug: true`를 설정하면 리로드와 디버그 로깅이 활성화됩니다. `dev.sh`와 `dev.ps1`은 웹 클라이언트를 빌드한 뒤 선택한 YAML로 서버를 실행합니다.

### 웹 클라이언트 실행

```bash
cd apps/web
npm ci
npm run dev
```

Vite는 `/api` 요청을 `https://localhost:9444`로 프록시합니다.

### 컨테이너 이미지 실행

`Containerfile`은 API 서버와 웹 클라이언트를 하나의 이미지로 빌드합니다. 배포 이미지는 `linux/amd64`, `linux/arm64`를 지원합니다.

| 태그 | 생성 조건 | 설명 |
| --- | --- | --- |
| `dev-latest` | `develop` push 또는 머지 | 최신 `develop` 이미지를 가리킵니다 |
| `latest` | release 게시 | 최신 릴리스 이미지를 가리킵니다 |
| 릴리스 태그(예: `v0.3.0`) | release 게시 | 해당 릴리스에 고정된 이미지 |

| 경로 | 용도 |
| --- | --- |
| `/app/deploy` | 설치용 YAML(`/app/deploy/config.yaml`), 키 링, 로컬 TLS 파일, 로그, 일정 데이터를 보관하는 영속 볼륨 |
| `/app/apps/web/dist`, `/app/apps/web/public` | 이미지에 포함된 웹 클라이언트 빌드 결과와 정적 자산 |
| `/app/migrations` | 시작 시 적용되는 Alembic 마이그레이션 |
| `/app/.venv` | 이미지에 포함된 Python 환경 |

`PDA_CONFIG_FILE` 기본값은 `/app/deploy/config.yaml`입니다. 다른 파일을 사용하려면 `--config <경로>`를 전달하거나 `PDA_CONFIG_FILE`을 설정합니다. 서비스는 설정을 위해 다른 환경변수를 읽지 않습니다. 컨테이너는 UID/GID `10001`로 실행되므로 `/app/deploy`는 이 사용자가 쓸 수 있어야 합니다.

서버는 `server.origin`에 지정한 포트로 바인딩하며, origin 호스트가 localhost가 아니면 `0.0.0.0`을 사용합니다. 이미지는 기본 origin 포트인 `9444`를 노출합니다. `https://pda.example.test:9444`처럼 localhost가 아닌 origin을 `/app/deploy/config.yaml`에 설정한 경우 같은 포트를 게시합니다.

```bash
docker run -d --name pda \
  -p 9444:9444 \
  -v pda-deploy:/app/deploy \
  ghcr.io/cultrcamp/pda:latest
```

기본 origin(`https://localhost:9444`)을 사용하면 최초 설정 화면을 포함해 서버가 컨테이너 내부 `127.0.0.1`에만 바인딩되므로 포트 매핑으로 접근할 수 없습니다. 컨테이너에서 최초 설정을 하려면 localhost가 아닌 origin을 담은 설치용 YAML을 마운트하거나, Linux에서 `--network host`로 실행한 뒤 `https://localhost:9444/setup`을 엽니다.

PostgreSQL과 Redis는 이미지에 포함되지 않습니다. 설치용 YAML의 연결 필드에 컨테이너에서 접근할 수 있는 호스트를 지정합니다.

알림 워커는 같은 이미지와 볼륨을 사용합니다.

```bash
docker run --rm -v pda-deploy:/app/deploy ghcr.io/cultrcamp/pda:latest python -m pda_worker.notify
```

## 설정

서버는 `packages/persistence/src/pda_persistence/install_config.py`가 검증하는 설치용 YAML(`schema_version: 1`)을 읽습니다. `deploy/config.yaml`에는 연결 비밀번호와 Provider API 키가 들어가므로 git에서 제외됩니다. 최초 설치 시에는 YAML 없이 서버를 시작해 `/setup` 화면에서 서버 연결 정보를 입력하면 서버가 이 파일을 생성합니다. 이어서 소유자 등록과 Provider 설정을 마치면 같은 경로의 YAML을 Provider 설정과 함께 갱신합니다. 기동·오류 코드·전환·롤백은 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)를 따릅니다.

`server` 필드(기본값 기준, `postgres_host`·`postgres_database`·`postgres_username` 필수):

| 필드 | 기본값 | 필수 | 설명 |
| --- | --- | --- | --- |
| `postgres_host` | — | 예 | PostgreSQL 호스트 |
| `postgres_port` | `5432` | 아니오 | PostgreSQL 포트 (1~65535) |
| `postgres_database` | — | 예 | PostgreSQL 데이터베이스 |
| `postgres_username` | — | 예 | PostgreSQL 사용자 |
| `postgres_password` | — | 아니오 | PostgreSQL 비밀번호 |
| `postgres_sslmode` | — | 아니오 | PostgreSQL SSL 모드 (`disable`/`allow`/`prefer`/`require`/`verify-ca`/`verify-full`) |
| `origin` | `https://localhost:9444` | 아니오 | 쿠키와 WebAuthn에 사용하는 canonical HTTPS origin |
| `auth_mode` | `enforce` | 아니오 | `enforce` 또는 `disabled`. `disabled`는 명시적으로 설정한 경우에만 적용됩니다 |
| `redis_host` | — | 아니오 | Redis 호스트. 비어 있으면 Redis를 사용하지 않습니다 |
| `redis_port` | `6379` | 아니오 | Redis 포트 (1~65535) |
| `redis_db` | `0` | 아니오 | Redis DB 번호 |
| `redis_username` / `redis_password` | — / — | 아니오 | Redis 인증 |
| `redis_tls` | `false` | 아니오 | Redis TLS 사용 |
| `timezone` | `Asia/Seoul` | 아니오 | 표시 시간대(IANA) |
| `chat_keys_ref` | `./deploy/.smoke-secrets/chat-keys.json` | 아니오 | 대화 내용 암호화용 AEAD 키 링 경로 |
| `provider_keys_ref` | `./deploy/.smoke-secrets/provider-keys.json` | 아니오 | 프로바이더 자격 증명용 키 링 경로 |
| `provider_slot_root` | `./deploy/.smoke-secrets/provider-slots` | 아니오 | 단일 요청 슬롯 영속 디렉터리 |
| `mcp_schedule_data_dir` | `./deploy/.smoke-secrets/schedule` | 아니오 | 번들 일정 MCP 로컬 저장 디렉터리 (쓰기 가능한 영속 경로) |
| `vapid_keys_ref` | `./deploy/.smoke-secrets/vapid-keys.json` | 아니오 | Web Push 키 쌍 경로 |
| `vapid_subject` | `mailto:owner@example.invalid` | 아니오 | VAPID 연락처 subject |
| `debug` | `false` | 아니오 | 리로드와 디버그 로깅 |
| `log_file` | — | 아니오 | 로그 파일 경로. 지정하면 로그를 해당 파일에 추가 기록한다 |
| `chat_logging` | `false` | 아니오 | 채팅 요청·응답 원문 로그(도구 호출 시도, 음성, 위젯 part 포함) |
| `llm_timeout_seconds` | `60` | 아니오 | LLM 요청 타임아웃 |
| `llm_connect_timeout_seconds` | `10` | 아니오 | LLM 연결 타임아웃 |
| `tool_call_ttl` | `300` | 아니오 | 도구 호출 승인 유효 시간 |
| `tool_timeout_seconds` | `10` | 아니오 | 도구 실행 타임아웃 |
| `ephemeral_ttl_seconds` | `1800` | 아니오 | 임시 대화 TTL |

그 밖의 `server` 필드: `redis_key_prefix`, `redis_channel_prefix`, `auth_idle_seconds`, `auth_absolute_seconds`, `auth_challenge_seconds`, `auth_reauth_seconds`, `auth_recovery_seconds`, `active_key_version`, `provider_active_key_version`, `llm_include_stream_usage`, `mcp_command_allowlist`, `mcp_timeout_seconds`, `mcp_max_concurrency`, `mcp_schedules_ref`.

MCP HTTP endpoint와 OAuth2 토큰 URL은 HTTPS여야 하며 SSRF 목적지 검증을 통과해야 합니다. 공인 HTTPS 호스트는 별도 hostname allowlist 없이 등록할 수 있으며, 기존의 `server.mcp_http_allowlist` 필드는 제거되었습니다(ADR-039). 기존 설치 YAML에 남은 키는 읽을 때 무시되고 다음 저장 시 제거됩니다. STDIO `mcp_command_allowlist`와 `mcp_cwd_allowlist`는 샌드박스 allowlist로 유지됩니다. 소유자가 직접 입력한 MCP HTTP endpoint·OAuth2 토큰 URL의 loopback·사설 주소는 `server.allow_private_network` 설정 없이 허용되며, TLS 인증서 검증·리다이렉트 금지·DNS pinning·metadata/link-local 차단은 유지됩니다(ADR-043).

MCP 클라이언트와 서버는 MCP 2026-07-28 표준을 사용하고, 레거시 서버는 `initialize` 핸드셰이크로 자동 폴백합니다. 클라이언트는 요청별 `_meta`와 Streamable HTTP 헤더를 보내고 JSON·SSE 응답을 모두 처리하며, STDIO는 영속 프로세스에서 줄바꿈으로 구분된 JSON-RPC를 사용합니다. 이 변경에는 설치 YAML·DB 스키마 변경이나 마이그레이션이 없습니다(ADR-044).

`mcp_schedule_data_dir`는 번들 일정 MCP가 일정·할 일(VTODO)·리마인더를 리소스별 JSON 파일(`<resource>.json`)로 저장하는 로컬 디렉터리입니다. 상대 경로는 서버 작업 디렉터리 기준으로 해석되며, 서버 프로세스가 쓸 수 있는 영속 볼륨이어야 합니다. 일정 내용은 애플리케이션 암호화 없이 저장되므로 디렉터리 권한을 제한하고 백업·복원 대상에 포함합니다.

선택적 `providers` 목록은 Provider 소스(`provider_key`, `adapter_type`, `endpoint`, `capabilities`, `capability_models`, `api_key`, `timeout_seconds`, `is_default`, `enabled`, `allow_fallback`, `fallback_order`, `speech_options`, `queue`, `usage_policy`, `decision_options`, `capability_settings`)를 담습니다. 서버는 시작 시 등록된 소유자에 대해 이 항목을 생성·갱신합니다.

키 링, VAPID, 프로바이더 키 파일은 첫 시작 시 `0600` 권한으로 생성되며 git에서 제외됩니다. 실제 자격 증명과 개인 데이터는 커밋하지 않습니다.

## 아키텍처

```mermaid
flowchart LR
    Web[React 웹 클라이언트 / PWA] --> API[FastAPI BFF]
    API --> Worker[채팅 워커 / LLM 게이트웨이]
    Worker --> Providers[LLM / STT / TTS / 임베딩 어댑터]
    API --> PG[(PostgreSQL + pgvector)]
    Worker --> PG
    API --> Redis[(Redis wakeup)]
    Web --> Avatar[live2d-adapter]
```

- `apps/api`는 FastAPI BFF로 인증, REST·WebSocket 라우트, health 및 진단 엔드포인트를 담당합니다.
- `apps/worker`는 채팅 워커와 단일 LLM 게이트웨이 슬롯을 소유합니다.
- `apps/web`은 React, TypeScript, Vite 기반 클라이언트와 PWA 매니페스트, 서비스 워커, Playwright E2E 테스트 스위트로 구성됩니다.
- `packages/`에는 Python 워크스페이스 패키지(`agent-runtime`, `decision-providers`, `emotion`, `mail`, `memory`, `notifications`, `persistence`, `providers`, `security`)와 TypeScript `live2d-adapter`가 포함됩니다.
- `migrations/`에는 비동기 Alembic 리비전이 있으며, API 시작 시 `apply_migrations`가 적용합니다.
- `vendor/langcore-live2d-studio`는 고정된 upstream 서브모듈입니다. 패치와 자산 매니페스트는 `vendor/` 아래에 있습니다.

## API 및 운영

API는 `/api/v1` 경로 아래에서 버전 관리됩니다. health 엔드포인트는 인증 없이 접근할 수 있으며 민감한 데이터를 포함하지 않습니다.

- `GET /health/live`는 프로세스가 실행 중인 동안 `200`을 반환합니다.
- `GET /health/ready`는 PostgreSQL에 연결할 수 있고 워커 heartbeat가 15초 이내인 경우 `200`을, 그렇지 않으면 `503`을 반환합니다. Redis는 워커의 응답 지연을 줄이기 위한 선택적 구성 요소입니다. Redis에 장애가 발생하더라도 다른 필수 구성 요소가 정상이라면 서비스 준비 상태(Readiness)는 유지됩니다.
- `GET /api/v1/ops/diagnostics`와 `GET /api/v1/ops/metrics`는 인증된 소유자 세션이 필요합니다.

## 개발

```bash
# Python 워크스페이스
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy

# Live2D 어댑터
cd packages/live2d-adapter
npm run lint && npm run typecheck && npm test

# 웹 클라이언트
cd apps/web
npm run lint
npm run build
```

### 테스트

Python 테스트는 PGlite와 `fakeredis`를 사용합니다. PGlite는 연결마다 백엔드 세션 하나를 공유하므로, 이 테스트 결과만으로 실제 PostgreSQL의 세션 격리와 advisory lock 동시성을 검증했다고 볼 수 없습니다.

```bash
uv run --locked pytest -v
uv run --locked pytest -v tests/test_chat_postgres.py
```

브라우저 기반 엔드투엔드 테스트에는 Playwright를 사용합니다. 아바타 테스트 스위트는 저장소에 포함된 사용자 제공 Live2D 모델을 사용하여 실행합니다.

```bash
cd apps/web
npm run test:e2e:avatar
```

격리된 Mock Compose 스택은 PostgreSQL과 Redis를 사용하여 채팅 픽스처를 실행합니다.

```bash
uv run --locked python deploy/prepare_chat_smoke.py
docker compose -f deploy/chat-smoke.compose.yml up --build --wait
(cd apps/web && npx playwright install --with-deps chromium && npm run test:e2e)
docker compose -f deploy/chat-smoke.compose.yml down --volumes
```

## 문서

- [SRS](docs/SRS.md)와 요구사항별 문서 [docs/srs/](docs/srs/README.md)
- [ADR 색인](docs/ADR.md)과 결정별 문서 [docs/adrs/](docs/adrs/README.md)
- [User Story 색인](docs/USER_STORY.md)과 묶음별 문서 [docs/user_story/](docs/user_story/README.md)
- [로드맵 및 종료 기준](docs/ROADMAP.md)
- [보안 모델 및 위협 모델](docs/SECURITY.md)
- [배포 및 재해 복구](docs/DEPLOYMENT.md)
- [데이터 모델](docs/DATA_MODEL.md), [에이전트 명세](docs/AGENT_SPEC.md), [IA](docs/IA.md)
- [CSI 연구 명세](docs/PDA_CSI_Research_Specification.md)
- [인계 기록](docs/handoffs/)

## 기여 및 보안

기여 절차는 [CONTRIBUTING.md](CONTRIBUTING.md)에, 보안 문제 보고와 비밀 정보 처리 정책은 [SECURITY.md](SECURITY.md)을 참고하세요.

## 라이선스

PDA는 GNU Affero General Public License v3.0(AGPL-3.0)에 따라 라이선스됩니다. 전체 라이선스 전문은 [LICENSE](LICENSE)에 있습니다.

제3자 및 벤더 구성 요소는 자체 라이선스를 따르며 [vendor/ASSET_MANIFEST.md](vendor/ASSET_MANIFEST.md)와 [docs/srs/references.md](docs/srs/references.md)를 참고하세요.

AGPL-3.0 §13은 수정된 버전을 네트워크를 통해 제공할 때 이용자에게 대응 소스(Corresponding Source)를 제공하도록 요구합니다. 대응 소스는 저장소 또는 배포·공개 시점에 확정된 배포 경로를 통해 제공합니다.
