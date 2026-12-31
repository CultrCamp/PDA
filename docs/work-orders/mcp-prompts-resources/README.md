# MCP 프롬프트·리소스 관리와 모델 활용 작업 기록

- **스펙**: [MCP 프롬프트·리소스 관리와 모델 활용 스펙](../../specs/mcp-prompts-resources-spec.md)
- **대응 요구사항·결정**: [FR-06](../../srs/FR-06.md), [FR-11](../../srs/FR-11.md), [FR-16](../../srs/FR-16.md), [ADR-045](../../adrs/ADR-045.md), [US-25](../../user_story/US-25.md)
- **사용자 승인**: 2026-12-31 `@to-spec` 및 구현·커밋·코드리뷰 지시.
- **추적**: 사용자 요구사항 → 스펙 Implementation Decisions → 아래 작업 → 검증 증거.

## 작업 목록

| ID | 크기 | 작업 | 선행 | 상태 |
| --- | --- | --- | --- | --- |
| T1 | S | MCP 프롬프트·리소스·리소스 템플릿 모델, URI 템플릿 검증, 저장소 인터페이스 | — | VERIFIED |
| T2 | S | MCP 프로토콜 결과 파서(`prompts/get`, `resources/read`)와 크기·바이너리 제한 | T1 | VERIFIED |
| T3 | S | Streamable HTTP·STDIO 전송의 프롬프트·리소스 목록·조회·읽기, 페이지네이션·캐싱 | T2 | VERIFIED |
| T4 | S | MCP 관리자 발견·저장·미지원 허용·프롬프트 인수/리소스 URI 검증·스냅샷 재검증·모델 도구 카탈로그 | T1~T3 | VERIFIED |
| T5 | S | PostgreSQL 스키마·저장소·`0044_mcp_prompts_resources` 마이그레이션과 기준 스키마 갱신 | T1 | VERIFIED |
| T6 | S | 연동 API·관리 화면 프롬프트·리소스 패널과 기존 도구·위젯 회귀 | T4, T5 | VERIFIED |
| T7 | XS | 스펙·ADR·SRS·US·DATA_MODEL·IA·SECURITY·AGENT_SPEC·ROADMAP 문서 동기화 | T1~T6 | VERIFIED |

## 이슈 크기 판단 (SIZE-01~18)

- T1~T7은 단일 목표(MCP 프롬프트·리소스 관리와 모델 활용)와 명확한 제외 범위를 가지며 기존 테스트 seam을 확장한다. `SIZE-01`~`SIZE-18` 모두 `PASS`이고 `FAIL`·`UNKNOWN`은 없다. 모두 XS 또는 S 크기다.
- M 크기로 묶지 않은 이유: 프로토콜·전송, 관리자·도구, 저장소·마이그레이션, API·UI, 문서를 각각 독립 검증 가능한 단위로 나눠 변경 범위와 회귀 위험을 관리했다.

## 요구사항 대응

| 사용자 지시·요구사항 | 담당 작업 | 검증 |
| --- | --- | --- |
| MCP `prompts/list`·`resources/list`·`resources/templates/list` 발견·저장 | T1, T4, T5 | `tests/test_mcp_manager.py`, `tests/test_mcp_postgres.py`, `tests/test_mcp_api.py` |
| `prompts/get`·`resources/read` 결과 검증·크기 제한·바이너리 생략 | T2, T3 | `tests/test_mcp_protocol.py`, `tests/test_mcp_transports.py`, `tests/test_mcp_stdio.py` |
| 모델 도구 `<scope>.prompt.get`·`<scope>.resource.read`와 정책·감사·스냅샷 재검증 | T4 | `tests/test_mcp_manager.py` |
| 프롬프트·리소스 API·화면·새로고침 | T6 | `tests/test_mcp_api.py`, `apps/web/tests/integration-card.test.ts`, `apps/web/tests/integrations.test.ts` |
| DB 스키마·마이그레이션·롤백 | T5 | `tests/test_migrations.py`, `tests/test_mcp_postgres.py` |
| 기존 도구·위젯·연동 회귀 | T3~T6 | `tests/test_mcp_schema_widgets.py`, `tests/test_mcp_tool_bridge.py`, `tests/test_chat_tool_loop.py`, `tests/test_chat_tool_boundaries.py`, `tests/test_chat_worker.py`, `tests/test_specialist_worker.py` |
| FR-11/FR-06/FR-16, ADR-045, US-25, 문서 동기화 | T7 | 문서 링크·목록 대조 및 최종 diff 검토 |

