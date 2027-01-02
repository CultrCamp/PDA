# Data Model and Event Contracts
v1.4 / 2027-01-03 KST | 설계 명세(실제 DDL은 구현 시 작성)
시간은 UTC timestamptz로 저장하고, 서버 전역 IANA 타임존 설정(초기 기본값은 브라우저 시스템 타임존)으로 달력 날짜·자정 경계·현지 시각을 계산·표시한다([ADR-033](adrs/ADR-033.md)). ID는 UUID, immutable event id, version은 낙관적 잠금용 정수. 민감 텍스트/secret은 SECURITY.md에 따라 암호화. JSONB는 schema version과 validation 포함; 무분별한 blob 저장 금지.

영속 계층은 [ADR-023](adrs/ADR-023.md)에 따라 SQLAlchemy 2.x asyncio ORM/Core(`postgresql+asyncpg`)로 구현한다. 테이블·제약·인덱스·뷰는 SQLAlchemy 메타데이터의 단일 모델로 정의하고, 스키마 이력과 DDL은 비동기 Alembic 마이그레이션으로 관리한다. 애플리케이션 코드의 raw SQL(prepared statement 포함)은 금지하며, 불가피한 경우에만 사용자 승인과 ADR 기록을 통해 예외로 둔다. SQLite 기반 비상·슬롯 저장소는 별도의 SQLAlchemy 비동기 인스턴스(`sqlite+aiosqlite`)와 별도 마이그레이션을 사용한다.

캐릭터 결합·기억 경계·CSI의 기준은 [SRS](srs/README.md) FR-03/04/06/10/13/15/21/22, NFR-11/12, [ADR-013](adrs/ADR-013.md), [ADR-014](adrs/ADR-014.md) 및 [CSI 명세](specs/PDA_CSI_Research_Specification.md)다. 아래 테이블과 API는 이 결정을 구체화한 논리 계약이며 구현/마이그레이션 완료를 뜻하지 않는다.

## 1. 논리 관계
```mermaid
erDiagram
  OWNER ||--o{ AUTH_IDENTITY : links
  OWNER ||--o{ SESSION : has
  OWNER ||--o{ PASSKEY_CREDENTIAL : registers
  OWNER ||--o{ DEVICE : registers
  DEVICE ||--o{ DEVICE_KEY : owns
  DEVICE |o--o{ SESSION : binds
  PASSKEY_CREDENTIAL |o--o{ SESSION : initially_authenticates
  SESSION ||--o{ SESSION_TOKEN : rotates
  SESSION ||--o{ CHALLENGE : binds
  DEVICE ||--o{ CHALLENGE : binds
  OWNER ||--o{ RECOVERY_CODE : holds
  OWNER ||--o{ AUTH_AUDIT : records
  OWNER ||--o{ AUTH_REVOCATION : tombstones
  OWNER ||--o{ PUSH_SUBSCRIPTION : registers
  OWNER ||--o{ CHARACTER : owns
  OWNER ||--|| ACTIVE_CHARACTER : selects
  CHARACTER ||--o| ACTIVE_CHARACTER : active
  CHARACTER ||--o{ CHARACTER_VERSION : versions
  CHARACTER ||--|| PERSONA : personality
  CHARACTER ||--|| AVATAR_BINDING : appearance
  CHARACTER ||--|| SPEECH_CONFIGURATION : speech
  PERSONA ||--o{ PERSONA_VERSION : versions
  AVATAR ||--o{ AVATAR_BINDING : binds
  SPEECH_CONFIGURATION ||--o{ SPEECH_BINDING : renders
  CHARACTER ||--o{ CONVERSATION : has
  CONVERSATION ||--o{ MESSAGE : contains
  OWNER ||--o{ MEMORY : owns
  CHARACTER |o--o{ MEMORY : scoped
  MEMORY ||--o{ MEMORY_REVISION : versions
  MEMORY ||--o{ MEMORY_SOURCE : cites
  CHARACTER ||--|| EMOTION_STATE : expresses
  CHARACTER ||--|| RELATIONSHIP_STATE : relates
  TARGET ||--o{ OBSERVATION : measured
  TARGET ||--o{ INCIDENT_TARGET : affected
  INCIDENT ||--o{ INCIDENT_TARGET : relates
  INCIDENT ||--o{ INCIDENT_EVENT : transitions
  JOB ||--o{ AGENT_RUN : executes
  AGENT_RUN ||--o{ TOOL_CALL : proposes
  TOOL_CALL ||--o| APPROVAL : requires
  NOTIFICATION ||--o{ DELIVERY : routes
```
Owner는 하나이고 여러 캐릭터 묶음을 저장·생성·전환한다. 캐릭터마다 Live2D binding·성격 profile·음성 configuration은 1:1:1이며 서버 전체의 활성 캐릭터는 하나다. 원본 asset/provider source의 재사용과 캐릭터의 논리적 binding 소유권을 구분한다. 묶음의 선택은 전체 버전 단위로 수행하며 구성 요소를 임의 교차 선택하지 않는다. 복수 저장 캐릭터가 병렬 인격/에이전트 실행을 뜻하지 않는다.

## 2. 스키마 명세
핵심 테이블의 PK는 id(명시 예외 제외); FK 참조 무결성, 삭제 범위를 per table 정의. 아래는 논리 필드이며 공개 API response와 저장소를 분리한다.

