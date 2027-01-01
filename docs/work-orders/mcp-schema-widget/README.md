# MCP 스키마 검증과 중립 모델 위젯 매칭 작업 기록

- **스펙**: [MCP 스키마 검증과 중립 모델 위젯 매칭 스펙](../../specs/mcp-schema-widget-spec.md)
- **사용자 승인**: 2026-12-29 `@to-spec` 지시 후 "진행" 승인.
- **추적**: 요구사항 원문 → 스펙 Implementation Decisions → 아래 작업 → 검증 증거.

## 작업 목록

| ID | 크기 | 작업 | 선행 | 상태 |
| --- | --- | --- | --- | --- |
| T1 | S | JSON Schema 검증기(로컬 `$ref`, 크기·깊이·노드 상한)와 단위 테스트 | — | VERIFIED |
| T2 | S | `integration_tool` 스키마 컬럼·`widget_registry` 매칭 컬럼 모델/저장소/마이그레이션 | — | VERIFIED |
| T3 | S | MCPManager refresh: 스키마 저장·지문, 중립 위젯 생성 주기·1:1 매칭·정리 | T1, T2 | VERIFIED |
| T4 | S | ToolService/catalog/chat_tools: `inputSchema` 모델 노출·인수 검증·출력 검증·`ToolOutputInvalid` | T1, T2 | VERIFIED |
| T5 | S | 중립 위젯 생성 프롬프트 번들·호출기와 API 서버 생성기 연결 | T3 | VERIFIED |
| T6 | S | 검증된 도구 출력의 매칭 위젯 자동 렌더(채팅 도구 세션·WidgetEngine)와 프롬프트 갱신 | T4, T5 | VERIFIED |
| T7 | S | 테스트 fixture `inputSchema` 반영, seam별 신규 테스트, 마이그레이션·기준 스키마 갱신, 회귀 실행 | T1–T6, T9 | VERIFIED |
| T8 | S | FR-11/FR-06/AGENT_SPEC/DATA_MODEL/SECURITY/ADR·스펙 상태 정합화 | T7 | VERIFIED |
| T9 | S | `widget_enabled` 옵션·컬럼 제거, 등록·갱신 시 위젯 지원 자동 판단(API·UI·manager·seeding) | T3 | VERIFIED |

## 이슈 크기 판단 (SIZE-01~18)

- 모든 작업 T1~T9은 단일 목표·응집된 책임·명확한 제외 범위를 가지며 하나의 작업 세션에서 구현·검증 가능하다. `SIZE-01`~`SIZE-18` 모두 `PASS`(T5의 프롬프트 번들·호출기는 기존 중립 호출 선례를 따르고, T7은 기존 테스트 seam만 확장한다). `FAIL`·`UNKNOWN` 없음. M 이상 작업 없음.

## 요구사항 대응

| 사용자 지시 | 담당 작업 | 검증 |
| --- | --- | --- |
| 모델은 `inputSchema`를 이용해 call | T4 | `tests/test_mcp_schema_widgets.py`, `tests/test_chat_tool_loop.py` |
| `inputSchema`를 이용해 검증 | T1, T4 | `tests/test_tool_schema.py`, `tests/test_mcp_tool_bridge.py` |
| 등록·업데이트 시 `inputSchema`/`outputSchema` 저장 | T2, T3 | `tests/test_mcp_manager.py`, `tests/test_mcp_postgres.py`, `tests/test_migrations.py` |
| `outputSchema` 도구 출력 검증 | T4 | `tests/test_mcp_tool_bridge.py`, `tests/test_mcp_schema_widgets.py` |
| `outputSchema` 기반 중립 모델 위젯 템플릿·1:1 매칭·사용 | T3, T5, T6 | `tests/test_mcp_schema_widgets.py`, `tests/test_tool_widget_generation.py`, `tests/test_chat_tool_loop.py` |
| 위젯이 없으면 불신 데이터로 취급 | T4, T6 | `tests/test_chat_tool_loop.py`, `tests/test_mcp_schema_widgets.py` |
| 위젯 지원 옵션 제거·등록/업데이트 자동 판단 (2026-12-30 추가 지시) | T9 | `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_migrations.py`, 웹 연동 화면 테스트 |

## 검증 기록

