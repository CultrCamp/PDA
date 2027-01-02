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

## 화면과 테마

화면 설정(`/settings/appearance`)에서 레이아웃 팩(`Affection`)과 컬러 스킴을 선택하며, 선택은 브라우저의 `pda:appearance` 키에 스키마 v2 형식으로 저장됩니다.

- **내장 프리셋.** 6개 스킴 20개 프리셋(Day of Seoul Dawn·Daylight·Sunset·Midnight, Catppuccin 4, Rosé Pine 3, Flexoki 2, Tokyo Night 4, Kanagawa 3)과 프로젝트 자체 정의 `Affection/Dark`를 제공합니다.
- **커스텀 컬러 스킴.** 필수 의미론적 토큰 15개를 정의하고 파생 색상 토큰 25개를 선택적으로 오버라이드할 수 있습니다. `stage-bg`는 합성 토큰이므로 오버라이드할 수 없습니다. 스키마 오류가 있으면 저장할 수 없습니다.
- **대비 경고.** 편집기 미리보기와 저장된 커스텀 컬러 스킴에 WCAG 2.2 AA 대비 경고를 표시합니다. 경고는 저장과 선택을 막지 않습니다.
- **라이선스 고지.** 화면 설정에 6개 스킴의 출처와 라이선스 고지를 표시합니다. Day of Seoul, Catppuccin, Rosé Pine, Flexoki, Kanagawa는 MIT이며, Tokyo Night는 Apache-2.0으로 귀속 고지와 라이선스 전문을 포함합니다.

토큰 모델, 스키마, 프리셋 출처는 [docs/COLOR_SCHEME.md](docs/COLOR_SCHEME.md)를 참고하세요.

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

`pytest`는 `pyproject.toml`의 `addopts`(`-n 4 --dist worksteal`)로 기본 4워커 병렬 실행됩니다. 직렬이 필요하면 `-n 0`, 워커 수 조정은 `-n <개수>`로 덮어씁니다. `-n auto`는 기본값으로 쓰지 않습니다. 8코어에서 서브프로세스·타임아웃 민감 테스트(MCP stdio, 번들 시딩, s3 provider, 메일 MCP transport, chat postgres restart)가 CPU 경합으로 불안정해집니다. 전체 스위트는 4워커 기준 약 12분, 직렬 기준 약 34분 걸립니다.

Python 워크스페이스 린트와 타입 검사:

```bash
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ruff format --check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy
```

### API 서버 실행

서버는 버전이 있는 설치용 YAML(기본 `deploy/config.yaml`)에서 설정을 읽습니다. 다른 파일은 `--config <경로>` 인자 또는 `PDA_CONFIG_FILE` 환경변수로 지정합니다. 서비스가 읽는 환경변수는 이 설정 파일 위치 하나뿐이며 `.env` 파일이나 다른 환경변수 override는 적용하지 않습니다. YAML이 없으면 서버는 초기 설정 모드로 기동해 `/setup`에서 Setup Token과 PostgreSQL·Redis 연결(개별 필드), 서버 주소, 시간대, 파일 저장소(`file_storage`, `system_file_io` 루트 또는 `s3_compatible` 설정)를 입력받고 설치용 YAML을 저장한 뒤 자동으로 다시 시작합니다. YAML이 있으면 첫 시작 시 로컬 TLS 인증서와 키 링을 생성하고 대기 중인 마이그레이션을 적용합니다. 소유자가 등록되지 않았으면 일회용 Setup Token을 표준 출력(STDOUT)에 `setup_token=<token>`으로 출력하며 파일로 저장하지 않습니다. PostgreSQL·Redis 연결은 host/port/database/username/password 등 개별 필드로 입력·기록하며 DSN/URL 문자열은 사용하지 않습니다. `server.postgres_host`, `server.postgres_database`, `server.postgres_username`은 YAML에 필수이며 `server.origin`은 canonical HTTPS origin이어야 합니다. 초기 설정 화면은 기본 origin 기준 `https://localhost:9444/setup`입니다.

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

서버는 `server.origin`에 지정한 포트로 바인딩하며, localhost origin이면 `127.0.0.1`, 아니면 `0.0.0.0`을 사용합니다. 이미지는 서버를 `--host 0.0.0.0`으로 시작하므로 기본 origin(`https://localhost:9444`)을 포함한 모든 origin에서 게시한 포트로 최초 설정 화면과 서버에 접근할 수 있습니다. 이미지는 기본 origin 포트인 `9444`를 노출합니다. `https://pda.example.test:9444`처럼 localhost가 아닌 origin을 `/app/deploy/config.yaml`에 설정한 경우 같은 포트를 게시합니다.

