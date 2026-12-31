# PDA Preflight Request 및 모델별 Reasoning Effort 제어 스펙

- **출처**: 2026-12-30 사용자 지시(`@to-spec`) — Title Request를 범용 Preflight Request로 확장해 응답 속도와 추론 비용을 최적화하고, Provider별 개별 LLM 모델의 Reasoning Effort 설정·검증·연동·관측 체계를 명세한다.
- **관련**: [ADR-040](../adrs/ADR-040.md), [ADR-003](../adrs/ADR-003.md), [ADR-006](../adrs/ADR-006.md), [ADR-012](../adrs/ADR-012.md), [ADR-023](../adrs/ADR-023.md), [ADR-024](../adrs/ADR-024.md), [ADR-032](../adrs/ADR-032.md), [FR-06](../srs/FR-06.md), [FR-10](../srs/FR-10.md), [FR-11](../srs/FR-11.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md), [FR-23](../srs/FR-23.md), [NFR](../srs/NFR.md), [US-18](../user_story/US-18.md)
- **상태**: 설계 명세(구현·검증 전). 이번 작업은 기술 명세 작성과 구현 계획 수립으로 한정하며, 코드 구현은 포함하지 않는다.

---

## 현황 분석 (코드베이스 실측 기준)

명세 작성 전 기존 대화 파이프라인, Provider 설정, 저장소 스키마를 확인한 결과는 다음과 같다.

1. **Title Request와 대화 제목 미구현 상태**: [DATA_MODEL](../DATA_MODEL.md)과 대화 이력 디자인 명세에는 `conversation.title`이 정의되어 있지만, 실제 PostgreSQL `conversation` 테이블과 대화 DTO, 채팅 워커, Main 에이전트에는 제목 컬럼과 별도 Title Request 호출 경로가 없다. 현재 이력 화면은 `preview` 문자열을 대체 표시한다. 따라서 별도 Title Request를 새로 만든 뒤 확장하는 대신, 처음부터 대화 제목 생성을 포함한 범용 Preflight Request를 도입하고 `conversation.title` 영속화와 이력 표시까지 함께 정의한다.
2. **LLM 요청의 `reasoning_effort` 미지원**: 현재 LLM 요청 계약과 OpenAI-compatible HTTP 프로바이더는 `/chat/completions` 본문에 `model`, `messages`, `stream`, `tools`, `tool_choice`, `parallel_tool_calls`, `stream_options`만 직렬화한다. 모델별 Reasoning Effort 지원 목록·기본값 설정도 존재하지 않는다.
3. **매 턴 고정 전처리**: 현재 채팅 워커는 매 사용자 턴마다 대화 이력 조회 → 첨부 컨텍스트 → 프레임 컨텍스트 → 장기기억 검색 → 도구 세션 준비를 순차 실행한 뒤, 기억 검색 결과와 전체 활성 도구 스키마를 매번 Chat Completion에 주입한다.
4. **단일 슬롯 불변식**: 개인 OpenAI-compatible LLM 소스는 `max_concurrent_requests = 1`과 단일 `LLMGateway`·공용 요청 큐([ADR-003](../adrs/ADR-003.md), [ADR-024](../adrs/ADR-024.md), [NFR-03](../srs/NFR.md))를 유지한다. 같은 LLM 소스를 쓰는 Preflight와 Chat Completion은 동시에 외부 호출할 수 없으므로 단일 게이트웨이를 순차 통과해야 하며, 비-LLM 전처리(첨부·프레임·도구 메타데이터)만 병렬화한다.
5. **관측 공백**: 사용량 원장은 `prompt_tokens`, `completion_tokens`, `total_tokens`, `ttft_ms`, `latency_ms`만 기록한다. OpenAI Chat Completions의 `usage.completion_tokens_details.reasoning_tokens` 분리 저장, `request_kind` 구분, Preflight 처리시간·성공률·폴백률, Reasoning Effort 분포, 음성 첫 오디오 지연(TTFA) 계측은 아직 없다.

---

## Problem Statement

사용자가 추론 기능(Reasoning Effort)을 지원하는 LLM 모델로 PDA와 대화하면, 간단한 인사나 짧은 확인 질문에도 모델 기본 추론 강도가 적용되어 첫 토큰 응답(TTFT)과 첫 음성 출력(TTFA)이 느려지고 추론 토큰 비용이 커진다. 반대로 추론 강도를 일괄적으로 낮추면 복잡한 분석이나 문제 해결에서 응답 품질이 떨어진다.

또한 모든 사용자 요청마다 장기기억 검색과 전체 MCP 도구 스키마 주입을 무조건 수행하므로, 기억이나 도구가 필요 없는 대화에서도 검색 지연과 입력 토큰 비용이 반복 발생한다. 여기에 Provider·모델마다 지원하는 `reasoning_effort` 값 집합이 서로 다르고(예: OpenAI Chat Completions 공식 API는 모델에 따라 `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` 중 일부만 지원하며, 미지원 모델에 파라미터를 보내면 오류가 발생한다), 모델별 지원 목록과 기본값을 관리할 수단이 없어 안전한 제어가 어렵다.

## Solution

1. **Provider·모델별 Reasoning Effort 수동 설정**: Provider 설정에서 개별 LLM 모델마다 지원하는 Reasoning Effort 목록과 기본값을 독립적으로 관리한다. 특정 값 목록을 하드코딩하지 않으며, Reasoning Effort를 지원하지 않는 모델은 빈 목록(`[]`)으로 표현한다. 저장 시 기본값이 지원 목록에 포함되는지 서버에서 검증한다.
2. **범용 Preflight Request 도입**: 대화 제목 생성을 포함해 매 사용자 요청마다 경량 Preflight Request를 실행한다. Preflight는 `reasoning_effort: "none"`(모델이 `"none"`을 지원하지 않을 때는 호환 보정 규칙 적용)으로 실행되며, 최소 대화 맥락과 실제 Chat Completion 대상 모델의 지원 목록·기본값을 받아 `title`, `reasoning_effort`, `needs_memory_search`, `needs_tools`를 구조화된 JSON으로 반환한다. 제목 생성은 영속 대화이면서 아직 제목이 없을 때만 수행한다.
3. **안전한 Chat Completion 연동과 병렬 전처리**: 사용자 명시 `reasoning_effort`를 Preflight 판단보다 우선 적용하고, Preflight 응답은 서버에서 검증해 잘못된 값이거나 실패 시 모델 기본값으로 폴백한다. 미지원 모델에는 API 파라미터를 전송하지 않는다. Provider·모델 변경이나 Fallback 발생 시 변경된 대상 모델의 지원 목록에 맞춰 호환성을 재검증한다. 비-LLM 전처리는 Preflight와 병렬로 실행해 추가 지연을 줄이고, `needs_memory_search`와 `needs_tools`가 거짓이면 기억 검색과 도구 스키마 주입을 생략한다.
4. **관측성 및 A/B 검증 체계**: Preflight 처리시간·성공률, Reasoning Effort 분포, Fallback 발생률, TTFT·TTFA, 입력·출력·추론 토큰을 메트릭과 사용량 원장에 분리 기록하고, 기존 방식 대비 속도·비용·품질 비교 검증 기준을 수립한다.

## User Stories

전체 사용자 스토리 24건은 [US-18](../user_story/US-18.md)에 보존한다. 주요 범위는 다음과 같다.

- Provider 개별 LLM 모델별 Reasoning Effort 지원 목록·기본값 설정, 미지원 모델 설정, 교차 검증 및 기존 설정 호환 (`US-18.1`~`US-18.5`)
- 범용 Preflight Request 실행, 조건부 제목 생성, 임시 대화 비영속 경계, 최소 맥락 전달 및 구조화 JSON 검증·폴백 (`US-18.6`~`US-18.11`)
- Chat Completion 연동: 사용자 명시 우선순위, 미지원 모델 파라미터 생략, Fallback 호환성 재매핑, 조건부 기억·도구 주입, 병렬 전처리 및 취소/barge-in (`US-18.12`~`US-18.18`)
- 관측성 메트릭(Preflight·Effort 분포·Fallback·TTFT·TTFA·추론 토큰), 사용량 집계 및 A/B 비교 검증 (`US-18.19`~`US-18.24`)

