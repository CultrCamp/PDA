# Handoff - Issue #103: SQLAlchemy 2.x 도입, 비동기 Alembic, raw SQL 금지

- 날짜: 2026-12-24
- 브랜치: `feat/issue-103-sqlalchemy-alembic` (base: `develop` @ `258f927`)
- 워크트리: `C:\Users\kudny\.local\share\opencode\worktree\9fdec1\witty-engine`
- 이슈: `CultrCamp/PDA#103` / ADR-023 (`docs/ADR.md`, 커밋 `fc0ee60`), `docs/DATA_MODEL.md`
- 커밋: **0건** (모든 변경이 작업 트리에 미커밋)

## 사용자 결정 사항 (반드시 준수)

1. SQLite slot store(`llm_slot.py`)는 **내부적으로 별도 스레드 이벤트루프를 돌리는 어댑터**로 `sqlite+aiosqlite` 전환. 동기 공개 API(`locked()`, `state()`, `request_id()`, `inspect()`, `operator_release()`, `initialize()`)와 OS 락/동작은 유지.
2. Alembic/SQLAlchemy 버전은 **현행 lock 그대로** (`alembic==1.20.1`, `sqlalchemy==2.1.10`, `greenlet==3.5.6`, `aiosqlite==0.22.1`, `pgvector==0.5.1`).
3. `pgvector` 공식 패키지(`pgvector.sqlalchemy.VECTOR`)를 **의존성으로 추가**하고, 불가능한 부분만 자체 구현.
4. `test_providers_postgres.py::_exercise_temp_tables`(pg_temp 스키마 실험)는 **테스트 재작성**.
5. 테스트는 **SQLAlchemy/Alembic 기준으로 전면 재작성** (fake asyncpg pool, SQL 텍스트 단언 제거).
6. 구현 후 `code-review` 스킬을 **서브에이전트 없이 순차 실행**하여 수정. 코드 구현·코드리뷰 중 나온 판단 필요 사항은 **코드리뷰가 끝난 후** 정리해 사용자에게 보고.

## 이미 완료된 작업 (작업 트리 상태)

### 의존성 / lock
- `packages/persistence/pyproject.toml`: `alembic>=1.18,<2`, `greenlet>=3.3,<4`, `sqlalchemy[asyncio]>=2.0.44,<3`, `pgvector>=0.4,<1` 추가
- `packages/agent-runtime/pyproject.toml`: `aiosqlite>=0.22,<1`, `sqlalchemy[asyncio]>=2.0.44,<3` 추가
- `uv.lock` 갱신됨. `uv sync` 완료.
- `tests/node_modules`는 `npm ci --prefix tests`로 설치됨 (PGlite 테스트 실행 조건).

### 신규 파일
- `packages/persistence/src/pda_persistence/db.py`
  - `asyncpg_url(dsn)` - `postgresql://` -> `postgresql+asyncpg://`, libpq 전용 쿼리(`sslmode`, `channel_binding`, `gssencmode`) 제거
  - `asyncpg_connect_args(dsn)` - `sslmode=disable` -> `{"ssl": False}`
  - `create_engine(dsn, pool_size, pool_timeout, command_timeout, utc)` - `pool_size`, `max_overflow=0`, `pool_timeout`, `pool_pre_ping`, `connect_args={timeout, command_timeout, server_settings:{timezone:"UTC"}}`
  - `create_null_pool_engine`, `create_sessionmaker`(`expire_on_commit=False`), `session_scope`, 에러 헬퍼(`is_database_error`, `is_unique_violation`, `is_check_violation`, `is_foreign_key_violation`, `constraint_name`)
