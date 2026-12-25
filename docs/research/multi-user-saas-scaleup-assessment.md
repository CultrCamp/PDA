# 다중 사용자 SaaS 스케일업 기술 조사 및 공수 산정

- 작성일: 2026-12-26 KST
- 기준 코드베이스: `develop` 브랜치 (`41bfb24`)
- 문서 성격: 사전 기술 조사 및 공수 산정 초안 (승인된 SRS/ADR을 대체하지 않음)

## 1. 조사 개요

단일 사용자 개인용 AI Companion으로 설계된 현재 PDA 코드베이스를 다중 사용자 환경으로 확장할 때 필요한 변경 범위와 개발 공수를 실측 기반으로 산정했다. 먼저 운영 형태별 티어를 비교한 뒤, 아래 목표 조건에 맞춘 상세 기술 갭과 마이그레이션 계획을 정리했다.

- 운영 형태: 상용 SaaS
- LLM 키 운영: 플랫폼 공용 풀(Shared Pool)과 사용자 BYOK 병행
- MCP 정책: HTTP(Streamable HTTP / Single Request)만 허용, 일반 사용자의 STDIO 실행 차단
- 권한 경계: 보안·운영 관련 설정은 플랫폼 관리자(Admin) 전용

### 1.1. 운영 형태별 공수 요약

| 구분 | 대상 및 성격 | 예상 공수 (시니어 1인) | 2~3인 팀 기준 기간 |
| --- | --- | --- | --- |
| 대안 0: 인스턴스 분리 | 코드 변경 없이 사용자별 컨테이너·DB 스택 프로비저닝 (5~15명) | 1~2 인주 (0.3~0.5 MM) | 1~2주 |
| Tier 1: 소규모 팀/가족 | 수 명~수십 명, 단일 서버, 초대 기반, BYOK 전용 | 8~12 인주 (2.0~3.0 MM) | 4~6주 |
| Tier 2: 사내/커뮤니티 | 수백 명, RBAC·관리자 UI, 공용 LLM 풀+쿼터, API/워커 분리 | 17~25 인주 (4.3~6.3 MM) | 2~3개월 |
| Tier 3: 범용 상용 SaaS | 수천 명+, PG RLS, 분산 HA, 오브젝트 스토리지, STDIO MCP 샌드박스, 과금 | 31~46 인주 (7.8~11.5 MM) | 4~6개월 |

### 1.2. 확정 목표 시나리오 공수 요약

MCP를 HTTP 전용으로 제한하면 테넌트별 STDIO 컨테이너/MicroVM 샌드박스 구축 부담이 사라지고, 기존 `StreamableHttpTransport`를 재사용할 수 있어 범용 SaaS 대비 약 3~5 인주가 줄어든다. 반면 공용 풀과 BYOK 이원화 라우팅, 사설 IP SSRF 차단 강화, OIDC 도입, 실시간 이벤트 팬아웃 전환이 주된 공수를 차지한다.

| 단계 | 포함 범위 | 예상 공수 (시니어 1인) | 2~3인 팀 기준 기간 |
| --- | --- | --- | --- |
| Phase A: SaaS MVP | 멀티테넌트 DB·RLS, OIDC+Passkey, Admin/User RBAC, 공용+BYOK 하이브리드 LLM·분산 워커, HTTP MCP+Strict SSRF, Redis 실시간 팬아웃, Admin 콘솔 | 21.0~30.5 인주 (5.3~7.6 MM) | 2.5~4개월 |
| Phase B: 상용 고도화 | 외부 결제·구독 웹훅 연동, 첨부·에셋 S3/MinIO 분리, KMS·테넌트별 키 래핑 고도화, 관측성·알람·완전 삭제 자동화 | +7.0~11.0 인주 (+1.8~2.8 MM) | +1~1.5개월 |
| 합계 | Phase A + Phase B | 28.0~41.5 인주 (7.0~10.4 MM) | 3.5~5.5개월 |

