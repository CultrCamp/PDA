# AI Companion (PDA)

개인용 AI Companion 모노레포입니다. 요구사항과 설계 기준은 [docs/SRS.md](docs/SRS.md), [docs/ADR.md](docs/ADR.md), [docs/ROADMAP.md](docs/ROADMAP.md), [docs/SECURITY.md](docs/SECURITY.md), [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)에 있습니다. 요구사항은 [docs/srs/](docs/srs/README.md), 결정 기록은 [docs/adrs/](docs/adrs/README.md)에 항목별로 분산되어 있습니다.

## 개발 전제

- **Python**: `3.15` (`.python-version`) 및 `uv`
- **Node.js**: `26` 및 `npm` (`apps/web`)
- **선택 인프라 (네이티브 통합 테스트 / Mock Compose E2E)**: Docker Compose, PostgreSQL 17 + `pgvector`, Redis 7.4
- **대상 환경**: Windows 11 Pro (개발/클라이언트), DietPi ARM64 / Ubuntu AMD64 (Docker Compose)
- **보안 전제**: 실제 API 키, 자격 증명, 개인 데이터를 저장소나 CI에 포함하지 않습니다. 모든 CI 및 로컬 자동 테스트는 합성 fixture와 Mock Provider만 사용합니다.

## 저장소 구조

- `apps/api`: FastAPI BFF, `/health/live`, `/health/ready`, `/api/v1/*`
- `apps/worker`: 단일 LLM Gateway 소유 기반 대화 워커 (`ChatWorker`)
- `apps/web`: React + TypeScript + Vite 웹 클라이언트 및 Playwright E2E (`apps/web/public/models/`에 사용자 제공 허용 모델 포함)
- `packages/live2d-adapter`: LangCore / `banana-live2d-player` 추상화 TS 파사드 및 합성 테스트 fixture
- `vendor/langcore-live2d-studio`: 공식 upstream 고정 git submodule (패치 관리: `vendor/patches/`, 라이선스 매니페스트: `vendor/ASSET_MANIFEST.md`)
- `packages/agent-runtime`: Main 에이전트, 중앙 LLM Gateway, durable slot
- `packages/persistence`: PostgreSQL 저장소, AES-GCM envelope 암호화, Redis wakeup, 순방향 마이그레이션
- `packages/providers`: LLM Provider 프로토콜 및 Mock 어댑터
- `packages/mcp`: 단일 MCP 관리자, 데이터소스별 독립 MCP transport(STDIO/Streamable HTTP), MCP별 `widget_enabled` capability와 위젯 템플릿/가이드라인 검증·캐시 (ADR-016)
- `packages/security`: 서버 도구 정책과 실행 전 재검증 wrapper. 기존 운영 확인 경로는 ADR-017에 따른 코드 이행 필요
- `migrations/`: 순방향 SQL 마이그레이션 (기반, Provider, 캐릭터·페르소나, 대화, heartbeat, 인증, 도구 정책, 감정, Provider 어댑터 제약 보정)
- `deploy/`: 격리된 Mock Compose 스택 및 임시 비밀 생성기
- `tests/`: 단위, 계약, 프로세스 복구, PostgreSQL 통합 테스트

## Bootstrap 및 검증 명령

### Python 백엔드·패키지

```bash
uv sync --locked
npm ci --prefix tests
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ruff format --check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy
uv run --locked pytest -v
```

### Live2D 어댑터 (`packages/live2d-adapter`)

```bash
cd packages/live2d-adapter
npm ci
npm run lint
npm run typecheck
npm test
```

### 웹 프론트엔드 (`apps/web`)

```bash
cd apps/web
npm ci
npm run lint
npm run build
npm run test:e2e:avatar
```

`npm run build`는 TypeScript 검사(`npm run typecheck`)와 Vite 번들링을 함께 실행합니다. `npm run test:e2e:avatar`는 합성 fixture 및 허용된 사용자 모델(`hanaka-haru`, `iruka`, `baek-sundeok`)의 WebGL2 렌더·오류 복구·모션 감소를 검증합니다.

### 데이터베이스 테스트

`npm ci --prefix tests`로 PGlite와 pgvector를 설치합니다. PostgreSQL 테스트는 테스트마다 새 PGlite 인스턴스를 사용하고, 대화 테스트는 fakeredis를 시작합니다. 외부 데이터베이스 접속 환경변수는 필요하지 않습니다.

PGlite의 연결들은 하나의 백엔드 세션을 공유합니다. 따라서 이 환경의 테스트 결과만으로 실제 PostgreSQL의 세션 격리와 advisory lock 동시성을 검증했다고 주장할 수 없습니다.

테스트용 소켓 어댑터는 연결별 prepared statement·portal 이름과 연결 종료를 처리합니다. 도구 저장소 테스트는 중첩된 독립 인증 트랜잭션을 피하도록 메모리 인증 저장소를 사용합니다. 영속 인증 저장소는 별도 PGlite 테스트로 검증합니다.

```bash
uv run --locked pytest -v tests/test_chat_postgres.py
```

### 데이터베이스 순방향 마이그레이션

기존 스키마 버전 1 볼륨을 포함한 PostgreSQL 인스턴스는 `pda_persistence.migrations.apply_migrations`로 순방향 마이그레이션을 적용합니다.

```bash
uv run --locked python -c "import asyncio, os; from pathlib import Path; from pda_persistence.migrations import apply_migrations; print(asyncio.run(apply_migrations(os.environ['DATABASE_URL'], Path('migrations'))))"
```

격리된 Mock Compose의 `bootstrap` 서비스도 시작 시 자동으로 `apply_migrations`를 실행합니다.

### 격리된 Mock Compose E2E

```bash
uv run --locked python deploy/prepare_chat_smoke.py
docker compose -f deploy/chat-smoke.compose.yml up --build --wait
(cd apps/web && npx playwright install --with-deps chromium && npm run test:e2e)
docker compose -f deploy/chat-smoke.compose.yml down --volumes
```

## Health 및 계측 엔드포인트

최초 소유자 등록·Passkey·세션·복구 실행과 검증은 [#3 인계 문서](docs/issue-3-handoff.md)를 참고하세요. 인증은 기본 거부이며 명시적인 서버 설정과 인증 저장소가 필요합니다.

- `GET /health/live`: 프로세스 생존 상태 (`200`)
- `GET /health/ready`: PostgreSQL 연결 및 최신 워커 heartbeat(`ready`, 15초 미만) 기준 준비 상태 (`200` / `503`). Redis는 wakeup 가속 경로이므로 Redis 장애만으로 준비 실패 처리하지 않습니다.
- `GET /api/v1/ops/diagnostics`: 인증된 소유자 전용 진단 JSON (모드, DB, Redis wakeup 도달성, 워커 상태, 상태별 작업 수)
- `GET /api/v1/ops/metrics`: 인증된 소유자 전용 저카디널리티 Prometheus 메트릭 (사용자 원문·URL·비밀·ID 미포함)
