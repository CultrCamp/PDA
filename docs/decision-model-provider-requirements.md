# 디시전 모델 프로바이더 어댑터 요구사항 정의서

## 1. 문서 개요

### 1.1 목적
이기종 디시전 모델 API(리소스 지향 REST 패턴 `/v1/decisions` 및 타입 안전 RPC 게이트웨이 패턴 `/typesafe/v1/systemone`)를 단일 내부 인터페이스로 추상화하는 **디시전 모델 프로바이더 어댑터(Decision Model Provider Adapter)**의 기능·비기능 요구사항을 정의한다. 호출자 서비스는 대상 엔진의 프로토콜, 경로, 스키마 차이를 인지하지 않고 일관된 방식으로 의사결정을 요청하고 결과를 처리할 수 있어야 한다.

### 1.2 적용 범위
* 내부 표준 요청·응답 모델(Canonical Model) 및 공통 프로바이더 인터페이스 설계
* `RestDecisionProvider` (`/v1/decisions` 계열) 어댑터 구현
* `TypesafeSystemOneProvider` (`/typesafe/v1/systemone` 계열) 어댑터 구현
* 프로바이더 라우팅, 스키마 검증, 에러 정규화, 장애 격리 및 관측성(Observability) 확보

### 1.3 용어 정의

| 용어 | 설명 |
| :--- | :--- |
| **Canonical Model** | 어댑터 경계 내부에서 호출자와 어댑터가 주고받는 표준화된 요청·응답 데이터 구조 |
| **Provider Adapter** | Canonical Model을 특정 외부/내부 디시전 엔진의 프로토콜과 스키마로 변환·호출하는 구현체 |
| **Shadow Mode** | 운영 의사결정 결과에 영향을 주지 않고 신규 모델·엔진에 트래픽을 복제 실행해 검증하는 모드 |
| **Decision Trace** | 특정 의사결정이 내려진 근거(적용된 룰, 피처 기여도, 실행 버전 등)를 담은 감사 데이터 |

---

## 2. 아키텍처 및 인터페이스 요구사항

### 2.1 핵심 설계 원칙
1. **단일 진입점(Unified Facade)**: 호출자는 `DecisionClient`를 통해서만 의사결정을 요청하며, 구체 프로바이더 구현체에 직접 의존하지 않는다.
2. **개방-폐쇄 원칙(OCP)**: 신규 디시전 엔진이 추가될 때 기존 호출자 코드나 코어 라우터 로직의 수정 없이 신규 어댑터 클래스 등록과 설정 추가만으로 확장할 수 있어야 한다.
3. **엄격한 경계 변환(Anti-Corruption Layer)**: 외부 엔진의 응답 구조 변경이나 에러 코드가 도메인 코어 레이어로 전파되지 않도록 어댑터 내부에서 매핑을 완결한다.

### 2.2 공통 프로바이더 인터페이스
모든 어댑터 구현체는 아래 계약을 준수해야 한다.

```typescript
export interface DecisionProviderAdapter {
  readonly providerId: string;

  // 단건 실시간 의사결정 평가
  evaluate(request: CanonicalDecisionRequest): Promise<CanonicalDecisionResponse>;

  // 다건 배치 의사결정 평가 (미지원 엔진은 내부 병렬 호출 또는 UnsupportedError 반환)
  batchEvaluate(
    requests: CanonicalDecisionRequest[]
  ): Promise<CanonicalDecisionResponse[]>;

  // 과거 의사결정 감사 로그 조회 (지원 프로바이더 한정)
  getDecision?(decisionId: string): Promise<CanonicalDecisionAudit>;

  // 프로바이더 연결 및 상태 확인
  healthCheck(): Promise<ProviderHealthStatus>;
}
```

---

## 3. 기능 요구사항 (Functional Requirements)

