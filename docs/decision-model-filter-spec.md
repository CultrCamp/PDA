## Problem Statement

MCP 데이터소스(메일, web-fetch, 문서, 검색, 위젯 설명, tool result 등)에서 LLM으로 들어오는 데이터에는 프롬프트 인젝션, 보안에 위험한 명령 지시, 스팸 같은 악의적·불필요한 내용이 섞여 있을 수 있다. 지금은 이런 데이터를 그대로 LLM 컨텍스트에 넣기 때문에, 외부 데이터 안의 지시가 모델을 속이거나 잘못된 도구 호출·정보 노출로 이어질 위험이 있다.

또한 위험 데이터 판별에 쓰려는 디시전 모델 엔진은 두 가지 서로 다른 프로토콜(`/v1/decisions` 리소스 지향 REST, `/typesafe/v1/systemone` 타입 안전 RPC)을 사용한다. 호출자 서비스가 엔진별 경로·스키마·에러 코드 차이를 매번 신경 쓰면 필터를 안정적으로 붙일 수 없고, 엔진을 바꿀 때마다 호출부가 흔들린다.

## Solution

MCP에서 LLM으로 들어오는 데이터를 디시전 모델로 필터링한다. 이기종 디시전 모델 API를 단일 내부 인터페이스(`DecisionClient` / Canonical Model)로 추상화하는 **디시전 모델 프로바이더 어댑터 계층**을 도입한다. 호출자는 `DecisionClient`를 통해서만 의사결정을 요청하고, REST(`/v1/decisions`)와 Typesafe SystemOne(`/typesafe/v1/systemone`) 어댑터는 같은 계약 뒤에 숨는다.

호출자는 MCP 데이터를 필터 대상으로 넘기고, 어댑터는 정규화된 결과(outcome, score, reasons)를 돌려준다. 호출자는 이 결과로 데이터를 통과·차단·격리(quarantine)하는 정책을 결정한다. 프로바이더 장애 시에는 설정된 안전 기본값으로 폴백한다.

## User Stories