1 MM은 4 인주 기준으로 계산했으며, 순수 설계·구현·테스트 공수만 반영했다.

---

## 2. 현재 코드베이스 실측 현황

### 2.1. 정량 규모

| 구분 | 모듈 | 파일 수 | 라인 수 (LOC) |
| --- | --- | ---: | ---: |
| Backend Python (프로덕션) | `packages/persistence` | 30 | 17,138 |
| | `apps/api` (라우트 131개) | 28 | 10,457 |
| | `packages/mcp` | 29 | 5,935 |
| | `packages/memory` | 9 | 5,067 |
| | `migrations` | 28 | 3,808 |
| | `packages/providers` | 17 | 3,516 |
| | `packages/speech` | 11 | 2,608 |
| | `packages/agent-runtime` | 10 | 2,495 |
| | `packages/decision-providers` | 17 | 2,174 |
| | `apps/worker` | 5 | 2,066 |
| | `packages/mail` | 9 | 1,663 |
| | `packages/notifications` | 7 | 1,219 |
| | `packages/emotion` | 6 | 1,146 |
| | `packages/attachments` | 11 | 1,140 |
| | `packages/security` | 3 | 739 |
| | `packages/request-queue` | 2 | 142 |
| **Backend 소계** | | **222** | **61,313** |
| Frontend TS/React (프로덕션) | `apps/web` | 103 | 21,717 |
| | `packages/live2d-adapter` | 5 | 929 |
| **Frontend 소계** | | **108** | **22,646** |
| **프로덕션 합계** | | **330** | **83,959** |
| 테스트 | `tests/` (Python) | 117 | 44,977 |
| | `apps/web` 테스트 | 15 | 2,702 |
| | `packages/live2d-adapter` 테스트 | 2 | 578 |
| **테스트 합계** | | **134** | **48,257** |

### 2.2. 멀티테넌트 전환에 유리한 기존 기반

- [schema.py](../../packages/persistence/src/pda_persistence/schema.py)에 정의된 61개 테이블 가운데 36개 테이블에 `owner_id` 외래키와 복합 유니크 제약이 이미 들어가 있다(`provider`, `secret_ref`, `usage_ledger`, `persona`, `character_bundle`, `conversation`, `memory`, `knowledge_*`, `notification*`, `mail_account`, `integration`, `attachment_blob`, `message_attachment`, `character_speech_profile` 등).
- [character_store.py](../../packages/persistence/src/pda_persistence/character_store.py), [emotion.py](../../packages/persistence/src/pda_persistence/emotion.py), [voice.py](../../apps/api/src/pda_api/voice.py), [manager.py](../../packages/mcp/src/pda_mcp/manager.py) 등 주요 서비스와 저장소 계층이 `owner_id: UUID`를 명시적 매개변수로 받는다.
- [http_support.py](../../packages/providers/src/pda_providers/http_support.py)에 DNS Rebinding 방어용 IP Pinning(`SSRFSafeNetworkBackend`)이 구현되어 있다.
- [transports.py](../../packages/mcp/src/pda_mcp/transports.py)에 `StreamableHttpTransport`와 5종 인증(`none`, `bearer`, `oauth2` Client Credentials/Authorization Code, `header`, `query`)이 구현되어 있다.

### 2.3. 단일 사용자로 잠긴 핵심 병목 지점