## 변경 파일 요약

- `packages/mcp/src/pda_mcp/model.py`: `PromptArgument`, `IntegrationPrompt`, `IntegrationResource`, `IntegrationResourceTemplate`, URI 템플릿 검증·매칭, 저장소 인터페이스 확장.
- `packages/mcp/src/pda_mcp/protocol.py`: `MCPPromptResult`, `MCPResourceResult`, `prompts/get`·`resources/read` 결과 파서와 크기·바이너리 제한.
- `packages/mcp/src/pda_mcp/transports.py`: HTTP·Mock 전송의 프롬프트·리소스·템플릿 목록·조회·읽기와 페이지네이션·캐싱.
- `packages/mcp/src/pda_mcp/stdio.py`: STDIO 전송의 같은 프롬프트·리소스 메서드.
- `packages/mcp/src/pda_mcp/manager.py`: 발견·저장·미지원 허용·목록/스냅샷 API·프롬프트 인수/리소스 URI 검증·스냅샷 재검증·전송 호출.
- `packages/mcp/src/pda_mcp/catalog.py`: 활성 연동별 `<scope>.prompt.get`·`<scope>.resource.read` 읽기 전용 도구와 재검증·설명 요약.
- `packages/mcp/src/pda_mcp/store.py`, `packages/persistence/src/pda_persistence/integrations.py`, `packages/persistence/src/pda_persistence/schema.py`: 인메모리·PostgreSQL 저장과 새 테이블.
- `migrations/versions/0044_mcp_prompts_resources.py`: 새 테이블 생성·downgrade 삭제.
- `apps/api/src/pda_api/integrations.py`, `apps/api/src/pda_api/server.py`: 프롬프트·리소스 API와 결과 allowlist 키.
- `apps/web/src/integrations.ts`, `apps/web/src/useIntegrationResource.ts`, `apps/web/src/IntegrationCard.tsx`: 타입·훅·프롬프트/리소스 패널·개수 배지·새로고침.
- 테스트: `tests/test_mcp_protocol.py`, `tests/test_mcp_transports.py`, `tests/test_mcp_stdio.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_mcp_postgres.py`, `tests/test_migrations.py`, `tests/fixtures/sql_baseline_schema.json`, `apps/web/tests/integration-card.test.ts`.
- 문서: `docs/specs/mcp-prompts-resources-spec.md`, `docs/adrs/ADR-045.md`, `docs/adrs/README.md`, `docs/adrs/ADR-044.md`, `docs/specs/mcp-protocol-standard-spec.md`, `docs/srs/FR-06.md`, `docs/srs/FR-11.md`, `docs/srs/README.md`, `docs/user_story/US-25.md`, `docs/user_story/README.md`, `docs/DATA_MODEL.md`, `docs/IA.md`, `docs/SECURITY.md`, `docs/specs/AGENT_SPEC.md`, `docs/ROADMAP.md`.

## 영향 범위 및 위험 분석

