# MCP 2026-07-28 표준 프로토콜 구현 작업 기록

- **스펙**: [MCP 2026-07-28 표준 프로토콜 구현 스펙](../../specs/mcp-protocol-standard-spec.md)
- **대응 요구사항·결정**: [FR-11](../../srs/FR-11.md), [ADR-044](../../adrs/ADR-044.md), [US-24](../../user_story/US-24.md)
- **이슈**: #437 (#438~#447)
- **사용자 승인**: 2026-12-30 `@to-spec` 지시로 스펙을 작성하고, 같은 날 구현·검증을 승인했다.
- **추적**: 요구사항 원문 → 스펙 Implementation Decisions → 아래 작업 → 검증 증거.

## 작업 목록

| ID | 크기 | 작업 | 선행 | 상태 |
| --- | --- | --- | --- | --- |
| T1 | S | JSON-RPC 2.0 봉투, 요청별 `_meta`, HTTP 헤더, `resultType`, `server/discover`, 레거시 폴백, 페이지네이션·캐싱 프로토콜 계층 구현(`protocol.py`) | — | VERIFIED |
| T2 | S | 영속 STDIO 줄 구분 JSON-RPC 전송, `notifications/cancelled`, 종료·재시작, 격리 환경·allowlist·크기 상한 유지(`stdio.py`) | T1 | VERIFIED |
| T3 | S | Streamable HTTP·STDIO 듀얼 에라 클라이언트, JSON/SSE 응답, `structuredContent`·`isError`·`input_required` 비재시도(`transports.py`) | T1, T2 | VERIFIED |
| T4 | S | 관리자·레지스트리·카탈로그·보안 도구·specialist 도구·워커 배선 정합화(`manager.py`, `registry.py`, `catalog.py`, `pda_security/tools.py`, `pda_security/service.py`, `specialist/tools.py`, `sources.py`) | T3 | VERIFIED |
| T5 | S | 번들·소스 MCP 서버의 표준 요청 검증·응답과 영속 STDIO 루프(`bundled/server.py`, `bundled/__main__.py`, `bundled/http.py`, `sources/__main__.py`) | T1 | VERIFIED |
| T6 | S | 기존 전송·관리자·API·번들·소스·메일 테스트 seam 확장과 프로토콜·STDIO 신규 테스트 추가 | T1~T5 | VERIFIED |
| T7 | S | FastMCP 4.2.11 기반 `pda-mail-mcp`의 STDIO·Streamable HTTP 최신/레거시 상호운용 확인(`packages/mail-mcp` 코드 변경 없음) | T3, T6 | VERIFIED |
| T8 | S | 스펙 상태·ROADMAP·작업 기록 갱신(#447) | T1~T7 | VERIFIED |

## 이슈 크기 판단 (SIZE-01~18)

- 작업 T1~T8은 단일 목표(MCP 2026-07-28 표준 구현과 레거시 호환)와 명확한 제외 범위를 가지며 기존 테스트 seam만 확장한다. `SIZE-01`~`SIZE-18` 모두 `PASS`이고 `FAIL`·`UNKNOWN`은 없다. 모두 XS 또는 S 크기다.

## 요구사항 대응

| 사용자 지시·요구사항 | 담당 작업 | 검증 |
| --- | --- | --- |
| JSON-RPC 2.0 봉투·요청별 `_meta`·헤더·`resultType`·`server/discover` | T1, T3 | `tests/test_mcp_protocol.py`, `tests/test_mcp_transports.py`, `tests/test_mcp_manager_transport.py` |
| Streamable HTTP JSON/SSE·페이지네이션·캐싱·레거시 `initialize` 폴백 | T1, T3 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager_transport.py` |
| STDIO 줄 구분 프레이밍·요청 상관·취소·종료·재시작 | T2, T3 | `tests/test_mcp_stdio.py`, `tests/test_mcp_transports.py`, `tests/test_source_stdio.py` |
| `content`·`structuredContent`·`isError`·`input_required` 비재시도 | T1, T3, T4 | `tests/test_mcp_tool_bridge.py`, `tests/test_mcp_schema_widgets.py`, `tests/test_mcp_manager.py` |
| 번들·소스 서버 최신 요청 검증·`202`·`405`·`400`/`-32020`/`-32022`·`404`/`-32601`·레거시 호환 | T5 | `tests/test_bundled_clock_mcp.py`, `tests/test_bundled_calendar_mcp.py`, `tests/test_bundled_schedule_mcp.py`, `tests/test_source_stdio.py` |
| 메일 MCP FastMCP 4.2.11 상호운용 | T7 | `tests/test_mail_mcp_transport.py` |
| FR-11, ADR-044, US-24, #437 (#438~#447) | T1~T8 | 아래 검증 기록 |

## 변경 파일 요약

- `packages/mcp/src/pda_mcp/protocol.py`(신규): JSON-RPC 2.0 봉투, 요청별 `_meta`, 헤더·Base64 센티널 인코딩, `resultType`·`server/discover`·오류 코드 처리.
- `packages/mcp/src/pda_mcp/stdio.py`(신규): 영속 STDIO 자식 프로세스, 줄 구분 JSON-RPC, 요청 `id` 상관, `notifications/cancelled`, 종료·재시작.
- `packages/mcp/src/pda_mcp/transports.py`: 듀얼 에라 Streamable HTTP·STDIO 클라이언트, JSON/SSE 응답 파서, 페이지네이션·캐싱, 레거시 `initialize` 폴백.
- `packages/mcp/src/pda_mcp/manager.py`: 도구 발견·페이지 수집·캐시, `widgets/list` 미지원 처리, `isError`·`input_required`·`outputSchema` 실패 구분, 자동 재시도 금지.
- `packages/mcp/src/pda_mcp/registry.py`, `catalog.py`: 도구 결과 계약의 `structuredContent` 보존과 비객체 구조화 결과 전달.
- `packages/security/src/pda_security/tools.py`, `service.py`: 도구 결과·정책 경로의 구조화 결과 전달 정합화.
- `packages/agent-runtime/src/pda_agent_runtime/specialist/tools.py`: specialist 도구 결과 전달 정합화.
- `packages/mcp/src/pda_mcp/bundled/server.py`, `bundled/__main__.py`, `bundled/http.py`: 번들 서버의 표준 요청 검증·응답, 영속 STDIO 루프, HTTP 상태·헤더 계약, 레거시 핸드셰이크 유지.
- `packages/mcp/src/pda_mcp/sources/__main__.py`: 소스 프로필 서버의 표준 요청 검증·응답과 영속 STDIO 루프.
- `apps/worker/src/pda_worker/sources.py`: 소스 프로세스 배선 갱신.
- 테스트 seam: `tests/test_mcp_protocol.py`·`tests/test_mcp_stdio.py` 신규, `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_manager_transport.py`, `tests/test_mcp_api.py`, `tests/test_mcp_schema_widgets.py`, `tests/test_mcp_tool_bridge.py`, `tests/test_bundled_clock_mcp.py`, `tests/test_bundled_calendar_mcp.py`, `tests/test_bundled_schedule_mcp.py`, `tests/test_source_stdio.py`, `tests/test_source_worker.py`, `tests/test_mail_mcp_transport.py` 확장.

## FastMCP 4.2.11 검증

- 2026-12-30 Context7로 FastMCP 4.2.11 공식 문서와 소스를 확인해 2026-07-28 modern era(`server/discover`, 요청별 `_meta`, MRTR)와 레거시 핸드셰이크 지원을 확인했다.
- 실제 `pda-mail-mcp` 프로세스로 STDIO·Streamable HTTP에서 최신·레거시 클라이언트 양쪽 상호운용을 `tests/test_mail_mcp_transport.py`에서 검증했다.
- `packages/mail-mcp` 코드 변경은 필요하지 않았다.

## 영향 범위 및 위험 분석

- 보안 경계: ADR-043의 HTTPS·TLS 인증서 검증·리다이렉트 금지·DNS pinning·metadata/link-local 차단과 STDIO allowlist·최소 환경·비밀값 write-only·응답 크기 상한을 유지했다.
- 호환: 최신 표준 서버는 `server/discover` 경로, 레거시 서버는 `initialize` 폴백 경로로 동작한다. `widgets/list` 미지원은 등록·도구 발견을 막지 않는다.
- 설정·DB: DB 스키마·Alembic 마이그레이션·설치 YAML 변경은 없다. 기존 연동·도구·위젯 데이터는 그대로 사용한다.
- 회귀 위험: 기존 MCP 인증(OAuth2 포함), 위젯·스키마 검증, 소스 워커, 메일 MCP 전송. 관련 테스트를 실행했다.

## 검증 기록

- 완료된 검증(실행):
  - `uv run --offline pytest -q`(MCP·번들·소스·메일·채팅·설치·마이그레이션 관련 28개 표적 테스트 스위트) → 578 passed, 3 skipped
  - `uv run --locked ruff check apps/api apps/worker packages tests deploy` → All checks passed
  - `uv run --offline ty check packages/mcp/src/pda_mcp packages/security/src/pda_security packages/agent-runtime/src/pda_agent_runtime/specialist/tools.py packages/mail-mcp/src/pda_mail_mcp apps/api/src/pda_api/server.py` → All checks passed
  - `npm --prefix apps/web run test` → 387 passed, 0 failed
  - `opengrep scan`(보안 관련 MCP 파일 4개, 규칙 342개) → 실제 취약점 0건. 소유자 전용 `0o700` `chmod` 경고 1건은 오탐으로 확인했다.
- 미실행·한계:
  - 실제 외부 MCP 서비스 대상 검증은 사용자 허용 범위에서만 수행하므로 이번 오프라인 검증에서 실행하지 않았다.
  - ARM64·컨테이너 콜드 설치 스모크는 실행하지 않았다.
  - `apps/web/e2e/integrations.spec.ts`의 Playwright 브라우저 E2E는 이번 오프라인 작업에서 실행하지 않았다.

## Migration/rollback

- DB 스키마·Alembic·YAML 설정 변경은 없다. 롤백은 코드 되돌리기만으로 가능하다.
- 되돌리면 클라이언트가 다시 비표준 메시지 형식을 보내 최신 표준 서버의 도구 발견·호출이 실패할 수 있고, 번들·소스 서버의 표준 요청 처리 변경도 함께 되돌려야 한다.

## 다음 과제

- 실제 서버를 띄운 환경에서 `apps/web/e2e/integrations.spec.ts` Playwright E2E를 실행한다.
- ARM64·컨테이너 콜드 설치 스모크를 실행한다.
- 사용자 허용 범위에서 실제 외부 MCP 서버(최신·레거시 양쪽) 대상 도구 발견·호출을 검증한다.
- 통합 전 전체 Python 테스트 스위트(`uv run --locked pytest -q`)를 실행한다.
