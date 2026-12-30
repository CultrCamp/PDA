# MCP HTTP 사설·루프백 주소 허용 작업 기록

- **스펙**: [MCP HTTP 사설·루프백 주소 허용 스펙](../../mcp-private-network-trust-spec.md)
- **사용자 승인**: 2026-12-30 `@to-spec` 지시로 설계 문서를 작성하고, 같은 날 "이 브랜치에서 구현 진행한다." 지시로 구현을 승인했다.
- **추적**: 요구사항 원문 → 스펙 Implementation Decisions → 아래 작업 → 검증 증거.

## 작업 목록

| ID | 크기 | 작업 | 선행 | 상태 |
| --- | --- | --- | --- | --- |
| T1 | S | MCP HTTP transport·OAuth2 토큰 요청의 목적지 검증을 `validate_mcp_destination`으로 통합하고 `allow_private_network` 옵션 제거 | — | VERIFIED |
| T2 | S | `MCPManager`·`build_transport`·API 서버 배선에서 `allow_private_network` 의존 제거(Decision Provider·Provider 설정은 유지) | T1 | VERIFIED |
| T3 | S | 기존 transport·manager·API·서버 배선 seam 테스트를 새 정책으로 갱신하고 사설·루프백 허용·metadata/link-local 차단·HTTPS 유지 회귀 추가 | T1, T2 | VERIFIED |
| T4 | S | README-KR·ADR-043·스펙·US-21·ROADMAP 정합화와 검증 기록 | T3 | VERIFIED |

## 이슈 크기 판단 (SIZE-01~18)

- 작업 T1~T4는 하나의 목표(사설·루프백 MCP 목적지 신뢰)와 명확한 제외 범위를 가지며 기존 테스트 seam만 확장한다. `SIZE-01`~`SIZE-18` 모두 `PASS`이고 `FAIL`·`UNKNOWN`은 없다. 모두 XS 또는 S 크기이며 GitHub 이슈는 `to-spec` 규칙에 따라 생성하지 않았다.

## 요구사항 대응

| 사용자 지시 | 담당 작업 | 검증 |
| --- | --- | --- |
| 사설·루프백 허용, `allow_private_network` 설정 의존 제거 | T1, T2 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_providers_api.py` |
| HTTPS·TLS 인증서 검증·리다이렉트 금지·DNS pinning 유지 | T1, T3 | `tests/test_mcp_transports.py`의 HTTPS 거부·pinning·redirect/env 옵션 테스트 |
| metadata·link-local 차단 유지 | T1, T3 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| 코드·테스트 변경 필요 | T1~T3 | 아래 검증 기록 |
| SRS/ADR/SECURITY/IA 문서 갱신 | T4, 선행 `@to-spec` 커밋 | FR-11, ADR-030/039/043, SECURITY, IA, DEPLOYMENT, README/README-KR, US-17/21 |

## 영향 범위 및 위험 분석

- 직접 변경: `packages/mcp/src/pda_mcp/transports.py`, `oauth.py`, `manager.py`, `apps/api/src/pda_api/server.py`.
- 보안 정책: 소유자가 입력한 MCP HTTP endpoint·OAuth2 토큰 URL에 한해 사설·루프백·CGNAT 목적지를 허용한다. HTTPS는 helper에서 먼저 강제하고, `SafeDestinationValidator`의 metadata·link-local·unspecified·multicast·reserved·Teredo 차단과 DNS pinning은 그대로 사용한다.
- 설정·DB: `server.allow_private_network` 스키마와 Decision Provider·Provider 설정 전달은 유지한다. DB 스키마·마이그레이션·설치 YAML 변경은 없다.
- 회귀 위험: 기존 MCP HTTPS 거부, OAuth2 토큰 흐름, STDIO command/cwd allowlist, 위젯/도구 발견, 서버 배선의 Provider 설정. 관련 테스트를 모두 실행했다.
- 롤백: 코드·문서 되돌리기로 가능하며 데이터 변환은 없다. 되돌리면 사설·루프백 MCP 주소가 다시 `endpoint_not_allowed`로 차단된다.

## 검증 기록

- 완료된 검증(실행):
  - `uv run --offline pytest -q tests/test_mcp_transports.py tests/test_mcp_manager.py tests/test_mcp_api.py tests/test_providers_api.py tests/test_mcp_manager_transport.py tests/test_mcp_end_to_end.py` → 149 passed
  - `uv run --offline pytest -q tests/test_mcp_transports.py tests/test_mcp_manager.py tests/test_mcp_api.py tests/test_mcp_manager_transport.py tests/test_mcp_end_to_end.py tests/test_mcp_schema_widgets.py tests/test_mcp_widgets.py tests/test_mcp_postgres.py tests/test_mcp_tool_bridge.py tests/test_bundled_clock_mcp.py tests/test_bundled_schedule_mcp.py tests/test_bundled_seeding.py tests/test_source_stdio.py tests/test_source_api.py tests/test_source_worker.py tests/test_providers_api.py` → 227 passed, 2 skipped
  - `uv run --offline ruff check packages/mcp/src/pda_mcp/transports.py packages/mcp/src/pda_mcp/oauth.py packages/mcp/src/pda_mcp/manager.py apps/api/src/pda_api/server.py tests/test_mcp_transports.py tests/test_mcp_manager.py tests/test_mcp_api.py tests/test_providers_api.py` → All checks passed
  - `uv run --offline ty check packages/mcp/src/pda_mcp apps/api/src/pda_api/server.py` → All checks passed
  - `npm --prefix apps/web run test` → 382 passed
  - `npm --prefix apps/web run typecheck` → 통과
  - `npm --prefix apps/web run lint` → 통과
  - `npm --prefix apps/web run test:e2e:integrations` → 1 passed (실제 서버 기반 브라우저 E2E)
  - OpenGrep 인라인 스캔(변경 보안 경계): `opengrep scan -e 'validator.validate_url($URL, allow_private_network=True)' -l python packages/mcp/src/pda_mcp` → 1 finding(`transports.py`의 의도된 단일 helper 지점), `opengrep scan -e 'follow_redirects=True' -l python packages/mcp/src/pda_mcp` → no findings, `opengrep scan -e 'verify=False' -l python packages/mcp/src/pda_mcp` → no findings. helper가 HTTPS를 먼저 강제하고 metadata/link-local 등 차단은 validator에 위임하는 것을 코드로 확인했다.
- 미실행·한계:
  - 실제 사설 LAN MCP 서버·사설 OAuth2 IdP·실제 TLS 인증서 대상 네트워크 검증은 실행하지 않았다(합성 전송·mock resolver 검증만 수행).
  - 전체 Python 테스트 스위트(`uv run --offline pytest -q`)는 실행하지 않았고 MCP·Provider·소스 관련 16개 파일을 표적으로 실행했다.
  - `ty check`를 테스트 파일까지 확장하면 기존 기준선의 진단(`widget_enabled`, `revalidate`, `recording_client` 등)이 남아 있다. 이번 변경으로 생긴 진단은 정리했고 프로덕션 패키지·서버 파일은 통과한다.
  - ARM64·컨테이너 검증과 실제 유료 LLM·외부 MCP 연동 테스트는 실행하지 않았다.