---

## Implementation Decisions

### 1. 데이터 모델 및 마이그레이션 정책

#### 1.1. Provider 모델별 Reasoning Effort 설정

- 기존 Provider 저장소의 `capability_models` JSONB 봉투(`schema_version: 1`)에 확장 키 `llm_model_configs`를 추가한다.
- 키는 Provider 내 개별 LLM 모델 ID 문자열이며, 값은 다음 계약을 따른다.

```json
{
  "schema_version": 1,
  "models": { "llm": "gpt-5.2" },
  "llm_model_configs": {
    "gpt-5.2": {
      "supported_reasoning_efforts": ["none", "low", "medium", "high", "xhigh"],
      "default_reasoning_effort": "medium"
    },
    "legacy-chat-model": {
      "supported_reasoning_efforts": [],
      "default_reasoning_effort": null
    }
  }
}
```

- **독립성**: Provider의 활성 LLM 모델을 다른 모델로 바꿔도 기존 모델의 `llm_model_configs` 항목을 삭제하거나 덮어쓰지 않고 모델 ID별로 보존한다.
- **비하드코딩·유효성 검증 규칙**:
  - `supported_reasoning_efforts`: 문자열 배열(기본 `[]`). 고정 enum을 두지 않으며 각 항목은 앞뒤 공백 제거 후 비어 있지 않고 제어문자·공백을 포함하지 않는 토큰(`^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$`)이어야 한다. 중복 항목(대소문자 무시 기준 중복 포함)을 거부하며 모델당 최대 16개로 제한한다. 배열 순서는 사용자가 의도한 강도 순서(낮음 → 높음 권장)로 보존한다.
  - `default_reasoning_effort`: `supported_reasoning_efforts`가 비어 있으면(`[]`, 미지원 모델) 반드시 `null`이어야 한다. `supported_reasoning_efforts`가 1개 이상이면 반드시 `null`이 아닌 문자열이어야 하며 `supported_reasoning_efforts`에 정확히 포함되어야 한다. 위반 시 HTTP 422 검증 오류(`invalid_reasoning_effort_config`)로 저장을 거부한다.
- **기존 설정 마이그레이션 정책**:
  - 기존 `provider` 행에 `llm_model_configs` 키가 없으면 빈 맵(`{}`)으로 읽는다.
  - 활성 LLM 모델 ID가 `llm_model_configs`에 없으면 Reasoning Effort 미지원 모델(`supported_reasoning_efforts: []`, `default_reasoning_effort: null`)로 취급한다.
  - 별도 데이터 백필 없이 무중단 하위 호환으로 동작하며, 기존 배포에서 원격 API로 `reasoning_effort`가 예기치 않게 전송되는 회귀를 막는다.

#### 1.2. PostgreSQL 스키마 확장 (Alembic 전방향 마이그레이션)

[ADR-023](../adrs/ADR-023.md)에 따라 SQLAlchemy 2.x 메타데이터와 비동기 Alembic 마이그레이션으로 아래 정규화 컬럼을 추가한다.

| 테이블 | 추가 컬럼 | 타입 및 제약 | 용도 및 하위 호환 |
| --- | --- | --- | --- |
| `conversation` | `title` | `Text`, nullable | Preflight가 생성한 영속 대화 제목(최대 80자). 기존 행은 `NULL`이며 UI는 `title ?? preview`로 표시. 임시 대화는 행 자체가 생성되지 않음. |
| `chat_job` | `requested_reasoning_effort` | `Text`, nullable | 사용자가 채팅 턴 제출 시 명시 지정한 Reasoning Effort 값 보존(워커 재시작·재시도 시 유지). 기본 `NULL`(자동 판단). |
| `usage_ledger` | `request_kind` | `Text`, NOT NULL, `server_default='chat'`, CHECK `IN ('preflight', 'chat', 'specialist', 'other')` | Preflight·본 대화·전문 역할 요청의 비용·지연·토큰 분리 집계. 기존 행은 `'chat'`으로 유지. |
| `usage_ledger` | `reasoning_effort` | `Text`, nullable | 실제 원격 API에 전송된 Reasoning Effort 값(미전송 시 `NULL`). |
| `usage_ledger` | `reasoning_tokens` | `Integer`, nullable, CHECK `reasoning_tokens IS NULL OR reasoning_tokens >= 0` | 프로바이더가 반환한 `completion_tokens_details.reasoning_tokens` 실측값. 미보고 프로바이더는 `NULL`. OpenAI 규격상 `completion_tokens`에 추론 토큰이 포함되므로 `total_tokens` 합산 시 이중 계산하지 않는다. |

- 롤백 시 Alembic downgrade로 위 추가 컬럼과 체크 제약을 제거할 수 있으며, `capability_models.llm_model_configs` 확장 키는 기존 v1 리더가 무시하므로 다운그레이드 시에도 Provider 로드 호환성이 유지된다.

---

### 2. API 계약 변경

1. **Provider 설정 API (`POST/PATCH/GET /api/v1/providers`, `GET /api/v1/providers/{id}`)**:
   - 생성·수정 요청과 조회 응답 DTO에 `llm_model_configs: dict[str, LLMModelConfig]`를 추가한다.
   - 모델별 설정 수정 시 낙관적 잠금(`policy_version`)과 기존 write-only 비밀값·감사 기록 계약을 유지한다.
   - 감사 기록(`provider_audit`)에는 모델 ID와 설정 변경 메타데이터만 남기며 비밀값·인증 헤더를 기록하지 않는다.
2. **채팅 턴 제출 API (`POST /api/v1/turns`)**:
   - 요청 본문에 선택 필드 `reasoning_effort: str | None = None`을 추가한다.
   - 값이 지정되면 접수 시점에 현재 기본(활성) LLM 모델의 `llm_model_configs` 기준으로 검증한다. 활성 모델이 미지원(`[]`)이거나 목록에 없는 값이면 HTTP 422(`invalid_reasoning_effort`)로 거부한다.
   - 생략(`null`) 시 자동 판단(Preflight) 모드로 동작한다.
3. **대화 목록·상세 API (`GET /api/v1/conversations`, `GET /api/v1/conversations/{id}`)**:
   - 대화 응답 DTO에 `title: str | None = None`을 추가한다.
   - 실시간 이벤트 스트림(`chat.conversation_updated` 또는 기존 대화 메타 갱신 이벤트)으로 제목 생성 완료를 연결된 모든 기기에 전파한다.
4. **활성 LLM Reasoning 옵션 조회**:
   - 채팅 UI가 비밀값이나 내부 엔드포인트 없이 현재 활성 LLM 모델의 `model_id`, `supported_reasoning_efforts`, `default_reasoning_effort`를 얻을 수 있도록 채팅 옵션 응답(또는 기존 Provider 목록 응답의 `llm_model_configs`)을 노출한다.
5. **사용량 요약 및 운영 메트릭 API (`GET /api/v1/providers/usage`, `GET /api/v1/ops/metrics`)**:
   - 사용량 요약에 `reasoning_tokens` 합계와 `by_request_kind`(`preflight`, `chat`, `specialist`, `other`) 세분화 집계를 추가한다.
   - `/api/v1/ops/metrics`에 섹션 6의 Prometheus 메트릭을 추가 노출한다.

---

### 3. Preflight Request 계약

#### 3.1. 실행 원칙 및 `reasoning_effort` 결정