```bash
docker run -d --name pda \
  -p 9444:9444 \
  -v pda-deploy:/app/deploy \
  ghcr.io/cultrcamp/pda:latest
```

PostgreSQL과 Redis는 이미지에 포함되지 않습니다. 설치용 YAML의 연결 필드에 컨테이너에서 접근할 수 있는 호스트를 지정합니다.

알림 워커는 같은 이미지와 볼륨을 사용합니다.

```bash
docker run --rm -v pda-deploy:/app/deploy ghcr.io/cultrcamp/pda:latest python -m pda_worker.notify
```

## 설정

서버는 `packages/persistence/src/pda_persistence/install_config.py`가 검증하는 버전이 있는 설치용 YAML(`schema_version: 1`)을 읽습니다. `deploy/config.yaml`에는 연결 비밀번호와 Provider API 키가 들어가므로 git에서 제외됩니다. 설정 파일 경로는 `--config <경로>` CLI 인자, `PDA_CONFIG_FILE` 환경변수, 기본값 `deploy/config.yaml` 순서로 결정됩니다. `PDA_CONFIG_FILE`은 서비스가 읽는 유일한 환경변수이며 `.env` 파일 로딩이나 로깅·기타 설정용 런타임 환경변수는 없습니다. 따라서 YAML이 단일 설정 출처입니다. 최초 설치 시에는 YAML 없이 서버를 시작해 `/setup` 화면에서 서버 연결 정보와 파일 저장소(`file_storage`, `system_file_io` 루트 또는 `s3_compatible` 설정)를 입력하면 서버가 이 파일을 생성합니다. 이어서 소유자 등록과 Provider 설정을 마치면 같은 경로의 YAML을 Provider 설정과 함께 갱신합니다. 기동·오류 코드·전환·롤백은 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)를 따릅니다.

### 최초 기동 부트스트랩과 로깅

`config.yaml`이 없으면 서버는 최초 기동 부트스트랩 설정 모드로 시작합니다. 이때 모든 설정·기동 이벤트를 관찰할 수 있도록 운영 로깅이 강제로 켜집니다: `level: trace`, `debug: true`, `sampling: "off"`, 허용된 서드파티 로거 `aiosqlite`·`httpx`·`uvicorn`을 `trace`로 설정하고 콘솔에만 출력하며(`file: null`), 표준 로그 마스킹과 표준 출력(STDOUT) 전용 `setup_token=<token>` 안내는 그대로 유지됩니다. Setup Token은 표준 출력에만 출력되고 파일로 저장되지 않습니다. 초기 설정이 `config.yaml`을 저장하고 서버가 다시 시작되면 로깅은 `config.yaml`의 `server.logging`에서 다시 읽힙니다.

### `config.yaml` 구조

최상위 키는 `schema_version`(`1`), `server`, `providers`, 선택적 `file_storage`이며 알 수 없는 최상위 키는 거부됩니다. 선택적 `server.notifications` 블록(알림 채널 시드, 라우팅, 네트워크 정책)은 `server`에 속하며 서버가 YAML을 읽고 다시 저장할 때 보존됩니다. 아래 예시는 합성 자리표시자만 사용합니다. 배포 값으로 바꾸고 실제 자격 증명과 개인 데이터는 커밋하지 않습니다.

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

`server` 필드(기본값 기준, `postgres_host`·`postgres_database`·`postgres_username` 필수):