| 영역 | 실측 잠금 지점 | 전환 시 필요한 변경 |
| --- | --- | --- |
| DB 싱글톤 제약 | [schema.py](../../packages/persistence/src/pda_persistence/schema.py): `owner`(`owner_singleton_key`/`check`), `auth_state`(`singleton=true` 단일 행 JSONB), `conversation`(`conversation_active_singleton`), `emotion_engine_owner`(`singleton=true`), `worker_heartbeat`(`role = 'agent'`) | 싱글톤 제약 제거, `conversation` 활성 유니크 인덱스를 `owner_id`별 부분 인덱스로 변경, `emotion_engine_owner`를 테넌트/페르소나 단위로 분리, `settings`·`deletion_tombstone`에 `owner_id` 스코프 추가, PostgreSQL RLS 적용 |
| 인증·세션 구조 | [auth.py (API)](../../apps/api/src/pda_api/auth.py), [auth.py (Persistence)](../../packages/persistence/src/pda_persistence/auth.py): 단일 소유자 Passkey 전용(OIDC 미구현). 모든 credential·session·challenge·recovery 코드가 `auth_state` 단일 행 JSONB에 들어 있어 모든 인증 쓰기가 1행 락으로 직렬화됨 | `users`, `user_identities`, `user_credentials`, `user_sessions`, `auth_challenges`, `recovery_codes` 테이블로 정규화, OIDC+Passkey 가입/로그인 및 `platform_admin`/`user` RBAC 도입 |
| 서버 기동·단일 소유자 루프 | [server.py](../../apps/api/src/pda_api/server.py): `resolve_owner()`, `worker_loop()`, `source_loop()`, `seed_bundled_integrations()`가 단일 `owner` 행 1건만 조회해 동작 | 모든 요청·스케줄·번들 시딩을 인증된 사용자 컨텍스트 또는 전체 활성 사용자 대상 분산 워커로 전환 |
| LLM 슬롯·워커 동시성 | [llm_slot.py](../../packages/agent-runtime/src/pda_agent_runtime/llm_slot.py) (로컬 SQLite + OS 파일 락 단일 슬롯), [runtime.py](../../apps/worker/src/pda_worker/runtime.py) (`max_concurrent_requests=1`), [request_queues.py](../../packages/providers/src/pda_providers/request_queues.py) (프로세스 인메모리 큐), [postgres.py](../../packages/persistence/src/pda_persistence/postgres.py) (`claim(owner_id, worker_id)` 단일 소유자 조회) | API/Worker 프로세스 분리, Redis 분산 슬롯·세마포어, `FOR UPDATE SKIP LOCKED` 멀티 워커 클레임, Fair Queue 및 사용자/플랜별 쿼터 제어 |
| 실시간 이벤트·임시 대화 | [main.py](../../apps/api/src/pda_api/main.py) (`/api/v1/events/ws`가 루프마다 DB 세션 재검증 + PG 폴링, 인메모리 `speech_output.hub`·`notification_hub`), [ephemeral.py](../../packages/persistence/src/pda_persistence/ephemeral.py) (프로세스 인메모리), [resources.py](../../packages/persistence/src/pda_persistence/resources.py) (단일 소유자 `blpop`) | Redis Pub/Sub(또는 Streams) 팬아웃 + 짧은 TTL 세션 캐시 + 재연결 시 `chat_outbox` catch-up, 임시 대화 Redis 암호화 TTL 이관 |
| MCP·첨부 스토리지 | [seeding.py](../../packages/mcp/src/pda_mcp/bundled/seeding.py) (번들 3종이 `MCP_STDIO`로 시딩, `schedule`이 호스트 단일 디렉터리 공유), [attachments.py](../../packages/persistence/src/pda_persistence/attachments.py) (PG 블롭 저장) | 일반 사용자 `mcp_stdio` 차단, 번들 3종 PG 기반 전환, Phase B에서 대용량 첨부·Live2D 에셋 S3/MinIO 분리 |
| 프론트엔드 | `apps/web/src/` (`AuthGate.tsx`, `AuthScreens.tsx`, `SetupWizard.tsx`, `BootstrapSetup.tsx`): 단일 소유자 초기 설정과 Passkey 전제 | 가입/로그인/프로필 UI, 공용 모델·BYOK 관리 UI, HTTP MCP UI, Admin 콘솔, 로그아웃 시 PWA·IndexedDB·ServiceWorker 캐시 완전 파기 |

