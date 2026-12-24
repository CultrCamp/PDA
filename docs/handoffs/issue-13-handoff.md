# 이슈 #13 임시 대화와 원문·파생 데이터 보존 관리 인계

[임시 대화를 지우고 원문 및 파생 데이터 보존을 관리한다](https://github.com/CultrCamp/PDA/issues/13) 구현 기록입니다. Phase 3의 FR-10/13/17/21/22, NFR-07, ADR-005/010/011/013/017에 대응합니다.

## 구현 범위

- `migrations/0016_retention_ephemeral.sql`
  - `retention_policy`(owner별 `retention_days`, nullable `archive_days`, `version`).
  - `conversation.status/archived_at/retention_policy_id`, `message.expires_at/expired_at`(만료 시 `content_cipher`/`key_version` NULL).
  - `outbox`(삭제 전파 이벤트), `deletion_tombstone.entity_type`에 `conversation`/`message` 추가.
- `packages/memory/src/pda_memory/`
  - `model.py`: `MemoryDeletionEvent`.
  - `store.py`/`memory.py`(Postgres): 기억 삭제 시 revision·link 삭제, tombstone `propagated`, `memory.deleted` outbox 기록. `InMemoryMemoryStore`도 동일.
- `packages/persistence/src/pda_persistence/`
  - `retention.py`: 보존 정책 모델·InMemory/Postgres 저장소, 제어 가능한 삭제 범위·외부 Provider 보존·백업 지연 안내 상수.
  - `chat.py`: `ActiveSnapshot`, `CleanupResult`, `Conversation`(status/archived_at/ephemeral), `Message`(expires_at/expired).
  - `postgres.py`: 메시지 `expires_at`(DB `now() + make_interval`), 만료 원문 조회/맥락 처리, `archive_conversation`, `delete_conversation`(message → chat_job 순서), `recalculate_expiry`, `cleanup_expired`(원문 만료·`memory_source.source_deleted`·outbox 원문 정리·비활성/활성 대화 자동 아카이브).
  - `ephemeral.py`: 프로세스 메모리 `EphemeralConversationStore`(TTL, recall 토글, session-local 표현, submit/claim/context/delta/finish/cancel, lease 만료 실패, 재시작 비복구, 실행 중 start/stop 시 `conversation_busy`).
  - `routing.py`: `RoutingChat` — 임시 모드 중 대화/메시지/이벤트/턴/워커 호출 라우팅. durable 테이블에 쓰지 않음.
  - `env_config.py`: `PDA_EPHEMERAL_TTL_SECONDS`(기본 1800).
- `packages/agent-runtime/src/pda_agent_runtime/main_agent.py`: 임시 대화의 기존 기억 조회 결과를 system context로 전달.
- `apps/worker/src/pda_worker/chat.py`: 임시 Claim에서 감정 `temporary`, 기억·성격 학습 스킵, recall 켜짐일 때만 기존 기억 조회, session-local 표현 저장.
- `apps/api/src/pda_api/main.py`, `server.py`: `/ephemeral`, `/ephemeral/start|recall|stop`, `/settings/retention` GET/PUT, `/conversations/{id}/archive`, `DELETE /conversations/{id}`, 주기적 cleanup, `RoutingChat` 연결.
- `apps/web/src/`: `chat.ts` API·타입, `App.tsx` 임시 대화 바·TTL·기억 조회 토글, `HistoryView.tsx` 만료 원문·아카이브 상태·아카이브/삭제, `MemoryView.tsx` 보존 기간 설정·삭제 범위 안내·임시 모드 recall, `style.css`.

## Migration / rollback

- 0016은 추가형이며 기존 대화·기억·메시지를 삭제하지 않습니다. 기존 메시지는 `expires_at` NULL(만료 대상 아님), 대화는 `status='open'`.
- 자동 down migration은 없습니다. 롤백 기본은 확장 스키마·데이터를 보존한 호환 빌드 복귀입니다.

## 검증

- Python 전체: `431 passed, 13 skipped` (`PDA_TEST_POSTGRES`/`PDA_TEST_REDIS` 미설정으로 PostgreSQL/Redis 통합 테스트 skip).
- `uv run ruff check apps/api apps/worker packages tests deploy`: 통과.
- `uv run ty check apps/api apps/worker packages tests deploy`: 통과.
- 변경 Python 파일 `uv run ruff format --check`: 통과.
- 웹(`apps/web`, `packages/live2d-adapter` 의존성 설치 후): `npm run typecheck`, `npm run lint`, `npm run build`, `npm test`(48 passed) 통과.
- 단위/API/워커 테스트: 보존 정책 버전/충돌, 보존 기간 변경 시 만료 재계산, 기억 삭제 전파(revision/link/tombstone/outbox), 임시 대화 TTL·recall·표현·취소·lease 만료·재시작 비복구·durable 미기록, 임시 플래그의 감정/기억/성격/recall 전파.
- PostgreSQL 통합 테스트(`tests/test_retention_postgres.py`, `tests/test_memory_postgres.py`)는 작성했으나 미실행입니다.

## 미검증 및 한계

- 실제 PostgreSQL에서 0016 migration, TTL cleanup, 자동/수동 아카이브, 수동 삭제 FK 순서, outbox 전파는 환경 설정 후 실행이 필요합니다.
- vector/document index/cache/snapshot/journal 저장소는 아직 구현 전이며, 현재는 revision·link·outbox·tombstone 전파와 outbox 이벤트로 확장 지점을 제공합니다. outbox 소비자(`published_at`/`retry_state` 갱신)도 후속입니다.
- 임시 대화는 단일 프로세스(API+worker 공유) 메모리 전제입니다. worker 분리 배포 시 공유되지 않으며, 임시 시작/종료는 이벤트가 아닌 `/conversations/active`·`/ephemeral` 조회로 반영됩니다.
- 첨부 기능은 아직 없어 임시 첨부 비영속은 해당 구현 시점에 검증 대상입니다.
- UI 화면 증거(스크린샷/E2E)는 기록하지 않았습니다.