- `packages/persistence/src/pda_persistence/schema.py` - 51개 테이블 + 제약/인덱스 metadata. **주의: `text()`를 server_default / postgresql_where에 사용 중** (정적 검사 예외 처리 판단 필요, 아래 참고)
- `packages/persistence/src/pda_persistence/alembic_runner.py`
  - `migration_directory()`, `migration_config()`, `head_revision()`, `current_revision(dsn)`, `apply_migrations(dsn, directory=None) -> list[str]`, `require_head(dsn)`, `MigrationError`
  - `apply_migrations`는 NullPool 엔진으로 `pg_advisory_lock(8162293)` 획득 -> `connection.run_sync(upgrade)` (cfg.attributes["connection"] 공유) -> `current_revision` 검증 -> `pg_advisory_unlock`
  - **반환형이 기존 `list[int]` -> `list[str]`(revision ID 리스트, 변경 없으면 `[]`)**. 모든 테스트 기대값 수정 필요.
- `alembic.ini`, `migrations/env.py` (async, `config.attributes["connection"]` 지원, `target_metadata = pda_persistence.schema.metadata`), `migrations/script.py.mako`
- `migrations/versions/*.py` 19개 (0001~0019 변환, revision ID = 원본 SQL 파일명 sha256 앞 12자리, 체인 순서 보존):
  - `8c3ee6655ddc` base / `82fb073bda77` providers / `7bfa25c8f5ae` characters / `276e58f438f9` chat / `9c31aa5d55a6` worker_heartbeat / `378bdc3d3ee9` auth / `24f991c5389c` tool_policy / `f5a3ba302cb4` emotion / `b4702dc78cba` provider_adapter_typecast / `652ce4a34efb` character_voice_options / `7958c19dd168` chat_voice / `88e14a5eed6c` character_model_id_format / `aff48f212616` memory / `cf1a2ac2ba4f` personality_history / `4c5f3710b6e0` tool_policy_immediate / `ccdc31d4064d` retention_ephemeral / `6e19d47974b1` knowledge_hybrid_search / `718eca4e8d8b` notifications / `6d80da5e79c0` mail_accounts
  - 0017에는 파티션 10개, HNSW 인덱스 5개(`halfvec_cosine_ops`), 뷰 2개(`security_barrier = true`), `character_bundle_id_owner_unique` 포함
  - 0015는 `DO $$` 블록을 `op.execute`로 그대로 유지

### 삭제된 파일
- `migrations/0001_base.sql` ~ `0019_mail_accounts.sql` (git rm 완료)
- `packages/persistence/src/pda_persistence/migrations.py` (git rm 완료)

### 전환 완료된 persistence 모듈 (전부 SQLAlchemy Core, `text()` 없음)
`postgres.py`, `auth.py`, `tools.py`, `retention.py`, `emotion.py`, `character_store.py`, `memory.py`, `personality.py`, `notifications.py`, `mail.py`, `providers.py`, `knowledge_store.py`, `routing.py`, `resources.py`
- 모든 생성자는 `asyncpg.Pool` 대신 **`session_factory` (`async_sessionmaker[AsyncSession]`)** 를 받음
- `PostgresChat.write_personality_base(session, ...)`는 `asyncpg.Connection` 대신 `AsyncSession`을 받음
- `resources.open_chat(settings)`는 `require_head(dsn)` 실패 시 `RuntimeError("Unsupported primary chat schema")`를 던지도록 변경됨
- import 및 구문 파싱 확인 완료. chat store end-to-end(PGlite) 동작 확인 완료 (`ensure_owner_conversation`->`submit`->`claim`->`delta`->`finish`->`messages`/`events`/`job_counts`)

## 남은 작업 (우선순위 순)

### A. 즉시 수정 필요 (전환 직후 깨진 부분)
1. `postgres.py`의 `make_interval()` 헬퍼: 현재 `func.make_interval(days=int(days))` - SQLAlchemy `Function.__init__`이 keyword 인자를 거부하므로 `text("make_interval(days => :d)").bindparams(d=int(days))` 또는 `sa.literal_column(f"days => {int(days)}")` 인자 방식으로 수정. 검증된 렌더링: `text("make_interval(days => :d)").bindparams(d=7)` -> `make_interval(days => 7)`
2. `providers.py`에 남은 `text()` 3곳 제거:
   - `text("'llm' = ANY(capabilities)")` 2곳 -> `literal("llm") == any_(provider.c.capabilities)` (검증됨. `ARRAY.any()`는 deprecated)
   - `text("capability ? 'settings'")` 1곳 -> `provider.c.capability.has_key("settings")` (JSONB comparator)
