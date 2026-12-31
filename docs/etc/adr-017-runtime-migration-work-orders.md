---
sessionId: session-261222-181724-1g0b
---

# 전체 작업 범위 및 계약

### Overview & Goals
커밋 `5a088ca6b63aa5887ad8754ca8ddfd29fa1246a4` (`docs: remove runtime approval gates across product documentation (#76)`)에서 갱신된 **ADR-017**, **SRS v1.3**, **DATA_MODEL**, **SECURITY**, **IA**, **AGENT_SPEC**, **AGENTS.md**, **`vendor/ASSET_MANIFEST.md`**, **`docs/etc/issue-3-policy.md`**에 맞춰 저장소 내 전체 소스코드를 이행한다.

본 계획은 **백엔드(Agent A)**와 **프론트엔드(Agent B)**의 물리적 디렉터리 경계를 100% 분리하여, 두 에이전트가 **공유 파일 0개·충돌 0건**으로 동시에 작업할 수 있도록 두 개의 자족적 작업지시서와 고정 API 계약을 정의한다.

---

### 커밋 `5a088ca6` 기준 변경 요구사항 전수 매트릭스

| 구분 | 문서 근거 (`5a088ca6`) | 현재 소스코드 격차 | 담당 |
| --- | --- | --- | --- |
| 1. 도구 정책·승인 경로 제거 | ADR-017, SRS FR-16/NFR-05, SECURITY, DATA_MODEL, `docs/etc/issue-3-policy.md` | `ToolDefinition.reviewed`, `CONFIRM`, `Approval`, `ApprovalSigner`, `waiting_approval`, `POST /api/v1/tools/calls/{id}/approval`, `approval_token`, `SMART_HOME_WRITE` 일괄 거부 잔존 | Agent A |
| 2. 도구 DB 스키마 v1/v2 호환 | `docs/etc/issue-3-policy.md`, DATA_MODEL, AGENTS.md | `migrations/0007_tool_policy.sql`의 `schema_version = '1'` CHECK 제약 및 `tool_audit` append-only 제약으로 인해 기존 v1 레코드 보존·확장 마이그레이션(`0015`)과 v1 읽기 호환 필요 | Agent A |
| 3. 서버·인증·배포 설정 동기화 | SECURITY, ADR-017, AGENTS.md | `auth.py`의 `"Tool DENY and approvals remain enforced."` 경고, `auth_process.py`·`server.py`·`env_config.py`·`deploy/auth.example.json`의 `tool_approval_key_ref`·`ApprovalSigner` 잔존 | Agent A |
| 4. 캐릭터팩 허용 목록 제거 | `vendor/ASSET_MANIFEST.md`, ADR-017, `0012_character_model_id_format.sql` | 백엔드 `characters.py`의 `ModelId = Literal["hanaka-haru", "iruka"]` 하드코딩(심지어 번들 `baek-sundeok`도 422), 프론트 `CharacterSettings.tsx`의 `<select>` 고정 및 `AvatarStage.tsx`의 번들 외 `hanaka-haru` 강제 폴백 | Agent A (백엔드) + Agent B (프론트엔드) |
| 5. 성격 경험 성장 승인 게이트 제거 | ADR-017, SRS FR-03 | `PersonalityExperienceContext.approved` 조건(`engine.py`, `model.py`, `chat.py`, `personality_gold_set.json`) 및 `main_agent.py`의 `"approved conversations"` 문구 잔존 | Agent A |
| 6. 비활성 Provider `/test` 차단 | ADR-017 ("활성 항목은 즉시 사용·테스트, 비활성 항목은 실행하지 않음") | `provider_service.py` `test_provider`가 `enabled=False`를 검사하지 않음; `ProviderCard.tsx`가 비활성 상태에서도 테스트 버튼을 열어둠 | Agent A (백엔드) + Agent B (프론트엔드) |

---

### 의도적 유지 (변경 금지 불변식)
전수 조사 결과, 아래 항목들은 커밋 `5a088ca6` 이후에도 **반드시 유지해야 하는 불변식**이므로 수정·삭제하지 않는다.
- **상위 DENY 5종**: `SERVER_WRITE`, `EMAIL_WRITE`, `PAYMENT`, `SHELL`, `DOCKER_SOCKET` (`immutable_deny`, `auth.mode == "disabled"`에서도 유지).
- **이메일 read-only 무결성**: `Effect.EMAIL_READ`의 `transport == "mcp"` 및 `mail_read_state_preserved == True` 검증 유지.
- **도구 실행 경계 보안**: `principal` 재검증(`revalidate=True`), 역할·리소스 스코프(`roles`, `resources`), 인수 스키마/해시 변조 차단, `expires_at` 만료 검증, `idempotency_key` 중복·경합 차단, `unknown` 결과 재실행 금지.
- **메모리 저신뢰 표시 (`packages/memory`)**: `MemoryStatus`의 `pending_review`는 ADR-017 운영 승인이 아니라 저신뢰 추론 메모리 분류(FR-05/FR-10)이므로 변경하지 않는다.
- **임시 대화·업무 컨텍스트 성격 성장 차단**: `temporary=True`, `status != "completed"`, `context != "general"` 차단 규칙 유지(SRS FR-03/FR-10).
- **Live2D 원작 자산 보호 (`packages/live2d-adapter/src/policy.ts`)**: `vendor/langcore-live2d-studio` 경로 차단 및 `license`/`attribution` 필수 검사는 자산 이용·재배포 조건이므로 유지한다.
- **인증 fail-closed**: `enforce` 기본, `disabled`는 명시 설정만, CSRF/Origin/rate-limit/감사 유지.

---

### 충돌 방지 분할 아키텍처

```mermaid
graph LR
  subgraph AgentA[Agent A: Python Backend + DB + Deploy]
    A1[packages/security + migrations/0015]
    A2[packages/persistence + memory + agent-runtime]
    A3[apps/api + apps/worker + deploy + tests]
  end
  subgraph Contract[Fixed API Contracts]
    C1[Tool API v2: no /approval, no token]
    C2[Characters API: regex ModelId + optional rig_path]
    C3[Providers API: 409 provider_disabled on /test]
  end
  subgraph AgentB[Agent B: Web Frontend + Live2D]
    B1[apps/web/src]
    B2[apps/web/tests + apps/web/e2e]
    B3[packages/live2d-adapter/tests]
  end
  AgentA --- Contract --- AgentB
```

#### 물리적 파일 소유권 매트릭스 (교집합 = 0)
- **Agent A 전용 영역**: `packages/security/**`, `packages/persistence/**`, `packages/memory/**`, `packages/agent-runtime/**`, `apps/api/**`, `apps/worker/**`, `migrations/**`, `deploy/**`, `tests/**`
- **Agent B 전용 영역**: `apps/web/**`, `packages/live2d-adapter/**`
- **양쪽 모두 수정 금지**: `docs/**`, `AGENTS.md`, `README.md`, `vendor/**`, 기존 마이그레이션 `migrations/0001_*.sql` ~ `migrations/0014_*.sql`, 워크트리 내 미추적 파일(`.issue-sync*`, `_workspace/**`)

