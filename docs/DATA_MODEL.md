# Data Model and Event Contracts
v1.0 / 2026-12-19 KST | 설계 명세(실제 DDL은 구현 시 작성)
시간은 UTC timestamptz, UI에서 사용자 timezone(기본 시스템 설정) 표시. ID는 UUID, immutable event id, version은 낙관적 잠금용 정수. 민감 텍스트/secret은 SECURITY.md에 따라 암호화. JSONB는 schema version과 validation 포함; 무분별한 blob 저장 금지.

## 1. 논리 관계
```mermaid
erDiagram
  OWNER ||--o{ AUTH_IDENTITY : links
  OWNER ||--o{ SESSION : has
  OWNER ||--o{ PASSKEY_CREDENTIAL : registers
  OWNER ||--o{ PUSH_SUBSCRIPTION : registers
  OWNER ||--o{ PERSONA : owns
  PERSONA ||--o{ PERSONA_VERSION : versions
  PERSONA ||--o{ AVATAR_BINDING : uses
  AVATAR ||--o{ AVATAR_BINDING : binds
  PERSONA ||--o{ CONVERSATION : has
  CONVERSATION ||--o{ MESSAGE : contains
  PERSONA ||--o{ MEMORY : remembers
  MEMORY ||--o{ MEMORY_REVISION : versions
  MEMORY ||--o{ MEMORY_SOURCE : cites
  PERSONA ||--|| EMOTION_STATE : expresses
  TARGET ||--o{ OBSERVATION : measured
  TARGET ||--o{ INCIDENT_TARGET : affected
  INCIDENT ||--o{ INCIDENT_TARGET : relates
  INCIDENT ||--o{ INCIDENT_EVENT : transitions
  JOB ||--o{ AGENT_RUN : executes
  AGENT_RUN ||--o{ TOOL_CALL : proposes
  TOOL_CALL ||--o| APPROVAL : requires
  NOTIFICATION ||--o{ DELIVERY : routes
```
Owner와 활성 대화/실행은 각각 하나다. ADR-013에 따라 character_bundle은 고정 ID 및 독점 persona·Live2D binding·음성 configuration을 1:1:1로 결합하고 버전을 저장한다. persona별 기억/관계/대화를 scope하고 conversation.character_id + persona_id 복합 FK로 다른 캐릭터 결합을 거부한다. 기존 데이터는 nullable 미매핑 상태로 보존하며 명시적으로 연결한다. Provider source는 owner 범위 FK로만 참조한다.

## 2. 스키마 명세
핵심 테이블의 PK는 id(명시 예외 제외); FK 참조 무결성, 삭제 범위를 per table 정의. 아래는 논리 필드이며 공개 API response와 저장소를 분리한다.

### 2.1 계정·구성
| 테이블 | 주요 속성/제약 |
|---|---|
| owner | id, singleton_key(unique), display_name, preferences, created_at, updated_at |
| auth_identity | owner_id, type(OIDC/passkey association), issuer, subject, linked_at, active; (issuer,subject) unique for OIDC |
| passkey_credential | owner_id, credential_id unique, public_key, sign_count, transports, flags, label, revoked_at |
| oidc_provider | provider_key unique, issuer, client_id, credential_ref, scopes, enabled, discovery metadata version; redirect config |
| session | owner_id, session_hash unique, device_id, auth_method, issued_at, expires_at, revoked_at, last_seen |
| recovery_code | owner_id, salted_hash, expires_at, used_at, generation |
| device | owner_id, label, device_type, last_seen, revoked_at |
| setup_token | token_hash, expires_at, consumed_at; only setup_pending state |
| settings | scope,key,value/schema_version, updated_by, version; unique(scope,key) |
| provider | provider_key unique per owner, adapter_type(openai_compatible), endpoint, capabilities[](llm/stt/tts/embedding/vision), capability_models(jsonb schema_version), secret_ref_id, key_scope_hash(unique for llm), max_concurrent_requests=1, capability(jsonb schema_version), timeout_seconds, is_default, enabled, allow_fallback, fallback_order, policy_version |
| secret_ref | logical secret identifier, key_version, encrypted blob or external ref, rotated_at; not exposed in DTO |
| usage_policy | provider_id, metric/unit, window, mode(unlimited/soft/hard), nullable threshold, on_limit, version |
| usage_ledger | provider_id, request_id, measured vs estimated quantities, unit, period_utc, pricing_version, cost/currency, outcome |
| provider_audit | append-only event_id, owner_id, provider_id, action, occurred_at, record(jsonb schema_version); no secrets |