- 보안 경계: 프롬프트·리소스 결과는 불신 데이터로 검증·크기 제한하고 이미지·오디오·blob은 모델에 전달하지 않는다. 저장된 활성 프롬프트 이름·문자열 인수, 저장된 활성 리소스 URI·템플릿 일치 URI만 허용하며 호출 전후 연동·스냅샷을 재검증한다. ADR-043의 HTTPS·TLS·SSRF·DNS pinning, STDIO allowlist·비밀값, 응답 크기·timeout·동시성 제한을 유지한다.
- 호환: `prompts/*`·`resources/*`를 지원하지 않는 서버는 빈 목록으로 처리한다. 기존 MCP 도구·위젯·연동 화면 계약은 유지한다.
- 설정·DB: `0044_mcp_prompts_resources`가 테이블 3개를 추가한다. 기존 데이터 변환은 없다.
- 회귀 위험: MCP 전송·관리자·카탈로그·채팅 도구 세션·마이그레이션·웹 연동 화면. 관련 표적 테스트를 실행했다.

## 검증 기록

- 완료된 검증(실행):
  - `uv run --locked pytest -q tests/test_mcp_protocol.py tests/test_mcp_transports.py tests/test_mcp_stdio.py tests/test_mcp_manager.py tests/test_mcp_api.py` → 272 passed
  - `uv run --locked pytest -q tests/test_mcp_postgres.py tests/test_migrations.py tests/test_mcp_schema_widgets.py tests/test_mcp_tool_bridge.py tests/test_chat_tool_loop.py tests/test_chat_tool_boundaries.py tests/test_mcp_end_to_end.py` → 106 passed
  - `uv run --locked pytest -q tests/test_chat_worker.py tests/test_specialist_worker.py tests/test_specialist_executor.py tests/test_role_tool_bridge.py tests/test_proactive_worker.py tests/test_source_worker.py tests/test_chat_widget_tool.py tests/test_widget_persistence.py` → 156 passed
  - `npm --prefix apps/web run test` → 400 passed
  - `npm --prefix apps/web run typecheck` → 통과
  - `npm --prefix apps/web run lint` → 경고 3건(기존 `ChatComposer.tsx`·`App.tsx` 미사용 변수), 오류 0건
  - `uv run --locked ty check packages/mcp/src/pda_mcp packages/persistence/src/pda_persistence/integrations.py apps/api/src/pda_api/integrations.py apps/api/src/pda_api/server.py` → 통과
  - `uv run --locked ruff check apps/api apps/worker packages tests deploy` → 통과
  - `uv run --locked pytest -q tests/test_mcp_postgres.py tests/test_migrations.py::test_mcp_prompts_resources_migration_creates_and_drops_tables tests/test_migrations.py::test_alembic_schema_matches_legacy_sql_baseline` → 5 passed
  - 전체 Python 테스트 스위트(`uv run --locked pytest -q`)는 실행 시간 한도로 완료하지 못했다. 표적 스위트로 검증했다.
- 미실행·한계:
  - 실제 외부 MCP 서버 대상 프롬프트·리소스 조회는 사용자 허용 범위에서만 수행하므로 이번 오프라인 검증에서 실행하지 않았다.
  - ARM64·컨테이너 콜드 설치 스모크는 실행하지 않았다.
  - 브라우저 E2E는 이번 작업에서 실행하지 않았다.
  - 저장소 전체 `ty check`는 기존 테스트 기준선 진단이 있어 변경 프로덕션 파일만 확인했다.

## Migration/rollback

- `0044_mcp_prompts_resources` upgrade가 `integration_prompt`, `integration_resource`, `integration_resource_template`을 생성한다. downgrade는 세 테이블을 삭제한다.
- 기존 연동·도구·위젯 데이터는 변환하지 않는다. 롤백은 코드 되돌리기와 Alembic downgrade로 가능하다.

## 다음 과제

- 실제 서버를 띄운 환경에서 연동 화면의 프롬프트·리소스 패널과 브라우저 E2E를 확인한다.
- 사용자 허용 범위에서 실제 MCP 서버(`contained_ssh_mcp` 등) 대상 `resources/read`·`prompts/get`을 검증한다.
- ARM64·컨테이너 콜드 설치 스모크와 전체 Python 스위트를 최종 통합 전에 재실행한다.