`schema.py`에서 `owner_id`가 없는 25개 테이블은 대부분 상위 엔티티의 자식 테이블(`persona_traits`, `chat_job`, `chat_attempt`, `message`, `message_part`, `widget_instance`, `chat_outbox`, `emotion_state`, `relationship_state`, `emotion_event`, `memory_revision`, `memory_source`, `personality_version`, `personality_state`, `personality_base_version`, `integration_tool`, `widget_registry`, `usage_policy`)이며, 나머지 7개(`owner`, `auth_state`, `auth_audit`, `emotion_engine_owner`, `worker_heartbeat`, `settings`, `deletion_tombstone`)는 싱글톤 또는 전역 구조로 되어 있다.

---

## 3. 확정 시나리오별 기술 갭 분석

### 3.1. LLM 키: 공용 풀 + BYOK 하이브리드

1. **복합 외래키 제약 해제**: `character_bundle`이 `FK (provider_id, owner_id) -> provider(id, owner_id)`로 묶여 있어 현재 스키마에서는 사용자가 플랫폼 공용 Provider를 캐릭터에 지정할 수 없다. `provider`에 `scope ('platform' | 'user')`와 nullable `owner_id`(또는 플랫폼 카탈로그 분리)를 도입하고 참조 검증 로직을 scope 기준으로 고쳐야 한다.
2. **쿼터·정책 이원화**: `usage_policy`는 현재 `provider.id`당 1행만 저장한다. 하이브리드 구조에서는 공용 풀용 플랜·사용자별 토큰/요청/비용 한도와 전역 동시성 상한, BYOK용 사용자 자체 한도와 키별 동시성 상한을 분리해야 한다.
3. **분산 동시성 제어**: 로컬 SQLite 파일 락([llm_slot.py](../../packages/agent-runtime/src/pda_agent_runtime/llm_slot.py))과 프로세스 내 큐([request_queues.py](../../packages/providers/src/pda_providers/request_queues.py))를 Redis 기반 분산 세마포어와 테넌트 공정 큐(Fair Queue)로 교체해야 멀티 워커가 안전하게 동작한다.
4. **BYOK Strict SSRF 차단**: [http_support.py](../../packages/providers/src/pda_providers/http_support.py)는 클라우드 메타데이터 대역과 link-local 주소만 차단하고 로컬 Ollama 연동을 위해 `is_private`(RFC1918)와 `is_loopback`을 허용한다. SaaS에서는 BYOK에 한해 사설 IP, 루프백, 내부 도메인을 전면 차단하고, 관리자 공용 풀에서만 필요 시 내부 VPC 엔드포인트를 허용하도록 정책을 나눠야 한다.

### 3.2. MCP: HTTP(Streamable HTTP / Single Request) 전용

1. **STDIO 차단**: [model.py](../../packages/mcp/src/pda_mcp/model.py)의 `IntegrationKind.MCP_STDIO`는 일반 사용자 등록·수정 경로에서 `IntegrationTransportDenied`로 즉시 차단한다.
2. **번들 MCP 3종 전환**: [seeding.py](../../packages/mcp/src/pda_mcp/bundled/seeding.py)에서 `clock`, `calendar`, `schedule`이 `pda-bundle-mcp` STDIO 서브프로세스로 시딩되고, `schedule`은 호스트의 단일 `schedule_data_dir`을 공유한다. SaaS에서는 이 3종을 PostgreSQL(`owner_id` 격리) 기반 내장 Native 도구 또는 내부 공용 Streamable HTTP MCP 서비스로 전환해야 한다.
3. **MCP HTTP 클라이언트의 SSRF 적용**: [transports.py](../../packages/mcp/src/pda_mcp/transports.py)의 `StreamableHttpTransport`와 OAuth2 `token_url` 요청은 현재 `SSRFSafeNetworkBackend`를 거치지 않는다. Public-Only IP Pinning, 리다이렉트 금지, 응답 크기 및 스트림 시간 상한을 공통 적용해야 한다.
4. **OAuth2 토큰 캐시 격리**: [transports.py](../../packages/mcp/src/pda_mcp/transports.py)의 프로세스 전역 `_OAUTH2_TOKEN_CACHE` 키에 `owner_id`와 `integration_id`를 포함하거나 Redis TTL 캐시로 이관해야 한다.