3. `postgres.py`에서 `make_interval` 수정 후 PGlite 스모크 재실행 (submit 경로가 `func.now() + make_interval(days=days)` 사용)

### B. 진입점 / 어댑터 전환
4. `apps/api/src/pda_api/server.py`
   - `asyncpg.create_pool(...)` -> `db.create_engine` + `create_sessionmaker`
   - `apply_migrations(config.postgres_dsn, migrations_path)` 시그니처 유지 (반환 로그 `applied=%s`만 revision ID 리스트)
   - `PostgresAuthStore(pool)` 등 -> session factory 전달
   - `_DynamicWakeup`의 `pool.fetchval("SELECT id FROM owner LIMIT 1")` 2곳, `owner_exists = await pool.fetchval(...)` 1곳 -> SQLAlchemy `select(owner.c.id)`로
   - `PostgresChat(pool, ...)`/`RoutingChat(pool, ...)`/`_AutoProvisionRoutingChat` 인자 변경
   - shutdown 시 `engine.dispose()`
5. `apps/api/src/pda_api/auth_process.py` - `create_pool` 2곳 -> `create_engine`+`create_sessionmaker`(bootstrap은 max_size 1 상당), `finally: dispose()`
6. `apps/worker/src/pda_worker/runtime.py` - 타입/생성은 `PostgresChat` 그대로, 변경은 `server.py`/`chat_fixture.py` 호출부에서
7. `tests/chat_fixture.py` - `asyncpg.connect` 시드 로직 -> SQLAlchemy 세션 + schema 테이블 `insert`로, `LLMSlotStore` 사용은 유지, `apply_migrations` 반환 변경 반영
8. `apps/api/src/pda_api/provider_service.py` - `LLMSlotStore(...).inspect()` / `.operator_release(...)` 호출은 동기 API 유지 전제
9. `packages/agent-runtime/src/pda_agent_runtime/llm_slot.py` - 별도 스레드 이벤트루프 어댑터로 `sqlite+aiosqlite` 전환
   - 동기 API 유지: `initialize()`, `locked()` contextmanager(`_LockedSlot`의 `claim/mark_unknown/release/operator_release/request_id/state`), `state()`, `request_id()`, `inspect()`, `operator_release()`
   - `slot.lock` OS 락, `slot.sqlite3` 파일, `PRAGMA synchronous=EXTRA`, `user_version` 마이그레이션(v1->v2), `STRICT` 테이블, `subscription_id` 검증, `mode=rw`(파일 없으면 생성 금지) 동작 보존
   - `llm_gateway.py`는 `slot.release/mark_unknown/claim/state` 동기 호출 그대로
   - 테스트: `tests/test_gateway_routing_and_slot.py`, `tests/test_llm_gateway_processes.py`(멀티프로세스, `slot.sqlite3` 삭제 시 `sqlite3.OperationalError` 기대), `tests/test_chat_worker.py`, `tests/test_chat_api.py`, `tests/test_character_card_fill.py`

### C. 배포 파일
10. `deploy/chat-smoke.compose.yml`: `../migrations:/docker-entrypoint-initdb.d:ro` 마운트 제거
11. `deploy/chat-smoke.Dockerfile`: `COPY migrations/ /app/migrations/`는 유지하되 `migrations/env.py`·`versions/`·`script.py.mako`가 포함되도록 확인(디렉터리 복사라 문제없음). `alembic.ini` 필요 시 COPY 추가 - `alembic_runner`는 `alembic.ini` 없이 Config를 직접 구성하므로 불필요할 수 있음 확인
12. `deploy/wslc_chat_smoke.py`: `_bind(MIGRATIONS_DIR, "/docker-entrypoint-initdb.d", readonly=True)` 제거 (line ~205)