---

### 에이전트 간 고정 API 계약 (병렬 작업 기준)

#### 1. Tool Execution API (`apps/api/src/pda_api/tools.py`)
- `POST /api/v1/tools/calls/{call_id}/approval`: **제거** (호출 시 404).
- `POST /api/v1/tools/calls`: 요청 `{ tool_id, arguments }` + `Idempotency-Key` 헤더 -> 응답 `201 ToolProposal` (`schema_version: 2`, `decision: "allow"`, `status: "ready"`, `approval` 필드 없음).
- `POST /api/v1/tools/calls/{call_id}/execution`: 요청 `{ tool_id, arguments }` (`approval_token` 필드 제거, `extra="forbid"` 유지) -> 응답 `200 ExecutionReceipt` (`{ call_id, status: "succeeded" | "unknown", result }`).
- 주요 오류 응답 `{ code, message, trace_id }`:
  - `403 immutable_deny`, `403 tool_disabled`, `403 tool_scope_denied`, `403 resource_scope_denied`, `403 mail_read_state_not_verified`, `403 tool_arguments_changed`, `403 principal_changed`
  - `409 tool_call_expired`, `409 tool_call_already_claimed`, `409 idempotency_conflict`, `409 policy_changed`, `409 tool_definition_changed`, `409 legacy_approval_record_obsolete`

#### 2. Characters API (`packages/persistence/src/pda_persistence/characters.py`, `apps/api/src/pda_api/characters.py`)
- `model_id` 형식: 정규식 `^[a-z0-9][a-z0-9-]{0,63}$` (`0012_character_model_id_format.sql`과 완전 일치). 번들 3종(`hanaka-haru`, `iruka`, `baek-sundeok`)뿐 아니라 모든 유효한 신규 캐릭터팩 ID 허용.
- `POST /api/v1/characters` (`CharacterCreate`): 기존 필드 유지 + 선택 필드 `rig_path: str | None = None` 추가(패턴 `^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$`, 생략 또는 `null`이면 서버가 `/models/{model_id}/rig.json` 생성).
- `PATCH /api/v1/characters/{character_id}/model` (`ModelUpdate`): `expected_version`, `model_id`(신규 패턴), `rig_path`(안전 패턴).

#### 3. Providers Test API (`apps/api/src/pda_api/provider_service.py`, `apps/api/src/pda_api/providers.py`)
- `POST /api/v1/providers/{provider_id}/test`:
  - `enabled == True`: 즉시 연결·모델(또는 TypeCast 보이스) 검사 실행 후 `200 ProviderTestResult` 반환.
  - `enabled == False`: 외부 요청을 전송하지 않고 즉시 `409 Conflict` 반환:
    ```json
    {
      "code": "provider_disabled",
      "message": "비활성화된 Provider는 테스트할 수 없습니다. Provider를 활성화한 뒤 다시 테스트해 주세요.",
      "trace_id": "<uuid>"
    }
    ```

---

### 공통 작업 규약 (Git & 워크트리)
1. 양쪽 에이전트 모두 `docs/agents/general/README.md` 및 `docs/agents/general/git_workflow.md`를 준수한다.
2. 작업 전 `git status`를 확인하고 기존 미추적 파일(`.issue-sync*`, `_workspace/`)을 건드리지 않는다.
3. 각 에이전트는 `develop`에서 독립 브랜치를 생성해 작업한다(예: `feat/adr-017-backend`, `feat/adr-017-frontend`), 커밋 메시지에 `Model:` 트레일러를 포함한다.
4. 새 외부 의존성은 추가하지 않는다.

# Agent A 작업지시서 (백엔드)

### 역할 및 목표
당신은 **Agent A (Python 백엔드·DB·배포 설정 전담)**이다. 커밋 `5a088ca6b63aa5887ad8754ca8ddfd29fa1246a4`에 갱신된 ADR-017, SRS v1.3, DATA_MODEL, SECURITY, `docs/etc/issue-3-policy.md`, `vendor/ASSET_MANIFEST.md`에 따라 **모든 Python 백엔드 코드, DB 마이그레이션, 배포 설정, Python 테스트**를 업데이트한다.

### 수정 권한 경계 (충돌 방지)
- **수정 허용 영역**: `packages/security/**`, `packages/persistence/**`, `packages/memory/**`, `packages/agent-runtime/**`, `apps/api/**`, `apps/worker/**`, `migrations/0015_tool_policy_immediate.sql`(신규), `deploy/auth.example.json`, `tests/**`
- **절대 수정 금지**: `apps/web/**`, `packages/live2d-adapter/**`, `docs/**`, `AGENTS.md`, `README.md`, `vendor/**`, 기존 `migrations/0001_*.sql` ~ `migrations/0014_*.sql`, 미추적 파일(`.issue-sync*`, `_workspace/**`)

---

### 세부 작업 지시