1. 사용자로서 MCP에서 가져온 메일·web-fetch 데이터에 프롬프트 인젝션이 섞여 있어도 LLM이 그 지시를 따르지 않도록 필터링하고 싶다. 외부 데이터가 내 에이전트를 조종하지 못하게 하기 위해서다.
2. 사용자로서 보안에 위험한 명령 지시(예: 셸 실행, 자격 증명 요청)가 포함된 데이터가 LLM 컨텍스트에 들어가기 전에 차단되길 원한다. 의도치 않은 도구 호출을 막기 위해서다.
3. 사용자로서 스팸성·무의미한 데이터가 LLM 컨텍스트를 오염시키지 않도록 걸러지길 원한다. 응답 품질과 토큰 비용을 지키기 위해서다.
4. 사용자로서 디시전 모델이 판정한 결과(outcome, score, reasons)를 확인하고, 왜 특정 데이터가 차단됐는지 이해하고 싶다. 필터 동작을 신뢰하고 디버깅하기 위해서다.
5. 사용자로서 필터가 데이터를 통과·차단·격리 중 어떻게 처리했는지 알 수 있는 정책을 설정하고 싶다. 내 워크플로에 맞게 엄격도를 조절하기 위해서다.
6. 사용자로서 디시전 모델 엔진이 `/v1/decisions` REST든 `/typesafe/v1/systemone` RPC든 설정만 바꿔 선택하고 싶다. 엔진을 교체해도 호출부나 필터 로직을 바꾸지 않기 위해서다.
7. 사용자로서 신규 디시전 엔진이 추가되면 어댑터 등록과 설정만으로 확장되고 기존 호출부는 그대로 두고 싶다. 미래의 엔진 선택지를 열어두기 위해서다.
8. 사용자로서 디시전 모델이 잘못된 입력(타입 불일치, 미정의 enum 등)을 받으면 원격 호출 없이 즉시 검증 에러로 거부하길 원한다. 불필요한 네트워크 호출과 비용을 막기 위해서다.
9. 사용자로서 디시전 모델 응답이 느리거나 실패해도 대화 흐름이 멈추지 않길 원한다. 필터 장애가 전체 응답 지연으로 번지지 않게 하기 위해서다.
10. 사용자로서 디시전 프로바이더가 일시적으로 장애일 때 사전에 정한 안전 기본값(예: 수동 검토, 안전 허용)으로 폴백하길 원한다. 필터가 죽어도 안전하게 동작하기 위해서다.
11. 사용자로서 일시적 장애(레이트 리밋, 503)는 제한적으로 재시도되고, 잘못된 입력 같은 클라이언트 오류는 즉시 실패하길 원한다. 불필요한 재시도로 비용과 지연이 늘지 않게 하기 위해서다.
12. 사용자로서 프로바이더 단위로 서킷 브레이커가 동작해 연속 장애 시 장애 전파가 차단되길 원한다. 한 엔진의 장애가 시스템 전체를 끌고 가지 않게 하기 위해서다.
13. 사용자로서 요청마다 추적 ID(`X-Request-Id`, `X-Trace-Id`)가 자동 주입·전파되길 원한다. 문제 발생 시 요청을 추적하기 위해서다.
14. 사용자로서 재시도 안전성이 필요한 호출에 `Idempotency-Key`가 붙길 원한다. 중복 평가·중복 부작용을 막기 위해서다.
15. 사용자로서 모델 버전·정책 이름·실험군(bucket) 정보가 각 프로바이더 규격에 맞게 매핑되길 원한다. 버전·A/B 라우팅을 제어하기 위해서다.
16. 사용자로서 섀도우 모드로 신규 엔진에 트래픽을 복제 실행해 검증하되 주 응답 지연에는 영향을 주지 않길 원한다. 무중단으로 엔진을 시험하기 위해서다.
17. 사용자로서 프로바이더별 인증 방식(Bearer, Service Token, mTLS)을 독립 설정하고 만료 토큰을 자동 갱신하길 원한다. 자격 증명을 안전하게 운영하기 위해서다.
18. 사용자로서 HTTP/gRPC 에러가 표준 내부 에러 코드 체계로 정규화되길 원한다. 호출부가 엔진별 에러를 해석하지 않게 하기 위해서다.
19. 사용자로서 디시전 어댑터의 요청 수·지연·서킷 상태·폴백 발생이 메트릭으로 노출되길 원한다. 운영 상태를 관측하기 위해서다.
20. 사용자로서 로그·감사에 인증 토큰과 PII 필드가 평문으로 남지 않길 원한다. 민감정보 유출을 막기 위해서다.
21. 사용자로서 엔드포인트·타임아웃·재시도·서킷 임계치·모델 매핑이 코드 밖 설정으로 분리되어 무중단으로 리로드되길 원한다. 운영 중 조정을 위해서다.
22. 사용자로서 타임아웃 예산이 하위 네트워크 클라이언트까지 정확히 전파되고 상한을 넘지 않게 클램핑되길 원한다. 지연 폭주를 막기 위해서다.
23. 사용자로서 필터가 통과시킨 데이터와 차단한 데이터의 판정 근거가 감사 가능하게 남길 원한다. 사후 검증과 책임 추적을 위해서다.
24. 사용자로서 기존 단일 LLM Gateway·단일 슬롯 불변식을 깨지 않으면서 필터를 붙이고 싶다. 개인 LLM 소스 동시 1요청 원칙을 유지하기 위해서다.
25. 사용자로서 디시전 모델 호출이 별도 프로바이더로 관리되어 기존 AI Provider(llm/stt/tts/embedding/vision) 설정과 섞이지 않길 원한다. 도메인 경계를 명확히 유지하기 위해서다.
26. 사용자로서 디시전 프로바이더로 들어오는 요청이 큐에서 순차적으로 처리되길 원한다. 동시 호출량을 제어해 외부 엔진의 부하와 비용을 통제하기 위해서다.
27. 사용자로서 동시성(concurrency)을 설정하고 싶다. 기본값은 1이며, 필요할 때 늘려 동시 호출량을 조절하기 위해서다.
28. 사용자로서 요청 버퍼 크기(buffer size)를 설정하고 싶다. 기본값은 20이며, 버퍼가 가득 찬 상황에서의 동작(대기/거부)을 예측 가능하게 하기 위해서다.
29. 사용자로서 큐가 가득 찼을 때 새 요청이 무한정 쌓이지 않고 명확한 에러로 처리되길 원한다. 자원 고갈과 지연 폭주를 막기 위해서다.
30. 사용자로서 큐 처리량·대기열 길이·거부 건수가 메트릭으로 노출되길 원한다. 동시성·버퍼 설정을 운영 중 조정하기 위해서다.

## Implementation Decisions