| ID | 분류 | 요구사항 상세 | 우선순위 |
| :--- | :--- | :--- | :--- |
| **FR-01** | 프로바이더 라우팅 | 설정 파일(YAML/JSON) 또는 레지스트리 매핑을 기반으로 `modelId` 또는 `providerId`에 해당하는 어댑터 인스턴스를 동적으로 선택해야 한다. | P0 |
| **FR-02** | REST 어댑터 (`/v1/decisions`) | `POST /v1/decisions` 및 `POST /v1/decisions:evaluate` 엔드포인트를 지원해야 한다. 설정에 따라 이력 저장형(`POST /v1/decisions`)과 단순 평가형(`:evaluate`) 모드를 전환할 수 있어야 한다. | P0 |
| **FR-03** | REST 배치 및 조회 | REST 프로바이더가 `POST /v1/decisions:batchEvaluate`를 지원하는 경우 단일 HTTP 호출로 배치 요청을 전송하고, `GET /v1/decisions/{decision_id}`를 통한 감사 이력 조회를 지원해야 한다. | P1 |
| **FR-04** | Typesafe RPC 어댑터 (`/typesafe/v1/systemone`) | `POST /typesafe/v1/systemone` (HTTP/JSON 트랜스코딩) 및 네이티브 gRPC(`typesafe.v1.SystemOne/Decide`) 호출 방식을 설정으로 선택할 수 있어야 한다. | P0 |
| **FR-05** | 정적 스키마 사전 검증 | `TypesafeSystemOneProvider`는 요청 전송 전 Protobuf 스키마 또는 JSON Schema 기반으로 필수 필드, 자료형(정수·실수·문자열), 열거형(`enum`) 유효성을 검증하고 불일치 시 원격 호출 없이 `VALIDATION_ERROR`를 즉시 반환해야 한다. | P0 |
| **FR-06** | 헤더 및 멱등성 관리 | 요청마다 추적 ID(`X-Request-Id`, `X-Trace-Id`)를 자동 주입·전파해야 하며, 재시도 안전성이 필요한 `/v1/decisions` 호출 시 `Idempotency-Key`를 생성 또는 외부에서 전달받아 헤더에 포함해야 한다. | P0 |
| **FR-07** | 버전 및 실험군 라우팅 | 요청에 포함된 `modelVersion`, `policyName`, `experimentBucket` 정보를 각 프로바이더 규격에 맞게 본문(`model_version` 또는 `routing` 객체)으로 매핑해야 한다. | P0 |
| **FR-08** | 섀도우 실행(Shadow Mode) | `options.shadowMode`가 활성화된 경우, 프로바이더가 네이티브 `shadow_mode` 필드를 지원하면 그대로 전달하고, 미지원 시 비동기 복제 호출 후 결과를 로그·메트릭에만 기록하며 주 응답 지연에 영향을 주지 않아야 한다. | P1 |
| **FR-09** | 인증 추상화 | 프로바이더별 인증 방식(Bearer Token, Service-to-Service Token, mTLS)을 독립적으로 설정하고, 만료 토큰 자동 갱신을 지원해야 한다. | P0 |
| **FR-10** | 에러 정규화 | HTTP 상태 코드(4xx/5xx) 및 gRPC 상태 코드를 어댑터 표준 에러 코드 체계로 일원화해 반환해야 한다. | P0 |

---

## 4. 데이터 모델 및 스키마 매핑 명세

### 4.1 표준 요청·응답 모델 (Canonical Model)

```json
// CanonicalDecisionRequest
{
  "requestId": "req-9f8e7d6c-5b4a",
  "traceId": "4bf92f3577b34da6a3ce929d0e0e4736",
  "idempotencyKey": "idem-123456789",
  "callerService": "checkout-orchestrator",
  "timestamp": "2026-12-24T00:18:00Z",
  "target": {
    "providerId": "systemone-prod",
    "modelId": "credit-approval-v2",
    "modelVersion": "2.4.0",
    "policyName": "default_decision_graph",
    "experimentBucket": "treatment_a"
  },
  "subject": {
    "entityType": "user",
    "entityId": "882910"
  },
  "features": {
    "segmentCode": "TIER_GOLD",
    "accountAgeDays": 420,
    "transactionAmount": 150000,
    "currency": "KRW",
    "riskScore": 0.14,
    "recentOrders30d": 5,
    "averageBasketValue": 45000.0,
    "isVerified": true,
    "flags": ["PROMO_ELIGIBLE", "FAST_TRACK"]
  },
  "options": {
    "explain": true,
    "shadowMode": false,
    "timeoutMs": 200
  }
}
```

```json
// CanonicalDecisionResponse
{
  "decisionId": "dec-20261224-0001",
  "providerId": "systemone-prod",
  "modelVersion": "2.4.0",
  "outcome": "APPROVE",
  "score": 0.86,
  "reasons": [
    {
      "code": "LOW_RISK_VERIFIED",
      "description": "Verified account with low risk score"
    }
  ],
  "latencyMs": 34,
  "rawMetadata": {}
}
```

### 4.2 프로바이더별 요청 필드 매핑표

