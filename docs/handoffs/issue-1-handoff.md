# PDA #1 인수인계

## 인계 시점의 목표와 권한

- 저장소는 `C:/Users/kudny/Workspace/Projects/Cultr.camp/PDA`, 브랜치는 `develop`이다. 사용자는 [GitHub #1](https://github.com/CultrCamp/PDA/issues/1)의 남은 PostgreSQL·Redis 통합 테스트, Compose E2E, 워커 준비 상태·계측, Python 타입 검사, 웹 lint를 요청했다.
- 기존 FastAPI(`127.0.0.1:8000`)와 Vite(`localhost:5173`)를 그대로 사용한다. 이전에 같은 서버에서 사용자가 Mock 로그인, 메시지 전송, 답변 표시를 확인하고 검증을 승인했다. 작업 중 두 서버의 재기동이나 교체를 전제로 삼지 않는다.
- 이번 작업 중 PostgreSQL·Redis·Compose를 기동하거나 실제 인스턴스에 접속하지 않았다. Windows PATH와 기존 WSL에서 Docker/Podman 및 PG·Redis CLI가 확인되지 않았다. 원격 브랜치 푸시로 현재 GitHub Actions를 트리거해도 PG·Redis 서비스 컨테이너가 시작되므로, 사용자와 확인된 실행 범위 안에서만 한다.
- 이 문서는 인계용이다. 사용자가 중단한 구현 단계로 되돌아가거나 별도 인프라를 준비하지 않았다.

## 커밋과 채택된 수용 기준

| 커밋 | 내용 |
| --- | --- |
| `d6a61c8` | 검증된 Gateway 선행 변경 통합 |
| `9be21c5` | 합성 텍스트 대화 vertical slice와 로컬 검증 모드 |
| `8b86d69` | 리뷰 후 취소 타임아웃, DB 복구 잠금 순서, 이벤트 스키마, 응답 검증, SSE 세션 복구 보완 |

- 현재 로컬 `HEAD`는 `8b86d69`이며 마지막 확인 때 `origin/develop`보다 5개 커밋 앞서 있었다. 이슈 #1은 열린 상태다.
- 상위 기준 7개 중 **owner·persona 단일성과 영속 대화**, **작업·실행·outbox 상태/실패·취소**, **버전이 있는 API 계약**을 검증해 체크했다. Compose/모노레포 종단 검증, 설정·암호화·로그·health/telemetry 묶음, 신규 CI 전체 재현, 네이티브 다중 클라이언트·워커 재시작 검증 네 항목은 미체크다.
- 완료 시점 기준은 `AGENTS.md`, `docs/ROADMAP.md` Phase 1, `docs/adrs/ADR-002.md`·`ADR-004.md`·`ADR-007.md`·`ADR-011.md`, `docs/DEPLOYMENT.md` §7·9 및 이슈 본문이다. 준비 상태는 의존성과 모드 가용성을 나타내고, 상세 진단은 인증하며, 계측 라벨에는 사용자 원문이나 비밀을 넣지 않는다.

## 미커밋 작업

- `AGENTS.md`의 수정은 사용자 기존 변경이다. 그대로 보존하고 #1 커밋에 포함하지 않는다.
- `pyproject.toml`과 `uv.lock`에 `ty` 1.5.0, `apps/web/package.json`과 lockfile에 Oxlint 1.98.0을 추가했다. `npm run lint`와 GitHub Actions 실행 단계는 아직 없다.
- `migrations/0002_worker_heartbeat.sql`이 추적되지 않은 새 파일이다. agent 역할의 worker ID, 관측 시각, 준비/차단 상태를 보관한다. `deploy/chat-smoke.compose.yml`은 초기화용 migrations 디렉터리를 마운트하도록 바뀌었다.
- `packages/persistence/src/pda_persistence/chat.py`에 `WorkerHealth`와 `ChatDiagnostics`, `postgres.py`에 heartbeat 기록·조회 및 상태별 작업 수 조회를 추가했다. 준비 기준은 가장 최근 heartbeat가 `ready`이고 15초 미만인 경우다.
- `apps/worker/src/pda_worker/chat.py`는 Gateway 종료 미확인 시 `blocked`, 다른 경우 `ready`를 기록한다. 현재 `ready` 기록이 `claim()` 뒤에 있어 heartbeat 쓰기가 실패하면 이미 임대한 작업이 provider에 전달되지 않은 채 lease 만료를 기다릴 수 있다. 배치 순서를 바꾸거나 같은 트랜잭션에서 처리하는 방안을 검토한다.
- `resources.py`는 저장소 스키마 `[1, 2]`를 요구하고 Redis wakeup 키를 owner UUID로 분리했으며 15초 TTL 및 도달성 probe를 추가했다. HTTP readiness 및 인증된 계측 엔드포인트는 미구현이다. 기존 smoke fixture의 `/health/ready`는 아직 활성 대화를 조회하는 수준이다.

## 최신 검증 결과와 주의점

- 마지막 **커밋된** 스냅샷에서 Python 26개 통과, 네이티브 PG·Redis 통합 테스트 1개 스킵, Ruff 검사와 포맷 검사, 웹 TypeScript 검사 및 Vite 빌드가 통과했다. 격리된 PostgreSQL WASM으로 Mock 성공·부분 실패·취소·멱등성·cursor·DB 단일성·만료 lease를 확인한 기록이 있다. WASM은 네이티브 PostgreSQL·Redis, Compose E2E, 실제 워커 프로세스 검증으로 집계하지 않았다.
- 검증 브라우저에서 Mock 세션을 만료시킨 뒤 새로고침 없이 재로그인하고 같은 대화가 돌아오는 것까지 확인했다. `deploy/.smoke-preview.local`은 무시된 로컬 플래그다. 이 루프백 미리보기는 메모리 저장소를 사용하며 별도 PG·Redis 검증으로 집계하지 않는다.
- **현재 작업 트리**에서 Oxlint 직접 실행은 통과했다. `apps/web`에서 `./node_modules/.bin/oxlint.cmd src e2e vite.config.ts playwright.config.ts`를 실행했다.
- 현재 작업 트리에서 `.venv/Scripts/ty.exe check apps/api apps/worker packages tests deploy --output-format concise`는 실패했다. 오류 5개와 경고 8개다. 오류 4개는 설치본을 참조하는 것으로 보인다. 워커에서 새 `record_worker_heartbeat` 두 호출과 `postgres.py`에서 새 `WorkerHealth`·`WorkerStatus`가 보이지 않는다. 로컬 테스트/타입 검사에서 작업 트리 소스가 참조되도록 설정하거나 해당 비편집 설치본을 다시 빌드한 뒤 확인한다. 남은 오류는 Redis asyncio pipeline의 `lpush(...).ltrim(...)` 체인이 타입상 `Awaitable[int]`를 반환한다고 인식되는 점이다. 경고는 Python 3.15에서 contextmanager의 `Iterator/AsyncIterator` 반환 타입 사용이 deprecated된 것이다.
- 이전에 이미 열린 Windows Uvicorn 리로더는 로드 이후 추가된 editable 패키지의 경로를 자식 프로세스에 전달하지 못해 `ModuleNotFoundError`가 발생했다. 같은 `.venv`에 `pda-persistence`, `pda-worker`, `pda-agent-runtime`, `pda-providers`를 비편집 설치한 뒤 소스 자동 리로드로 복구했다. 기본 `uv sync`를 무심코 실행해 이 상태를 덮어쓰지 않는다. 현재 작업 트리에는 설치본에 아직 반영되지 않은 코드가 있다.

## 다음 에이전트가 이어갈 순서

1. `git status --short --branch`를 확인한다. 새 마이그레이션과 작업 중인 라이브러리 변경은 미커밋 상태다.
2. 기존 앱에 준비 상태를 연결한다. `/health/live`는 프로세스 상태로 유지하고, `/health/ready`는 PG와 유효한 워커 heartbeat를 기준으로 200/503을 반환한다. 상세 큐 상태와 워커·Redis 상태 계측은 인증된 경로로 제공한다. Redis는 wakeup 가속 경로이고 PG polling fallback이 있으므로 Redis 장애만으로 워커가 준비되지 않았다고 판정하지 않는다. 미리보기와 실제 저장소 앱의 probe 결과를 혼동하지 않는다.
3. `tests/test_chat_postgres.py`가 현재 `0001_chat.sql`만 적용하는 문제를 해결한다. 지정한 격리 DB에서 두 마이그레이션을 정해진 순서로 적용하고, 기존 Compose 볼륨의 버전 1에는 명시적인 순방향 적용 절차를 둔다. 테스트가 명시적으로 지정한 격리 PG/Redis 설정을 요구하도록 Redis localhost 기본 fallback을 점검한다. `pda_test_*` DB는 해당 격리 테스트 인스턴스에서만 사용한다.
4. API 계약 테스트에서 활성·차단·만료 heartbeat와 익명 계측 접근 거부를 확인한다. 통합 테스트에서는 네이티브 PG·pgvector와 Redis wakeup, Mock 성공·실패·취소, 두 클라이언트가 공유한 active ID, 워커 강제 종료와 재시작 후 같은 대화 및 준비 상태 복구를 확인한다.
5. Python 타입과 웹 lint 명령을 로컬 및 CI에 연결한다. Compose E2E는 기존 격리 Docker 환경/러너를 확인한 뒤 실행한다. 기존 개발 5173/8000 포트와 앱 프로세스는 검증에 유지한다. full-stack Compose CI가 필요하면 기존 앱과 충돌하지 않는 격리 실행 범위를 사용자에게 확인한다.
6. 결과를 별도로 기록해 실제 통과한 항목만 이슈 #1에서 체크한다. `AGENTS.md` 사용자 변경과 로컬 mock 플래그는 커밋에서 제외한다. 새로운 UI 변경에는 화면 증거와 테스트 결과를 기록한다.