| 필드 | 기본값 | 필수 | 설명 |
| --- | --- | --- | --- |
| `postgres_host` | — | 예 | PostgreSQL 호스트 (공백과 `/`, `@`, `?`, `#` 불가) |
| `postgres_port` | `5432` | 아니오 | PostgreSQL 포트 (1~65535) |
| `postgres_database` | — | 예 | PostgreSQL 데이터베이스 |
| `postgres_username` | — | 예 | PostgreSQL 사용자 |
| `postgres_password` | `null` | 아니오 | PostgreSQL 비밀번호 (최대 1024자, 빈 값은 `null`) |
| `postgres_sslmode` | `null` | 아니오 | PostgreSQL SSL 모드 (`disable`/`allow`/`prefer`/`require`/`verify-ca`/`verify-full`) |
| `redis_host` | `null` | 아니오 | Redis 호스트. 비어 있으면 Redis를 사용하지 않습니다 |
| `redis_port` | `6379` | 아니오 | Redis 포트 (1~65535) |
| `redis_username` | `null` | 아니오 | Redis 사용자 이름. `redis_host` 필요 |
| `redis_password` | `null` | 아니오 | Redis 비밀번호. `redis_host` 필요 |
| `redis_db` | `0` | 아니오 | Redis DB 번호 (0~65535) |
| `redis_tls` | `false` | 아니오 | Redis TLS 사용. `redis_host` 필요 |
| `redis_key_prefix` | `""` | 아니오 | Redis 키 접두사 |
| `redis_channel_prefix` | `""` | 아니오 | Redis 채널 접두사 |
| `origin` | `https://localhost:9444` | 아니오 | 쿠키와 WebAuthn에 사용하는 canonical HTTPS origin |
| `auth_mode` | `enforce` | 아니오 | `enforce` 또는 `disabled`. `disabled`는 명시적으로 설정한 경우에만 적용됩니다 |
| `timezone` | `Asia/Seoul` | 아니오 | 표시 시간대(유효한 IANA 이름, 최대 64자) |
| `auth_idle_seconds` | `1800` | 아니오 | 유휴 세션 타임아웃(초) |
| `auth_absolute_seconds` | `86400` | 아니오 | 세션 절대 수명(초) |
| `auth_challenge_seconds` | `120` | 아니오 | WebAuthn Challenge 유효 시간(초) |
| `auth_reauth_seconds` | `300` | 아니오 | 최근 재인증 허용 시간(초) |
| `auth_recovery_seconds` | `2592000` | 아니오 | 복구 코드 유효 시간(초) |
| `chat_keys_ref` | `./deploy/.smoke-secrets/chat-keys.json` | 아니오 | 대화 내용 암호화용 AEAD 키 링 경로 |
| `active_key_version` | `1` | 아니오 | 활성 대화 키 버전 |
| `provider_keys_ref` | `./deploy/.smoke-secrets/provider-keys.json` | 아니오 | 프로바이더 자격 증명용 키 링 경로 |
| `provider_active_key_version` | `1` | 아니오 | 활성 프로바이더 키 버전 |
| `provider_slot_root` | `./deploy/.smoke-secrets/provider-slots` | 아니오 | 단일 요청 슬롯 영속 디렉터리 |
| `llm_timeout_seconds` | `60` | 아니오 | LLM 요청 타임아웃 |
| `llm_connect_timeout_seconds` | `10` | 아니오 | LLM 연결 타임아웃 |
| `llm_include_stream_usage` | `true` | 아니오 | LLM 프로바이더에 스트림 사용량 요청 |
| `allow_private_network` | `false` | 아니오 | Decision Provider 요청에 사설·LAN·루프백 엔드포인트 허용(SSRF 보호 약화). MCP HTTP는 이 설정과 무관합니다 |
| `tool_call_ttl` | `300` | 아니오 | 도구 호출 승인 유효 시간(초) |
| `tool_timeout_seconds` | `10` | 아니오 | 도구 실행 타임아웃(초) |
| `ephemeral_ttl_seconds` | `1800` | 아니오 | 임시 대화 TTL(초) |
| `mcp_command_allowlist` | `[]` | 아니오 | 허용된 STDIO MCP 명령(샌드박스 allowlist) |
| `mcp_cwd_allowlist` | `[]` | 아니오 | 허용된 STDIO MCP 작업 디렉터리(샌드박스 allowlist) |
| `mcp_timeout_seconds` | `10` | 아니오 | MCP 요청 타임아웃(초) |
| `mcp_max_concurrency` | `4` | 아니오 | 최대 동시 MCP 호출 수 |
| `mcp_schedules_ref` | `null` | 아니오 | 선택적 소스 스케줄 정의 파일 |
| `mcp_schedule_data_dir` | `./deploy/.smoke-secrets/schedule` | 아니오 | 번들 일정 MCP 로컬 저장 디렉터리 (쓰기 가능한 영속 경로) |
| `vapid_keys_ref` | `./deploy/.smoke-secrets/vapid-keys.json` | 아니오 | Web Push 키 쌍 경로 |
| `vapid_subject` | `mailto:owner@example.invalid` | 아니오 | VAPID 연락처 subject |
| `notifications` | `null` | 아니오 | 선택적 알림 채널 시드·라우팅·네트워크 정책 블록(`server.notifications`). YAML을 다시 저장할 때 보존됩니다 |
| `capture_retention_default_days` | `7` | 아니오 | 컨텍스트 캡처 기본 보존 일수 |
| `capture_retention_min_days` | `1` | 아니오 | 컨텍스트 캡처 최소 보존 일수 |
| `capture_retention_max_days` | `30` | 아니오 | 컨텍스트 캡처 최대 보존 일수 (min <= default <= max) |
| `context_capture_step_max_bytes` | `262144` | 아니오 | 단계별 캡처 페이로드 최대 바이트 (64~2147483647) |
| `context_capture_total_max_bytes` | `52428800` | 아니오 | 전체 캡처 최대 바이트 (64~2147483647, 단계 한도 이상) |
| `debug` | `false` | 아니오 | 리로드와 디버그 로깅. 명시적 `server.logging.level`이 없을 때만 `server.logging.level: debug`를 도출합니다 |
| `logging` | `null` | 아니오 | 중첩 로깅 설정. [`server.logging` 설정](#serverlogging-설정) 참고. 누락 값은 부팅 백필이 채웁니다 |
| `chat_logging` | `false` | 아니오 | 레거시 최상위 키. 부팅 시 `server.logging.chat_logging`으로 마이그레이션되고 제거됩니다 |
| `log_file` | `null` | 아니오 | 레거시 최상위 키. 부팅 시 `server.logging.file`로 마이그레이션되고 제거됩니다 |
| `log_max_bytes` | `10485760` | 아니오 | 레거시 최상위 키. 부팅 시 `server.logging.max_bytes`로 마이그레이션되고 제거됩니다 |
| `log_backup_count` | `5` | 아니오 | 레거시 최상위 키. 부팅 시 `server.logging.backup_count`로 마이그레이션되고 제거됩니다 |

`mcp_schedule_data_dir`는 번들 일정 MCP가 일정·할 일(VTODO)·리마인더를 리소스별 JSON 파일(`<resource>.json`)로 저장하는 로컬 디렉터리입니다. 상대 경로는 서버 작업 디렉터리 기준으로 해석되며, 서버 프로세스가 쓸 수 있는 영속 볼륨이어야 합니다. 일정 내용은 애플리케이션 암호화 없이 저장되므로 디렉터리 권한을 제한하고 백업·복원 대상에 포함합니다.

`allow_private_network`의 기본값은 `false`입니다. Decision Provider 엔드포인트(설치용 YAML로 적용하는 Decision Provider 포함) 등 서버 발 요청은 loopback·사설·링크 로컬 등 비공개 목적지를 SSRF 방지 정책으로 차단합니다. 운영자가 신뢰하는 사설/LAN 엔드포인트를 명시적으로 사용할 때만 `true`로 설정합니다. 이 값을 켜면 해당 서버 발 요청의 사설 주소 차단이 해제되어 SSRF 보호가 약화되므로 신뢰할 수 있는 엔드포인트만 등록합니다. MCP HTTP endpoint와 OAuth2 토큰 URL은 이 설정과 무관하게 소유자가 입력한 사설·루프백 주소를 허용하며 TLS 인증서 검증·리다이렉트 금지·DNS pinning·metadata/link-local 차단은 유지합니다(ADR-043). Web Push와 알림 채널의 대상 검증은 채널별 설정을 따릅니다.

MCP HTTP endpoint와 OAuth2 토큰 URL은 HTTPS여야 하며 SSRF 목적지 검증을 통과해야 합니다. 공인 HTTPS 호스트는 별도 hostname allowlist 없이 등록할 수 있으며, 기존의 `server.mcp_http_allowlist` 필드는 제거되었습니다(ADR-039). 기존 설치 YAML에 남은 키는 읽을 때 무시되고 다음 저장 시 제거됩니다. STDIO `mcp_command_allowlist`와 `mcp_cwd_allowlist`는 샌드박스 allowlist로 유지됩니다.

MCP 클라이언트와 서버는 MCP 2026-07-28 표준을 사용하고, 레거시 서버는 `initialize` 핸드셰이크로 자동 폴백합니다. 클라이언트는 요청별 `_meta`와 Streamable HTTP 헤더를 보내고 JSON·SSE 응답을 모두 처리하며, STDIO는 영속 프로세스에서 줄바꿈으로 구분된 JSON-RPC를 사용합니다. 이 변경에는 설치 YAML·DB 스키마 변경이나 마이그레이션이 없습니다(ADR-044).

### `server.logging` 설정

`server.logging`은 알 수 없는 키를 거부하는 `ServerLoggingConfig`로 검증합니다. 모든 키는 선택 사항이며 누락 값은 부팅 백필이 기본값으로 채웁니다. `sampling`에는 따옴표로 감싼 `"off"`를 사용합니다. 따옴표 없는 YAML `off`는 불리언으로 해석되어 거부됩니다.

핵심 런타임 설정:

| 키 | 기본값 | 허용 값·비고 |
| --- | --- | --- |
| `level` | `info` | `trace`, `debug`, `info`, `warning`, `error` |
| `component_levels` | `{}` | 컴포넌트 로거 이름과 레벨의 매핑. 미리 정의된 컴포넌트 로거(`api`, `worker`, `gateway`, `tool`, `provider`, `speech`, `memory`, `emotion`, `personality`, `notification`, `audit`, `config`, `pda_*` 패키지 로거, `uvicorn`, `uvicorn.error`, `uvicorn.access` 등) 또는 최대 128자의 점 표기 `pda_*` 로거 이름만 허용 |
| `third_party_levels` | `{}` | 허용된 서드파티 로거 이름과 레벨의 매핑. 허용 키: `aiosqlite`, `httpx`, `httpcore`, `uvicorn`, `uvicorn.error`, `uvicorn.access`, `asyncio`, `sqlalchemy`, `psycopg`, `redis`, `mcp`, `watchfiles`, `websockets`. `aiosqlite`는 재정의하지 않으면 기본 `warning`입니다 |
| `format` | `console` | `console`(ID를 축약한 1줄 레이아웃) 또는 `json`(전체 ID를 담은 JSON Lines) |
| `timestamp_format` | `iso8601` | `iso8601`만 허용. 이벤트 봉투 시각은 항상 UTC입니다 |
| `timezone` | `null` | 콘솔 표시용 IANA 시간대. `null`이면 `server.timezone`을 사용합니다 |
| `file` | `null` | 운영 로그 파일 경로. 상대 경로는 서버 작업 디렉터리 기준이며 비어 있지 않고 최대 4096자, 제어 문자 불가. `null`이면 콘솔에만 출력합니다 |
| `max_bytes` | `10485760` (10 MiB) | 1024~1073741824 |
| `backup_count` | `5` | 0~100 |
| `retention_days` | `null` | 1~3650. 콘텐츠 sink 회전 백업에만 적용되며 운영 로그 파일에는 적용되지 않습니다 |
| `max_field_length` | `2048` | 64~65536 |
| `max_line_bytes` | `16384` | 256~1048576 |
| `sampling` | `"off"` | `"off"` 또는 `0.0`~`1.0` 숫자. 불리언은 거부됩니다. 오류·`audit`/`audit.*`·terminal 이벤트는 샘플링에서 제외되지 않습니다 |

`file`은 서버 작업 디렉터리 기준 상대 경로로 해석됩니다. POSIX에서는 서버가 새로 생성한 부모 디렉터리만 `0700`으로 설정하고, 이미 존재하던 부모 디렉터리의 권한은 변경하지 않으며, 로그 파일과 회전 파일(`<file>.1` … `<file>.N`)을 새로 생성하거나 `0600`으로 보정합니다. 로그는 재시작을 넘어 추가(append)되며 파일이 `max_bytes`에 도달하면 회전하고, `backup_count`개의 이전 파일을 보존한 뒤 가장 오래된 파일을 삭제하므로 보존 로그 용량은 대략 `(backup_count + 1) × max_bytes`로 제한됩니다. Windows에서는 POSIX 권한 비트를 적용하지 않으며 대상 디렉터리의 상속된 NTFS ACL을 따릅니다. `/tmp` 같은 공유 위치 대신 서비스 사용자 소유의 전용 로그 디렉터리를 사용합니다. 기존 부모 디렉터리의 권한은 서버가 바꾸지 않으므로 운영자가 별도로 제한해야 합니다. 파일을 열 수 없으면 서버는 콘솔 로그만으로 계속 기동하며, sink 쓰기 실패는 안전 sink가 격리해(`logging_sink_failed`) 요청 실패 없이 처리합니다. `retention_days`는 운영 로그 파일에 적용되지 않습니다.

독립 콘텐츠 캡처 토글(모두 기본 비활성이며 서로 독립적입니다):

| 키 | 기본값 | 설명 |
| --- | --- | --- |
| `chat_logging` | `false` | FR-23 사용자 선택 대화 원문 기록. 세부 토글과 무관하게 사용자 요청 전문과 필터되지 않은 LLM 응답 전문을 content sink에 보존합니다 |
| `log_user_messages` | `false` | 사용자 메시지 원문 캡처(content sink 전용) |
| `log_assistant_responses` | `false` | 어시스턴트 응답 원문 캡처(content sink 전용) |
| `log_tool_io` | `false` | 도구 입출력 원문 캡처(content sink 전용). 범위는 `tool_io_scope`로 제어합니다 |
| `tool_io_scope` | `off` | `off`, `args`, `result`, `both`. 캡처할 도구 입출력 부분을 선택합니다 |
| `log_raw_model_jsonc` | `false` | 원본 모델 JSONC 출력 캡처(content sink 전용) |
| `log_stream_frames` | `false` | 원본 스트리밍 프레임 캡처(content sink 전용) |
| `log_network_metadata` | `false` | 네트워크 메타데이터 캡처(content sink 전용) |
| `content_file` | `null` | 격리 content sink 경로. `null`이면 `file`이 설정된 경우 `<file>.content`, 아니면 `./deploy/logs/content.log`를 사용합니다 |

콘텐츠 등급 기록은 운영 로그·콘솔/JSON 출력·감사·메트릭과 물리적으로 분리된 전용 content sink에만 기록됩니다. `chat_logging: true`는 세부 토글과 무관하게 사용자 요청 전문과 필터되지 않은 LLM 응답 전문을 content sink에 보존하며, 임시 대화는 영속화하지 않습니다. content sink 경로는 `content_file`이 우선하고, `null`이면 `server.logging.file`이 설정된 경우 `<server.logging.file>.content`, 운영 로그 파일도 없으면 `./deploy/logs/content.log`입니다. 기록은 JSON Lines이며 POSIX에서 active/rotated 파일은 `0600`, 새 부모 디렉터리는 `0700`이고 Windows에서는 상속된 NTFS ACL을 따릅니다. 회전은 `max_bytes`와 `backup_count`를 재사용하며 `retention_days`는 지정한 일수보다 오래된 회전 백업만 삭제합니다(운영 로그 파일은 삭제하지 않습니다). 쓰기는 유계 비동기 큐를 사용하고 큐 포화·쓰기 실패는 건수로 집계되며 운영 로그로 대체 기록하지 않습니다(`logging_content_sink_unavailable`, `logging.content_sink_failed`).

콘텐츠 sink의 운영 부팅 배선은 현재 미완료입니다(ADR-046): API 서버와 워커는 `chat_logging` 불리언만 전달하고 `open_content_file_sink`, 세부 콘텐츠 토글, `content_file`, `retention_days`를 운영 부팅 경로에 주입하지 않습니다. 콘텐츠 정책·sink·격리 라우팅은 구현되어 단위 테스트로 검증되었지만 운영 부팅에서의 콘텐츠 캡처 저장은 아직 배선·검증되지 않았습니다.

`server.debug: true`는 리로드와 디버그 로깅을 활성화하고 명시적 `server.logging.level`이 없을 때만 `server.logging.level: debug`를 도출합니다. 부팅 백필은 기본값을 채우기 전에 `level: debug`를 기록하므로 디버그가 `info`로 조용히 강등되지 않습니다. 명시적 `server.logging.level`이 항상 우선합니다.

레거시 최상위 `server.chat_logging`, `server.log_file`, `server.log_max_bytes`, `server.log_backup_count`는 부팅 시 `load_install_config_for_boot`(`python -m pda_api.server`와 `python -m pda_worker.notify`가 사용)가 각각 `server.logging.chat_logging`, `file`, `max_bytes`, `backup_count`로 자동 마이그레이션합니다. 마이그레이션된 레거시 키는 제거되며 새 중첩 키가 충돌 시 우선하고 빈 `server.log_file`은 `null`이 됩니다. 부팅 백필은 `<config>.lock` advisory lock 안에서 누락된 `server.logging` 기본값을 채우고 YAML을 `0600` 권한으로 원자적으로 교체합니다. 쓰기가 불가능하면(읽기 전용 파일시스템, 권한, 잠금, 쓰기 실패) 서버는 안전한 사유 코드와 파일 이름만 담은 `logging_config_backfill_skipped` 경고를 남기고 정규화된 메모리 설정으로 계속 기동합니다. 표준 라이브러리 `PyYAML`은 YAML 주석을 보존하지 못하므로 백필·설정 저장 시 주석이 사라질 수 있습니다. 운영 메모는 파일 밖에 둡니다. 중첩 `server.logging`으로 마이그레이션된 YAML은 이전 바이너리에서 거부되므로 롤백용으로 마이그레이션 이전 사본을 보관합니다.

운영 절차와 롤백은 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), 로깅 프라이버시·마스킹 계약은 [docs/SECURITY.md](docs/SECURITY.md), 로깅 아키텍처 결정과 검증 기록은 [docs/adrs/ADR-046.md](docs/adrs/ADR-046.md)를 참고합니다.