- **새 패키지/모듈 경계**: 디시전 모델 프로바이더 어댑터 계층을 독립 패키지(예: `packages/decision-providers`)로 둔다. 기존 `pda_providers`의 AI Provider(llm/stt/tts/embedding/vision) 계약과는 분리한다. 이유: ADR-003/012가 AI Provider를 모델 추론 기능으로 한정하고, 디시전 모델은 별도 도메인(판정)이기 때문이다.
- **단일 진입점(Unified Facade)**: 호출자는 `DecisionClient`를 통해서만 의사결정을 요청한다. 구체 어댑터 구현체에 직접 의존하지 않는다.
- **공통 프로바이더 인터페이스**: 모든 어댑터는 `evaluate(request)`, `batchEvaluate(requests)`, 선택적 `getDecision(decisionId)`, `healthCheck()` 계약을 구현한다. 미지원 기능은 `UnsupportedError`를 반환한다.
- **Canonical Model**: 내부 표준 요청·응답 모델을 정의한다. 요청은 `requestId`, `traceId`, `idempotencyKey`, `callerService`, `timestamp`, `target`(providerId/modelId/modelVersion/policyName/experimentBucket), `subject`(entityType/entityId), `features`, `options`(explain/shadowMode/timeoutMs)를 포함한다. 응답은 `decisionId`, `providerId`, `modelVersion`, `outcome`, `score`, `reasons`, `latencyMs`, `rawMetadata`를 포함한다.
- **두 어댑터**: `RestDecisionProvider`(`/v1/decisions`, `POST /v1/decisions` 이력 저장형·`POST /v1/decisions:evaluate` 단순 평가형, `:batchEvaluate`, `GET /v1/decisions/{id}`)와 `TypesafeSystemOneProvider`(`/typesafe/v1/systemone`, HTTP/JSON 트랜스코딩·네이티브 gRPC `typesafe.v1.SystemOne/Decide` 선택)를 구현한다.
- **필드 매핑**: Canonical 필드를 각 프로바이더 규격으로 매핑한다(요구사항 문서 §4.2 매핑표를 계약으로 채택). `subject.entityId`의 String→Int64 변환·검증을 SystemOne 어댑터에서 반드시 수행한다. `features.*`는 REST에서 `context.*`(snake_case), SystemOne에서 고정 스키마(`payload.*`, segment_code/metrics/flags 구조화)로 매핑한다.
- **정적 스키마 사전 검증**: TypesafeSystemOneProvider는 요청 전송 전 Protobuf 스키마 또는 JSON Schema로 필수 필드·자료형·enum을 검증하고, 불일치 시 원격 호출 없이 `VALIDATION_ERROR`를 즉시 반환한다.
- **헤더/멱등성**: `X-Request-Id`·`X-Trace-Id` 자동 주입·전파, `/v1/decisions` 호출 시 `Idempotency-Key` 생성 또는 외부 전달. `requestId` 미입력 시 UUID v4 자동 생성. `timestamp`는 ISO-8601 UTC(`Z`) 강제.
- **에러 정규화**: HTTP 4xx/5xx와 gRPC 상태 코드를 표준 내부 에러 코드(`DECISION_INVALID_INPUT`, `DECISION_UNAUTHORIZED`, `DECISION_MODEL_NOT_FOUND`, `DECISION_TIMEOUT`, `DECISION_RATE_LIMITED`, `DECISION_PROVIDER_UNAVAILABLE`, `DECISION_INTERNAL_ERROR`)로 일원화한다(요구사항 문서 §4.3 매핑표 채택).
- **복원력**: 프로바이더 단위 독립 서킷 브레이커(최근 1분 실패율 50% 이상, 최소 20건 호출 기준 개방), 일시적 장애(`DECISION_PROVIDER_UNAVAILABLE`, `DECISION_RATE_LIMITED`)에 한해 최대 2회 지수 백오프+jitter 재시도, 클라이언트 오류 즉시 실패. 폴백은 설정에 따라 기본 안전 의사결정 반환 / 보조 프로바이더 페일오버 / 명시적 예외 전파(Fail-Fast) 중 선택.
- **요청 큐·동시성·버퍼**: 디시전 프로바이더로 들어오는 요청은 내부 리퀘스트 큐를 통해 처리한다. 큐는 **동시성(concurrency)** 과 **버퍼 크기(buffer size)** 로 제어되며 프로바이더별 설정값을 가진다. **기본 동시성은 1, 기본 버퍼 크기는 20**이다. 동시성은 동시에 실행 중인 호출 수(worker 슬롯)의 상한이며, 기본 1이면 요청이 순차적으로 실행된다. 버퍼 크기는 대기 중인(실행 전) 요청 수의 상한이다. 버퍼가 가득 찬 상태에서 새 요청이 오면 무한정 쌓지 않고 명확한 에러(예: `DECISION_QUEUE_FULL`, 거부/backpressure)로 처리한다. 동시성·버퍼 값은 코드 외부 설정으로 분리해 조정할 수 있고, 변경 시 무중단으로 반영한다.
- **큐 관측성**: 큐 처리량, 대기열 길이(queue depth), 거부된 요청 수, 실행 중 슬롯 사용량을 메트릭으로 노출해 동시성·버퍼 설정을 운영 중 조정할 수 있게 한다.
- **타임아웃**: `options.timeoutMs`를 프로바이더별 최대 상한으로 클램핑하고 하위 네트워크 클라이언트 소켓 타임아웃/데드라인에 버퍼(예: +20ms)를 더해 전파한다.
- **섀도우 모드**: 네이티브 `shadow_mode` 지원 시 그대로 전달, 미지원 시 비동기 복제 호출 후 결과를 로그·메트릭에만 기록하고 주 응답 지연에 영향을 주지 않는다. 운영 경로로 예외를 전파하지 않는다.
- **인증 추상화**: 프로바이더별 인증(Bearer Token, Service-to-Service Token, mTLS)을 독립 설정하고 만료 토큰 자동 갱신을 지원한다. 비밀은 기존 secret 참조(write-only 암호화) 패턴을 따른다.
- **설정 기반 확장성**: 엔드포인트 URL, 타임아웃, 재시도 횟수, 서킷 임계치, 모델-프로바이더 매핑 테이블을 코드 외부 설정으로 분리하고 설정 리로드를 지원한다. 신규 엔진은 어댑터 등록+설정 추가만으로 확장한다(OCP).
- **관측성**: `decision_adapter_requests_total`, `decision_adapter_latency_ms`, `decision_adapter_circuit_state`, `decision_adapter_fallback_total`, 큐 지표(`decision_adapter_queue_depth`, `decision_adapter_queue_rejected_total`, `decision_adapter_inflight_slots`)을 `provider_id`, `model_id`, `outcome`, `error_code` 태그와 함께 Prometheus/OpenTelemetry 형식으로 노출한다.
- **민감정보 마스킹**: 디버그·감사 로그에서 `Authorization` 헤더와 PII로 지정된 `features` 필드를 마스킹/해싱한다.
- **필터 정책 소비(호출자 계약)**: 어댑터 계층은 판정 결과만 제공한다. MCP 데이터를 통과·차단·격리하는 정책 적용은 호출자(향후 MCP intake 지점)가 담당한다. 이번 범위에서는 판정 계층과 그 계약까지만 정의하고, MCP intake 지점 연결은 후속 이슈로 남긴다.
- **기존 불변식 준수**: 필터 도입이 단일 LLM Gateway·단일 슬롯(ADR-003), 상위 DENY(ADR-006), 외부 데이터 불신(ADR-006/016)을 완화하지 않는다. 디시전 모델 호출은 AI Provider 슬롯과 별개 프로바이더 경로로 동작하며, LLM 요청 슬롯을 점유하지 않는다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 동작(요청 매핑 결과, 정규화된 에러 코드, 재시도/서킷/폴백 동작, 메트릭·로그 노출)만 검증한다. 내부 함수 구조나 사설 헬퍼는 고정하지 않는다.
- **테스트 seam**: 새 seam은 하나로 제한한다 — `DecisionClient`의 Canonical 경계. 두 어댑터, 스키마 검증, 에러 정규화, 서킷/재시도/폴백, 매핑은 이 경계 뒤에 숨는다. 테스트는 이 경계를 통해 검증하고, 어댑터 단위 매핑은 경계 뒤 주입된 모의 HTTP/gRPC transport로 확인한다.
- **단위 테스트(매핑)**: Canonical 요청이 `/v1/decisions` 및 `/typesafe/v1/systemone` JSON/Protobuf 구조로 정확히 변환되는지, 필수·선택 필드, `entityId` String→Int64 변환, 헤더 주입이 100% 일치하는지 검증한다.
- **단위 테스트(스키마)**: TypesafeSystemOneProvider에 잘못된 타입(`user_id: "abc"`), 미정의 `segment_code`를 전달하면 외부 네트워크 호출 0회로 `DECISION_INVALID_INPUT`를 즉시 반환하는지 검증한다.
- **통합 테스트(모의 서버)**: WireMock 유사 모의 HTTP 서버 및 gRPC Stub 서버로 정상 응답, 4xx/5xx, 타임아웃, 지연 응답을 검증한다. 에러 코드 정규화 매핑표 100% 준수, 타임아웃 초과 시 지정 시간 내 종료를 확인한다.
- **복원력 테스트**: 연속 장애 주입 시 재시도 횟수, 서킷 브레이커 개방·반개방(Half-Open) 전환, 폴백 응답을 검증한다. 임계치 도달 시 개방 및 폴백 정상 반환, 복구 후 자동 닫힘(Closed) 전환을 확인한다.
- **큐·동시성 테스트**: 기본 동시성 1에서 요청이 순차적으로(동시 실행 1개) 처리되는지, 동시성을 N으로 올리면 동시 실행 호출 수가 N을 넘지 않는지 검증한다. 기본 버퍼 크기 20에서 대기 요청이 최대 20건까지 수용되고, 버퍼가 가득 찬 상태의 추가 요청이 무한 대기 없이 명확한 에러(`DECISION_QUEUE_FULL` 등)로 거부되는지 확인한다. 동시성·버퍼 설정값 변경이 무중단으로 반영되는지도 검증한다.
- **섀도우 모드 테스트**: `shadowMode: true` 요청 시 보조 엔진 타임아웃·에러가 주 응답에 미치는 영향을 검증한다. 보조 엔진 장애 시 주 응답 지연 증가 5ms 이하 및 정상 결과 반환을 확인한다.
- **보안·로깅 테스트**: 로그 출력물에 인증 토큰과 지정 PII 필드가 평문 노출되는지 점검한다. 민감정보 평문 노출 0건, 모든 요청 로그에 `traceId`·`requestId` 포함을 확인한다.
- **선례**: 기존 `tests/test_openai_compatible_provider.py`, `tests/test_llm_gateway.py`, `tests/test_gateway_routing_and_slot.py`처럼 모의 transport와 contract 테스트로 프로바이더 어댑터를 검증하는 패턴을 따른다. `tests/test_tool_policy.py`의 정책·감사 테스트 패턴을 참고한다.