#### 1. 도구 정책·보안 도메인 전환 (`packages/security/`)
1. **`packages/security/src/pda_security/tools.py`**
   - `ToolDefinition`:
     - `reviewed: bool = False` 필드를 제거하고 `enabled: bool = True` 필드로 교체한다.
     - `fingerprint()`에 `"reviewed"` 대신 `"enabled": self.enabled`를 해시 재료로 포함한다.
   - `Policy` 상수 및 `evaluate()`:
     - `IMMUTABLE_DENY` 5종(`SERVER_WRITE`, `EMAIL_WRITE`, `PAYMENT`, `SHELL`, `DOCKER_SOCKET`)은 그대로 유지한다.
     - `CONFIRM` 상수를 제거한다.
     - `ALLOW`(또는 `AUTO_ALLOW`) 집합에 `SERVER_READ`, `EMAIL_READ`, `CALENDAR_READ`, `CALENDAR_WRITE`, `TASK_READ`, `TASK_WRITE`, `TASK_DELETE`, `REMINDER_WRITE`, `DOCUMENT_READ`, `DOCUMENT_WRITE`, `SMART_HOME_READ`, `SMART_HOME_WRITE`, `MESSAGE_SEND`를 모두 포함한다(SRS FR-16 표와 1:1 일치).
     - `Policy.evaluate(definition, arguments, principal) -> Literal["allow"]`:
       1) `definition.effect in IMMUTABLE_DENY` -> `raise ToolError("immutable_deny")`
       2) `not definition.enabled` -> `raise ToolError("tool_disabled", 403)`
       3) `principal.role not in definition.roles` -> `raise ToolError("tool_scope_denied")`
       4) `arguments.resource_id not in definition.resources` -> `raise ToolError("resource_scope_denied")`
       5) `definition.effect == Effect.EMAIL_READ and (definition.transport != "mcp" or not definition.mail_read_state_preserved)` -> `raise ToolError("mail_read_state_not_verified")`
       6) `definition.effect in ALLOW` -> `return "allow"`
       7) 그 외 -> `raise ToolError("policy_missing")`
   - `Approval`, `ApprovalGrant`, `ApprovalSigner` 클래스를 제거한다.
   - `ToolCall` / `ToolAudit` v2 스키마 + v1 읽기 호환:
     - 신규 생성 기본값: `schema_version: Literal[1, 2] = 2` (신규 생성 시 항상 `2`로 생성).
     - `ToolCall`:
       - `decision: Literal["allow"] = "allow"`
       - `status: Literal["ready", "running", "succeeded", "unknown", "blocked"]`
       - `legacy_status: Literal["waiting_approval"] | None = None` (또는 별도 내부 플래그 `legacy_obsolete: bool = False`, v2 직렬화에서는 제외하거나 명확히 구분).
       - `model_validator(mode="before")` (또는 `parse_tool_call_json()` 헬퍼): `schema_version == 1` 레코드에 `"approval"`, `decision == "confirm"`, `status == "waiting_approval"`이 들어 있어도 `ValidationError` 없이 읽도록 정규화한다:
         - `"approval"` 키는 무시(drop).
         - `decision == "confirm"` -> `"allow"`로 정규화.
         - `status == "waiting_approval"` -> `status = "blocked"`(또는 내부 상태 유지 + `legacy_obsolete = True`)로 읽어 조회와 `idempotency_key` 충돌 검사는 그대로 동작하되, `execute()` 시 실행을 차단한다.
         - 이미 완료(`succeeded`)·실행중(`running`)·불명확(`unknown`)·차단(`blocked`)·대기(`ready`)였던 v1 레코드는 기존 `status`와 `request_hash`·`idempotency_key`를 그대로 보존한다.
       - `binding()`에서 `"approval"` 제외 구문을 정리한다(`exclude={"status"}`).
     - `ToolAudit`:
       - `schema_version: Literal[1, 2] = 2` (신규 감사 이벤트는 항상 `2`).
       - `event: Literal["proposed", "claimed", "succeeded", "unknown", "denied"]` (v1 감사 로그 조회 함수가 필요하면 `"approved"` 읽기 호환 고려; 신규 생성에서는 `"approved"` 금지).

2. **`packages/security/src/pda_security/service.py`**
   - `ToolService.__init__`: `signer` 파라미터와 `self.signer` 속성 제거.
   - `resolve()`: 반환 타입을 `tuple[RegisteredTool, ToolArguments, Literal["allow"]]`로 갱신, 주석에서 `reviewed` 표현 제거.
   - `audit()`: `event` 리터럴에서 `"approved"` 제거, `schema_version=2`로 생성.
   - `prepare()`:
     - `ToolCall`을 `schema_version=2`, `decision="allow"`, `status="ready"`로 생성한다.
     - `self.audit(..., "proposed", "allow", call=call)` 기록.
   - `approve()` 및 `check_approval()` 메서드 제거.
   - `check()`:
     - 인수·리소스 불일치 오류 코드를 `"tool_arguments_changed"`로 갱신한다(구 `"approval_arguments_changed"` 제거).
     - `self.resolve()` 호출로 `definition.enabled`, `roles`, `resources`, `IMMUTABLE_DENY`, `EMAIL_READ` 조건이 실행 직전 재검증됨을 보장한다.
   - `execute(reader, call_id, tool_id, arguments)` (`token` 파라미터 제거):
     - 트랜잭션 내부에서:
       - 과거 v1 `waiting_approval` 레코드(`legacy_obsolete`)인 경우 `raise ToolError("legacy_approval_record_obsolete", 409)`로 차단하고 `denied` 감사를 기록한다.
       - `tx.call.status != "ready"`이면 `raise ToolError("tool_call_already_claimed", 409)`.
       - `tx.call = tx.call.model_copy(update={"status": "running", "schema_version": 2})`로 원자적 claim 커밋(기존 `approval.consumed_at` 로직 제거).
     - 커밋 후 원격/어댑터 호출 직전 `revalidate=True` + `self.check(call, current, tool_id, arguments)` 재검증 유지(실패/취소 시 `finish(call, "blocked")`).
     - 타임아웃/예외 시 `finish(call, "unknown")` 및 재실행 금지, 성공 시 `finish(call, "succeeded")` 유지.

---

#### 2. DB 마이그레이션 및 도구 영속화 (`migrations/`, `packages/persistence/`)
3. **`migrations/0015_tool_policy_immediate.sql` (신규)**
   - 기존 `migrations/0007_tool_policy.sql`은 절대 수정하지 않는다.
   - forward-only SQL 마이그레이션 작성:
     - `tool_call`의 `schema_version` CHECK 제약을 안전하게 교체해 `(state ? 'schema_version' AND state->>'schema_version' IN ('1', '2'))`를 허용한다(PostgreSQL 기본 제약 이름 또는 `DO $$ ... pg_constraint` 동적 조회로 기존 CHECK 제약을 안전하게 drop 후 명시적 이름 `tool_call_schema_version_check` 추가).
     - `tool_audit`의 `schema_version` CHECK 제약도 동일하게 `(record->>'schema_version' IN ('1', '2'))`를 허용하는 `tool_audit_schema_version_check`로 확장한다.
     - 기존 테이블 삭제, 데이터 삭제/초기화, `tool_audit` UPDATE/DELETE 금지. `tool_audit`의 `REVOKE UPDATE, DELETE, TRUNCATE` 불변식 유지.
     - `INSERT INTO schema_version(version) VALUES (15);`
4. **`packages/persistence/src/pda_persistence/tools.py`**
   - 모듈 docstring을 `"Durable tool claim and idempotent execution."`으로 갱신한다.
   - `PostgresToolStore.create()` / `transaction()` 및 `MemoryToolStore`에서 v1 레코드 읽기 호환(`ToolCall.model_validate_json`이 v1 JSONB를 오류 없이 역직렬화하고 `request_hash`·`idempotency_key` 보존)을 검증한다.
5. **`packages/persistence/src/pda_persistence/env_config.py`**
   - `ServerEnvConfig`에서 `tool_approval_key_ref` 필드를 제거한다.
   - `from_mapping()`에서 `PDA_TOOL_APPROVAL_KEY_REF`를 더 이상 읽지 않되, 기존 `.env` 파일에 해당 환경 변수가 남아 있더라도 오류 없이 무시되도록 한다.
   - `ensure_hmac_key()` 함수는 저장소 내 다른 사용처가 없음을 확인했으므로 제거한다.

---