선택적 `providers` 목록은 Provider 소스(`provider_key`, `adapter_type`, `endpoint`, `capabilities`, `capability_models`, `api_key`, `timeout_seconds`, `is_default`, `enabled`, `allow_fallback`, `fallback_order`, `speech_options`, `queue`, `usage_policy`, `decision_options`, `capability_settings`)를 담습니다. 서버는 시작 시 등록된 소유자에 대해 이 항목을 생성·갱신합니다.

선택적 `file_storage` 섹션은 서버 전체에 하나만 두는 영속 파일 저장소(`FileStorageProvider`)를 정합니다. 선택한 `adapter_type`의 필드만 허용하고 다른 어댑터의 필드는 거부합니다. `file_storage`가 없는 YAML은 `system_file_io`와 기본 루트로 동작하며 `schema_version`은 1을 유지하고, 다음 YAML 저장 시 기본값을 명시적으로 기록합니다. 지원하는 `adapter_type`은 `system_file_io`와 `s3_compatible`입니다. 초기 설정 1단계의 `파일 저장소` 영역에서 `system_file_io`와 `s3_compatible` 중 하나를 선택해 선택한 어댑터의 필드만 입력할 수 있으며, `secret_access_key`는 쓰기 전용으로 입력하고 별도 허용 목록·사설 네트워크 설정 UI는 두지 않습니다. 서버는 선택한 저장소를 검증(probe)한 뒤 서버 연결 설정과 함께 YAML에 원자적으로 저장하고, 2단계는 저장한 `file_storage` 설정과 S3 비밀값을 노출하지 않고 보존합니다.