### 3.3. 보안 및 운영 설정: 관리자(Admin) 전용 (131개 API 라우트 분류)

전체 131개 라우트를 실측해 `platform_admin`과 `user` 경계를 분류했다.

| 권한 구분 | 대상 API 및 기능 | 비고 및 보안 포인트 |
| --- | --- | --- |
| Admin 전용 (보안·운영) | `/api/v1/ops/diagnostics`, `/api/v1/ops/metrics`, `/api/v1/setup/*`, `/api/v1/setup/bootstrap/*`, Decision Provider 관리(MCP 필터·mTLS), 공용 LLM/Embedding/STT/TTS 풀 관리, 전역 도구·보안 정책, 전체 사용자·플랜·쿼터·감사 로그, 전역 Retention 상한·SSRF 정책 | [provider_service.py](../../apps/api/src/pda_api/provider_service.py)의 Decision Provider는 서버 로컬 파일 경로(`Path(path).is_file()`)로 mTLS 인증서를 읽으므로 일반 사용자 노출을 반드시 차단해야 함 |
| 하이브리드 (Admin / User 분리) | `/api/v1/providers*` (Admin: 공용 풀·전역 슬롯 해제·전체 사용량 / User: 본인 BYOK 등록·테스트·본인 사용량), `/api/v1/integrations*` (Admin: 플랫폼 기본 MCP·정책 / User: 본인 HTTP MCP·OAuth), `/api/v1/settings/retention` (Admin: 상·하한 정책 / User: 허용 범위 내 본인 설정) | 일반 사용자에게는 공용 풀의 시크릿, 내부 엔드포인트, 타 사용자 사용량을 노출하지 않고 모델 카탈로그 메타데이터만 제공 |
| User 전용 (본인 `owner_id` 격리) | `/api/v1/conversations*`, `/api/v1/turns*`, `/api/v1/messages`, `/api/v1/ephemeral*`, `/api/v1/characters*`, `/api/v1/characters/*/personality*`, `/api/v1/characters/*/speech*`, `/api/v1/memories*`, `/api/v1/knowledge/*`, `/api/v1/attachments*`, `/api/v1/notifications*`, `/api/v1/push/*`, `/api/v1/mail/*`, `/api/v1/voice/ws`, `/api/v1/events/*` | 애플리케이션 `owner_id` 필터와 PostgreSQL RLS로 이중 격리. `/api/v1/mail/*`는 외부 SMTP/IMAP 대상 Strict SSRF 및 발송 제한 적용 필요 |
| Public / 인증 전 | `/health/live`, `/health/ready`, `/api/v1/auth/*` (가입·로그인·OIDC 콜백), `/api/v1/integrations/oauth/callback`, 정적 PWA 자산 | OAuth 콜백은 `state`와 `owner_id` 바인딩 검증 필수, `/health/ready`는 민감정보 비노출 |

### 3.4. SaaS 멀티노드 운영 핵심 병목

- **인증 체계**: [auth.py (API)](../../apps/api/src/pda_api/auth.py)에는 OIDC 구현이 없고 Passkey 기반 1인 설정 토큰 방식만 존재한다. SaaS 가입·로그인을 위해 OIDC와 Passkey를 함께 지원하는 정규화 스키마가 필요하다.
- **WebSocket·SSE 팬아웃**: [main.py](../../apps/api/src/pda_api/main.py)의 `/api/v1/events/ws`가 연결마다 루프를 돌며 DB 세션 재검증과 PG 이벤트 폴링을 수행한다. 동시 접속 증가 시 DB가 포화되고 다중 API 노드 간 이벤트가 끊기므로, Redis Pub/Sub 팬아웃과 짧은 TTL 세션 캐시로 전환해야 한다.
- **멀티테넌트 워커 클레임**: [postgres.py](../../packages/persistence/src/pda_persistence/postgres.py)의 `claim(owner_id, worker_id)`를 전체 활성 사용자 큐 대상 `FOR UPDATE SKIP LOCKED`로 재작성하되, 같은 `conversation_id` 내부의 순차 실행과 사용자 간 공정성을 유지해야 한다.