#### 3. API·서버·인증·배포 설정 동기화 (`apps/api/`, `deploy/`)
6. **`apps/api/src/pda_api/tools.py`**
   - `ApprovalGrant`, `ApprovalSigner`, `ExecuteRequest` 제거.
   - `install_tools(app, auth, store=None, registry=None)`에서 `approval_key` 파라미터와 `signer` 연결 제거.
   - `POST /api/v1/tools/calls/{call_id}/approval` 라우트 제거.
   - `POST /api/v1/tools/calls/{call_id}/execution`의 `body` 타입을 `ToolRequest`로 변경하고 `service.execute(reader, call_id, body.tool_id, body.arguments)` 호출.
   - `tool_error` 예외 핸들러: ADR-017("기술적 오류가 발생하면 원인과 해결 방법을 표시하며 승인 대기로 바꾸지 않는다")에 따라 주요 `exc.code`별 명확한 원인·해결 안내 한국어 메시지 맵을 반환한다(`immutable_deny`, `tool_disabled`, `tool_scope_denied`, `resource_scope_denied`, `mail_read_state_not_verified`, `tool_arguments_changed`, `tool_call_expired`, `tool_call_already_claimed`, `idempotency_conflict`, `legacy_approval_record_obsolete`, `invalid_arguments`, `unknown_tool`, `tool_storage_unavailable`).
7. **`apps/api/src/pda_api/auth.py`**
   - L363 경고 로그 문구를 `"Application authentication explicitly DISABLED; protect ingress. Tool DENY, scope and activation policies remain enforced."`로 변경한다.
8. **`apps/api/src/pda_api/auth_process.py`**
   - `ApprovalSigner` import, `ProcessSettings.tool_approval_key_ref`, `lifespan` 내 `app.state.tools.signer` 설정/해제 제거.
9. **`apps/api/src/pda_api/server.py`**
   - `ApprovalSigner`, `ensure_hmac_key` import 제거, `lifespan` 내 `approval_key = ensure_hmac_key(...)` 및 `app.state.tools.signer` 설정/해제 제거.
10. **`deploy/auth.example.json`**
    - `"tool_approval_key_ref": null` 키 제거.

---

#### 4. 비활성 Provider `/test` 차단 (`apps/api/`)
11. **`apps/api/src/pda_api/provider_service.py`**
    - `test_provider(owner_id, provider_id, *, trace_id)`에서 `item = await self._repo.get_provider(owner_id, provider_id)` 직후:
      ```python
      if not item.enabled:
          raise ProviderConflict("provider_disabled")
      ```
      외부 HTTP 호출과 capability 업데이트 없이 즉시 차단한다(TypeCast·OpenAI-compatible 공통 적용).
12. **`apps/api/src/pda_api/providers.py`**
    - `handle_conflict` 예외 핸들러에 `exc.code == "provider_disabled"` 분기를 추가해 `409 Conflict`와 `"비활성화된 Provider는 테스트할 수 없습니다. Provider를 활성화한 뒤 다시 테스트해 주세요."` 메시지를 반환한다.

---

#### 5. 백엔드 캐릭터팩 허용 목록 제거 (`packages/persistence/`)
13. **`packages/persistence/src/pda_persistence/characters.py`**
    - `type ModelId = Literal["hanaka-haru", "iruka"]`를 아래 정규식 타입으로 교체한다(`migrations/0012_character_model_id_format.sql`과 동일):
      ```python
      type ModelId = Annotated[
          str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
      ]
      type RigPath = Annotated[
          str,
          StringConstraints(pattern=r"^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$"),
      ]
      ```
    - `CharacterCreate`에 `rig_path: RigPath | None = None` 선택 필드를 추가한다.
    - `Live2DBinding.rig_path`, `ModelUpdate.rig_path`도 `RigPath`를 재사용한다.
14. **`packages/persistence/src/pda_persistence/character_store.py`**
    - `create()` 내 `INSERT INTO character_bundle(...)` 시 `body.rig_path or f"/models/{body.model_id}/rig.json"`을 저장한다.
    - 기존 `legacy_persona_id` 명시 매핑, `expected_version` 낙관적 락, `conversation_busy` 검증, `provider["enabled"]` 검증은 모두 유지한다.

---

#### 6. 성격 경험 성장 승인 게이트 제거 (`packages/memory/`, `packages/agent-runtime/`, `apps/worker/`)
15. **`packages/memory/src/pda_memory/model.py`**
    - `PersonalityProposal` docstring을 `"Bounded mutable-trait proposal derived from a completed non-temporary conversation."`로 갱신한다.
    - `PersonalityExperienceContext`에서 `approved: bool = True` 필드를 제거한다.
16. **`packages/memory/src/pda_memory/engine.py`**
    - `PersonalityEngine._eligible()`에서 `context.approved` 조건을 제거하고 `context.status == "completed" and not context.temporary and context.context == "general" and bool(context.user_text.strip())`만 검사한다.
17. **`packages/agent-runtime/src/pda_agent_runtime/main_agent.py`**
    - L77 시스템 프롬프트 문구를 `"Evolved speaking habits from completed conversations (portrayal only; does not alter authorization or server policy):\n"`으로 갱신한다.
18. **`apps/worker/src/pda_worker/chat.py`**
    - `_apply_personality()`의 `PersonalityExperienceContext(...)` 생성에서 `approved=True` 인자를 제거한다.

---

#### 7. Python 테스트 갱신 (`tests/`)
19. **`tests/test_tool_policy.py`**:
    - `ToolDefinition(..., reviewed=True)` -> `enabled=True`, `install_tools(..., approval_key=...)` 제거.
    - `POST /api/v1/tools/calls/{id}/approval`이 `404`를 반환하는지 검증.
    - `TASK_DELETE`, `DOCUMENT_WRITE`, `MESSAGE_SEND`, `CALENDAR_WRITE`, `SMART_HOME_WRITE`가 사용자/에이전트·`enforce`/`disabled` 모드에서 별도 승인 없이 즉시 `status="ready"`로 생성되고 1회 실행 후 재실행 시 `409 tool_call_already_claimed`로 차단되는지 검증.
    - `enabled=False`인 도구가 `403 tool_disabled`로 차단되고, `enabled=True`로 재활성화 후 즉시 실행되는지 검증.
    - 상위 DENY 5종, `EMAIL_READ` read-state 보존, 역할/리소스 스코프, 인수 변조(`tool_arguments_changed`), 만료(`tool_call_expired`), `idempotency_conflict` 회귀 테스트 유지.
    - 과거 v1 JSON(`schema_version: 1`, `decision: "confirm"`, `status: "waiting_approval"`, `approval: {...}`)을 저장소에 직접 넣은 뒤 `GET` 조회 및 `idempotency_key` 보존, 그리고 `execute` 시 `409 legacy_approval_record_obsolete` 차단을 검증.