`adapter_type`은 두 어댑터를 구분하는 값입니다: `system_file_io`(기본값) 또는 `s3_compatible`. 선택한 어댑터의 필드만 허용합니다.

`system_file_io` 필드:

| 필드 | 기본값 | 필수 | 설명 |
| --- | --- | --- | --- |
| `root_dir` | `./deploy/.smoke-secrets/files` | 아니오 | 루트 디렉터리. 상대 경로는 서버 작업 디렉터리 기준으로 해석됩니다 |

`s3_compatible` 필드:

| 필드 | 기본값 | 필수 | 설명 |
| --- | --- | --- | --- |
| `endpoint` | — | 예 | HTTP/HTTPS endpoint URL. 스킴·호스트·포트만 검증하고 사용자 정보·쿼리·프래그먼트는 거부하며 path는 비어 있거나 `/`만 허용합니다 |
| `region` | `us-east-1` | 아니오 | S3 리전(`A-Z`, `a-z`, `0-9`, `-`) |
| `bucket` | — | 예 | 버킷 이름 |
| `prefix` | `pda` | 아니오 | 모든 객체 키 앞에 붙는 접두사. 앞뒤 `/`는 제거하며 빈 값이면 접두사 없음 |
| `access_key_id` | — | 예 | 액세스 키 ID |
| `secret_access_key` | — | 예 | 시크릿 액세스 키. 설치 YAML에만 저장하고 API·화면·로그에 다시 노출하지 않습니다 |
| `path_style` | `false` | 아니오 | `false`는 virtual-hosted-style(`https://<bucket>.<host>/<key>`), `true`는 path-style(`<endpoint>/<bucket>/<key>`) |
| `timeout_seconds` | `30` | 아니오 | 요청 타임아웃(초, 양수) |
| `connect_timeout_seconds` | `5` | 아니오 | 연결 타임아웃(초, 양수) |