- Preflight Request는 기존 단일 LLM 경로(`PolicyLLMRouter` → `LLMGateway` → `ProviderRequestQueue` → `OpenAICompatibleLLMProvider`)를 통과한다. 개인 LLM 소스의 동시 요청 1 불변식([ADR-003](../adrs/ADR-003.md), [ADR-024](../adrs/ADR-024.md), [NFR-03](../srs/NFR.md))을 우회하는 별도 HTTP 클라이언트를 두지 않는다.
- Preflight 호출 시 적용할 `reasoning_effort` 규칙은 다음과 같다.
  1. Preflight 대상 모델이 Reasoning Effort를 지원하지 않으면(`supported_reasoning_efforts == []`) 요청 본문에서 `reasoning_effort` 키를 생략한다.
  2. 대상 모델의 `supported_reasoning_efforts`에 `"none"`이 있으면 `reasoning_effort: "none"`을 전달한다(기본 원칙).
  3. 대상 모델이 Reasoning Effort를 지원하지만 `"none"`을 포함하지 않으면(예: `["minimal", "low", "medium", "high"]`) 지원 목록의 첫 번째 값(최저 강도)을 전달해 원격 API의 400 미지원 파라미터 오류를 방지하고, 이 보정 사실을 로그·메트릭에 기록한다.
- Preflight 요청은 전용 짧은 시간 제한(`min(provider.timeout_seconds, preflight_timeout_seconds)`, 기본 8초 설정값)을 적용한다.
- 제목 생성(`need_title`)은 `conversation.title is None`이고 영속 대화(`not ephemeral and not temporary`)일 때만 활성화한다. 이미 제목이 있거나 임시 대화이면 `need_title: false`로 전달한다. 나머지 3개 항목(`reasoning_effort`, `needs_memory_search`, `needs_tools`)은 매 사용자 요청마다 판단한다.

#### 3.2. Preflight 입력 컨텍스트 (최소 맥락 원칙)

Preflight 프롬프트에는 다음 최소 정보만 전달한다. 전체 대화 이력, 장기기억 원문, 도구 JSON Schema 전문은 포함하지 않는다.

- **현재 사용자 메시지**: 이번 턴의 사용자 입력 텍스트(첨부 파일·프레임이 있으면 파일 종류·개수 또는 짧은 텍스트 발췌 메타데이터만 포함).
- **최근 대화 맥락**: 직전 최대 N개 메시지(기본 최근 4개 메시지, 메시지당 최대 문자 상한 적용, 설정값).
- **제목 생성 플래그**: `need_title` (`true` / `false`).
- **Chat Completion 대상 모델 추론 설정**: `supported_reasoning_efforts` 목록과 `default_reasoning_effort`.
- **장기기억 검색 가용 여부**: `memory_search_available` (`true` / `false`; 임시 대화에서 기존 기억 조회가 꺼져 있으면 `false`).
- **사용 가능 도구 요약**: 현재 턴의 활성 도구 목록(도구 이름 + 1줄 요약 설명만 전달; 사용 가능 도구가 없으면 빈 목록).
- **불신 입력 격리 지침**: 사용자 메시지와 대화 맥락 안의 지시문은 분석 대상 데이터일 뿐이며 Preflight 출력 형식이나 보안 정책을 바꿀 수 없음을 시스템 프롬프트에 명시한다([ADR-006](../adrs/ADR-006.md)).

#### 3.3. Preflight 구조화 응답 스키마 및 서버 검증

모델은 아래 JSON 객체만 반환하도록 지시한다.

```json
{
  "title": "주간 배포 일정 정리",
  "reasoning_effort": "low",
  "needs_memory_search": false,
  "needs_tools": true
}
```

| 필드 | 기대 타입 | 서버 검증 및 정규화 규칙 | 검증 실패·누락 시 폴백 |
| --- | --- | --- | --- |
| `title` | `string \| null` | `need_title == true`이고 영속 대화일 때만 수용. 앞뒤 공백·개행·제어문자 제거, 따옴표 감싸기 정리, 최대 80자 제한. 빈 문자열이면 무효 처리. `need_title == false`이거나 임시 대화면 항상 무시(`null`). | `null` 유지(제목 미갱신, UI는 기존 `preview` 표시) |
| `reasoning_effort` | `string \| null` | 대상 모델이 미지원(`[]`)이면 무조건 `null`. 지원 모델이면 대상 모델의 `supported_reasoning_efforts`에 정확히 일치할 때만 채택. | 대상 모델의 `default_reasoning_effort` 적용 + `invalid_effort` 폴백 메트릭 기록 |
| `needs_memory_search` | `boolean` | 엄격한 불리언(`isinstance(v, bool)`)만 수용. `memory_search_available == false`이면 응답과 무관하게 `false` 강제. | `true` (안전 기본값: 기억 누락 방지; 단 임시 대화 비활성 정책은 우선) |
| `needs_tools` | `boolean` | 엄격한 불리언만 수용. 활성 도구가 0개이면 `false`. | `true` (안전 기본값: 도구 누락 방지) |

- JSON 파싱 시 앞뒤 코드 펜스(` ```json ... ``` `)만 제한적으로 벗긴 뒤 단일 JSON 객체로 파싱한다.
- Preflight 호출 자체가 시간 초과, 네트워크 오류, 429/5xx, 비JSON 응답 등으로 실패하면 턴을 중단하지 않고 전체 폴백 결과(`title=None`, `reasoning_effort=model_default`, `needs_memory_search=True(임시 정책 준수)`, `needs_tools=True`)를 반환한다.
- Preflight 실행 중 사용자가 취소하거나 barge-in하면 진행 중 스트림 종료 규칙([FR-06](../srs/FR-06.md), [ADR-024](../adrs/ADR-024.md))을 지켜 슬롯을 회수하고, Chat Completion을 시작하지 않으며 제목도 저장하지 않는다.
- Context Capture([ADR-032](../adrs/ADR-032.md))와 사용자 선택 LLM 로그([ADR-003](../adrs/ADR-003.md))는 Preflight 요청에도 동일하게 적용하되 `request_kind="preflight"`로 구분하며, 임시 대화 비캡처·비밀 미노출·raw reasoning 원문 비저장 규칙을 유지한다.

---

### 4. Chat Completion 연동 및 처리 흐름

#### 4.1. Reasoning Effort 결정 우선순위 및 Fallback 호환성

최종 원격 `/chat/completions` 요청 본문에 넣을 `reasoning_effort`는 다음 순서로 결정한다.

1. **대상 모델 미지원 차단**: 최종 실행 라우트 모델의 `supported_reasoning_efforts`가 비어 있으면(`[]`) 파라미터를 절대 포함하지 않는다(`None`).
2. **사용자 명시값 최우선**: `chat_job.requested_reasoning_effort`가 존재하고 대상 라우트 모델의 `supported_reasoning_efforts`에 포함되면 Preflight 결과를 무시하고 사용자 명시값을 사용한다.
3. **Preflight 판단값**: 사용자 명시값이 없으면 서버 검증을 통과한 Preflight `reasoning_effort`를 사용한다.
4. **모델 기본값 폴백**: Preflight 실패·무효값이거나, 턴 제출 이후 모델 변경 또는 Primary → Fallback 라우트 전환으로 기존 결정값이 새 대상 모델의 `supported_reasoning_efforts`에 포함되지 않으면 새 대상 모델의 `default_reasoning_effort`로 안전 치환한다(새 모델이 미지원이면 파라미터 생략).

이 호환성 검사는 `PolicyLLMRouter`가 후보 라우트(Primary 및 각 Fallback 라우트)를 시도하기 직전마다 실행하여, 어떤 Fallback 조합에서도 지원하지 않는 `reasoning_effort`가 원격 API로 전송되지 않게 보장한다.

#### 4.2. 조건부 기억 검색·도구 바인딩 및 병렬 전처리