### 2.2 인격 및 감정
| 테이블 | 필드 |
|---|---|
| persona | owner_id, name, active_core_version, active_avatar_binding_id, state/version |
| persona_version | persona_id, version(unique per persona), immutable_core_cipher, mutable_traits_schema, editor, created_at, parent_id |
| avatar | asset_ref, native_format_version, attribution, license_ref, manifest_hash, imported_at, valid |
| avatar_binding | persona_id, avatar_id, expression_map, motion_map, lip_sync_map, voice_profile_id, version |
| voice_profile | provider_id, voice_id, language, rate/style/prosody capability-safe settings |
| emotion_state | persona_id unique, valence[-1,1], arousal/dominance/energy[0,1], baseline, last_event_at, version |
| relationship_state | persona_id unique, affection/familiarity[0,1], derived_traits, updated_at, version |
| emotion_event | persona_id, context_ref(nullable), validated_delta, reason summary, occurred_at; no temporary input persistence |
임시 모드는 session-local 표현만 허용, emotion_event/relationship 갱신 금지. 평시에는 core version과 mutable trait change history 별도. 변경 제안은 엔진 검증 후 커밋하며 과거 version 복원 지원.

### 2.3 대화·기억·지식
| 테이블 | 필드 |
|---|---|
| conversation | owner_id, persona_id, title, status, created_at, last_activity, retention_policy_id; persistent only |
| message | conversation_id, seq unique per conversation, role, content_cipher, status, created_at, expires_at, trace_id; optional provenance |
| message_attachment | message_id, ref, content_hash, mime, size, ttl, consent/persistence flag |
| retention_policy | scope, retention_days, archive_rule, version |
| memory | persona_id, area, type, current_revision_id, importance, confidence, pinned, status, last_accessed, expires_at(nullable), version |
| memory_revision | memory_id, parent_id, content_cipher, fact_kind(explicit/inferred/verified_external), confidence, valid_from/to, reason, created_at, actor |
| memory_source | memory_revision_id, source_kind, optional message/document/event pointer, source_time, citation_label, source_deleted; source text minimized |
| memory_link | from_memory_id,to_memory_id, kind(contradicts/merges/supersedes/related) |
| knowledge_document | owner_id, area, connector_id, external_id, uri, title, content_hash, version, last_seen, expires_at, access_scope, status |
| knowledge_chunk | document_id, position, content_cipher, minimal FTS/searchable representation, scope, version |
| search_vector | entity_type, entity_id, embedding_space_id, embedding, updated_at, index_version |
| embedding_space | provider/model/dimension, metric, version, state |
| deletion_tombstone | entity_type/id, deleted_at, scope, version, propagation_state |
대화 임시 모드는 durable conversation/message에 INSERT하지 않고 TTL 있는 ephemeral context에만 존재; 재시작 복구 대상 아님. 원문 만료 후 memory_source는 비식별 포인터/시각 등 필요한 최소 provenance만 유지. 독립 기억 삭제 시 revision 및 파생 index 제거. 정기 아카이브/TTL/backup 삭제 처리. 검색 필터 owner/persona/area/scope before rank; FTS와 vector 각각 후보 후 RRF 또는 검증된 fusion, dedup/limit, 출처/시각. 언어별 FTS tokenizer 실제 한국어 품질 측정; 특정 extension 미지원 시 검증된 대체 tokenizer.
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
### 2.5 도구·작업
| 테이블 | 필드 |
|---|---|
| integration | kind(mcp_stdio/mcp_http/native), enabled, config_schema, secret_ref, server fingerprint |
| tool_registry | integration_id, tool_name, schema_hash, effect_class, resource_type, capabilities, review_state, enabled |
| policy_rule | role, tool_id, resource_scope, decision, immutable, version |
| job | kind, priority_base/effective, status, idempotency_key unique, due_at, attempts, lease_owner/epoch, deadline, budget, checkpoint_ref, created_at |
| job_attempt | job_id, attempt_no unique per job, worker_id, started/ended, error_code, usage |
| agent_run | trace_id, job_id, role, prompt_version, input_refs, sanitized_result, status, provider_request_id |
| tool_call | run_id, tool_id, normalized_params_cipher/hash, resource_scope, policy_result, status, idempotency_key unique, timings, result_ref |
| approval | tool_call_id unique, bound_hash, owner/session info, policy_version, expires_at, approved_at, consumed_at, status |
| schedule | owner_id, kind, timezone, recurrence, next_due_at, enabled, payload_ref, version |
| outbox | event_id unique, topic, payload/schema_version, trace_id, created_at, published_at, retry_state |
| inbox_consumption | consumer, event_id, processed_at; unique(consumer,event_id) |
| gateway_request | request_id unique, key_scope_hash, lifecycle_state, remote_id, started/ended, owner_epoch, unknown_status |
### 2.6 알림 및 감사
| 테이블 | 필드 |
|---|---|
| push_subscription | owner_id, device_id, endpoint_cipher, key_cipher, active, last_error/rotation |
| notification | owner_id, severity, type, source_ref, redacted_summary, dedup_key, created_at, read_at, ack_at, status |
| notification_delivery | notification_id, channel, destination_ref, attempt, status, provider_id, sent_at, retry_at, error_redacted |
| audit_event | event_id, time, actor/scope, action, object_ref, outcome, trace_id, policy_version, sanitized_metadata |
| worker_heartbeat | instance_id/role, observed_at, status, schema_version; no secrets |
외부 시스템에는 generic push payload + notification id, message content는 authenticated fetch. SMTP/Webhook/MQTT channel effect dedup/timeout. Push 404/410 등 영구 실패 구독 비활성화(실제 Provider 규격에 따름).