S3 호환 `endpoint`는 별도 allowlist나 `allow_private_network` 설정 없이 입력한 주소를 무조건 신뢰합니다. loopback·사설·링크 로컬 주소와 HTTP 주소도 그대로 사용합니다. HTTPS endpoint는 유효한 인증서가 필요하며 만료된 인증서·호스트 불일치·신뢰할 수 없는 체인을 거부하고 TLS 인증서 검증을 끄는 설정은 없습니다.

대용량 객체 multipart 스트리밍 업로드: 5 MiB 이하 객체는 단일 PUT으로 쓰고, 5 MiB를 초과하는 객체는 5 MiB 파트 크기의 multipart upload로 스트리밍합니다. multipart 업로드 중인 객체는 완료 전까지 버킷에 보이지 않으며, 업로드 실패·취소 시 서버가 multipart upload를 자동으로 abort하고 abort가 실패하면 재시도합니다. 남은 미완료 파트가 누적되지 않도록 S3 버킷 수명 주기(lifecycle) 규칙에서 미완료 multipart upload를 만료하도록 설정하는 것을 운영 보강책으로 권장합니다.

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
- `packages/`에는 Python 워크스페이스 패키지(`agent-runtime`, `decision-providers`, `emotion`, `file-storage`, `mail`, `memory`, `notifications`, `persistence`, `providers`, `security`)와 TypeScript `live2d-adapter`가 포함됩니다.
- `migrations/`에는 비동기 Alembic 리비전이 있으며, API 시작 시 `apply_migrations`가 적용합니다.
- `vendor/langcore-live2d-studio`는 고정된 upstream 서브모듈입니다. 패치와 자산 매니페스트는 `vendor/` 아래에 있습니다.

