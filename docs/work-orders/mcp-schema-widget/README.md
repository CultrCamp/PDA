# MCP 스키마 검증과 중립 모델 위젯 매칭 작업 기록

- **스펙**: [MCP 스키마 검증과 중립 모델 위젯 매칭 스펙](../../mcp-schema-widget-spec.md)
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
  - `uv run --offline pytest -q` → 2648 passed, 10 skipped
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
  - 문서 상대 링크 점검: 변경 문서의 신규 누락 링크 0건(기존 `DATA_MODEL.md`의 `llm/stt/tts/embedding/vision/decision` 링크 1건은 이번 변경과 무관)
- 미실행·한계: 실제 유료 LLM·실제 외부 MCP 연동 테스트, ARM64/컨테이너 검증은 실행하지 않았다. 전체 Python 테스트의 skipped 10건은 기존 환경 제외 항목이다.