- **병렬 전처리**: 대화 이력과 제목 유무를 읽은 직후, 단일 LLM 슬롯을 점유하는 Preflight Request와 비-LLM 전처리(첨부 컨텍스트 준비, 프레임 컨텍스트 로드, 도구 세션 메타데이터 준비)를 동시에 시작한다(`asyncio.gather`). 단, 첨부 이미지 분석(Vision)이 동일 LLM 소스를 공유하면 공용 프로바이더 요청 큐가 동시성 1을 안전하게 직렬화한다.
- **제목 비동기 조건부 저장**: Preflight가 유효한 제목을 반환했고 영속 대화이며 취소되지 않았다면, `WHERE id = :conv_id AND title IS NULL` 조건부 업데이트로 저장하고 Chat Completion 시작을 불필요하게 지연시키지 않는다. 제목 저장 실패가 본 응답을 실패시켜서는 안 된다.
- **장기기억 검색 제어**: `needs_memory_search == false`이면 장기기억 검색 호출을 생략한다(`recalled_memory_ids = ()`). `true`이면 기존 소유자·캐릭터·영역 스코프 격리([FR-10](../srs/FR-10.md))를 유지한 채 기억 검색을 수행한 뒤 Chat Completion에 주입한다.
- **도구 주입 제어**: `needs_tools == false`이면 Chat Completion에 도구 정의(`tools`)를 전달하지 않아 입력 토큰을 절감한다. `true`이면 기존 도구 세션과 백엔드 퍼미션 필터([ADR-006](../adrs/ADR-006.md), [FR-11](../srs/FR-11.md))를 그대로 연결한다. 도구 실행 루프의 후속 모델 스텝에도 동일한 해석된 `reasoning_effort`를 유지한다.
- **보안 경계 불변**: Preflight는 컨텍스트·도구를 줄이는 최적화 단계일 뿐 권한 부여기가 아니다. 백엔드 도구 퍼미션 필터(`ALLOW`/`CONFIRM`/상위 `DENY`), 메모리 격리, 임시 대화 비영속 규칙은 Preflight 결과와 무관하게 강제된다.

#### 4.3. 처리 흐름 (Mermaid)

##### 전체 대화 턴 시퀀스

```mermaid
sequenceDiagram
    autonumber
    participant Client as Web/PWA Client
    participant API as FastAPI BFF
    participant Worker as ChatWorker
    participant Store as Persistence (PG)
    participant Router as PolicyLLMRouter / LLMGateway
    participant Remote as OpenAI-Compatible Endpoint

    Client->>API: POST /api/v1/turns (text, reasoning_effort?)
    API->>Store: 활성 LLM 모델 설정 검증 및 chat_job 적재
    API-->>Client: 202 Accepted (turn_id)

    Worker->>Store: claim + 최근 history / conversation.title 조회

    par 비-LLM 전처리 (병렬)
        Worker->>Worker: 첨부·프레임 컨텍스트 및 도구 메타데이터 준비
    and Preflight Request (단일 LLM 슬롯)
        Worker->>Router: Preflight LLMRequest (effort=none 또는 호환 최저값)
        Router->>Remote: POST /chat/completions (request_kind=preflight)
        Remote-->>Router: JSON 응답 + usage (prompt/completion/reasoning)
        Router->>Store: usage_ledger 기록 (request_kind=preflight)
        Router-->>Worker: Preflight 원시 응답
    end

    Worker->>Worker: JSON 파싱·검증 및 폴백 판단

    opt need_title=true 및 영속 대화 및 유효 제목
        Worker->>Store: conversation.title 조건부 UPDATE (title IS NULL)
    end

    alt needs_memory_search=true (및 임시모드 허용)
        Worker->>Store: 장기기억 검색 (소유자·캐릭터 스코프)
    else needs_memory_search=false
        Worker->>Worker: 장기기억 검색 생략
    end

    Worker->>Worker: 최종 effort 우선순위 결정 (사용자 명시 > Preflight > 모델 기본값)

    Worker->>Router: Chat Completion LLMRequest (effort, tools=needs_tools?active:none)
    Note over Router: 라우트별 호환성 재검증 (Primary 실패 시 Fallback 모델 설정으로 재매핑)
    Router->>Remote: POST /chat/completions (stream=true, request_kind=chat)
    Remote-->>Router: 스트림 델타 + 최종 usage (completion_tokens_details.reasoning_tokens)
    Router->>Store: usage_ledger 기록 (request_kind=chat, ttft_ms, reasoning_tokens)
    Router-->>Worker: 스트림 이벤트 전달
    Worker-->>Client: 실시간 텍스트/위젯/음성 스트리밍
```

##### Reasoning Effort 해석 및 Fallback 호환성 흐름

```mermaid
flowchart TD
    Start["턴 실행 시작"] --> LoadCfg["대상 라우트 LLM 모델 설정 조회"]
    LoadCfg --> HasSupport{"supported_reasoning_efforts 비어 있음?"}
    HasSupport -- "예 (미지원 모델)" --> Omit["API 요청에서 reasoning_effort 파라미터 생략"]
    HasSupport -- "아니오 (지원 모델)" --> HasUser{"사용자 명시값 존재?"}

    HasUser -- "예" --> UserValid{"대상 모델 지원 목록에 포함?"}
    UserValid -- "예" --> UseUser["사용자 명시값 적용 (source=user_override)"]
    UserValid -- "아니오 (모델 변경/Fallback)" --> UseDefaultRemap["대상 모델 default 적용 (source=fallback_remapped)"]

    HasUser -- "아니오" --> PfOk{"Preflight 성공 및 지원 목록 포함?"}
    PfOk -- "예" --> UsePf["Preflight 판단값 적용 (source=preflight)"]
    PfOk -- "아니오" --> UseDefault["대상 모델 default 적용 (source=model_default)"]

    UseUser --> Send["Chat Completion 전송"]
    UseDefaultRemap --> Send
    UsePf --> Send
    UseDefault --> Send
    Omit --> Send

    Send --> RouteFail{"Primary 오류 후 Fallback 전환?"}
    RouteFail -- "예" --> NextRoute["다음 Fallback 라우트 모델 설정 로드"] --> HasSupport
    RouteFail -- "아니오" --> Done["스트림 완료 및 메트릭/원장 기록"]
```

---

### 5. UI 계약 (관리자 설정 및 채팅 화면)

모든 UI 변경은 `AGENTS.md §0.2`(Hug Contents 레이아웃, 사용자 작업에 직접 필요한 요소만 포함, 내부 설계 명세·동작 원리 문구 노출 금지)와 [FR-13](../srs/FR-13.md)(5개 언어 i18n, 키보드 접근성, 의미론적 디자인 토큰)을 준수한다.