### D. 테스트 전면 재작성 (SQLAlchemy/Alembic 기준)
공통 패턴: `postgres_dsn` fixture(PGlite) -> `create_engine(dsn)` + `create_sessionmaker(engine)` -> `apply_migrations(dsn)` (기대값은 revision ID 리스트가 아니라 `len(applied) == 19` 또는 `head_revision()` 비교) -> `insert(schema.owner).values(id=...)` 시드 -> store에 `session_factory` 전달 -> `await engine.dispose()`

13. `tests/test_migrations.py` - 완전 재작성:
    - `discover_migrations`/`plan_migrations`/`_split_statements`/`_is_ignorable_error` 테스트 삭제
    - 새 검증: 빈 DB에서 `apply_migrations` -> head 도달, 재실행 no-op(`[]`), `alembic_version` 존재, `schema_version` 테이블 부재, 테이블/뷰/파티션/HNSW 인덱스/extension(`vector`) 존재, revision 체인 순서
14. `tests/test_chat_postgres.py` - `apply_migrations` 반환 기대, `asyncpg.connect` 검증 쿼리 3곳, 부분 마이그레이션 시나리오(`0001_base.sql` 직접 실행) -> Alembic `command.upgrade(cfg, "8c3ee6655ddc")` 후 `require_head` 실패 확인 등으로 재설계, `"Unsupported primary chat schema"` 기대 유지
15. `tests/test_auth_postgres.py`, `tests/test_tool_policy_postgres.py`, `tests/test_providers_postgres.py` - 부분 마이그레이션(디렉터리 복사 후 일부만) 시나리오 -> `alembic.command.upgrade(cfg, "<revision>")` 또는 임시 versions 디렉터리로 재설계. `test_providers_postgres.py`의 `_exercise_temp_tables`는 pg_temp 실험 제거하고 일반 DB + Alembic으로 재작성. `_exercise_typecast_constraint_forward_migration`은 0002 시점 상태를 만들기 어렵다는 점 고려해 재설계
16. `tests/test_characters_postgres.py`, `test_emotion_postgres.py`, `test_mail_postgres.py`, `test_memory_postgres.py`, `test_notifications_postgres.py`, `test_retention_postgres.py`, `test_knowledge_postgres.py` - pool -> session factory, raw 검증 쿼리 -> `select(schema...)`, `asyncpg.ForeignKeyViolationError`/`CheckViolationError` 기대 -> `SQLAlchemyError` + `is_foreign_key_violation`/`is_check_violation`
17. `tests/test_knowledge_postgres.py` - `Pool()`/`Connection` stub 제거, SQL 텍스트 단언 제거(외부 동작 검증으로), `_split_statements` 테스트 삭제, `EXPLAIN` 검증은 SQLAlchemy `select`로 가능한지 확인(불가하면 제거/대체)
18. `tests/test_provider_capability_storage.py` - `RepairPool`/`RepairConnection` stub 제거, PGlite + SQLAlchemy 세션으로 실제 provider 행 시드 후 `migrate_capability_settings` 검증
19. `tests/test_realtime_and_history.py` - `_FakePool`/`_FakeConn` stub 제거, PGlite + SQLAlchemy로 실제 검증 (현재는 SQL 텍스트 단언 포함 -> 외부 동작 검증으로)
20. `tests/test_chat_worker.py`/`test_chat_api.py`/`test_character_card_fill.py` - `LLMSlotStore` 동기 API 유지 전제라 수정 최소화 예상, `cast(PostgresChat, store)` fake store는 그대로
21. **raw SQL 정적 검사 테스트 신규 작성**: `packages/`, `apps/` 에서 `text(`, `exec_driver_sql`, `execute("`/`execute('''` 패턴 검사, `migrations/versions`·`migrations/env.py`·`schema.py`(server_default용 `text()`) 제외 여부는 아래 판단 사항

### E. 문서
22. `docs/DATA_MODEL.md` - ADR-023 문구는 이미 반영됨(커밋 `fc0ee60`). 추가로 SQLAlchemy metadata/ORM 기준으로 갱신할 내용이 있는지 확인