## API 및 운영

API는 `/api/v1` 경로 아래에서 버전 관리됩니다. health 엔드포인트는 인증 없이 접근할 수 있으며 민감한 데이터를 포함하지 않습니다.

- `GET /health/live`는 프로세스가 실행 중인 동안 `200`을 반환합니다.
- `GET /health/ready`는 PostgreSQL에 연결할 수 있고 워커 heartbeat가 15초 이내인 경우 `200`을, 그렇지 않으면 `503`을 반환합니다. Redis는 워커의 응답 지연을 줄이기 위한 선택적 구성 요소입니다. Redis에 장애가 발생하더라도 다른 필수 구성 요소가 정상이라면 서비스 준비 상태(Readiness)는 유지됩니다.
- `GET /api/v1/ops/diagnostics`와 `GET /api/v1/ops/metrics`는 인증된 소유자 세션이 필요합니다.

자격 증명이나 민감한 설정을 변경하는 작업(예: MCP 통합 변경·매니페스트 새로고침·삭제)은 최근 사용자 검증(재인증)이 필요합니다. 마지막 WebAuthn 검증 후 `auth_reauth_seconds`(기본 300초)가 지나면 서버는 해당 작업을 `403 step_up_required`로 거부합니다. 이런 재인증이 필요한 동작은 이 브라우저를 신뢰하는 기기로 추가하거나 Passkey로 재인증해야 하며, 웹 클라이언트는 Passkey 재인증을 자동으로 요청한 뒤 작업을 한 번 다시 시도합니다.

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
uv run --locked pytest -v -n 0 tests/test_chat_postgres.py
```

기본 `addopts`(`-n 4 --dist worksteal`)는 단일 파일 실행에도 적용됩니다. 직렬 실행이 필요하면 `-n 0`을 지정합니다.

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
- [데이터 모델](docs/DATA_MODEL.md), [에이전트 명세](docs/specs/AGENT_SPEC.md), [IA](docs/IA.md)
- [CSI 연구 명세](docs/specs/PDA_CSI_Research_Specification.md)
- [인계 기록](docs/handoffs/)

## 기여 및 보안

기여 절차는 [CONTRIBUTING.md](CONTRIBUTING.md)에, 보안 문제 보고와 비밀 정보 처리 정책은 [SECURITY.md](SECURITY.md)을 참고하세요.

## 라이선스

PDA는 GNU Affero General Public License v3.0(AGPL-3.0)에 따라 라이선스됩니다. 전체 라이선스 전문은 [LICENSE](LICENSE)에 있습니다.

제3자 및 벤더 구성 요소는 자체 라이선스를 따르며 [vendor/ASSET_MANIFEST.md](vendor/ASSET_MANIFEST.md)와 [docs/srs/references.md](docs/srs/references.md)를 참고하세요.

AGPL-3.0 §13은 수정된 버전을 네트워크를 통해 제공할 때 이용자에게 대응 소스(Corresponding Source)를 제공하도록 요구합니다. 대응 소스는 저장소 또는 배포·공개 시점에 확정된 배포 경로를 통해 제공합니다.