20. **`tests/test_tool_policy_postgres.py`**:
    - `apply_migrations` 기대 버전을 `[5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]`로 갱신.
    - `/approval` 및 `approval_token` 제거 후 다중 인스턴스 동시 `execution` 1회 실행·재시작 후 `unknown` 재실행 차단 검증.
    - 실제 PostgreSQL에 v1 `tool_call`/`tool_audit` row를 INSERT한 뒤 `0015` 적용 후 v1 조회·v2 신규 실행이 공존함을 검증.
21. **`tests/test_tool_policy_races.py`**:
    - `approved` 헬퍼 대신 `prepare` 직후 `execution` 호출로 변경.
    - `change == "key"`를 `change == "disabled"`(claim 커밋 중 `enabled=False`로 변경)로 교체해 실행 직전 비활성 전환 시 `calls == []` 및 `status == "blocked"` 검증.
22. **`tests/test_migrations.py`**:
    - 버전 15 및 `"0015_tool_policy_immediate.sql"` 추가.
23. **`tests/test_server_env.py`**:
    - `ensure_hmac_key` 테스트 제거, `.env`에 레거시 `PDA_TOOL_APPROVAL_KEY_REF=/tmp/old.key`가 존재해도 `ServerEnvConfig.from_mapping`이 오류 없이 파싱함을 검증.
24. **`tests/test_characters.py` & `tests/test_characters_postgres.py`**:
    - `baek-sundeok` 및 신규 캐릭터팩 ID(`custom-pack-01`) + 선택적 `rig_path` 등록·업데이트 허용 테스트 추가.
    - 잘못된 `model_id`(`../escape`, `UPPER`, 공백) 및 잘못된 `rig_path` 거부 검증 유지.
25. **`tests/test_personality_engine.py` & `tests/fixtures/personality_gold_set.json`**:
    - `approved` 키와 `"unapproved experience never changes traits"` 케이스 제거, 임시/실패/취소/`work` 컨텍스트 차단 회귀 유지.
26. **`tests/test_providers_api.py`**:
    - `enabled=False` Provider에 `POST /api/v1/providers/{id}/test` 호출 시 외부 요청 없이 `409 provider_disabled` 반환 검증.
    - `PATCH`로 `enabled=True` 활성화 직후 `/test`가 즉시 `200 ok` 성공함을 검증.

---

### 완료 기준 & 검증 명령 (Agent A)
- `uv run --locked pytest` 전체 통과(PG/Redis 미지정 시 통합 테스트 skip은 정상; 가능하면 격리 테스트 DB로 `test_tool_policy_postgres.py`, `test_characters_postgres.py`까지 실행).
- `git diff --name-only`로 수정 파일이 Agent A 소유 영역 밖(`apps/web/**`, `packages/live2d-adapter/**`, `docs/**`)을 전혀 건드리지 않았는지 확인.
- 변경 요약, 대응 FR/ADR, 테스트 명령·결과, migration/rollback 주의사항, 미검증 한계를 기록해 제출한다.

# Agent B 작업지시서 (프론트엔드)

### 역할 및 목표
당신은 **Agent B (TypeScript 프론트엔드·Live2D 어댑터·웹/E2E 테스트 전담)**이다. 커밋 `5a088ca6b63aa5887ad8754ca8ddfd29fa1246a4`에 갱신된 ADR-017, IA, `vendor/ASSET_MANIFEST.md`에 따라 **프론트엔드 UI, 모델 해석 로직, Live2D 정책 테스트, 웹 단위·E2E 테스트**를 업데이트한다.

### 수정 권한 경계 (충돌 방지)
- **수정 허용 영역**: `apps/web/**`, `packages/live2d-adapter/**`
- **절대 수정 금지**: `packages/security/**`, `packages/persistence/**`, `packages/memory/**`, `packages/agent-runtime/**`, `apps/api/**`, `apps/worker/**`, `migrations/**`, `deploy/**`, `tests/**`, `docs/**`, `AGENTS.md`, `README.md`, `vendor/**`, 미추적 파일(`.issue-sync*`, `_workspace/**`)

---

### 세부 작업 지시

#### 1. 번들 외 신규 캐릭터팩 모델 해석 지원 (`apps/web/src/`)
1. **`apps/web/src/avatarPreferences.ts`**
   - 기존 `resolveAvatarModelId`, `getAvatarModelById`는 레거시 로컬 스토리지 선호도 호환을 위해 유지한다.
   - 신규 함수 `resolveCharacterAvatarModel(character: CharacterBundle): AvatarModelSource`를 추가한다:
     - `USER_AVATAR_MODELS`에서 `character.live2d.model_id`와 일치하는 번들 모델이 있으면 `{ ...bundled, rigUrl: character.live2d.rig_path }`를 반환한다.
     - 일치하는 번들 모델이 **없더라도 `hanaka-haru`로 폴백하지 않고**, 캐릭터팩 정보를 기반으로 아래 `AvatarModelSource`를 반환한다:
       ```ts
       {
         id: character.live2d.model_id,
         name: character.name,
         rigUrl: character.live2d.rig_path,
         license: "user-configured",
         attribution: "user-configured",
         origin: "user-provided",
       }
       ```
     - 단, `vendor/langcore-live2d-studio` 경로 차단 및 `rigUrl` 유효성 검증은 `@pda/live2d-adapter`의 `assertPermittedModelSource`가 그대로 강제하므로 우회하지 않는다.
2. **`apps/web/src/AvatarStage.tsx`**
   - `character` prop이 전달될 때 기존 `getAvatarModelById(character.live2d.model_id)` + `rigUrl` 오버라이드 대신 `resolveCharacterAvatarModel(character)`를 사용한다.
   - `ERROR_COPY.LICENSE_NOT_PERMITTED` 등 오류 문구가 기술적 원인(라이선스·경로 형식 오류)을 명확히 설명하고 승인 대기 문구를 포함하지 않도록 확인한다.

---