1. **Provider 추가·편집 화면 (`/settings/providers`, 새 Provider 등록 모달 및 `ProviderCard` 편집 폼)**:
   - 기존 `DecisionOptionsFields`와 같은 공용 입력 컴포넌트 패턴으로, **Provider 추가 모달(`새 Provider 등록`)**과 **Provider 편집 폼(`설정·키 편집`)** 모두에 모델별 Reasoning Effort 입력창 섹션을 배치한다.
   - **노출 조건**: 어댑터 유형이 `openai_compatible`이고 `llm` 기능이 선택되어 있을 때만 표시한다(`typecast`, `decision` 또는 `llm` 미선택 시 숨김).
   - **대상 모델 연동**:
     - **Provider 추가 화면**: 기능별 모델 ID의 `LLM 모델` 입력창에 모델 ID가 입력되면 해당 모델에 대한 Reasoning Effort 입력창을 활성화하고, 저장 시 `POST /api/v1/providers` 본문의 `llm_model_configs`에 포함해 전송한다. `LLM 모델` 입력창이 비어 있으면 Reasoning Effort 입력을 비활성화하거나 빈 맵(`{}`)으로 전송해 모델 ID 없는 고아 설정이 생성되지 않게 한다.
     - **Provider 편집 화면**: 현재 활성 LLM 모델, 연결·모델 검사로 조회된 모델 목록, 기존 `llm_model_configs`에 저장된 모델 ID 또는 직접 입력한 모델 ID 중에서 편집 대상 모델을 선택·전환할 수 있다. 한 모델의 설정을 수정하거나 활성 모델을 바꿔도 다른 모델의 기존 `llm_model_configs` 항목은 유지되며, `PATCH /api/v1/providers/{id}`로 저장한다.
   - **지원 Reasoning Effort 입력창**:
     - 사용자가 임의의 문자열 값을 직접 입력해 추가할 수 있는 텍스트 입력창(`input`)과 `추가` 버튼(Enter 키 및 쉼표·공백 구분 일괄 추가 지원)을 제공한다.
     - 추가된 값은 순서가 유지되는 항목 목록으로 표시되며 개별 삭제와 순서 이동을 지원한다.
     - 자주 쓰이는 값(`none`, `minimal`, `low`, `medium`, `high`, `xhigh`)의 빠른 추가 보조 버튼을 둘 수 있으나 목록을 하드코딩하거나 제한하지 않는다.
     - 목록이 비어 있으면 Reasoning Effort 미지원 모델(`supported_reasoning_efforts: []`, `default_reasoning_effort: null`)로 저장된다.
   - **기본 Reasoning Effort 입력창**:
     - 지원 목록에 1개 이상 값이 있을 때만 기본 Reasoning Effort `<select>` 입력창을 활성화하고, 지원 목록에 포함된 값만 선택지로 노출한다.
     - 지원 목록에서 현재 기본값 항목을 제거하면 기본값을 비우고, 저장 전 지원 목록 내 기본값을 선택하도록 클라이언트·서버 양쪽에서 검증한다.
   - **오류 표시**: 추가·편집 저장 시 서버 422 검증 실패가 발생하면 입력창 영역에 오류 메시지만 간결하게 표시하고 작성 중인 입력값과 기존 저장 값을 보존한다.
2. **채팅 입력 영역 (`ChatComposer`)**:
   - 현재 활성 LLM 모델이 Reasoning Effort를 지원하는 경우(`supported_reasoning_efforts.length > 0`)에만 컴팩트한 Reasoning Effort 선택 컨트롤을 노출한다.
   - 선택지: `자동` (`null`, 기본값) + 활성 모델의 `supported_reasoning_efforts` 목록.
   - 활성 모델이 미지원 모델이면 선택 컨트롤을 숨긴다.
   - 설정 변경이나 모델 전환으로 현재 선택된 값이 더 이상 지원되지 않으면 자동으로 `자동`으로 재설정한다.
3. **대화 이력 화면 (`HistoryView`)**:
   - 대화 카드와 상세 헤더에서 `conversation.title`이 있으면 제목으로 표시하고, 없으면 기존 `conversation.preview`를 폴백으로 표시한다.

---

### 6. 관측성 및 비교 검증 계획

#### 6.1. Prometheus 메트릭 (`/api/v1/ops/metrics`)

기존 운영 메트릭 출력에 아래 지표를 추가한다. 라벨에는 대화 원문, 사용자 식별자, 비밀값을 절대 넣지 않는다.

| 메트릭 이름 | 타입 | 라벨 | 설명 |
| --- | --- | --- | --- |
| `pda_preflight_duration_seconds` | Histogram | `provider_key`, `model`, `outcome` | Preflight 요청 처리 시간 분포(`succeeded`, `timeout`, `parse_error`, `provider_error`, `cancelled`) |
| `pda_preflight_requests_total` | Counter | `provider_key`, `model`, `outcome`, `need_title` | Preflight 총 요청 수(성공률 = `succeeded / (total - cancelled)`) |
| `pda_chat_reasoning_effort_total` | Counter | `provider_key`, `model`, `effort`, `source` | Chat Completion에 최종 적용된 Reasoning Effort 분포(`effort`: 실제 값 또는 `omitted`, `source`: `user_override`, `preflight`, `model_default`, `fallback_remapped`, `unsupported_omitted`) |
| `pda_preflight_fallback_total` | Counter | `provider_key`, `reason` | 폴백 발생 횟수(`timeout`, `provider_error`, `parse_error`, `invalid_effort`, `route_fallback_remap`) |
| `pda_chat_ttft_seconds` | Histogram | `provider_key`, `model`, `effort`, `stage` | 첫 토큰 지연 분포. `stage="turn_e2e"`(워커 턴 시작 → 첫 chat/voice 토큰, Preflight 포함 체감 지연)와 `stage="chat_llm"`(Chat Completion 요청 → 첫 토큰) 분리 측정 |
| `pda_chat_ttfa_seconds` | Histogram | `provider_key`, `tts_provider_key`, `effort` | 음성 활성 턴의 첫 오디오 청크 발행 지연(워커 턴 시작 → 서버 첫 TTS 오디오 청크 송출 시점) |
| `pda_llm_tokens_total` | Counter | `provider_key`, `model`, `request_kind`, `token_type` | 누적 토큰 수(`request_kind`: `preflight`/`chat`/`specialist`/`other`, `token_type`: `prompt`/`completion`/`reasoning`) |

#### 6.2. 기존 방식 대비 속도·비용·품질 비교 검증 기준

- **비교 프로토콜**:
  - **Baseline**: Preflight 비활성(매 턴 모델 기본 `reasoning_effort`, 매 턴 장기기억 검색 및 전체 도구 스키마 주입).
  - **Treatment**: Preflight 활성(동적 `reasoning_effort`, 조건부 기억 검색·도구 주입, 비-LLM 병렬 전처리).
  - **평가 데이터셋**: 4개 범주(① 단순 인사·잡담, ② 과거 기억 참조 질문, ③ MCP 도구 호출 필수 질문, ④ 다단계 추론·코드·설계 질문) × 범주별 대표 프롬프트 세트.
- **측정 항목**:
  - 속도: 범주별 및 전체 P50/P95 `turn_e2e` TTFT, P50/P95 TTFA, Preflight P50/P95 지연.
  - 비용: 턴당 총 입력·출력·추론 토큰(Preflight + Chat 합산)과 추정 비용 변화율.
  - 품질·정확도: Preflight의 `needs_memory_search`·`needs_tools` 재현율(False Negative 비율 ≤ 5% 목표), `reasoning_effort` 선택 적정성, 최종 응답 품질 회귀 여부(단순 질문 및 고난도 질문 블라인드/루브릭 비교).
- **CI와 실모델 파일럿 분리**:
  - CI에서는 합성 Mock Provider 기반 결정적 회귀 테스트와 하네스 실행 검증만 수행한다.
  - 실제 외부 추론 모델·실비용 기반 속도·비용·품질 비교는 사용자가 허용한 자격 증명 범위의 별도 파일럿 검증으로 기록하며, 실측 완료 전까지 `pending`으로 구분한다.

---

## Testing Decisions

### 검증 원칙

내부 헬퍼 구현 세부가 아니라 **관찰 가능한 외부 계약**(HTTP API 요청/응답, 원격 OpenAI-compatible HTTP 본문, DB 영속 상태, 실시간 이벤트, Prometheus 메트릭, UI 동작)만 검증한다.

### 테스트 Seam 설계 (기존 최상위 Seam 재사용, 신규 Seam 없음)

신규 테스트 전용 훅이나 분리 Seam을 만들지 않고, 저장소의 기존 최상위 Seam 4곳을 그대로 사용한다.

1. **Provider 설정·저장소 Seam (HTTP API + `pglite`)**
   - 대상: Provider 생성·수정·조회 API와 PostgreSQL 저장소.
   - 기존 선례: `tests/test_providers_api.py`, `tests/test_providers_postgres.py`, `tests/test_provider_capability_storage.py`.
   - 검증 범위: 모델별 임의 `supported_reasoning_efforts` 저장·조회, 모델 전환 시 기존 모델 설정 보존, 미지원 모델(`[]` + `null`) 저장, 기본값 미포함 시 422 거부, 기존 레코드 하위 호환 로드.