## 3. 상태·데이터 일관성
체크포인트는 안전하게 재시작 가능한 단계 결과/다음 step/side-effect receipt를 기록. job lease, epoch, idempotency key, outbox append를 트랜잭션에 포함. 외부 효과에는 exactly-once를 가정하지 않으며, 상대 API 지원 시 idempotency key. 실패 후 성공 여부 불명(UNKNOWN)은 조회/검토 전 반복 금지. 스케줄 발생 키 schedule_id+due_utc, 알림 key incident+transition+channel+recipient. 모델 출력은 스키마 검증 실패 시 효과 실행하지 않음.
정상 primary commit→outbox→snapshot/materialization. 비상 저장소:
| 포함 | 제외 |
|---|---|
| persona core/traits, settings, emotion/relationship, 선별 핵심 기억 | 전체 conversation archive |
| 최소 owner/auth/policy, active session validity, recovery status, device/push 설정 | 전체 검색 인덱스/벡터 |
| monitor target/rules, active incident, latest observations | 과거 메트릭/완전한 로그 |
| provider/secret ref와 필요한 별도 암호화 비밀, MCP 등록/정책, scheduler, jobs/approvals/outbox | 전체 tool output |
작은 SQLite store는 WAL mode, transactions, single local owner (service IPC for multiworker), snapshot_schema_version/last_synced_at, epoch, journal sequence, op_id unique, entity_id/version/hash, op_kind/upsert/delete, payload_cipher, created_at, applied_at. 삭제 tombstone 포함. 비상 mode에선 최소 데이터만 사용하고 기존 snapshot이 최신성 기준 미달이면 쓰기 권한/인증을 거부. 기존 원문이 없어도 현재 대화는 제한적 처리; 일반 대화 변경 journal 보존/TTL 적용. 임시 대화 journal 금지.
복구는 일관된 epoch, journal ordered idempotent apply, expected_version conflict 검사, external effect receipt 교차 확인, deleted item resurrection 방지, snapshot 재생성 및 mode 전환. 전체 backups는 비상 snapshot과 다른 목적.