#### 2. 캐릭터 등록·업데이트 UI에서 신규 캐릭터팩 허용 (`apps/web/src/`)
3. **`apps/web/src/CharacterSettings.tsx`**
   - **기존 E2E 호환성 필수**: `apps/web/e2e/avatar.spec.ts`가 `page.getByLabel("Live2D 모델", { exact: true }).selectOption("iruka")`를 사용하므로, 캐릭터 등록 폼의 `<select aria-label="Live2D 모델">` 자체와 번들 3종 옵션(`hanaka-haru`, `iruka`, `baek-sundeok`)의 `value`는 그대로 유지한다.
   - `ProviderCard.tsx`의 모델 선택 UX 패턴과 동일하게, **캐릭터 등록 폼**과 **모델 업데이트 폼** 양쪽 `<select>`에 `<option value="__custom__">-- 직접 입력 (신규 캐릭터팩) --</option>` 옵션을 추가한다:
     - `__custom__` 선택 시(또는 기존 상세 캐릭터의 `detail.live2d.model_id`가 번들 목록에 없을 때) 신규 캐릭터팩 ID 입력 `<input>`(정규식 안내: 소문자·숫자·하이픈 `^[a-z0-9][a-z0-9-]{0,63}$`, 최대 64자)을 노출한다. 선택적 리깅 경로 `<input>`(기본 `/models/<model_id>/rig.json`, 패턴 `^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$`)은 등록 폼과 업데이트 폼 모두에 항상 노출하되, 번들 모델 선택 시에는 값을 비워두면 서버 기본값을 사용하고 직접 입력 모드에서만 리깅 경로를 전송한다.
     - `POST /api/v1/characters` 전송 시:
       - `model_id`는 번들 선택값 또는 직접 입력값(소문자 trim)을 전송한다.
       - 직접 입력 모드에서 사용자가 `rig_path`를 입력한 경우 `rig_path` 필드를 함께 전송하고, 비워두면 생략해 서버 기본값(`/models/{model_id}/rig.json`)을 사용한다(Agent A와 합의된 고정 계약). 번들 모델 선택 시에는 `rig_path` 필드를 전송하지 않는다.
     - `PATCH /api/v1/characters/{id}/model` 전송 시:
       - `expected_version`, `model_id`(번들 또는 직접 입력), `rig_path`를 전송한다.
       - 번들 목록을 바꿀 때 사용자가 수동 편집하지 않았다면 `updatePath`도 `/models/<selected>/rig.json`으로 자연스럽게 연동되도록 확인한다.
   - 안내 문구에서 "허용 목록"·"승인" 같은 표현을 쓰지 않고, 번들 외 캐릭터팩도 등록·설정 후 즉시 사용할 수 있음을 간결히 안내한다.

---

#### 3. 비활성 Provider 테스트 차단 및 오류 UX 동기화 (`apps/web/src/`)
4. **`apps/web/src/ProviderCard.tsx`**
   - `연결·모델 검사` 버튼(L340)을 `disabled={busy || !item.enabled}`로 변경해 비활성(`enabled === false`) Provider에 대해 테스트 실행을 사전에 막는다.
   - `!item.enabled`일 때 카드 내에 간결한 안내 문구(예: `"비활성화된 Provider는 테스트 및 실행되지 않습니다. 활성화 후 즉시 테스트·사용할 수 있습니다."`)를 표시한다.
   - 활성/비활성 토글 후 별도 확인 절차 없이 즉시 테스트·사용할 수 있는 흐름을 유지한다.
5. **`apps/web/src/ProviderSettings.tsx` & `apps/web/src/providersApi.ts`**
   - 백엔드(Agent A)가 `POST /api/v1/providers/{id}/test`에서 `409` + `{ code: "provider_disabled", message: "..." }`를 반환할 때 `ProviderRequestError`의 `code`와 서버 `message`(원인 및 활성화 해결 안내)를 누락 없이 사용자 알림 영역에 표시하는지 확인하고 보강한다.
   - 기존 코드에 남아 있는 승인/심사 관련 UI 문구가 없는지 전체 `apps/web/src/`를 재점검한다(`AuthGate.tsx`, `MemoryView.tsx`, `VoiceControls.tsx` 포함).

---

#### 4. Live2D 정책·웹 단위 테스트·E2E 테스트 보강 (`packages/live2d-adapter/`, `apps/web/`)
6. **`packages/live2d-adapter/tests/vendor-policy.test.ts`**
   - `packages/live2d-adapter/src/policy.ts`의 vendor upstream 경로 차단 및 라이선스/출처 검증 불변식은 그대로 유지한다.
   - 번들 3종(`hanaka-haru`, `iruka`, `baek-sundeok`)이 아닌 임의의 신규 사용자 캐릭터팩(`id: "custom-pack-01"`, `rigUrl: "/models/custom-pack-01/rig.json"`, `origin: "user-provided"`, `license`, `attribution`)이 `assertPermittedModelSource`를 통과함을 검증하는 테스트 케이스를 추가한다.
7. **`apps/web/tests/avatar-preferences.test.ts`**
   - `resolveCharacterAvatarModel` 단위 테스트 추가:
     - 번들 모델(`baek-sundeok`, `iruka`, `hanaka-haru`)은 번들 메타데이터(크레딧·라이선스·`renderConfig`)를 유지하되 `rig_path`를 반영.
     - 번들 외 신규 캐릭터팩(`custom-pack-01`, `/models/custom-pack-01/rig.json`)은 `hanaka-haru`로 폴백하지 않고 `id: "custom-pack-01"`, `rigUrl: "/models/custom-pack-01/rig.json"`, `origin: "user-provided"`로 반환.
8. **`apps/web/e2e/avatar.spec.ts` & `apps/web/e2e/providers.spec.ts`**
   - `avatar.spec.ts`: 기존 번들 3종 테스트(`selectOption("iruka")`, `baek-sundeok` 등)가 깨지지 않음을 유지하고, 신규 캐릭터팩 직접 입력 UI 흐름(모의 라우팅으로 커스텀 `model_id` 등록·렌더)을 검증할 수 있도록 보강한다(백엔드 병합 전 단독 실행 시 모의 응답 또는 병합 후 실제 서버 대상 검증 시나리오 명시). 단, 제거된 구 UI(`aria-pressed` 모델 전환 버튼, `.avatar-attribution`)를 참조하는 레거시 S4 블록은 현재 등록 폼 기반 UI에 맞게 정리한다.
   - `ProviderCard.tsx` 루트 요소에 `data-provider-id={item.id}`를 추가해 `providers.spec.ts`의 비활성 Provider 직접 API 검증(`409 provider_disabled`)에서 Provider ID를 참조할 수 있게 한다.
   - `providers.spec.ts`: Provider를 비활성(`enabled=false`) 상태로 전환했을 때 `연결·모델 검사` 버튼이 비활성화되고 안내 문구가 표시되며, 다시 활성화(`enabled=true`)하면 즉시 테스트가 가능함을 검증하는 케이스를 추가한다.

---

### 완료 기준 & 검증 명령 (Agent B)
- `packages/live2d-adapter` 테스트 통과 (`npm test` 또는 `apps/web`의 워크스페이스 테스트 명령).
- `apps/web`에서 TypeScript 타입 검사, 린트, 프로덕션 빌드, 단위 테스트 통과 (`npm run typecheck` / `npm run lint` / `npm run build` / `npm test` — `apps/web/package.json` 스크립트 기준).
- `git diff --name-only`로 수정 파일이 Agent B 소유 영역(`apps/web/**`, `packages/live2d-adapter/**`) 밖을 건드리지 않았는지 확인.
- UI 변경 화면 증거(신규 캐릭터팩 직접 입력 폼, 비활성 Provider 테스트 차단 표시)와 검증 결과를 제출한다.

# 통합 검증