| Canonical 필드 | `/v1/decisions` 매핑 위치 | `/typesafe/v1/systemone` 매핑 위치 | 변환 규칙 및 주의사항 |
| :--- | :--- | :--- | :--- |
| `requestId` | Header: `X-Request-Id` | Body: `metadata.request_id` | 미입력 시 어댑터가 UUID v4 자동 생성 |
| `traceId` | Header: `X-Trace-Id` | Header: `X-Trace-Id` | W3C Trace Context 표준 준수 |
| `idempotencyKey` | Header: `Idempotency-Key` | (선택) `metadata.request_id` 재사용 | 비멱등 엔드포인트 재시도 방지용 |
| `callerService` | (선택) Header: `X-Caller-Service` | Body: `metadata.caller_service` | 서비스 환경변수에서 기본값 로드 |
| `timestamp` | (생략 가능) | Body: `metadata.timestamp` | ISO-8601 UTC(`Z`) 형식 강제 |
| `target.modelId` | Body: `model_id` | 프로바이더/정책 라우팅 키로 사용 | 설정 테이블 통해 매핑 |
| `target.modelVersion` | Body: `model_version` | (생략 또는 정책 버전에 포함) | 생략 시 엔진 기본 운영 버전 적용 |
| `target.policyName` | (생략 또는 `model_id`와 통합) | Body: `routing.policy_name` | SystemOne 필수 라우팅 키 |
| `target.experimentBucket` | `context.experiment_bucket` (선택) | Body: `routing.experiment_bucket` | A/B 테스트 분기 제어 |
| `subject.entityType` | Body: `subject.entity_type` | (스키마 고정으로 암묵적 매핑) | SystemOne은 사용자 도메인 고정 시 생략 |
| `subject.entityId` | Body: `subject.entity_id` (String) | Body: `payload.user_id` (Int64) | **타입 변환 주의**: 문자열을 정수로 파싱 및 검증 필수 |
| `features.*` | Body: `context.*` (snake_case) | Body: `payload.*` (고정 스키마 매핑) | SystemOne은 매퍼 함수를 통해 `segment_code`, `metrics`, `flags`로 구조화 |
| `options.explain` | Body: `options.explain` | (지원 시 메타데이터 플래그 매핑) | 기본값 `false` |
| `options.shadowMode` | Body: `options.shadow_mode` | 어댑터 레벨 비동기 복제 실행 | 운영 경로 예외 전파 금지 |
| `options.timeoutMs` | Body: `options.timeout_ms` + HTTP 타임아웃 | HTTP/gRPC Deadline 헤더 | 네트워크 오버헤드 감안해 클라이언트 타임아웃에 버퍼(예: +20ms) 적용 |

### 4.3 에러 코드 정규화 매핑표

| 표준 내부 에러 코드 | HTTP 상태 (`/v1/decisions`) | gRPC / RPC 상태 (`/typesafe/v1/systemone`) | 재시도 가능 여부 |
| :--- | :--- | :--- | :--- |
| `DECISION_INVALID_INPUT` | `400 Bad Request`, `422 Unprocessable Entity` | `INVALID_ARGUMENT` | 불가 |
| `DECISION_UNAUTHORIZED` | `401 Unauthorized`, `403 Forbidden` | `UNAUTHENTICATED`, `PERMISSION_DENIED` | 토큰 갱신 후 1회 한정 |
| `DECISION_MODEL_NOT_FOUND` | `404 Not Found` | `NOT_FOUND` | 불가 |
| `DECISION_TIMEOUT` | `408 Request Timeout`, `504 Gateway Timeout` | `DEADLINE_EXCEEDED` | 조건부 가능 (타임아웃 예산 잔여 시) |
| `DECISION_RATE_LIMITED` | `429 Too Many Requests` | `RESOURCE_EXHAUSTED` | 가능 (지연 후 재시도) |
| `DECISION_PROVIDER_UNAVAILABLE` | `502 Bad Gateway`, `503 Service Unavailable` | `UNAVAILABLE` | 가능 (지수 백오프) |
| `DECISION_INTERNAL_ERROR` | `500 Internal Server Error` | `INTERNAL`, `UNKNOWN` | 제한적 가능 (멱등성 보장 시) |

공용 요청 큐의 버퍼가 가득 차면 어댑터는 원격 호출 전에 `REQUEST_QUEUE_FULL`을 반환한다. 이 거부는 재시도, 서킷 브레이커 실패 집계, 보조 프로바이더 페일오버에서 제외한다.

---

## 5. 비기능 요구사항 (Non-Functional Requirements)

### 5.1 성능 및 지연 시간 (NFR-01)
* **어댑터 오버헤드**: 직렬화, 스키마 매핑, 검증을 포함한 어댑터 내부 처리 시간은 P99 기준 5ms 이하를 유지해야 한다.
* **커넥션 풀링**: 프로바이더별 독립적인 HTTP Keep-Alive 커넥션 풀 및 gRPC 채널 풀을 유지해 핸드셰이크 비용을 최소화해야 한다.
* **타임아웃 전파**: `options.timeoutMs`가 프로바이더별 최대 허용 상한을 초과하지 않도록 클램핑(Clamping)하고, 하위 네트워크 클라이언트의 소켓 타임아웃/데드라인으로 정확히 전파해야 한다.