### 2.1 계정·구성
| 테이블 | 주요 속성/제약 |
|---|---|
| owner | id, singleton(unique), display_name(nullable), preferences, event_sequence, created_at, updated_at(nullable) |
| auth_identity | (OIDC 범위 제외 — 2026-12-31 #461로 테이블을 두지 않는다) |
| passkey_credential | id, owner_id, credential_id unique, public_key, aaguid, transports, sign_count, flags, backup_eligible, backup_state, label, created_at, last_used_at, revoked_at, revoked_reason |
| oidc_provider | (OIDC 범위 제외 — 2026-12-31 #461) |
| device | id, owner_id, name, client_type, assurance_level, trust_state(pending/trusted/expired/revoked), trust_established_at, trust_expires_at, created_at, last_seen_at, last_proof_at, capabilities(jsonb), revoked_at, revoked_reason, version |
| device_key | id, device_id, key_id unique, public_key_jwk, algorithm, protection(software_non_extractable/browser_managed/hardware_backed/unknown), created_at, last_used_at, expires_at, rotated_from_key_id, retired_at, revoked_at, revoked_reason |
| auth_session | id(public), owner_id, device_id(nullable), initial_credential_id(nullable), auth_method(passkey/oidc/device_renewal/recovery), binding_level(0/1/2), issued_at, last_activity_at, last_proof_at, last_verified_at, absolute_expires_at, revoked_at, revoked_reason, recovery(bool), version |
| session_token | id, session_id, token_hash unique, csrf_hash, issued_at, retired_at, grace_expires_at, revoked_at; 세션당 현재 토큰 1개 부분 unique |
| auth_challenge | id, purpose(setup/login/register/reauth/device_register/device_proof/device_key_rotate/recovery/connection_ticket), challenge_hash unique, state(jsonb), binding_type, binding_id, session_id(nullable), device_id(nullable), action_hash(nullable), created_at, expires_at, consumed_at |
| recovery_code | id, owner_id, generation, salt, digest, created_at, expires_at, used_at, revoked_at |
| setup_token | token_hash, expires_at, consumed_at; only setup_pending state |
| auth_attempt | id(bigint identity), bucket_hash, occurred_at; 실패 인증 시도 rate limit 인덱스 |
| auth_proof_jti | jti_hash(PK, jti의 SHA-256 hex), device_id(FK device.id ON DELETE RESTRICT), occurred_at, expires_at; CHECK expires_at > occurred_at, index(expires_at); 5분(300초) 보존 후 60초 주기 배치 정리 |
| auth_audit | id(bigint identity), event, outcome, trace_id, occurred_at, actor_id, session_id, target_id, status_code, error_code, device_id(nullable), credential_id(nullable), key_id(nullable), assurance_level(nullable), reason(nullable); append-only |
| auth_revocation | id(bigint identity), entity_type, entity_id, revoked_at, reason, actor, trace_id; append-only 폐기 원장 |
| auth_meta | singleton, schema_version, revocation_high_water, restore_guard_at |
| settings | scope,key,value/schema_version, updated_by, version; unique(scope,key). 서버 전역 IANA 타임존은 scope=`server`, key=`timezone` 행에 저장하고 설치용 YAML `server.timezone`과 함께 유지한다 |
| provider | provider_key unique per owner, source(user/bundled), adapter_type(openai_compatible·openai_realtime·typecast·rest_decisions_v1·typesafe_systemone_v1·tinyasr 등 검증된 Adapter), endpoint, capabilities[](llm/stt/tts/embedding/vision/decision), capability_models(jsonb schema_version; models, settings, queue, decision), realtime_options(jsonb schema_version; transport websocket·webrtc), secret_ref_id, key_scope_hash(unique for llm), max_concurrent_requests=1, capability(jsonb schema_version), timeout_seconds, is_default, enabled, allow_fallback, fallback_order, policy_version |
| secret_ref | logical secret identifier, key_version, encrypted blob or external ref, rotated_at; not exposed in DTO |
| usage_policy | provider_id, metric/unit, window, mode(unlimited/soft/hard), nullable threshold, on_limit, version |
| usage_ledger | provider_id, request_id, measured vs estimated quantities, unit, period_utc, pricing_version, cost/currency, outcome |
| provider_audit | append-only event_id, owner_id, provider_id, action, occurred_at, record(jsonb schema_version); no secrets |

`provider.source`는 `user`/`bundled`이며 기존 행은 `user`다. 번들 tinyasr STT Provider는 소유자마다 자동 시딩되는 고정 행(`provider_key=tinyasr`, `adapter_type=tinyasr`, `capabilities=["stt"]`, `capability_models.stt="auto"`, `speech_options.stt.language=null`=자동, 비밀 없음, `endpoint=on-device://tinyasr`)으로, 사용자는 `enabled`와 인식 언어 설정만 바꿀 수 있다. 모델 파일·WASM·Silero VAD·`tinylid`는 DB가 아니라 컨테이너의 웹 정적 자산과 자산 매니페스트(버전·언어 매핑·SHA-256)로 관리하며 브라우저 IndexedDB에 버전별로 캐시한다. 서버 발 요청이 없어 프로바이더 요청 큐·사용량 원장 대상이 아니다([ADR-047](adrs/ADR-047.md)). `openai_realtime` Provider는 `stt`·`llm`·`tts`를 항상 포함하는 기본 capability와 선택 `vision` capability를 가지며, `realtime_options`(`schema_version: 1`, `transport: websocket|webrtc`, 기본 `websocket`)로 서버↔Provider 전송을 정한다. `capability_models.llm`이 realtime 세션 모델이고 `tts`·켜진 `vision` 모델은 이와 같아야 하며 `stt`는 입력 오디오 전사 모델이다. 기존 Provider 행은 `realtime_options` 기본값으로 하위 호환하고, 다른 Adapter의 `realtime_options`는 거부한다([ADR-048](adrs/ADR-048.md)).

인증 저장소는 [ADR-036](adrs/ADR-036.md)와 [인증 아키텍처 재설계](design/specs/auth-architecture.md)에 따라 정규화된 PostgreSQL 테이블로 관리한다. 기존 단일 `auth_state` JSONB 집계는 Alembic `0047_migrate_auth_state`(revision `e3a7c9d1f4b6`)가 정규화 테이블로 이관하고 검증한 뒤 같은 트랜잭션에서 삭제하므로 호환 기간을 두지 않는다(2026-12-31 #461; 롤백은 마이그레이션 전 PostgreSQL 백업 복원으로만 가능). 정규화 테이블이 인증 상태의 유일 권위다. 토큰·Challenge·Setup Token·복구 코드는 해시만 저장하고 Device 개인키는 서버에 저장하지 않는다. 세션 토큰은 `session_token` 패밀리(현재 토큰 + 제한 Grace 이전 토큰)로 관리하며 로그아웃·폐기 시 전체를 무효화한다. 폐기는 `auth_revocation` append-only 원장에 남겨 백업 복원 후 부활을 막는다. 위 표의 인증 DDL은 Alembic `0045_normalized_auth_schema`(revision `c4a9e2f7b1d6`)로 작성하며, OIDC `auth_identity`·`oidc_provider` 테이블은 #461 범위로 보류한다. 요청별 Device Proof의 `jti` 재전송 기록은 `0046_auth_proof_jti`(revision `9f3b7c2e5a81`)의 `auth_proof_jti` 테이블에 SHA-256 해시만 저장하고 원문 `jti`는 저장·로그하지 않는다. `auth_proof.py`의 검증기는 PostgreSQL 재전송 저장소와 함께 JWS ES256 헤더·키·Device 신뢰·세션 바인딩·서명·요청 바인딩·`iat`·Challenge를 순서대로 검증하고 저장소 장애 시 Fail-closed로 거부한다. 디바이스 신뢰 등록은 세션·동작(`sha256("device-register")`)에 바인딩된 `device_register` Challenge(`state.device_id`, 기본 120초 TTL)를 원자적으로 소비하고 `device`(`trusted`, `assurance_level=1`, `trust_expires_at` 기본 180일)와 `device_key`(ES256 공개 JWK)를 같은 트랜잭션에서 생성한 뒤 이전 세션을 폐기하고 `binding_level=1`·`device_id`가 설정된 새 세션을 발급한다. `binding_level>=1` 세션의 인증된 API·인증 명령·도구 요청은 `X-PDA-Device-Proof` JWS(`aud`·`htm`·`htu`·`iat`·`jti`·`did`·`sid`)를 요구하고 `auth_proof_jti`에 `jti` SHA-256 해시를 기록하며, `binding_level=0` 세션은 쿠키 전용 예외를 유지한다.

민감 작업 Step-up(#483)은 `auth_challenge`의 `reauth` 행에 `session_id`·`device_id`·현재 세션 토큰 해시(`binding_id`)·`origin`(`state.origin`)·선택 동작(`action_hash=sha256(f"{origin}:{action}")`)을 바인딩하고 단일 사용·TTL을 적용하며, 성공 시 `session_token` 회전과 `last_verified_at` 갱신만 수행하고 `absolute_expires_at`을 연장하지 않는다. 복구(#484)는 한 트랜잭션에서 모든 세션·디바이스·디바이스 키·Challenge·복구 코드·Passkey Credential을 폐기하고 `auth_revocation`에 기록한 뒤 `auth_method=recovery`·`binding_level=0`·`recovery=true`·`reauth_seconds` 수명의 제한 세션을 발급한다. 새 Passkey 등록(UV) 전에 중단하면 Credential과 복구 코드가 0개가 되므로 운영자 DB 백업 복원이 필요하다. `device-retrust`(#482)는 `device_id` 없는 Level 0 세션도 요청 본문 `device_id`·유효한 Device Proof·최근 UV로 신뢰를 갱신하고 기존 Level 0 세션을 폐기한 뒤 Level 1 세션을 발급한다.

`auth_session.last_activity_at`은 `pda_api.auth.is_user_activity_request`가 서버에서 분류한 실제 사용자 활동 요청(채팅 제출, 실제 음성·PTT, 사용자 UI·설정 mutation, 인증된 voice WebSocket의 사용자 음성 frame)에서만 갱신한다. GET/HEAD/OPTIONS 조회·polling, SSE 연결·재연결, WebSocket handshake·keepalive, `/api/v1/auth/*` 증명·회전·목록·재발급 명령, 도구·내부 작업은 갱신하지 않으며 클라이언트 제공 활동 flag·시각은 무시한다. 갱신은 `record_activity`의 조건부 단일 행 UPDATE로 세션·`activity_write_interval_seconds`(기본 60초) 주기당 한 번의 행 쓰기로 제한된다.

정규화 인증 저장소 연산은 세 계약 슬라이스로 나뉜다. `auth_sessions.py`는 `auth_session`과 `session_token` 패밀리(현재 토큰, Grace 이전 토큰, 폐기)를, `auth_credentials.py`는 Challenge·Passkey credential·복구 코드·Setup Token·rate-limit 시도를, `auth_devices.py`는 Owner·`auth_meta`·`auth_audit`·`auth_revocation` 폐기 원장과 Device·Device Key를 다룬다. 각 슬라이스는 PostgreSQL 연산과 동일한 계약의 인메모리 구현을 제공하며(운영 대체 아님), 모든 시간 비교는 호출자가 전달한 UTC 시각을 사용하고 저장소 오류는 `AuthUnavailable`로 변환한다.

### 2.2 인격 및 감정
| 테이블 | 필드 |
|---|---|
| character | id(고정 character_id), owner_id, name, active_bundle_version, state/version; file path/name 변경과 식별 독립 |
| character_version | character_id, version(unique per character), avatar_binding_version, persona_version, speech_configuration_version, created_at, editor; 같은 캐릭터의 구성만 참조 |
| active_character | owner_id unique, character_id, bundle_version, generation_id, epoch, version; 유일한 서버 활성 묶음 |
| persona | character_id unique, name, active_core_version, mutable_traits_version, state/version |
| persona_version | persona_id, version(unique per persona), immutable_core_cipher, mutable_traits_schema, editor, created_at, parent_id |
| avatar | asset_ref, native_format_version, attribution, license_ref, manifest_hash, imported_at, valid |
| avatar_binding | character_id unique, avatar_id, version, expression_map, motion_map, lip_sync_map; 이력은 별도 버전으로 보존 |
| speech_configuration | character_id unique, voice_profile_id, profile_version, mapping_version, fallback_policy, required_features, dsp_allowed(default false), version |
| voice_profile | speech_configuration_id unique, voice_identity_description, language, model-independent expression/baseline/habit settings, version |
| speech_binding | speech_configuration_id, configuration_version, role(primary/fallback), provider_id, model_id, voice_id, language, capability_ref, binding_version; 구성 버전별 주 바인딩 1개 |
| speech_capability | provider/model/version/region/language/voice scope, feature levels(native/approximate/emulated/unsupported/unknown), parameter ranges, combination constraints, documented/tested evidence, verified_at, version |
| speech_mapping | mapping_id/version, adapter_id, capability_scope, declarative template, schema_version, validation_status; no executable code |
| emotion_state | character_id unique, valence[-1,1], arousal/dominance/energy[0,1], baseline/mood, last_event_at, version |
| relationship_state | character_id unique, affection/familiarity[0,1], derived_traits, updated_at, version |
| emotion_event | character_id, context_ref(nullable), validated_delta, reason summary, occurred_at; no temporary input persistence |
임시 모드는 session-local 표현만 허용, emotion_event/relationship 갱신 금지. 평시에는 core version과 mutable trait change history 별도. 변경 제안은 엔진 검증 후 커밋하며 과거 version 복원 지원.

persona/avatar_binding/speech_configuration은 캐릭터별 논리적 정의를 하나씩 소유하며, 그 변경 이력은 별도 immutable version 레코드로 관리한다. 각 묶음 버전의 소유 캐릭터 일치와 FK 무결성을 검증한다. 음성 구성은 Provider source/secret 값의 복제가 아니라 등록된 source 참조를 사용한다. 같은 엔진·소스는 다른 캐릭터 구성에서도 참조 가능하되 실제 voice/style/mapping·대체는 캐릭터 구성에 결합한다. 세부 정규화/DDL은 구현 시 확정한다.

캐릭터 카드 채우기가 생성하는 `voice_style_description`은 구현 저장 테이블 `character_bundle`의 nullable 텍스트 컬럼에 저장한다. NULL 또는 앞뒤 공백이 제거된 1~2000자 길이를 보장하는 CHECK를 두며, API 입력은 앞뒤 공백을 제거한 뒤 1~2000자를 요구해 빈 문자열·공백만 있는 값은 검증 오류로 거부하고 값을 비우려면 명시적 `null`을 보낸다. TTS Provider 바인딩(`provider_id`·`voice`·`style`)과 독립이므로 Provider나 음성 바인딩이 없어도 저장·조회할 수 있고 Provider를 바꿔도 유지된다. `voice_profile.voice_identity_description`과는 소유와 목적이 다른 필드다. 기존 행은 NULL로 남아 하위 호환하며 일괄 백필하지 않는다. Alembic `0050_character_voice_style_description`이 컬럼과 CHECK를 추가하고 downgrade에서 제거한다([ADR-052](adrs/ADR-052.md)).

감정 엔진만 캐릭터별 감정·기분·관계 상태를 검증/적용한다. Director는 읽기 전용 상태와 허용 범위로 연출을 생성한다. 핵심 성격은 사용자만 편집·버전 변경하고 자동 성장은 세부 성향에 제한한다. 모델 파일 업데이트는 같은 character ID/기억을 유지한다. 복제는 새 ID로 설정을 복사하며 감정·관계·대화·일화·자기 기억 등 경험 레코드는 복사하지 않는다.

### 2.3 대화·기억·지식
| 테이블 | 필드 |
|---|---|
| conversation | owner_id, character_id, title, status, created_at, last_activity, retention_policy_id; persistent only, 생성 캐릭터 귀속 불변 |
| chat_submission | owner_id(UUID, FK owner.id, NOT NULL), idempotency_key(UUID, NOT NULL), conversation_id(UUID, nullable), turn_id(UUID, nullable), request_hash(bytea, NOT NULL), created_at(timestamptz, NOT NULL, default now()); PK(owner_id, idempotency_key); owner 범위 제출 멱등 영수증. 0036·0042 마이그레이션은 기존 chat_job을 빈 request_hash 센티널로 백필하며(기존 영수증·tombstone 보존), 대화 삭제 시 기존 영수증과 레거시 chat_job 모두 tombstone으로 정리(conversation_id·turn_id=NULL, request_hash=빈 bytea), 보존 TTL 만료(created_at <= cutoff) 시 삭제 |
| chat_outbox | event_id, conversation_id, stream_id, seq, schema_version, type, occurred_at, trace_id, content_cipher(nullable), key_version(nullable), error_code(nullable); unique(conversation_id, seq), index(stream_id, seq)(0039), type별 payload·content_cipher/key_version 쌍 제약 |
| message | conversation_id, seq unique per conversation, role, content_cipher, status, created_at, expires_at, trace_id; optional provenance |
| message_attachment | message_id, ref, content_hash, mime, size, ttl, consent/persistence flag |
| retention_policy | scope, retention_days, archive_rule, version |
| memory | owner_id, scope_kind(owner_shared/character), character_id(nullable), area, type, layer, current_revision_id, importance, confidence, pinned, status, content_cipher(bytea, nullable), key_version(integer, nullable), normalized_content_hash(text, length 64), last_accessed, expires_at(nullable), version; (content_cipher IS NULL) = (key_version IS NULL), (status = 'deleted') = (content_cipher IS NULL), key_version IS NULL OR key_version > 0. 삭제 시 content_cipher·key_version을 NULL로 scrub하고 normalized_content_hash tombstone만 유지한다 |
| memory_revision | memory_id, parent_id, content_cipher(bytea, NOT NULL), key_version(integer, NOT NULL, > 0), fact_kind(explicit/inferred/verified_external), confidence, valid_from/to, reason, created_at, actor; 기억 삭제 시 revision 제거 |
| memory_source | memory_revision_id, source_kind, source_character_id(nullable), optional message/document/event pointer, source_time, citation_label, source_deleted; source text minimized, source ACL 유지 |
| memory_link | from_memory_id,to_memory_id, kind(contradicts/merges/supersedes/related) |
| knowledge_document | owner_id, area, connector_id, external_id, uri, title, content_hash, version, last_seen, expires_at, access_scope, status |
| knowledge_chunk | document_id, position, content_cipher, minimal FTS/searchable representation, scope, version |
| search_vector | entity_type, entity_id, embedding_space_id, embedding, updated_at, index_version |
| embedding_space | provider/model/dimension, metric, version, state |
| deletion_tombstone | entity_type/id, deleted_at, scope, version, propagation_state |
`owner_shared`이면 character_id는 null, `character`이면 같은 owner의 character_id가 필수다. 사용자 기본 정보·선호/업무·개인 지식·인프라 정보는 공유 범위, 성격 변화·감정·관계·자기 기억과 대화/일화는 캐릭터 범위다. 공유 영역 fact가 원래 캐릭터의 대화 원문/다른 개인 경험 조회 권한까지 부여하지 않는다. 출처 포인터 접근도 별도로 검증한다. 다른 캐릭터 대화/일화의 자동 조회·재귀속은 기본 차단한다.

대화 임시 모드는 durable conversation/message에 INSERT하지 않고 TTL 있는 ephemeral context에만 존재; 재시작 복구 대상 아님. 원문 만료 후 memory_source는 비식별 포인터/시각 등 필요한 최소 provenance만 유지. 독립 기억 삭제 시 revision 및 파생 index 제거. 정기 아카이브/TTL/backup 삭제 처리. 검색 필터 owner + (허용된 owner_shared 또는 해당 character) + area/resource scope를 FTS/vector 각각의 후보 생성 전에 적용하고 rank fusion/rerank/dedup/limit을 수행한다. 클라이언트/LLM이 보내는 character ID만으로 조회 권한을 인정하지 않는다. 언어별 FTS tokenizer 실제 한국어 품질 측정; 특정 extension 미지원 시 검증된 대체 tokenizer.
### 2.4 인프라
| 테이블 | 필드 |
|---|---|
| target | kind, label, endpoint_ref, credential_ref, enabled, interval, timeout, tags, last_seen |
| target_dependency | source_target, depends_on_target, type, unique pair |
| monitor_rule | target_id, metric/query/template_ref, threshold, op, duration, severity, hysteresis, silence |
| observation | target_id, observed_at, status(ok/warn/fail/unknown), sample/value meta, source, ttl |
| incident | fingerprint, severity, status(open/acknowledged/resolved), started_at, updated_at, resolved_at, root_candidate, trace_id |
| incident_target | incident_id,target_id, relation, unique pair |
| incident_event | incident_id, observed_at, kind, evidence_ref, confirmed_or_inferred, detail_redacted |
raw metric 장기 원본은 기존 Prometheus 우선. unknown은 fail과 구별. 새 incident fingerprint/transition은 dedup. ACK와 resolved는 독립 이벤트(ACK 후 장애 계속 가능).

첨부 등 사용자·모델 파일의 원문 Blob은 서버 전역에 하나 활성화되는 `FileStorageProvider` 경계로 저장한다. 프로바이더는 불투명한 바이트만 저장하고 파일 이름·MIME·소유자·암호화 키·AAD 바인딩·TTL·보존·삭제 상태는 소비 도메인(첨부는 DB)이 소유한다([ADR-041](adrs/ADR-041.md), [FR-17](srs/FR-17.md)). `attachment_blob`은 `storage_adapter`, `storage_key`, `storage_fingerprint`, `storage_state`(`pending`/`stored`/`pending_delete`, 기본 `stored`)를 가진 포인터·상태 테이블이며, `content_cipher`는 nullable(호환 기간 동안 레거시·백필 행을 위해 유지)이고 `key_version`은 유지한다. 기존 행은 DB 암호문 기반 `stored`로 해석한다. 호환 기간 동안 자동 백그라운드 백필이 `content_cipher`만 있고 저장소 필드가 없는 레거시 행을 활성 프로바이더의 `attachments/{owner_id}/{ref}`로 배치 복사해 `storage_adapter`·`storage_key`·`storage_fingerprint`·`storage_state='stored'`를 기록하며 `content_cipher`는 유지한다. CHECK 제약으로 저장소 필드 쌍은 둘 다 있거나 둘 다 없어야 하고, `content_cipher`와 저장소 필드 중 적어도 하나는 있어야 하며, `pending`·`pending_delete`는 저장소 필드가 있어야 한다. 읽기는 `stored` 행만 허용하고 저장소 필드가 있으면 활성 프로바이더 읽기를 우선하며 `storage_fingerprint`로 저장소를 확인해 저장소 신원(어댑터·지문) 불일치에서는 폴백하지 않고, 일시적 프로바이더 장애나 객체 없음일 때만 `content_cipher`로 폴백한다. 저장소 필드가 없고 `content_cipher`가 있으면 기존 DB 암호문을 읽는 이중 읽기를 호환 기간 동안 유지한다. 임시 대화 첨부는 기존 메모리 기반 임시 저장소에만 두고 영속 `FileStorageProvider`를 호출하지 않는다. 삭제·만료·대화 삭제·보존·임시 대화·미완료(stale) 업로드 정리 경로는 DB 트랜잭션 안에서 참조를 끊고 프로바이더 기반 Blob은 `pending_delete`로 표시하며, 레거시 DB 전용 행은 즉시 삭제한다. 백그라운드 정리(reaper)는 `pending_delete` 행의 프로바이더 객체를 배치로 멱등 삭제하고 성공한 행만 제거하며 실패한 행은 다음 주기에 재시도하고, 장기간 `pending`에 남은 미완료 업로드 행도 함께 정리한다. 이 전환은 Alembic `0049_attachment_file_storage`(revision `b6e2f4a8c1d3`)가 작성하며, `content_cipher` 호환 기간은 자동으로 만료되지 않고 별도의 향후 운영자 정리 마이그레이션으로만 종료한다. `0049` downgrade는 `content_cipher`가 NULL인 행이 하나라도 있으면 거부되며, downgrade 전에는 프로바이더에만 있는 신규 첨부를 역방향 복사하는 `pda_persistence.attachment_migration --mode reverse` CLI 실행이 선행되어야 한다. downgrade 성공 후 이전 서버 버전을 재개하기 전에는 마이그레이션된 `attachments/` 객체를 파일 저장소 프로바이더에서 퍼지·정리한다.
### 2.5 도구·작업
| 테이블 | 필드 |
|---|---|
| integration | kind(mcp_stdio/mcp_http/native), source(bundled/user), cwd, auth_type(none/bearer/oauth2/header/query), auth_header, auth_query_param, oauth2_flow(client_credentials/authorization_code), oauth2_authorization_url, oauth2_token_url, oauth2_client_id(최대 2048자, CIMD HTTPS URL 포함), oauth2_scope, enabled, config_schema, secret_ref, server fingerprint; 비밀값·OAuth2 토큰·DCR 클라이언트 비밀값은 secret_ref 테이블에 write-only 암호화 저장(ADR-030). OAuth2 자동 검색 결과는 기존 OAuth2 컬럼에, 검증된 issuer와 issuer 필수 여부는 `config_schema.oauth_discovery`에 저장하며 DB 스키마 변경은 없다. 데이터소스별 독립 MCP, 단일 MCP 관리자. 번들 MCP(시계·달력·일정)는 source=bundled로 기본 등록. `widget_enabled` 컬럼은 0043에서 제거(ADR-042) |
| integration_tool | integration_id, name, description, schema_hash, input_schema(JSONB, nullable), output_schema(JSONB, nullable), effect(default server_write), enabled; schema_hash는 서버가 저장된 input_schema/output_schema에서 계산. MCP `inputSchema`/`outputSchema`는 받은 그대로 저장하고 `inputSchema`가 없으면 `{"type":"object"}` 기본값으로 저장한다(2027-01-01 사용자 지시, ADR-042 추가 승인). 스키마가 없는 기존 행은 다음 refresh 전까지 모델 도구 목록에서 제외(fail closed). effect DB 기본값은 IntegrationTool 모델 기본값 server_write와 일치(0041). 기존 저장 행(레거시 server_read 포함)은 재작성하지 않으며, USER 통합 도구는 classify_tool_effect가 저장값과 MCP 보고 effect를 무시하고 user_mcp로 분류해 호출마다 Permission filter를 요구하고(config_schema의 tool_effects는 BUNDLED에만 적용, ADR-050), BUNDLED 통합은 서버 소유 reported/config_schema 값을 사용 |
| integration_prompt | integration_id, name(PK), title, description, arguments(JSONB 배열: name·description·required, 최대 32개·중복 금지), enabled; MCP `prompts/list`에서 발견한 프롬프트 템플릿(0044, ADR-045). 서버가 프롬프트를 지원하지 않으면 빈 목록 |
| integration_resource | integration_id, uri(PK), name, title, description, mime_type(nullable), enabled; MCP `resources/list`에서 발견한 정적 리소스(0044, ADR-045) |
| integration_resource_template | integration_id, uri_template(PK), name, title, description, mime_type(nullable), enabled; MCP `resources/templates/list`에서 발견한 URI 템플릿(0044, ADR-045). RFC 6570 단순 표현식 부분집합만 허용 |
| mail_account | owner_id, label, mode(smtp_imap/smtp/imap), enabled, access_read, access_write, smtp/imap host·port·tls, username_cipher, password_cipher, created_at/updated_at |
| mail_recipient_allowlist | owner_id, address(normalized), created_at; unique(owner_id, address) |
| tool_registry | integration_id, tool_name, schema_hash, effect_class, resource_type, capabilities, enabled |
| widget_registry | integration_id, widget_id, version, mode(template/guideline), template_or_guideline, template_hash, params_schema, enabled, tool_name(nullable, unique per integration), origin(mcp/neutral), schema_fingerprint; origin=neutral은 tool_name 필수·mode=template, origin=mcp은 tool_name 없음(0043, ADR-042) |
| message_part | id, message_id, position, part_type(text/widget), text_or_ref_cipher, key_version, rendered_html_cipher, source_spec_cipher, data_cipher, widget_version, fetched_at, render_status |
| widget_instance | message_part_id, widget_id(optional), template_hash, render_mode(template/guideline/generated), sanitized_html_cipher, source_cipher, data_cipher, key_version, created_at |
| policy_rule | role, tool_id, resource_scope, decision, immutable, version |
| job | kind, origin_character_id(nullable), scope_kind(owner_shared/character), generation_id(nullable), bundle_version(nullable), priority_base/effective, status, idempotency_key unique, due_at, attempts, lease_owner/epoch, deadline, budget, checkpoint_ref, created_at |
| job_attempt | job_id, attempt_no unique per job, worker_id, started/ended, error_code, usage |
| agent_run | trace_id, job_id, role, prompt_version, input_refs, sanitized_result, status, provider_request_id |
| tool_call | run_id, tool_id, normalized_params_cipher/hash, resource_scope, policy_result, status, idempotency_key unique, timings, result_ref |
| schedule | owner_id, kind, timezone, recurrence, next_due_at, enabled, payload_ref, version |
| outbox | event_id unique, topic, payload/schema_version, trace_id, created_at, published_at, retry_state |
| inbox_consumption | consumer, event_id, processed_at; unique(consumer,event_id) |
| gateway_request | request_id unique, key_scope_hash, lifecycle_state, remote_id, started/ended, owner_epoch, unknown_status |
MCP 위젯 지원은 수동 `widget_enabled` 플래그 없이 등록·업데이트·재발견 때 `widgets/list` 제공 여부와 `outputSchema` 도구 유무로 자동 판단한다(ADR-042). MCP 프롬프트·리소스·리소스 템플릿은 연동별로 `integration_prompt`·`integration_resource`·`integration_resource_template`에 저장하며 연동 삭제 시 CASCADE로 함께 삭제한다. 모델에는 활성 연동별 읽기 전용 `<scope>.prompt.get`·`<scope>.resource.read` 도구로 노출하고 결과는 불신 데이터로 제한한다(ADR-045). MCP가 `widgets/list`로 제공한 위젯은 `origin=mcp`, `tool_name` 없음으로 저장하고, `outputSchema` 도구마다 중립 모델이 생성한 템플릿은 `origin=neutral`, `tool_name`, `schema_fingerprint`로 도구와 1:1 저장한다. 위젯 지원 여부와 무관하게 일반 도구는 유지된다(ADR-016). 위젯 정의·메시지 part·인스턴스는 템플릿/가이드라인, 데이터, 정제 HTML을 모두 보존해 다른 기기에서 렌더링한다(ADR-015). `widget_registry.template_or_guideline`은 평문으로 저장하고, `message_part`·`widget_instance`의 렌더링 payload(정제 HTML·source·data)는 암호화해 저장한다. 캐릭터별 작업은 intake 시 origin_character_id/버전을 고정하고 실행/커밋 시 다시 검증한다. 전환 때문에 과거 결과를 새 캐릭터 경험으로 재귀속하거나 외부 효과를 재실행하지 않는다. 공유 일정/알림 등 owner 작업은 캐릭터 전환과 독립적이며 idempotency·상위 DENY를 유지한다. 사용자 등록 MCP 도구 호출의 Permission filter 판정(approved/denied·filter_version)은 tool_call 상태와 tool_audit에 기록하며 인수 원문·도구 설명 원문·대화 원문·`reason` 원문·모델 출력 원문은 저장하지 않는다(ADR-050).

번들 일정 MCP의 일정·할 일(VTODO)·리마인더는 DB 테이블이 아니라 설치 설정 YAML의 `server.mcp_schedule_data_dir`(기본 `./deploy/.smoke-secrets/schedule`) 아래 리소스별 JSON 파일(`<resource>.json`, `version: 1`)에 저장된다. 파일에는 개인 일정 원문이 애플리케이션 암호화 없이 들어가므로 파일 권한·볼륨 보호·백업 정책을 적용한다. 기존 `schedule` 테이블은 스케줄러 작업용이며 번들 일정 MCP 저장소와 구분한다.

### 2.6 알림 및 감사
| 테이블 | 필드 |
|---|---|
| push_subscription | owner_id, device_id, endpoint_cipher, key_cipher, active, last_error/rotation |
| notification | owner_id, severity, type, source_ref, redacted_summary, dedup_key, created_at, read_at, ack_at, status |
| notification_delivery | notification_id, channel, destination_ref, attempt, status, provider_id, sent_at, retry_at, error_redacted |
| audit_event | event_id, time, actor/scope, action, object_ref, outcome, trace_id, policy_version, sanitized_metadata |
| worker_heartbeat | instance_id/role, observed_at, status, schema_version; no secrets |
외부 시스템에는 generic push payload + notification id, message content는 authenticated fetch. SMTP/Webhook/MQTT channel effect dedup/timeout. Push 404/410 등 영구 실패 구독 비활성화(실제 Provider 규격에 따름).

### 2.7 디버그 콘텍스트 캡처
| 테이블 | 필드 |
|---|---|
| context_capture | id, owner_id, stream_kind(`conversation`/`agentic_task_run`), stream_id, turn_id, trace_id, request_id, model, provider_id/provider_key, core_prompt_version, prompt_hash, character_id/character_name/bundle_version, outcome(`succeeded`/`failed`/`cancelled`), error_code, started_at/ended_at, input_tokens/output_tokens/total_tokens, usage_measured, pricing_version, components_cipher, key_version, recalled_memory_ids, created_at, deleted_at |

`context_capture`는 [ADR-032](adrs/ADR-032.md)과 FR-13.30~33에 따른 소유자 전용 암호화 디버그 데이터다. 로그·추적 데이터와 분리해 저장하며, NFR-10의 로그 비밀 미노출 규칙은 그대로 유지한다. 캡처 단위는 모델 요청 하나(모델 단계)이고, 스트림은 LLM 요청을 묶는 실행 단위다. 대화의 한 턴이 도구 호출로 여러 모델 요청을 만들면 각 요청을 별도 단계로 기록하고 같은 `turn_id`·`trace_id`로 묶는다.

캡처는 모든 LLM 요청이 지나는 단일 LLM Gateway의 요청 경계에서만 수행한다. 호출자가 LLM 요청에 스트림 참조(종류·스트림 ID·소유자)를 넘긴 요청만 대상으로 하며, 스트림 참조가 없는 요청(캐릭터 카드 채우기, 중립 보정 등), 임시 대화, 비상 모드 요청은 기록하지 않는다. 캡처는 기본으로 켜져 있고 소유자 설정(`diagnostics`/`context_capture`, 기본 `enabled: true`)으로 끌 수 있으며 변경은 다음 모델 요청부터 적용한다. 기록은 요청이 끝난 뒤 성공·실패·취소 모두 한 번만 쓰고, Provider 슬롯을 해제한 뒤 수행한다. 캡처 쓰기가 실패하면 오류 코드만 로그에 남기고 대화와 작업 실행은 계속하며, 캡처가 Gateway 슬롯 점유나 LLM 호출 수를 바꾸지 않는다.

`components_cipher`에는 `schema_version: 1`인 JSON을 암호화해 저장한다. 구성 요소는 모델에 보낸 입력의 송신 순서(요청 메시지 순서, 그다음 도구 정의 순서)대로 빈 조각을 제외해 담으며, 각 항목은 `location`(`system`/`tools`/`messages`), `kind`(핵심 프롬프트 `core_prompt`, 말투 `tone`, 캐릭터 카드 `character_card`, 성격 표현 `personality_expression`, 기억 회상 `memory_recall`, 대화 이력 `conversation_history`, 도구 정의 `tool_definition`, 도구 호출 `tool_call`, 도구 결과 `tool_result`), `chars`, `tokens`, `token_measured`, `token_offset`, `ref`(턴·메시지·도구 호출·도구 인덱스), `body`를 가진다. 모델 출력과 내부 추론 원문, Provider의 추론 필드, 비밀 값, 인증 헤더, 비밀 참조 값은 저장하지 않는다. 회상에 포함된 기억 ID 목록은 `recalled_memory_ids`에 따로 기록해 삭제 전파에 사용한다.

구성 요소 본문은 대화 메시지와 같은 방식으로 기록별 데이터 키와 버전이 있는 마스터 키로 암호화하고, 데이터 키 없이는 읽을 수 없다. 스트림·단계·본문 조회와 내보내기는 소유자 인증과 소유권 필터를 통과해야 하며 응답은 캐시하지 않는다(`no-store`). 내보내기 파일은 형식 버전(`format_version: 1`), 내보낸 시각(UTC), 가림 여부(`redacted`), 스트림 정보(종류·ID·원래 캐릭터·기간·단계 수), 단계 목록(메타데이터·캡처 당시 설정 버전·구성 요소)을 담는다. 가림 내보내기, 보존 기간 자동 삭제, 대화·메시지·기억 삭제 전파, 크기 상한과 감사 기록은 후속 이슈 #196~#200에서 같은 저장소·API·화면·형식 계약을 확장한다.

## 3. 상태·데이터 일관성
체크포인트는 안전하게 재시작 가능한 단계 결과/다음 step/side-effect receipt를 기록. job lease, epoch, idempotency key, outbox append를 트랜잭션에 포함. 외부 효과에는 exactly-once를 가정하지 않으며, 상대 API 지원 시 idempotency key. 실패 후 성공 여부 불명(UNKNOWN)은 조회/검토 전 반복 금지. 스케줄 발생 키 schedule_id+due_utc, 알림 key incident+transition+channel+recipient. 모델 출력은 스키마 검증 실패 시 효과 실행하지 않음.
정상 primary commit→outbox→snapshot/materialization. 비상 저장소:
| 포함 | 제외 |
|---|---|
| character/결합 version/전역 활성 epoch, 캐릭터별 core/traits/emotion/관계, settings, scope가 보존된 선별 공유/캐릭터 기억 | 전체 conversation archive, 일시 오디오/전체 IR |
| 최소 owner/auth/policy, active session validity, recovery status, device/push 설정 | 전체 검색 인덱스/벡터 |
| monitor target/rules, active incident, latest observations | 과거 메트릭/완전한 로그 |
| provider/secret ref와 필요한 별도 암호화 비밀, MCP 등록/정책, scheduler, jobs/outbox | 전체 tool output |
작은 SQLite store는 WAL mode, transactions, single local owner (service IPC for multiworker), snapshot_schema_version/last_synced_at, epoch, journal sequence, op_id unique, entity_id/version/hash, op_kind/upsert/delete, payload_cipher, created_at, applied_at. 삭제 tombstone 포함. 비상 mode에선 최소 데이터만 사용하고 기존 snapshot이 최신성 기준 미달이면 쓰기 권한/인증을 거부. 기존 원문이 없어도 현재 대화는 제한적 처리; 일반 대화 변경 journal 보존/TTL 적용. 임시 대화 journal 금지.
복구는 일관된 epoch, journal ordered idempotent apply, expected_version conflict 검사, external effect receipt 교차 확인, deleted item resurrection 방지, snapshot 재생성 및 mode 전환. 전체 backups는 비상 snapshot과 다른 목적.

### 3.1 캐릭터 전환과 발화 일관성

대상 묶음·자산·구성/기능/권한을 사전 검증·로딩한 뒤 expected active version과 writer epoch를 확인하여 활성 묶음+generation을 원자적으로 갱신하고 outbox에 비민감 `character.changed`를 기록한다. 검증/로딩 실패 또는 동시 전환 충돌 시 기존 묶음을 유지하거나 최신 상태를 resync하며 일부 구성만 활성화하지 않는다. 성공 시 이전 답변/음성/연출의 로컬 출력을 중단하고 이전 generation 이벤트를 폐기한다. 외부 LLM이 아직 살아 있으면 기존 Gateway 슬롯은 종료 확인 전 유지한다.

발화마다 character/bundle/persona/speech configuration/mapping/실제 binding version을 고정한다. 일반 설정 변경은 다음 발화부터 적용한다. 이미 재생된 구절은 확정하며 늦은 감정 제안이나 장애로 재합성하지 않는다. 부분 재생 후 오류는 음성 중단·남은 텍스트·중단 표시로 처리하며 terminal event는 한 번만 발행한다. 오디오 재생 중단과 원격 요청 종료/과금 종료는 구분한다.

## 4. API 및 실시간 계약 (초기 제안)
REST /api/v1: /auth/passkey/{options,verify}, /auth/device/{options,register}, /auth/device-proof/{options,complete}, /auth/device-key/rotate, /auth/devices, /auth/revoke-device, /auth/connection-ticket, /widgets, /widgets/{id}, /messages/{id}/parts, /auth/oidc/{provider}/{login,callback}, /auth/sessions, /auth/logout, /setup/{status,complete}; /conversations, /messages, /memories, /knowledge, /characters, /characters/{id}/versions, /characters/{id}/activate, /characters/{id}/duplicate, /characters/{id}/speech, /characters/{id}/speech/preview, /characters/{id}/package, /characters/import, /avatars, /incidents, /targets, /jobs, /notifications, /subscriptions, /settings, /providers, /integrations, /policies, /usage, /ops, /backup, /diagnostics/context/streams, /diagnostics/context/streams/{stream_kind}/{stream_id}/steps, /diagnostics/context/streams/{stream_kind}/{stream_id}/steps/{step_id}, /diagnostics/context/streams/{stream_kind}/{stream_id}/export. 실제 method/schema는 OpenAPI에서 확정하며 예시 경로는 구현 완료를 뜻하지 않는다. 성격/외형/음성 수정은 캐릭터 묶음 하위 계약이며 독립 persona/avatar 선택 API로 결합을 우회하지 않는다. 활성화/수정은 expected version과 idempotency를 검증한다. preview도 비용이 발생할 수 있는 합성이므로 허용된 Provider/동의/예산 검증을 통과한다. OIDC callback은 GET redirect 규약, state/PKCE 검증. POST/DELETE/PATCH은 CSRF/권한/validation. 목록 cursor paging, error {code,message,trace_id}, 비밀 반환 없음. 진단 콘텍스트 조회·내보내기는 소유자 인증을 요구하고 응답을 캐시하지 않는다.
Event envelope:
```json
{
  "event_id": "uuid",
  "schema_version": 1,
  "type": "chat.delta",
  "occurred_at": "2026-12-19T00:00:00Z",
  "trace_id": "uuid",
  "stream_id": "uuid",
  "seq": 1,
  "payload": {}
}
```
타입: chat.started/part.started/part.delta/part.completed/completed/cancelled(기존 delta는 text part delta로 호환), widget.rendered, character.changed, character.settings_updated, speech.started/chunk/segment_started/segment_completed/completed/cancelled/stopped/error, speech.capability_warning, speech.timing, speech.usage, emotion.updated, job.status, incident.opened/updated/resolved, notification.created/read/ack, system.mode_changed. CSI 의미 이벤트와 전송 이름의 정확한 대응은 버전 명세에서 확정한다. 캐릭터/발화 이벤트 payload는 character/bundle/configuration/mapping version, generation/utterance/session/segment ID, sequence, audio format/timebase, native/estimated 타이밍 출처 및 적용/근사/생략 정보를 필요한 범위로 포함한다.

payload는 typed/auth-scoped이며 character 변경 같은 영속 상태 이벤트는 cursor/catch-up으로 복구한다. 일시 mic/audio chunk·오디오 결합 timing/표정 연출은 durable outbox/REST 이력/로그/백업에 넣지 않고 재연결·재시작 시 재생하지 않는다. 텍스트 턴 speech ephemeral 오디오는 인메모리 follower가 생성하며, API 재시작 시 진행 중 턴의 잔여 오디오는 생성되지 않는다(비영속 트레이드오프). 필요한 사용량/terminal metadata만 원문·오디오 없이 기록한다. 실제 오디오 재생 클록으로 Live2D를 동기화하며 이전 generation이나 버전의 연출을 폐기한다. 비상 mode/state freshness와 불러올 수 없는 자산·기능은 명시한다.
## 5. 인덱스/마이그레이션

FK 및 unique constraints, character(owner,id), active_character(owner unique), character_version(character,version), 1:1 구성 소유권, message(conversation,seq), memory(owner,scope_kind,character,area,status), context_capture(owner,stream_kind,stream_id,started_at), context_capture(owner,request_id), incident(fingerprint,status), job(status,priority,due_at), outbox(created_at,published_at), usage(provider,period), notification(owner,read_at,created_at) 등. vector index는 embedding_space/model/dimension별이며 원문과 같은 scope 경계를 적용한다. 스키마 이력은 Alembic `alembic_version`이 유일한 기준이며 별도의 `schema_version` 테이블을 두지 않는다. 기존 SQL 마이그레이션은 원본 파일 이름의 해시를 revision ID로 사용하는 Alembic revision으로 전환하고, 이후 새 마이그레이션은 Alembic이 생성한다. 레거시 DB에 연속된 `schema_version` 이력이 있으면 최대 버전에 해당하는 Alembic revision으로 승계한 뒤 head까지 업그레이드하고, 레거시 테이블은 삭제하지 않는다. Alembic 이력도 `schema_version` 이력도 없는 DB는 자동으로 채택하지 않는다. 마이그레이션 중 이미 존재하거나 없는 객체 오류는 경고로 처리하되 타입 불일치 등 실제 오류는 실패로 남긴다. Alembic 마이그레이션 내부의 DDL SQL은 raw SQL 금지의 예외다. forward/backward compatibility window, SQLite migration 별도, backup before destructive change. 필요 데이터·검색·큐 상태의 schema validation이 실패하면 fail safely.

위젯 placement 제거 마이그레이션(`0038_drop_widget_placement`)은 `widget_instance`와 `widget_registry`에서 `placement` 컬럼과 `placement IN ('inline', 'screen')` 체크 제약을 제거하며, 기존 위젯의 정제 HTML·템플릿·가이드라인·source·data는 그대로 보존한다. 롤백은 Alembic downgrade로 두 테이블의 `placement` 컬럼과 체크 제약을 기본값 `inline`으로 복원하는 방식이다. 기존 placement 값은 복구하지 않으며 새 WidgetRail 전용 표시 계약에는 필요하지 않다(ADR-038).

이번 동기화는 DDL/config migration을 실행하지 않는다. 기존 persona/avatar/voice·memory 데이터가 있으면 실제 구현 브랜치에서 소유권과 참조를 조사하고 expand → 명시적 backfill/검증 → caller 전환 → contract 순서와 롤백을 설계한다. 확인된 기존 persona의 경험은 지정 캐릭터에 보존하며 불명확한 기억을 임의 공유·복제·삭제하지 않는다. 새 저장 형태로 작성된 데이터가 있다면 구버전으로의 무손실 롤백 가능 여부를 별도 검증한다. 최소 비상 저장소/저널·tombstone·검색 인덱스도 scope와 version을 함께 이행한다.

설정 패키지는 character/bundle 구성과 허용 자산/참조만 포함한다. 기억·경험·자격 증명·사용자 identity 데이터는 기본 패키지에서 제외하며 개인 데이터 백업과 구분한다. asset 경로가 ID를 바꾸거나 가져온 코드/플러그인을 실행하지 못하도록 검증한다.