## 4. API 및 실시간 계약 (초기 제안)
REST /api/v1: /auth/passkey/{options,verify}, /auth/oidc/{provider}/{login,callback}, /auth/sessions, /auth/logout, /setup/{status,complete}; /conversations, /messages, /memories, /knowledge, /personas, /avatars, /incidents, /targets, /jobs, /approvals, /notifications, /subscriptions, /settings, /providers, /integrations, /policies, /usage, /ops, /backup. 실제 method/schema는 OpenAPI에서 확정. OIDC callback은 GET redirect 규약, state/PKCE 검증. POST/DELETE/PATCH은 CSRF/권한/validation; explicit mutation idempotency. 목록 cursor paging, error {code,message,trace_id}, 비밀 반환 없음.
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
타입: chat.started/delta/completed/cancelled, speech.chunk/stopped, emotion.updated, job.status, approval.requested/resolved, incident.opened/updated/resolved, notification.created/read/ack, system.mode_changed. payload typed per event, auth-scoped. stream cursor와 REST catch-up, generation id for late output rejection. transient mic/audio chunk는 보존하지 않음. 비상 모드 mode/state freshness는 명시.
텍스트 턴 speech ephemeral 오디오는 인메모리 follower가 생성하며, API 재시작 시 진행 중 턴의 잔여 오디오는 생성되지 않는다(비영속 트레이드오프).
## 5. 인덱스/마이그레이션
FK 및 unique constraints, message(conversation,seq), memory(persona,area,status), incident(fingerprint,status), job(status,priority,due_at), outbox(created_at,published_at), usage(provider,period), notification(owner,read_at,created_at) 등. vector index는 embedding_space/model/dimension별. Migration version 명시, forward/backward compatibility window, SQLite migration 별도, backup before destructive change. 필요 데이터·검색·큐 상태의 schema validation이 실패하면 fail safely.

## Personality 베이스 구현 확장 (#56)

0013은 persona_traits에 base_system_prompt_cipher와 key version을 nullable로 추가한다. 원문은 persona ID에 결합한 기존 ChatCipher envelope로 암호화하며 로그/감사에는 기록하지 않는다. 기존 행의 null은 미설정으로 조회하고 배경스토리를 자동 생성하지 않는다. CharacterCreate.system_prompt와 PersonalityProfile.system_prompt는 최대 16000자로 제한한다. 초기 생성/명시적 기존 persona 매핑과 사용자 편집 시 저장하며 expected bundle version으로 경합을 거부한다. 편집은 tone/암호화 베이스와 persona_traits·묶음 버전을 같은 트랜잭션으로 갱신하고 감사 메타데이터만 남긴다. 대기/실행 중 대화는 편집 저장을 거부하여 현재 요청과 새 설정이 섞이지 않게 한다. 비어 있는 베이스는 기존 등록 요청 해시 계산에서 제외해 v12 요청 키 재시도를 보존한다.

대화 워커 Claim은 persona의 베이스를 읽어 요청 스냅샷으로 전달한다. 사용자 편집의 raw/보정안/적용 버전 및 감정/성격 반영 데이터 구조는 #10·#12에서 정하며 이번 스키마가 그 이력이나 엔진을 구현했다고 간주하지 않는다.