### 5.2 복원력 및 장애 격리 (NFR-02)
* **서킷 브레이커(Circuit Breaker)**: 프로바이더 단위로 독립된 서킷 브레이커를 적용한다. 최근 1분간 실패율 50% 이상(최소 20건 호출 기준) 시 서킷을 개방(Open)하여 장애 전파를 차단한다.
* **재시도 정책(Retry Policy)**: 일시적 장애(`DECISION_PROVIDER_UNAVAILABLE`, `DECISION_RATE_LIMITED`)에 한해 최대 2회, 지수 백오프(Exponential Backoff + Jitter)로 재시도한다. `DECISION_INVALID_INPUT` 등 클라이언트 오류는 즉시 실패 처리한다.
* **폴백 전략(Fallback)**: 서킷 개방 또는 최종 타임아웃 발생 시 모델 설정에 따라 아래 중 하나를 수행할 수 있어야 한다.
  1. 사전 정의된 기본 안전 의사결정(Default Safe Outcome, 예: `MANUAL_REVIEW` 또는 `FALLBACK_ALLOW`) 반환
  2. 보조 프로바이더(Secondary Provider)로 자동 페일오버
  3. 명시적 예외 전파(Fail-Fast)

### 5.3 관측성 및 보안 (NFR-03)
* **메트릭 수집**: 아래 지표를 `provider_id`, `model_id`, `outcome`, `error_code` 태그와 함께 Prometheus/OpenTelemetry 형식으로 노출해야 한다.
  * 요청 수 (`decision_adapter_requests_total`)
  * 지연 시간 히스토그램 (`decision_adapter_latency_ms`)
  * 서킷 브레이커 상태 (`decision_adapter_circuit_state`)
  * 폴백 발생 건수 (`decision_adapter_fallback_total`)
* **민감정보 마스킹**: 디버그 로그 및 감사 로그 기록 시 `Authorization` 헤더와 개인식별정보(PII)로 지정된 `features` 필드는 마스킹 또는 해싱 처리해야 한다.

### 5.4 설정 기반 확장성 (NFR-04)
* 엔드포인트 URL, 타임아웃, 재시도 횟수, 서킷 브레이커 임계치, 모델-프로바이더 매핑 테이블은 코드 외부 설정으로 분리하여 무중단 배포 또는 설정 리로드를 지원해야 한다.

```yaml
decision_providers:
  credit_rest_v1:
    type: "rest_decisions_v1"
    base_url: "https://api.example.com"
    evaluate_path: "/v1/decisions"
    auth_type: "bearer_token"
    timeout_ms: 250
    max_retries: 2
    fallback_outcome: "MANUAL_REVIEW"

  systemone_typesafe_v1:
    type: "typesafe_systemone_v1"
    transport: "http_json" # 또는 "grpc"
    base_url: "https://gateway.internal.example.com"
    endpoint_path: "/typesafe/v1/systemone"
    auth_type: "service_token"
    strict_schema_validation: true
    timeout_ms: 150
    max_retries: 1
```

---

## 6. 검증 및 인수 기준 (Verification & Acceptance Criteria)

| 테스트 유형 | 검증 항목 | 통과 기준 |
| :--- | :--- | :--- |
| **단위 테스트 (매핑)** | Canonical 요청이 `/v1/decisions` 및 `/typesafe/v1/systemone` JSON/Protobuf 구조로 정확히 변환되는지 검증 | 모든 필수·선택 필드, `entityId` 타입 변환(`string` → `int64`), 헤더 주입 100% 일치 |
| **단위 테스트 (스키마)** | `TypesafeSystemOneProvider`에 잘못된 타입(`user_id: "abc"`, 미정의 `segment_code`) 전달 시 동작 확인 | 외부 네트워크 호출 0회, `DECISION_INVALID_INPUT` 즉시 반환 |
| **통합 테스트 (모의 서버)** | WireMock 또는 gRPC Stub 서버를 띄워 정상 응답, 4xx/5xx, 타임아웃, 지연 응답 시나리오 검증 | 에러 코드 정규화 매핑표 100% 준수 및 타임아웃 초과 시 지정 시간 내 종료 |
| **복원력 테스트** | 프로바이더 연속 장애 주입 시 재시도 횟수, 서킷 브레이커 개방·반개방(Half-Open) 전환 및 폴백 동작 검증 | 임계치 도달 시 서킷 개방 및 폴백 응답 정상 반환, 복구 후 자동 닫힘(Closed) 전환 |
| **섀도우 모드 테스트** | `shadowMode: true` 요청 시 보조 엔진 타임아웃·에러가 주 응답에 미치는 영향 검증 | 보조 엔진 장애 시에도 주 응답 지연 증가 5ms 이하 및 정상 결과 반환 |
| **보안·로깅 테스트** | 로그 출력물에 인증 토큰 및 지정된 PII 필드가 평문 노출되는지 점검 | 민감정보 평문 노출 0건, 모든 요청 로그에 `traceId` 및 `requestId` 포함 |