---

## 4. 상세 공수 산정표 (WBS)

### 4.1. 일반 티어 비교 (단위: 인주)

| 작업 영역 | Tier 1 (소규모 팀) | Tier 2 (사내/커뮤니티) | Tier 3 (범용 SaaS) |
| --- | --- | --- | --- |
| 1. DB 스키마·마이그레이션·격리 | 1.5~2.0주 | 2.5~3.5주 | 4.0~5.5주 |
| 2. 인증·인가·온보딩·RBAC | 1.5~2.0주 | 2.5~3.5주 | 4.0~6.0주 |
| 3. LLM Gateway·워커·큐·쿼터 | 1.5~2.5주 | 3.5~5.0주 | 6.0~9.0주 |
| 4. 보안 격리 (MCP·암호키·메일) | 0.5~1.0주 | 2.0~3.0주 | 4.5~7.0주 |
| 5. 실시간·임시대화·스토리지·인프라 | 0.5~1.0주 | 1.5~2.5주 | 4.0~6.0주 |
| 6. 프론트엔드 (UI/UX·캐시 격리) | 1.0~1.5주 | 2.0~3.0주 | 3.5~5.0주 |
| 7. 테스트 전환·보안/부하 검증 | 1.5~2.0주 | 3.0~4.5주 | 5.0~7.5주 |
| **합계** | **8.0~12.0 인주** | **17.0~25.0 인주** | **31.0~46.0 인주** |

### 4.2. 확정 목표 시나리오 WBS (단위: 인주)

| 작업 영역 | Phase A (SaaS MVP) | Phase B (상용 고도화) | 핵심 산출물 및 변경 대상 |
| --- | --- | --- | --- |
| 1. DB 스키마 정규화·싱글톤 해제·RLS | 3.0~4.0주 | +0.5~1.0주 | 싱글톤 제약 제거, `provider.scope` 및 `character_bundle` FK 재설계, `settings`·`deletion_tombstone` `owner_id` 추가, PG RLS 전수 적용 |
| 2. 인증(OIDC+Passkey)·온보딩·Admin RBAC | 3.0~4.5주 | +0.5~1.0주 | 다중 계정 가입·로그인, `platform_admin`/`user` RBAC 미들웨어, 131개 라우트 권한 가드, 계정 정지·탈퇴·세션 강제 만료 |
| 3. 공용 풀 + BYOK LLM·분산 워커·쿼터 | 4.5~6.5주 | +2.0~3.0주 | Redis 분산 슬롯, 멀티유저 `SKIP LOCKED` + Fair Queue, 공용 풀 플랜 쿼터/토큰 계량, BYOK Strict SSRF, (Phase B) 결제·크레딧 웹훅 |
| 4. HTTP 전용 MCP·번들 전환·보안 강화 | 2.0~3.0주 | +0.5~1.0주 | 일반 사용자 `mcp_stdio` 차단, `StreamableHttpTransport`+OAuth2 Strict SSRF·제한, 번들 3종 PG 전환, Decision Provider Admin 격리 |
| 5. 실시간 팬아웃·임시대화·스토리지·인프라 | 2.0~3.0주 | +2.0~3.0주 | WS/SSE Redis Pub/Sub 팬아웃, 임시 대화 Redis 암호화 TTL, API/Worker 분리 배포, (Phase B) S3/MinIO 분리, KMS/키 래핑, 관측성·알람 |
| 6. 프론트엔드 (인증·BYOK/MCP·Admin 콘솔) | 3.0~4.5주 | +1.0~1.0주 | 가입/로그인/프로필 UI, 공용 모델+BYOK UI, HTTP MCP UI, Admin 콘솔, 로그아웃 시 PWA·로컬 캐시 완전 파기 |
| 7. 테스트 정비·보안/부하 검증 | 3.5~5.0주 | +0.5~1.0주 | 기존 48k LOC 테스트 픽스처 정비, 교차 테넌트 IDOR/RLS 테스트, BYOK/MCP SSRF 테스트, 동시 스트리밍·워커 장애 부하 검증 |
| **합계** | **21.0~30.5 인주** | **+7.0~11.0 인주** | **총 28.0~41.5 인주 (7.0~10.4 MM)** |