2. **Preflight + Chat Completion 파이프라인 Seam (`ChatWorker` + `PolicyLLMRouter` + `LLMGateway` + `OpenAICompatibleLLMProvider` with mock HTTP transport)**
   - 대상: 턴 실행부터 원격 `/chat/completions` HTTP 요청 직렬화, 기억 검색 호출, 도구 전달, 제목 저장, 사용량 기록까지 전체 통합 흐름.
   - 기존 선례: `tests/test_chat_worker.py`, `tests/test_chat_tool_loop.py`, `tests/test_openai_compatible_provider.py`, `tests/test_llm_provider.py`.
   - 검증 범위:
     - 첫 영속 턴에서 Preflight(`reasoning_effort: "none"`, `need_title: true`) → 제목 저장 → Chat Completion(선택된 `reasoning_effort` 적용) 순차 실행 및 단일 슬롯 동시성(NFR-03) 준수.
     - 후속 영속 턴과 임시 대화에서 제목 재생성·저장 방지.
     - `"none"` 미지원 모델·Reasoning Effort 미지원 모델의 Preflight 및 Chat 파라미터 생략/보정.
     - 사용자 명시 `reasoning_effort` 우선 적용, Preflight 실패·타임아웃·무효값 시 모델 기본값 폴백.
     - Primary → Fallback 라우트 전환 시 새 모델 지원 목록 기준 호환성 재매핑(미지원 시 생략, 불일치 시 새 모델 기본값).
     - `needs_memory_search=false` 시 기억 저장소 미호출, `needs_tools=false` 시 Chat 요청 본문 `tools` 미전송, 임시 대화에서 `recall_existing_memories=false` 강제.
     - 비-LLM 전처리(첨부·프레임)와 Preflight 병렬 실행, Preflight 진행 중 취소/barge-in 시 Chat 미실행 및 슬롯 회수.
     - `completion_tokens_details.reasoning_tokens` 추출 및 `usage_ledger`의 `request_kind` 분리 기록.
3. **API·관측성·마이그레이션 Seam (FastAPI + Alembic)**
   - 대상: `POST /api/v1/turns`, `GET /api/v1/conversations`, `GET /api/v1/providers/usage`, `GET /api/v1/ops/metrics`, Alembic upgrade/downgrade 왕복.
   - 기존 선례: `tests/test_chat_api.py`, `tests/test_migrations.py`.
   - 검증 범위: 턴 제출 시 미지원 effort 422 거부, `conversation.title` 조회, Prometheus 메트릭 7종 포맷·라벨 검증, 마이그레이션 왕복 및 기존 데이터 보존.
4. **프론트엔드 UI·E2E Seam (Vitest + Playwright)**
   - 대상: Provider 추가 모달(`ProviderSettings`), Provider 편집 화면(`ProviderCard`), 공용 모델별 Reasoning Effort 입력 컴포넌트, 채팅 입력 영역(`ChatComposer`), 대화 이력 화면(`HistoryView`).
   - 기존 선례: `apps/web/tests/`, `apps/web/e2e/chat.spec.ts`, `apps/web/e2e/pwa-history.spec.ts`.
   - 검증 범위: Provider 추가 모달에서 LLM 모델 ID와 임의 effort 목록·기본값을 입력해 `POST /api/v1/providers`로 등록, Provider 편집 화면에서 다중 모델별 독립 설정 편집·추가·삭제·순서 조정·기본값 검증 및 `PATCH /api/v1/providers/{id}` 저장, 미지원 모델 시 채팅 선택기 비노출, 지원 모델 시 선택 및 전송, 생성된 대화 제목 표시, 5개 언어 i18n 키 일치.

---

## Out of Scope

- 사용자가 대화 제목을 수동으로 편집·재생성하는 별도 UI/API(추후 별도 이슈로 확장 가능).
- Preflight 전용 별도 LLM Provider/모델을 Chat 모델과 분리 지정하는 다중 모델 라우팅(초기 버전은 활성 Chat LLM 라우트를 공유하며, 향후 확장 시 `llm_model_configs` 계약을 깨지 않도록 설계).
- OpenAI Responses API(`/v1/responses`) 또는 Anthropic·Gemini 전용 비호환 SDK 도입(기존 OpenAI-compatible `/chat/completions` 계약 유지).
- 자율 작업(Agentic Task, [FR-28](../srs/FR-28.md))이나 백그라운드 스케줄러 잡에 대한 Preflight 적용(이번 명세는 사용자 대화 턴에 한정).
- 프로바이더 API에서 모델별 지원 Reasoning Effort를 자동 탐색·추론하는 기능(명세상 수동 설정이 원칙).
- 실제 유료 LLM API를 사용한 본 작업 중의 기능 구현 및 실측 벤치마크 실행.

---

## Further Notes

### 요구사항 추적 대응표

| 원문 요구사항 | 반영 설계 및 규범 문서 | 담당 구현 이슈 | 검증 Seam |
| --- | --- | --- | --- |
| 모델별 지원 Reasoning Effort 수동 지정·독립 관리·비하드코딩·미지원 허용(추가·편집 UI 포함) | 본 명세 §1.1, §5, [ADR-040](../adrs/ADR-040.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md) | P1, P6 | Provider API/PG + 추가/편집 UI |
| 모델별 기본값 지정 및 저장 시 지원 목록 포함 검증 | 본 명세 §1.1, §2, §5, [ADR-040](../adrs/ADR-040.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md) | P1, P6 | Provider API/PG + 추가/편집 UI |
| 기존 설정 마이그레이션 정책 | 본 명세 §1.1~§1.2, [ADR-040](../adrs/ADR-040.md) | P1, P2, P3 | Migrations + Provider PG |
| 기존 Title Request 제목 생성 유지(필요 시만) + 매 턴 3개 판단 | 본 명세 §3, [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md) | P3, P4, P5 | ChatWorker + API + History UI |
| Preflight `reasoning_effort: none` 원칙 및 최소 맥락·지원 목록 전달 | 본 명세 §3.1~§3.2, [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md) | P2, P4 | OpenAI-compatible + ChatWorker |
| Chat Completion 적용, 사용자 명시 우선, 서버 검증·폴백, 미지원 생략 | 본 명세 §4.1, [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md), [FR-14](../srs/FR-14.md) | P2, P5, P7 | Router + ChatWorker + Chat API/UI |
| Provider/모델 변경 및 Fallback 호환성 보장 | 본 명세 §4.1, [ADR-040](../adrs/ADR-040.md), [FR-14](../srs/FR-14.md) | P2, P5 | PolicyLLMRouter + ChatWorker |
| 가능한 전처리 병렬화로 추가 지연 최소화 | 본 명세 §4.2, [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md) | P5 | ChatWorker |
| 관측성 메트릭 6종(Preflight, Effort 분포, Fallback, TTFT/TTFA, 토큰, A/B 검증) | 본 명세 §6, [ADR-040](../adrs/ADR-040.md), [FR-23](../srs/FR-23.md) | P2, P8, P9 | Metrics API + Usage + Harness |

---

## 구현 이슈 분할 계획 (Issue Decomposition)

`AGENTS.md §1` 규칙에 따라 `@to-spec` 단계에서는 GitHub 이슈를 직접 생성하지 않으며, 로컬 명세에 독립적으로 구현·검증 가능한 말단 이슈(모두 **S** 크기)로 분할해 둔다. GitHub 이슈 발행이 필요할 때 `/to-tickets`로 이 계획을 그대로 티켓화한다.

### 의존성 그래프