- 구현·검증 완료 기록.
- 완료된 검증(실행):
  - `uv run --offline pytest -q` → 2654 passed, 10 skipped
  - `uv run --offline pytest -q tests/test_tool_schema.py tests/test_tool_widget_generation.py tests/test_mcp_schema_widgets.py` → 38 passed
  - `uv run --offline pytest -q tests/test_mcp_schema_widgets.py tests/test_tool_schema.py tests/test_tool_widget_generation.py tests/test_mcp_postgres.py tests/test_mcp_manager.py tests/test_mcp_api.py tests/test_mcp_widgets.py tests/test_mcp_tool_bridge.py tests/test_chat_tool_loop.py tests/test_chat_tool_boundaries.py tests/test_chat_widget_tool.py` → 149 passed
  - `uv run --offline pytest -q tests/test_migrations.py::test_mcp_schema_widget_migration_round_trips_and_drops_widget_flag` → 1 passed
  - `uv run --offline pytest -q tests/test_mcp_manager.py tests/test_mcp_api.py tests/test_mcp_widgets.py tests/test_mcp_tool_bridge.py tests/test_mcp_manager_transport.py tests/test_mcp_transports.py tests/test_mcp_postgres.py tests/test_mcp_end_to_end.py` → 118 passed (T9 반영 후)
  - `uv run --offline pytest -q tests/test_server_boot.py tests/test_chat_worker.py tests/test_chat_widget_tool.py tests/test_widget_engine.py tests/test_widget_persistence.py tests/test_source_worker.py tests/test_mcp_manager.py tests/test_mcp_api.py tests/test_mcp_widgets.py tests/test_mcp_tool_bridge.py tests/test_mcp_manager_transport.py tests/test_mcp_transports.py tests/test_mcp_end_to_end.py tests/test_chat_tool_loop.py` → 246 passed
  - `uv run --offline ruff check ...`(수정 Python 파일·신규 테스트) → All checks passed
  - `uv run --offline ty check ...`(수정 패키지·앱·신규 모듈) → All checks passed
  - `npm --prefix apps/web run test` → 380 passed
  - `npm --prefix apps/web run typecheck` → 통과
  - `npm --prefix apps/web run lint` → 통과
  - `npm --prefix apps/web run build` → 통과
  - `npm --prefix apps/web run test:e2e:integrations` → 1 passed (실제 서버 기반 브라우저 E2E)
  - 화면 증거: [연동 화면 자동 위젯 상태](integrations-widgets.png) — 실제 서버 기반 E2E 중 캡처(자동 판단 `위젯 1` 배지, 경로 문자열 마스킹)
  - 문서 상대 링크 점검: 변경 문서의 신규 누락 링크 0건(기존 `DATA_MODEL.md`의 `llm/stt/tts/embedding/vision/decision` 링크 1건은 이번 변경과 무관)
  - 문서 산문: `humanize-korean` quick-rules로 변경 한국어 문서를 수동 점검했다(기술 용어·식별자·의미 보존). 설치된 스킬에 정량 shim·게이트 스크립트가 없어 자동 점수·게이트는 실행하지 못했다.
- 미실행·한계: 실제 유료 LLM·실제 외부 MCP 연동 테스트, ARM64·컨테이너 검증은 실행하지 않았다. 전체 Python 테스트의 skipped 10건은 기존 환경 제외 항목이다.

## 코드리뷰 후속 수정 (2026-12-30)