---

## 5. Phase A 단계별 마이그레이션 로드맵

2~3인 팀 기준 약 12~16주(7개 스프린트) 구성안이다.

1. **Sprint 1~2 (3~4주) — 데이터·인증·RBAC 기반 전환**
   - DB 싱글톤 제약 제거, `auth_state` 정규화, OIDC+Passkey 다중 계정 인증과 `platform_admin`/`user` RBAC 도입.
   - 131개 API 라우트에 권한 가드와 `owner_id` 컨텍스트를 일괄 적용하고 PostgreSQL RLS 활성화.
2. **Sprint 3~4 (3~4주) — 공용 풀 + BYOK 하이브리드 LLM 및 분산 워커**
   - `provider.scope` 및 `character_bundle` 참조 모델 개편, Decision Provider Admin 전용 잠금.
   - `llm_slot.py`를 Redis 분산 슬롯·세마포어로 교체하고 `claim()` 멀티테넌트 `SKIP LOCKED` + Fair Queue 구현.
   - 공용 풀 플랜별 토큰·비용 쿼터 가드 및 BYOK Strict Public-Only SSRF 적용.
3. **Sprint 5 (2~3주) — HTTP 전용 MCP 및 실시간/인프라 분리**
   - 일반 사용자 `mcp_stdio` 차단, `StreamableHttpTransport`와 OAuth2 토큰 요청에 Strict SSRF 및 응답·시간 제한 적용.
   - 번들 MCP 3종(`clock`, `calendar`, `schedule`)을 PostgreSQL 멀티테넌트 구조로 전환.
   - `/api/v1/events/ws`·SSE를 Redis Pub/Sub 팬아웃으로 전환하고 임시 대화를 Redis로 이관, API/Worker 컨테이너 분리.
4. **Sprint 6~7 (3~5주) — 프론트엔드(사용자/Admin 콘솔) 및 보안·부하 검증**
   - 가입/로그인, 공용 모델+BYOK 전환 UI, HTTP MCP 설정 UI, Admin 보안·운영 콘솔 구현 및 로그아웃 캐시 완전 초기화.
   - 교차 테넌트 IDOR·RLS·SSRF 검증, 동시 스트리밍 및 워커 중단 부하 테스트, 기존 테스트 스위트 안정화.

---

## 6. 착수 전 확정 필요 사항

1. **기존 규범(SRS/ADR) 개정 선행**: 현재 저장소의 [ADR-001](../adrs/ADR-001.md)(단일 개인 에이전트), [ADR-003](../adrs/ADR-003.md)(단일 활성 LLM 슬롯), [ADR-011](../adrs/ADR-011.md)(단일 감정 엔진·활성 대화), [ADR-013](../adrs/ADR-013.md)(서버 전역 단일 활성 캐릭터), [ADR-025](../adrs/ADR-025.md)(번들 STDIO MCP)와 직접 충돌한다. 구현 전에 멀티테넌트 SaaS 전환 ADR과 SRS 개정안을 먼저 확정해야 한다.
2. **공용 풀과 BYOK의 우선순위·폴백 규칙**: BYOK 등록 시 공용 쿼터 차감 제외 여부, 공용 크레딧 소진 시 BYOK 자동 폴백 여부, Embedding·STT/TTS·Vision의 공용 기본값 vs. BYOK 오버라이드 범위를 정해야 한다. 특히 Embedding은 `embedding_space` 차원 일치 제약 때문에 플랫폼 공용 기본 모델을 고정하고 BYOK 선택 시 재인덱싱을 강제하는 편이 안전하다.
3. **이메일 기능(`/api/v1/mail/*`)의 SaaS 노출 범위**: 사용자가 임의 SMTP/IMAP 서버를 등록하면 내부망 SSRF와 스팸 릴레이 악용 위험이 크다. 초기 SaaS에서는 Admin 플래그로 비활성화하거나 OAuth 기반 주요 메일(Gmail/Microsoft) HTTP 연동으로 제한하는 방안을 검토해야 한다.

