# MCP OAuth2 콜백 리디렉트 처리 작업 기록

- **스펙**: [MCP OAuth2 콜백 리디렉트 처리 스펙](../../specs/mcp-oauth-callback-redirect-spec.md)
- **대응 요구사항·결정**: [FR-11](../../srs/FR-11.md), [ADR-030](../../adrs/ADR-030.md) 추가 승인, [US-22](../../user_story/US-22.md)
- **사용자 승인**: 2027-01-02 "MCP Oauth 인증 redirect 어떻게 잡아야해" 질문과 "? 씨발 Oauth callback이 인증을 해야 접근 가능하다고?" 확인 뒤 "코드 수정하고 @to-spec 문서 수정해" 지시로 구현과 문서 갱신을 승인했다.
- **추적**: 요구사항 원문 → 스펙 Implementation Decisions → 아래 작업 → 검증 증거.

## 작업 목록

| ID | 크기 | 작업 | 선행 | 상태 |
| --- | --- | --- | --- | --- |
| T1 | S | OAuth2 콜백을 owner 세션 경계 밖 공개 라우트로 바꾸고 pending state의 owner·통합으로 완료 | — | VERIFIED |
| T2 | S | 인증 시작 redirect URI를 설정 origin으로 고정하고 API·manager 테스트 갱신·추가 | T1 | VERIFIED |
| T3 | S | FR-11·ADR-030·SECURITY·US-22·스펙·목록·ROADMAP·SRS 정합화와 작업 기록 | T2 | VERIFIED |

## 이슈 크기 판단 (SIZE-01~18)

- T1~T3은 하나의 목표(외부 IdP 리디렉트를 받는 MCP OAuth2 콜백)와 명확한 제외 범위를 가지며 기존 API·manager 테스트 seam만 확장한다. `SIZE-01`~`SIZE-18` 모두 `PASS`이고 `FAIL`·`UNKNOWN`은 없다. 모두 XS 또는 S 크기이며 GitHub 이슈는 `to-spec` 규칙에 따라 생성하지 않았다.

## 요구사항 대응

| 사용자 지시·요구사항 | 담당 작업 | 검증 |
| --- | --- | --- |
| 외부 IdP 콜백이 owner 세션 없이 처리 | T1 | `tests/test_mcp_api.py`의 `test_oauth2_callback_completes_cross_site_redirect_without_owner_session` |
| 잘못·재사용·만료 state와 `error` 콜백 거부, 토큰 요청 없음 | T1 | 같은 테스트, `tests/test_mcp_manager.py` OAuth2 테스트 |
| PKCE·`resource`·`iss`·HTTPS/SSRF 검증 유지 | T1 | `tests/test_mcp_manager.py` |
| redirect URI가 설정 origin·CIMD 문서와 일치 | T2 | `tests/test_mcp_api.py`의 `test_oauth_authorize_redirect_uri_uses_configured_origin_and_matches_cimd` |
| 결과를 고정 same-origin 설정 경로로 리디렉트, 토큰 비노출 | T1 | `tests/test_mcp_api.py` 리디렉트 위치 단언 |
| SRS/ADR/SECURITY/US/스펙 문서 갱신 | T3 | 아래 문서 검증 |

## 영향 범위 및 위험 분석