- 브랜치·커밋 규칙: `develop`(b9e5b3e) 기반 기능 브랜치 `feat/mcp-schema-widget-matching`으로 연결하고, 커밋 메시지에 변경 이유와 `Model:` trailer를 추가했다.
- 중립 위젯 생성 감사: `MCPManager`가 `ToolAudit(namespace="widget")`를 생성하고 API 서버가 `PostgresToolStore.record`로 기록한다. 메타데이터에는 성공/실패 결과, 스키마 지문, 템플릿 해시, 선택적 토큰 사용량만 넣고 도구 설명·스키마·템플릿·출력 원문은 넣지 않는다.
- `tool_schema_invalid`: 잘못된 스키마로 거부된 도구 이름을 매니저가 추적해 직접 호출을 `tool_schema_invalid`로 거부한다. 스키마 없는 레거시 저장 도구도 매니저가 전송 전에 같은 코드로 거부하며, 모델 노출 목록에서는 제외한다. `pda-source` 같은 서버 신뢰 소스 도구는 자체 `SourceArguments`·`SourcePolicy`로 검증하므로 이 검사를 적용하지 않는다.
- 스키마 검증기: 지원 키워드 허용 목록을 두어 `dependencies`·`additionalItems`·미지원/알 수 없는 키워드를 fail closed로 거부한다.
- 엄격 JSON: 중립 위젯 생성 응답에서 markdown 코드 펜스 허용을 제거했다.
- 중립 호출 검증: 등록 Provider store와 라우터를 거쳐 단일 슬롯 경합(`LLMGatewayBusy`)과 중립 요청 메시지를 확인하는 테스트를 추가했다.
- API 계약 검증: 도구 응답의 `input_schema`/`output_schema`, 위젯 응답의 `origin`/`tool_name`/`schema_fingerprint`를 API 테스트에서 확인한다.
- 중복 제거·명명: 출력 검증 래퍼를 `validated_tool_output`으로 통합하고 `mcp_payload`를 `mcp_arguments`로 이름을 바꿨다.
- 후속 검증(실행): `uv run --offline pytest -q` → 2654 passed, 10 skipped(18분 4초). 관련 표적 테스트 217 passed·2 skipped, `tests/test_source_worker.py`·`tests/test_source_api.py`·`tests/test_mcp_schema_widgets.py` 포함 17 passed. `ruff check`·`ty check`(수정 패키지·앱) 통과. 웹 `npm --prefix apps/web run test` 380 passed, `typecheck`·`lint` 통과, 실제 서버 기반 E2E `npm --prefix apps/web run test:e2e:integrations` 1 passed.
- 후속 미검증·한계: 실제 유료 LLM·실제 외부 MCP 연동 테스트와 ARM64·컨테이너 검증은 실행하지 않았다. `humanize-korean` 스킬 설치에 정량 shim·게이트 스크립트가 없어 quick-rules 수동 점검만 수행했다.

## origin/develop 병합 (2026-12-30)

- 사용자 지시로 `origin/develop`(`8538a50`, PR #430 위젯 중복 방지·응답 로그 보강 포함)을 기능 브랜치에 병합하고 충돌을 해소했다.
- 번호 충돌 해소: `develop`의 ADR-039(MCP HTTP endpoint allowlist 제거)·ADR-040(Preflight Request)·ADR-041(FileStorageProvider)과 겹쳐 이 작업의 결정을 **ADR-042**, 사용자 스토리를 **US-20**으로 재번호했다. 기존 `docs/adrs/ADR-039.md`와 `docs/user_story/US-17.md`는 `develop` 내용을 유지했고, 인덱스·FR-06·FR-11·IA·SECURITY·ADR-015/016·DATA_MODEL·AGENT_SPEC·ROADMAP의 참조를 갱신했다.
- `develop`이 제거한 `MCPManager.http_allowlist` 인자에 맞춰 신규 테스트를 조정했다. IA의 Integrations 화면 서술은 자동 판단된 위젯 지원과 `widget_enabled` 제거에 맞게 정리했다.
- 병합 후 표적 검증: `uv run --offline pytest -q`(MCP 스키마·위젯·API·Postgres·브리지·채팅 루프·소스 도구 관련 11개 파일) → 147 passed. PR #430 변경과의 병합 미리보기 충돌 없음. 열린 `develop` 대상 PR 없음.

## 후속 변경 (2027-01-01·2027-01-02 사용자 지시)

위 "코드리뷰 후속 수정 (2026-12-30)"의 스키마 검증기 서술(63–64행)은 [MCP 스키마 소비와 사용자 MCP 결과 전달 스펙](../../specs/mcp-schema-consume-result-delivery-spec.md)으로 대체됐다(2027-01-01 사용자 지시, PR #587). 스키마 문서 검사·거부를 제거하고 `resource_id` 예약 속성 충돌 도구와 스키마 없는 레거시 행만 `tool_schema_invalid`로 거부하며, 스키마 없는 레거시 행은 다음 refresh 전까지 모델에 노출하지 않는다. 이 문서는 당시 작업 기록으로 원문을 보존한다.