### Validation Approach
1. **1단계 — 에이전트별 독립 검증**: Agent A와 Agent B가 각자 브랜치에서 소유 영역 테스트를 먼저 통과시키고, `git diff --name-only`로 수정 파일 교집합이 0개임을 확인한다.
2. **2단계 — 통합 병합 검증**: 두 브랜치를 `develop` 기준 통합 브랜치에 병합한 뒤, 백엔드↔프론트엔드 고정 계약(Tool API v2, Character `ModelId`/`rig_path`, Provider `409 provider_disabled`)이 실제 런타임에서 맞물리는지 전체 테스트 및 실제 워크트리 서버(`python -m pda_api.server`)로 검증한다.

---

### Key Scenarios

#### Agent A 단독 검증 (Python)
- `uv run --locked pytest tests/test_tool_policy.py tests/test_tool_policy_races.py tests/test_migrations.py tests/test_server_env.py tests/test_characters.py tests/test_personality_engine.py tests/test_providers_api.py`
- 격리 테스트 PostgreSQL 환경(`PDA_TEST_POSTGRES`)이 제공된 경우:
  - `uv run --locked pytest tests/test_tool_policy_postgres.py tests/test_characters_postgres.py`
- 전체 백엔드 회귀: `uv run --locked pytest`

#### Agent B 단독 검증 (TypeScript / Web)
- `apps/web`에서 `npm run build`, 단위 테스트(`avatar-preferences.test.ts` 포함), `packages/live2d-adapter` 테스트(`vendor-policy.test.ts` 포함) 실행 및 통과.
- 프론트엔드 타입 체크·린트 오류 0건.

#### 병합 후 통합·E2E 검증
- `POST /api/v1/tools/calls/{id}/approval` -> `404` 확인; 허용 도구(`TASK_DELETE`, `DOCUMENT_WRITE`, `MESSAGE_SEND`, `CALENDAR_WRITE`, `SMART_HOME_WRITE`)가 `prepare` 직후 `status="ready"`로 생성되고 `execution`이 토큰 없이 1회 실행됨을 확인.
- 비활성 도구(`enabled=False`)는 `403 tool_disabled`, 상위 DENY 5종은 `403 immutable_deny`, 실행 직전 비활성화 시간차는 `blocked` 및 어댑터 미호출 확인.
- `migrations/0015_tool_policy_immediate.sql` 적용 후 기존 v1 `tool_call`·`tool_audit` 레코드 조회·idempotency 보존 및 과거 v1 `waiting_approval` 레코드 실행 시 `409 legacy_approval_record_obsolete` 차단 확인.
- 실제 서버(`python -m pda_api.server`) + Playwright E2E(`apps/web/e2e/auth.spec.ts`, `avatar.spec.ts`, `providers.spec.ts`):
  - 번들 모델 3종(`hanaka-haru`, `iruka`, `baek-sundeok`)과 신규 캐릭터팩(`custom-pack-01`) 등록·수정·렌더 확인.
  - 비활성 Provider는 UI에서 테스트 버튼 비활성화 및 직접 API 호출 시 `409 provider_disabled` 반환, 활성화 직후 즉시 테스트 성공 확인.
  - UI 변경 화면 증거(신규 캐릭터팩 입력 UI, 비활성 Provider 안내 상태) 기록.

---

### Edge Cases
- **레거시 `.env` 호환**: 기존 로컬 `.env`에 `PDA_TOOL_APPROVAL_KEY_REF`가 남아 있어도 서버 기동(`ServerEnvConfig.load`)이 실패하지 않는지 검증.
- **레거시 DB `tool_call` / `tool_audit` 공존**: `schema_version = 1` 레코드와 신규 `schema_version = 2` 레코드가 동일 PostgreSQL 테이블에 공존할 때 `GET`, 중복 `Idempotency-Key` 재요청(`request_hash` 일치/불일치), 감사 append-only가 모두 정상 동작하는지 검증.
- **신규 캐릭터팩 경로 보안**: 신규 `model_id`를 허용하더라도 `../` 경로 탈출, 대문자/특수문자, `vendor/langcore-live2d-studio` 경로는 백엔드 Pydantic 검증과 프론트 `live2d-adapter` 정책 양쪽에서 차단되는지 검증.
- **성격 경험 성장 불변식**: `approved` 필드 제거 후에도 임시 대화(`temporary=True`), 실패/취소(`status != "completed"`), 업무 컨텍스트(`context="work"`)는 성격 특성을 변경하지 않는지 검증.
- **미검증 범위 명시**: 실제 외부 LLM/TTS/MCP 유료 호출, 실기기 모바일, ARM64 컨테이너 검증은 본 작업 범위 외 `pending`으로 구분 기록한다.

# Delivery Steps

###   Step 1: [Agent A] 도구 정책·보안 도메인 전환 및 0015 DB v1/v2 호환 마이그레이션 구현
도구 정책 계층이 운영 승인·서명 토큰 없이 활성/비활성·범위·상위 DENY 기반으로 동작하며 기존 DB v1 레코드 조회와 idempotency를 보존한다.

- `packages/security/src/pda_security/tools.py`에서 `ToolDefinition.reviewed`를 `enabled: bool = True`로 교체하고, `CONFIRM`·`Approval`·`ApprovalGrant`·`ApprovalSigner`를 제거하며 `TASK_DELETE`·`DOCUMENT_WRITE`·`MESSAGE_SEND`·`CALENDAR_WRITE`·`SMART_HOME_WRITE`를 허용 집합으로 통합한다(`IMMUTABLE_DENY` 5종과 `EMAIL_READ` read-state 보존 검증은 유지).
- `ToolCall`과 `ToolAudit`의 신규 레코드를 `schema_version=2`(`decision="allow"`, `status`에서 `waiting_approval` 제거, `event`에서 `approved` 제거)로 정의하고, 기존 `schema_version=1` JSONB 레코드를 오류 없이 읽어 조회·idempotency를 유지하는 호환 파서를 구현한다.
- `packages/security/src/pda_security/service.py`에서 `signer`, `approve()`, `check_approval()`, `execute(..., token=...)`를 제거하고, `prepare()` 시 즉시 `ready` 상태로 생성하며 `execute()`에서 실행 직전 `enabled`·범위·만료·정의 해시 재검증과 과거 v1 `waiting_approval` 레코드 실행 차단(`409 legacy_approval_record_obsolete`)을 강제한다.
- `migrations/0015_tool_policy_immediate.sql`을 추가해 `tool_call.state`와 `tool_audit.record`의 CHECK 제약을 `schema_version IN ('1', '2')`로 확장하고(`schema_version`에 15 삽입, 기존 데이터 및 `tool_audit` append-only 유지), `packages/persistence/src/pda_persistence/tools.py`에서 v1/v2 호환 직렬화·역직렬화를 검증한다.
- `tests/test_tool_policy.py`, `tests/test_tool_policy_postgres.py`, `tests/test_tool_policy_races.py`, `tests/test_migrations.py`를 갱신·통과시킨다.