- 직접 변경: `apps/api/src/pda_api/integrations.py`(콜백 라우트·인증 시작 redirect URI), `packages/mcp/src/pda_mcp/manager.py`(`complete_oauth` 시그니처·owner 결정).
- 인증·보안 정책: 콜백 라우트 하나만 공개로 전환한다. owner는 서버 보관 단일 사용 state의 `owner_id`로 정하고 PKCE verifier·issuer·TTL 검증을 유지한다. 다른 라우트의 owner 세션·CSRF·step-up·`Sec-Fetch-Site` 경계는 바꾸지 않는다.
- API 인터페이스: 콜백 쿼리 계약(`code`·`state`·`error`·`iss`)과 응답 리디렉트 형식은 같다. MCP 관리자 내부 완료 메서드에서 owner ID 인자를 제거했다.
- 설정·DB: 설정·DB 스키마·마이그레이션·프론트엔드 변경은 없다.
- 회귀 위험: OAuth2 Authorization Code 시작·완료·refresh, 같은 출처 콜백 오류 처리, 인증 경계. 관련 테스트를 실행했다.
- 롤백: 코드·문서 되돌리기로 가능하며 데이터 변환은 없다. 되돌리면 외부 IdP 콜백이 다시 인증 경계에 막힌다.

## 검증 기록

- 완료된 검증(실행):
  - `uv run --locked pytest -q tests/test_mcp_api.py tests/test_mcp_manager.py` → 77 passed
  - `uv run --locked pytest -q tests/test_mcp_oauth_discovery.py tests/test_mcp_transports.py tests/test_mcp_manager_transport.py tests/test_mcp_end_to_end.py tests/test_mcp_protocol.py tests/test_mcp_stdio.py tests/test_mcp_tool_bridge.py tests/test_mcp_audit.py tests/test_mcp_mail_policy.py` → 257 passed
  - `uv run --locked pytest -q tests/test_mcp*.py` → 420 passed, 4 errors(PGlite 환경: `npm ci --prefix tests` 미실행으로 `tests/conftest.py`에서 실패, 변경 무관)
  - `uv run --locked pytest -q tests/test_auth_stepup_and_recovery.py` → 7 passed, 1 error(PGlite 환경)
  - `uv run --locked ruff check apps/api apps/worker packages tests deploy` → All checks passed
  - `uv run --locked ty check apps/api/src/pda_api/integrations.py packages/mcp/src/pda_mcp/manager.py tests/test_mcp_api.py tests/test_mcp_manager.py` → 12 diagnostics(모두 기존 줄, 변경 구간 진단 없음)
  - `uv run --locked ruff format --check`(변경 4개 파일) → 기존 기준선 여러 구간에서 미포맷 판정, 이번 변경 구간은 지적 없음
  - `opengrep scan --config auto --json apps/api/src/pda_api/integrations.py packages/mcp/src/pda_mcp/manager.py` → 342 rules, 0 findings
  - `opengrep scan -e 'RedirectResponse(url=$URL, status_code=303)' -l python apps/api/src/pda_api/integrations.py` → 4 findings 모두 고정 `target` 경로와 고정 쿼리·인코딩된 내부 오류 코드임을 확인
  - 문서 검증: 변경한 Markdown의 상대 링크 누락 0건, `docs/adrs/ADR-*.md` 51개와 `docs/user_story/US-*.md` 32개가 각 목록 행 수와 일치함을 확인했다.
- 미실행·한계:
  - 실제 외부 IdP·MCP 서버 대상 브라우저 인증 흐름은 실행하지 않았다(합성 OAuth transport와 익명 TestClient 검증만 수행).
  - 브라우저 E2E와 웹 단위 테스트는 실행하지 않았다(`apps/web/node_modules` 없음, UI 변경 없음).
  - PGlite 기반 테스트 5건은 `tests/node_modules` 부재로 실행하지 못했다.
  - 멀티 워커·재시작 환경의 pending state 공유는 범위 밖이며 검증하지 않았다.

## 다음 과제

- 실제 개발 서버(`python -m pda_api.server`)에서 외부 IdP를 쓰는 MCP HTTP 통합으로 인증 시작→콜백→도구 재발견 흐름을 확인한다(사용자 허용 범위에서).
- 브라우저 E2E에서 콜백 리디렉트를 검증할 합성 IdP 하네스가 필요하면 별도 스펙으로 다룬다.
- 통합 전 전체 Python 테스트 스위트와 PGlite 테스트(`npm ci --prefix tests`)를 실행한다.