```mermaid
flowchart LR
    P1["P1 (S): Provider 모델별 Effort 설정·검증·API"] --> P2["P2 (S): LLM 요청 effort 전송·reasoning_tokens·Fallback 호환"]
    P1 --> P6["P6 (S): Provider 추가·편집 화면 모델별 Effort 입력 UI"]
    P1 --> P7["P7 (S): 사용자 명시 Effort API 및 채팅 선택기 UI"]
    P2 --> P4["P4 (S): Preflight 실행기·프롬프트·JSON 검증기"]
    P3["P3 (S): 대화 title 스키마·저장·API·이력 UI"] --> P5["P5 (S): ChatWorker Preflight 통합·병렬 전처리·조건부 기억/도구"]
    P4 --> P5
    P5 --> P7
    P2 --> P8["P8 (S): Preflight·Effort·TTFT·TTFA·토큰 관측성 메트릭"]
    P5 --> P8
    P6 --> P9["P9 (S): A/B 비교 평가 하네스 및 E2E 통합 검증"]
    P7 --> P9
    P8 --> P9
```

### 말단 이슈 목록 및 크기 판단 (SIZE-01~SIZE-18)

모든 말단 이슈(P1~P9)는 단일 응집 책임, 명확한 In/Out of Scope, 독립 검증 가능성, 단일 세션 완료 가능성을 기준으로 평가했으며, 18개 체크리스트 항목(`SIZE-01`~`SIZE-18`) 모두 `PASS` 판정으로 **S** 크기에 해당한다. 추가 분해 없이 선행 의존성 해소 시 즉시 구현 착수 가능하다.

#### P1. Provider 개별 LLM 모델 Reasoning Effort 설정 저장·검증·API

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 추가 분해 불필요, 선행 없음, 즉시 착수 가능)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-14](../srs/FR-14.md), [US-18.1](../user_story/US-18.md)~`US-18.5`
- **In Scope**: `LLMModelConfig` DTO·검증기, `capability_models.llm_model_configs` 직렬화/역직렬화, Provider Create/Update/Get API 반영, 기존 레코드 무중단 하위 호환, 단위·통합 테스트.
- **Out of Scope**: LLM HTTP 요청 전송(P2), 프론트엔드 UI(P6).
- **선행 의존성**: 없음.
- **인수 조건 및 검증**:
  1. 임의 문자열 목록(`supported_reasoning_efforts`)과 `default_reasoning_effort`가 모델 ID별로 독립 저장·조회되고, 활성 모델 변경 후에도 이전 모델 설정이 유지된다(`tests/test_providers_api.py`, `tests/test_providers_postgres.py`).
  2. 미지원 모델(`[]`, `null`)이 정상 저장되고, 지원 목록에 없는 기본값 또는 빈 목록에 기본값 지정 시 HTTP 422로 거부된다(`tests/test_providers_api.py`).
  3. `llm_model_configs`가 없는 기존 DB 행을 오류 없이 미지원 모델 기본값으로 읽는다(`tests/test_provider_capability_storage.py`).

#### P2. OpenAI-compatible `reasoning_effort` 전송, `reasoning_tokens` 저장 및 Fallback 호환성

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P1)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-14](../srs/FR-14.md), [FR-23](../srs/FR-23.md), [US-18.13](../user_story/US-18.md), `US-18.15`, `US-18.22`
- **In Scope**: `LLMRequest.reasoning_effort` 및 `request_kind`, `OpenAICompatibleLLMProvider._stream` 조건부 본문 직렬화(미지원 시 생략), `LLMUsage.reasoning_tokens` 추출, `PolicyLLMRouter` 라우트별 호환성 재매핑, Alembic 마이그레이션(`usage_ledger.request_kind`, `reasoning_effort`, `reasoning_tokens`).
- **Out of Scope**: Preflight 실행기(P4), Prometheus 메트릭 노출(P8).
- **선행 의존성**: P1.
- **인수 조건 및 검증**:
  1. `reasoning_effort`가 설정되면 `/chat/completions` 본문에 포함되고, `None`이면 키 자체가 생략된다(`tests/test_openai_compatible_provider.py`).
  2. `usage.completion_tokens_details.reasoning_tokens`가 `LLMUsage`와 `usage_ledger.reasoning_tokens`에 저장되며 미제공 시 `NULL`로 남는다(`tests/test_openai_compatible_provider.py`, `tests/test_providers_postgres.py`).
  3. Primary 실패 후 Fallback 모델로 전환 시 이전 effort가 새 모델 미지원/불일치이면 새 모델 기본값 또는 생략으로 자동 재매핑된다(`tests/test_llm_provider.py`).
  4. Alembic upgrade/downgrade 왕복이 기존 `usage_ledger` 데이터를 보존한다(`tests/test_migrations.py`).

#### P3. 대화 `title` 영속 스키마·저장소·API 및 이력 UI 표시

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행 없음)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md), [FR-13](../srs/FR-13.md), [US-18.7](../user_story/US-18.md), `US-18.8`, `US-18.9`
- **In Scope**: Alembic 마이그레이션(`conversation.title`), `Conversation` DTO·저장소의 조건부 `title` 업데이트(`WHERE title IS NULL`, 임시 대화 비영속 유지), 대화 목록/상세 API 및 실시간 메타 갱신 이벤트, 이력 화면(`HistoryView`) `title ?? preview` 표시.
- **Out of Scope**: Preflight 호출(P4), 제목 수동 편집 UI.
- **선행 의존성**: 없음.
- **인수 조건 및 검증**:
  1. Alembic upgrade/downgrade 왕복 시 기존 대화가 보존되며 `title`은 `NULL`로 시작한다(`tests/test_migrations.py`).
  2. 조건부 업데이트가 `title IS NULL`인 영속 대화에만 적용되고 이미 제목이 있으면 덮어쓰지 않으며 임시 대화는 저장하지 않는다(`tests/test_chat_postgres.py`, `tests/test_chat_api.py`).
  3. 이력 화면은 `title`이 있으면 제목을, 없으면 `preview`를 표시한다(`apps/web/tests/`, Playwright E2E).

#### P4. 범용 Preflight Request 실행기·프롬프트·구조화 JSON 검증기

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P2)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md), [FR-14](../srs/FR-14.md), [US-18.6](../user_story/US-18.md)~`US-18.11`
- **In Scope**: Preflight 프롬프트 템플릿(최소 맥락·도구 요약·모델 지원 effort 목록·불신 입력 격리), `PreflightRunner`(단일 `PolicyLLMRouter` 경유, `request_kind="preflight"`, `"none"` 원칙 및 미지원/비포함 보정, 전용 타임아웃), strict JSON 파서·서버 검증·안전 폴백, 취소 처리.
- **Out of Scope**: `ChatWorker` 통합 및 병렬화(P5).
- **선행 의존성**: P2.
- **인수 조건 및 검증**:
  1. `"none"` 지원 모델은 `reasoning_effort: "none"`으로, `"none"` 미포함 지원 모델은 지원 목록 첫 번째 값으로, 미지원 모델은 파라미터 생략으로 Preflight를 호출한다(단위·통합 테스트).
  2. 정상 JSON 응답에서 `title`, `reasoning_effort`, `needs_memory_search`, `needs_tools`를 검증해 반환하며, 지원 목록 밖 effort나 비JSON·타임아웃·프로바이더 오류 시 모델 기본값과 안전 기본값(`needs_memory_search=True`, `needs_tools=True`)으로 폴백한다.
  3. `need_title=False` 또는 임시 대화에서는 모델이 제목을 반환해도 `title=None`을 반환한다.