---

## 7. 한계 및 미확인 사항

- **미구현 컴포넌트 제외**: `AGENTS.md` 구조에 적힌 `apps/watchdog`, 독립 `packages/scheduler`, `packages/monitoring`, 비상 모드(PG/Redis 장애 시 경량 저널)는 현재 코드베이스에 별도 패키지로 구현되어 있지 않다. 해당 기능을 멀티테넌트 기준으로 함께 구축하면 추가 공수가 든다.
- **전수 SQL 쿼리 감사 미수행**: 61개 테이블의 스키마·외래키와 131개 API 라우트 목록을 실측했으나, 모든 Repository 메서드 내부의 개별 `SELECT`/`UPDATE`/`DELETE` 구문에 `owner_id` 조건이 빠짐없이 들어가 있는지는 구현 단계에서 PG RLS와 함께 전수 검증해야 한다.
- **비개발·법무·라이선스 범위 제외**: 결제 연동은 PG 웹훅·플랜 동기화 개발 공수만 포함했다. 세무/정산 백오피스, 개인정보 처리방침·컴플라이언스(ISMS/SOC2), UI/UX 디자인, 그리고 Live2D 에셋 및 `vendor/langcore-live2d-studio`의 상용 SaaS 재배포 라이선스 검토는 별도다.

---

## 8. 실측 참조 파일

- 스키마·영속성: [schema.py](../../packages/persistence/src/pda_persistence/schema.py), [postgres.py](../../packages/persistence/src/pda_persistence/postgres.py), [auth.py](../../packages/persistence/src/pda_persistence/auth.py), [character_store.py](../../packages/persistence/src/pda_persistence/character_store.py), [emotion.py](../../packages/persistence/src/pda_persistence/emotion.py), [ephemeral.py](../../packages/persistence/src/pda_persistence/ephemeral.py), [attachments.py](../../packages/persistence/src/pda_persistence/attachments.py), [resources.py](../../packages/persistence/src/pda_persistence/resources.py), [settings.py](../../packages/persistence/src/pda_persistence/settings.py)
- API·인증·실시간: [main.py](../../apps/api/src/pda_api/main.py), [server.py](../../apps/api/src/pda_api/server.py), [auth.py](../../apps/api/src/pda_api/auth.py), [provider_service.py](../../apps/api/src/pda_api/provider_service.py), [integrations.py](../../apps/api/src/pda_api/integrations.py), [voice.py](../../apps/api/src/pda_api/voice.py)
- 에이전트·워커·큐·SSRF: [llm_gateway.py](../../packages/agent-runtime/src/pda_agent_runtime/llm_gateway.py), [llm_slot.py](../../packages/agent-runtime/src/pda_agent_runtime/llm_slot.py), [chat.py](../../apps/worker/src/pda_worker/chat.py), [runtime.py](../../apps/worker/src/pda_worker/runtime.py), [request_queues.py](../../packages/providers/src/pda_providers/request_queues.py), [http_support.py](../../packages/providers/src/pda_providers/http_support.py)
- MCP·보안: [model.py](../../packages/mcp/src/pda_mcp/model.py), [manager.py](../../packages/mcp/src/pda_mcp/manager.py), [transports.py](../../packages/mcp/src/pda_mcp/transports.py), [seeding.py](../../packages/mcp/src/pda_mcp/bundled/seeding.py), [service.py](../../packages/security/src/pda_security/service.py)
- 기준 문서: [adrs/README.md](../adrs/README.md), [DATA_MODEL.md](../DATA_MODEL.md), [SECURITY.md](../SECURITY.md), [ROADMAP.md](../ROADMAP.md)