### F. 검증·커밋·리뷰
23. `uv run ruff check`, `uv run ty check`, `uv run pytest` 전체 실행
24. 논리 단위 커밋 (예: (1) 의존성+db/schema/alembic (2) persistence 모듈 전환 (3) slot 어댑터 (4) 진입점/배포 (5) 테스트 (6) 정적검사/문서). 커밋 메시지에 `Model:` trailer 포함 (docs/agents/general/git_workflow.md)
25. `code-review` 스킬을 **서브에이전트 없이 순차 실행** (Standards / Spec 두 축). 고정점은 `258f927`(develop). Spec 소스는 이슈 #103 본문 + ADR-023
26. 코드리뷰 후 판단 필요 사항 정리해 사용자 보고

## 판단이 필요했던 사항 (코드리뷰 후 사용자 보고용)

- **`schema.py`의 `text()`**: `server_default=text(...)`(SQLAlchemy DDL 기본값 표현의 표준), `postgresql_where=text(...)`(부분 인덱스 predicate), `postgresql_partition_by` 문자열. raw SQL 금지 규칙의 예외 범위를 "Alembic 마이그레이션 내부"만으로 할지 `schema.py`(메타데이터 선언)까지 포함할지 결정 필요. 현재 정적 검사 설계는 schema.py 제외를 가정.
- **`knowledge_store.py`의 scoped CTE**: `_scope_predicate` + `bindparam`으로 구현. `get_index_lag`의 `space_id` 비교는 현재 `search_vector.c.space_id == space_id` 그대로.
- **`apply_migrations` 반환형 변경** (`list[int]` -> `list[str]`): 이슈는 "기존 revision ID" 반환을 요구하지 않음. 로그/테스트 기대값만 조정.
- **부분 마이그레이션 테스트 시나리오**(auth/tool_policy/providers): Alembic에서는 `command.upgrade(cfg, revision)`로 중간 revision까지 올린 뒤 최종 upgrade하는 방식으로 재설계 예정. `_exercise_typecast_constraint_forward_migration`은 0002의 제약을 일부러 옛 형태로 바꾸는 테스트인데, Alembic revision 파일을 패치해야 하므로 테스트 구조 재설계 필요.
- **`test_chat_postgres.py`의 `"Unsupported primary chat schema"`**: `resources.open_chat` -> `require_head` -> `MigrationError` -> `RuntimeError(str)`로 유지 중.
- **`test_knowledge_postgres.py`의 `EXPLAIN` 검증**: SQLAlchemy `select`로 `EXPLAIN`을 구성하기 어려우면 `session.execute`의 컴파일된 statement를 EXPLAIN에 넣는 방식 검토 필요(또는 테스트 제거 판단).
- **`pgvector` 의존성**: `pgvector==0.5.1` (`VECTOR` 사용). ARM64 호환성은 pure Python/바이너리 없음 - 확인 완료.

## 참고 명령 / 환경
- Python: `.venv/Scripts/python.exe` (Python 3.15.3), uv 0.14.0
- PGlite 수동 스모크 스크립트 패턴: `node tests/pglite-server.mjs` 실행 -> 첫 줄 JSON에서 port 추출 -> DSN `postgresql://postgres@127.0.0.1:{port}/postgres?sslmode=disable` -> `asyncio.run(...)`
- 테스트: `.venv/Scripts/python.exe -m pytest tests/<file> -x -q`
- ruff/ty: `uv run ruff check`, `uv run ty check`
- `AGENTS.md` 및 `docs/agents/` 지침 준수 (특히 git workflow: 커밋 1 논리 변경, `Model:` trailer; 이슈 인수 기준 체크박스 갱신; main 대상 PR 금지)
- 이슈 인수 기준 체크박스 갱신은 완료 후 `gh issue edit`/`gh issue view 103` 사용 (gh CLI 인증됨)

## Suggested skills
- `code-review` - 구현 완료 후 서브에이전트 없이 순차 실행 (고정점 `258f927`)
- `tdd` - 테스트 재작성 구간에서 가능한 지점