## Out of Scope

- MCP 데이터소스·통합 자체의 구현(Phase 4/5 미구현, 이슈 #60 등)과 MCP intake 지점에 필터를 실제로 연결하는 작업.
- MCP에서 LLM으로 들어가는 파이프라인의 구체 배선 및 필터 정책 적용 UI.
- 기존 AI Provider(llm/stt/tts/embedding/vision) 레지스트리·테이블의 확장이나 변경.
- 필터 판정 결과를 사용자에게 보여주는 UI(관리 화면 등).
- 실제 디시전 모델 엔진/외부 서비스와의 실비용·실연동 테스트(사용자 허용 범위에서만).
- 디시전 모델 자체의 학습·튜닝·프롬프트 설계.
- 위젯 렌더·structured content parts(ADR-015) 내부 로직 변경.

## Further Notes

- 요구사항 원문은 `docs/decision-model-provider-requirements.md`다. 이 스펙은 그 요구사항을 이 저장소의 도메인 어휘와 ADR 구조에 맞춰 정리한 것이다.
- 관련 ADR: ADR-003/012(AI Provider 경계·단일 슬롯), ADR-006(도구/보안 정책, 외부 데이터 불신), ADR-016(데이터소스별 독립 MCP), ADR-017(사용자 책임·즉시 사용). 새 결정은 ADR-022로 기록한다.
- 요구사항 문서의 예시 코드는 TypeScript 형태이나, 이 저장소의 백엔드는 Python(FastAPI/asyncio)이다. 인터페이스 계약은 Python Protocol/typing으로 구현한다.
- ADR-017에 따라 등록·설정 후 즉시 사용하며, 별도 운영 승인·재심사 대기 절차를 두지 않는다. 인증·스키마·리소스 범위·중복 실행 방지·상위 DENY 검증은 유지한다.
- 이 스펙과 ADR은 설계 문서이며 런타임 구현·검증 완료를 뜻하지 않는다.