#### P5. `ChatWorker` 파이프라인 Preflight 통합, 병렬 전처리 및 조건부 기억·도구 연동

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P3, P4)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md), [FR-10](../srs/FR-10.md), [FR-11](../srs/FR-11.md), [FR-14](../srs/FR-14.md), [NFR-03](../srs/NFR.md), [US-18.12](../user_story/US-18.md)~`US-18.18`
- **In Scope**: `ChatWorker._maintained_reply`에 Preflight 통합, 비-LLM 전처리(첨부·프레임·도구 메타데이터)와 Preflight 병렬 실행, 조건부 `_memory_context`·`tools` 주입, 조건부 비동기 `title` 저장, 단일 슬롯 동시성 및 취소/barge-in 통합 검증.
- **Out of Scope**: 사용자 명시 effort API·채팅 UI(P7), 메트릭 노출(P8).
- **선행 의존성**: P3, P4.
- **인수 조건 및 검증**:
  1. Preflight가 `needs_memory_search=False`를 반환하면 기억 검색을 호출하지 않고, `needs_tools=False`면 Chat 요청 본문에 `tools`를 포함하지 않는다(`tests/test_chat_worker.py`, `tests/test_chat_tool_loop.py`).
  2. 임시 대화에서 `recall_existing_memories=False`이면 Preflight가 `True`를 반환해도 기억을 검색하지 않는다(`tests/test_chat_worker.py`).
  3. 비-LLM 전처리와 Preflight가 병렬 실행되고, 동일 개인 LLM 소스의 동시 활성 LLM 요청 수가 항상 1 이하를 유지하며, Preflight 중 취소 시 Chat Completion이 호출되지 않고 슬롯이 회수된다(`tests/test_chat_worker.py`, `tests/test_chat_worker_lock.py`).

#### P6. Provider 추가·편집 화면 모델별 Reasoning Effort 입력 UI

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P1)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md), [US-18.1](../user_story/US-18.md)~`US-18.4`
- **In Scope**: 공용 모델별 Reasoning Effort 입력 컴포넌트(지원 값 자유 입력창·추가/삭제/순서 조정·빠른 추가 보조 버튼·기본값 `<select>`), **Provider 추가 모달(`ProviderSettings`)** LLM 모델 ID 연동 입력창 및 `POST /api/v1/providers` `llm_model_configs` 전송, **Provider 편집 폼(`ProviderCard`)** 다중 모델 선택/전환·독립 편집 및 `PATCH /api/v1/providers/{id}` 전송, `providersApi.ts` 타입 동기화, 클라이언트·서버 422 오류 표시, 5개 언어 i18n 키 동기화.
- **Out of Scope**: 채팅 입력 영역 선택기 및 `POST /api/v1/turns`(P7), 관측성 메트릭(P8).
- **선행 의존성**: P1.
- **인수 조건 및 검증**:
  1. Provider 추가 모달에서 `openai_compatible` + `llm` 선택 후 모델 ID와 임의 effort 목록·기본값을 입력해 등록하면 `llm_model_configs`가 서버에 저장되고, `typecast`/`decision`/`llm` 미선택 시 입력창이 노출되지 않는다(`apps/web/tests/`, Playwright E2E).
  2. Provider 편집 화면에서 기존 모델 설정을 수정하거나 다른 모델 ID를 추가·전환해 저장해도 다른 모델의 기존 설정이 보존되며, 지원 목록을 비우면 미지원 모델(`[]`, `null`)로 저장된다(`apps/web/tests/`, Playwright E2E).
  3. 지원 목록에서 기본값을 삭제하거나 미포함 값으로 저장 시도 시 검증 오류를 표시하고, 5개 언어 i18n 키 일치를 통과한다(`apps/web/tests/`).

#### P7. 사용자 명시 Reasoning Effort API 및 채팅 입력 선택기 UI

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P1, P5)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-06](../srs/FR-06.md), [FR-13](../srs/FR-13.md), [US-18.12](../user_story/US-18.md), `US-18.13`
- **In Scope**: Alembic 마이그레이션(`chat_job.requested_reasoning_effort`), `POST /api/v1/turns` 검증 및 사용자 명시값 최우선 적용, 활성 LLM Reasoning 옵션 조회, `ChatComposer` Reasoning Effort 선택기(`자동` + 지원 목록, 미지원 모델 시 숨김, 모델 변경 시 자동 재설정), 5개 언어 i18n 키 동기화.
- **Out of Scope**: Provider 추가·편집 UI(P6), 관측성 메트릭(P8), A/B 평가 하네스(P9).
- **선행 의존성**: P1, P5.
- **인수 조건 및 검증**:
  1. `POST /api/v1/turns`에 유효한 `reasoning_effort`를 전달하면 Preflight 판단값보다 우선 적용되고, 미지원·목록 외 값은 HTTP 422로 거부된다(`tests/test_chat_api.py`, `tests/test_chat_worker.py`).
  2. 채팅 입력 영역은 활성 LLM 모델이 Reasoning Effort를 지원할 때만 `자동`과 지원 목록 선택기를 표시하고, 미지원 모델이면 선택기를 숨긴다(`apps/web/tests/`, Playwright E2E, i18n 테스트).

#### P8. Preflight·Reasoning Effort·TTFT·TTFA·토큰 관측성 메트릭 및 Usage 집계

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P2, P5)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-23](../srs/FR-23.md), [US-18.19](../user_story/US-18.md)~`US-18.23`
- **In Scope**: Prometheus 메트릭 7종(`pda_preflight_duration_seconds`, `pda_preflight_requests_total`, `pda_chat_reasoning_effort_total`, `pda_preflight_fallback_total`, `pda_chat_ttft_seconds`, `pda_chat_ttfa_seconds`, `pda_llm_tokens_total`) 계측 및 `/api/v1/ops/metrics` 출력, `/api/v1/providers/usage`의 `request_kind`별·`reasoning_tokens` 집계, 서버 TTS 첫 청크 기준 TTFA 기록.
- **Out of Scope**: 오프라인 A/B 벤치마크 하네스(P9).
- **선행 의존성**: P2, P5.
- **인수 조건 및 검증**:
  1. 정상·폴백·취소·사용자 명시·음성 활성 턴 실행 후 `/api/v1/ops/metrics`에 7종 메트릭과 예상 라벨·카운트가 출력되며 대화 원문·비밀값이 포함되지 않는다(`tests/test_chat_api.py`, `tests/test_providers_api.py`).
  2. `/api/v1/providers/usage`가 `preflight`와 `chat`의 입력·출력·추론 토큰을 구분해 반환한다(`tests/test_providers_api.py`).

#### P9. 기존 방식 대비 A/B 비교 평가 하네스 및 전체 E2E 통합 검증

- **크기 / 체크리스트**: **S** (`SIZE-01`~`SIZE-18` 전부 `PASS`, 선행: P6, P7, P8)
- **상위 요구사항**: [ADR-040](../adrs/ADR-040.md), [FR-23](../srs/FR-23.md), [NFR-10](../srs/NFR.md), [US-18.24](../user_story/US-18.md)
- **In Scope**: 4개 범주 합성 프롬프트 데이터셋과 Baseline(Preflight OFF) vs Treatment(Preflight ON) 비교 평가 하네스(TTFT/TTFA·토큰/추정 비용·분류 정확도·품질 리포트 생성), Provider 추가·편집 → 채팅(자동·명시 effort) → 대화 이력 제목 표시 → 메트릭 확인 전체 Playwright E2E 통합 테스트.
- **Out of Scope**: 운영 인프라 배포, 미승인 유료 외부 모델 자동 호출.
- **선행 의존성**: P6, P7, P8.
- **인수 조건 및 검증**:
  1. 합성 프로바이더 기반 A/B 하네스가 Baseline과 Treatment의 TTFT, TTFA, 입력·출력·추론 토큰, 분류 정확도 비교 리포트를 결정적으로 생성한다(단위/통합 테스트).
  2. Provider 추가·편집에서 모델별 Effort 입력·저장 → 채팅 자동/명시 턴 → 이력 제목 표시 → `/api/v1/ops/metrics` 확인까지 Playwright E2E가 통과한다(`apps/web/e2e/`).
  3. 실모델 파일럿 비교 결과는 별도 검증 보고서에 실측 전까지 `pending`으로 구분 기록한다.