###   Step 2: [Agent A] API·서버·배포 설정 승인 경로 제거 및 비활성 Provider 테스트 차단 구현
API·서버 부트스트랩·배포 설정에서 도구 승인 엔드포인트와 승인 서명 키 의존성이 제거되고 비활성 Provider 테스트가 409로 차단된다.

- `apps/api/src/pda_api/tools.py`에서 `POST /api/v1/tools/calls/{call_id}/approval` 라우트, `ExecuteRequest.approval_token`, `install_tools(..., approval_key=...)`를 제거하고, `tool_error` 핸들러가 오류 코드별 원인과 해결 안내를 반환하도록 보강한다.
- `apps/api/src/pda_api/auth.py`의 `disabled` 모드 경고 로그를 `"Tool DENY, scope and activation policies remain enforced."`로 갱신한다.
- `apps/api/src/pda_api/auth_process.py`, `apps/api/src/pda_api/server.py`, `packages/persistence/src/pda_persistence/env_config.py`, `deploy/auth.example.json`에서 `tool_approval_key_ref`·`ApprovalSigner`·미사용 `ensure_hmac_key`를 제거한다(기존 `.env`에 `PDA_TOOL_APPROVAL_KEY_REF`가 남아 있어도 기동 오류 없이 무시되도록 처리).
- `apps/api/src/pda_api/provider_service.py`의 `test_provider` 시작 시 `not item.enabled`이면 `ProviderConflict("provider_disabled")`를 발생시키고, `apps/api/src/pda_api/providers.py`의 `handle_conflict`에서 `409 provider_disabled`와 활성화 안내 메시지를 반환하도록 구현한다.
- `tests/test_server_env.py`, `tests/test_providers_api.py`를 갱신해 비활성 Provider `/test` 차단과 활성 후 즉시 테스트·사용을 검증한다.

###   Step 3: [Agent A] 백엔드 캐릭터팩 허용 목록 제거 및 성격 성장 승인 게이트 제거 구현
백엔드 캐릭터팩 등록·수정 시 번들 모델 허용 목록 제한이 사라지고 성격 경험 성장이 승인 플래그 없이 완료된 일반 대화에서 즉시 동작한다.

- `packages/persistence/src/pda_persistence/characters.py`에서 `ModelId`를 `Literal["hanaka-haru", "iruka"]`에서 `0012_character_model_id_format.sql`과 동일한 패턴(`^[a-z0-9][a-z0-9-]{0,63}$`)으로 교체하고 `CharacterCreate`에 선택적 `rig_path`(`^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$`)를 허용한다.
- `packages/persistence/src/pda_persistence/character_store.py`에서 `body.rig_path`가 제공되면 해당 경로를, 없으면 기본 `/models/{body.model_id}/rig.json`을 저장하도록 갱신한다.
- `packages/memory/src/pda_memory/model.py`, `packages/memory/src/pda_memory/engine.py`, `apps/worker/src/pda_worker/chat.py`, `packages/agent-runtime/src/pda_agent_runtime/main_agent.py`에서 `PersonalityExperienceContext.approved` 게이트와 `"approved conversations"` 문구를 제거한다(임시 대화·실패·취소·`work` 컨텍스트 차단은 유지).
- `tests/test_characters.py`, `tests/test_characters_postgres.py`, `tests/test_personality_engine.py`, `tests/fixtures/personality_gold_set.json`을 갱신·통과시킨다.

###   Step 4: [Agent B] 프론트엔드 신규 캐릭터팩 등록·렌더 및 비활성 Provider UI 동기화 구현
프론트엔드가 번들 3종 외 신규 캐릭터팩의 등록·수정·렌더를 지원하고 비활성 Provider의 테스트 차단 UX와 오류 안내를 반영한다.

- `apps/web/src/avatarPreferences.ts`에 `resolveCharacterAvatarModel(character)`를 추가해 번들(`USER_AVATAR_MODELS`)에 없는 신규 캐릭터팩 `model_id`·`rig_path`가 `hanaka-haru`로 폴백되지 않고 유효한 `AvatarModelSource`로 구성되도록 한다(`vendor/langcore-live2d-studio` 차단은 `live2d-adapter` 정책으로 유지).
- `apps/web/src/AvatarStage.tsx`에서 `character`가 존재할 때 `getAvatarModelById` 대신 `resolveCharacterAvatarModel(character)`를 사용하도록 변경한다.
- `apps/web/src/CharacterSettings.tsx`의 캐릭터 등록·모델 업데이트 폼에서 기존 `<select aria-label="Live2D 모델">` 옵션(`hanaka-haru`, `iruka`, `baek-sundeok`)과 E2E 호환성을 유지하면서 `-- 직접 입력 (신규 캐릭터팩) --` 선택 시 `model_id`(패턴 `^[a-z0-9][a-z0-9-]{0,63}$`)와 선택적 `rig_path`를 입력·전송할 수 있게 구현한다.
- `apps/web/src/ProviderCard.tsx`, `apps/web/src/ProviderSettings.tsx`, `apps/web/src/providersApi.ts`에서 비활성(`!item.enabled`) Provider의 `연결·모델 검사` 버튼을 비활성화하고 안내 문구를 표시하며, 서버의 `409 provider_disabled` 응답 시 원인과 해결 방법(활성화 후 테스트)을 명확히 렌더링한다.
- `apps/web/tests/avatar-preferences.test.ts`, `packages/live2d-adapter/tests/vendor-policy.test.ts`, `apps/web/e2e/avatar.spec.ts`, `apps/web/e2e/providers.spec.ts`를 보강하고 lint·typecheck·build·unit 테스트를 통과시킨다.

###   Step 5: [통합] 백엔드·프론트엔드 병합 및 전체 계약·회귀·E2E 검증
Agent A와 Agent B의 브랜치를 병합해 전체 백엔드·프론트엔드 계약 정합성과 E2E 회귀를 검증한다.

- Agent A(Python 백엔드)와 Agent B(TypeScript 프론트엔드)의 변경을 `develop` 기준 통합 브랜치로 병합하고 파일 충돌이 0건임을 확인한다.
- 전체 Python 테스트 스위트(`uv run --locked pytest`), 프론트엔드 lint·typecheck·build·unit(`npm run build`, `npm test`), 관련 Playwright E2E(`avatar.spec.ts`, `providers.spec.ts`, `auth.spec.ts`)를 실행해 계약 불일치와 회귀가 없음을 확인한다.
- 실제 워크트리 서버(`python -m pda_api.server`) 기동으로 마이그레이션 `0015` 적용, 신규 캐릭터팩 설정 화면, 비활성/활성 Provider 테스트 동작의 화면 증거와 검증 결과를 기록한다.