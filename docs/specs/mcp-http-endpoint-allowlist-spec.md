# MCP HTTP endpoint allowlist 제거 스펙

- **출처**: 2026-12-29 사용자 지시(`@to-spec`) — 서버에 추가되는 캐릭터팩·MCP·Provider 등은 별도 검증 대상이 아니며, 제품 운영은 종류를 불문하고 등록·설정·활성화 후 즉시 사용·테스트한다. MCP HTTP endpoint를 hostname allowlist로 거부하는 동작을 제거하고 STDIO command/cwd allowlist는 보안상 유지한다.
- **관련**: [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md), [ADR-030](../adrs/ADR-030.md), [ADR-031](../adrs/ADR-031.md), [ADR-039](../adrs/ADR-039.md), [US-17](../user_story/US-17.md)
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.
- **후속**: MCP HTTP endpoint·OAuth2 토큰 URL의 사설·루프백 주소 차단과 `server.allow_private_network` opt-in 부분은 [MCP HTTP 사설·루프백 주소 허용 스펙](mcp-private-network-trust-spec.md)과 [ADR-043](../adrs/ADR-043.md)로 대체했다(2026-12-30 사용자 지시). hostname allowlist 제거, HTTPS 요구, STDIO 샌드박스 유지 결정은 그대로다.

## Problem Statement

소유자가 `/settings/integrations`에서 공인 HTTPS MCP HTTP 서버(예: `https://<host>/mcp`)를 등록하면 서버는 `server.mcp_http_allowlist`에 host가 없다는 이유로 422 `endpoint_not_allowed`를 반환한다. `server.mcp_http_allowlist`는 기본값이 빈 목록이고, 바꾸려면 설치 설정 YAML을 직접 편집하고 서버를 재시작해야 하며 제품 안에 설정 경로가 없다.

단일 사용자 제품에서 소유자가 곧 관리자이고 사용자가 직접 등록·설정·활성화한 MCP는 즉시 사용·테스트할 수 있어야 한다는 ADR-017, FR-16, ADR-006, AGENTS.md의 운영 원칙과 충돌한다. 같은 호스트가 AI Provider endpoint로는 별도 hostname allowlist 없이 등록되는 것과도 비대칭이다. FR-11 8행의 "OAuth2 토큰 URL과 endpoint는 서버 allowlist를 통과해야 한다" 문장이 나머지 규범과 다른 예외 문장이다.

## Solution

MCP HTTP endpoint와 OAuth2 토큰 URL에 대한 서버 hostname allowlist 검사를 제거한다. 소유자가 등록한 공인 HTTPS endpoint는 별도 서버 설정 없이 저장·발견·활성화되어 즉시 사용할 수 있다.

HTTPS 요구와 SSRF 목적지 검증(loopback·사설·링크 로컬·메타데이터 주소 차단, `server.allow_private_network` 명시 허용 시 예외)은 유지한다. (MCP HTTP endpoint·OAuth2 토큰 URL의 사설·루프백 허용과 `server.allow_private_network` 의존 제거는 [ADR-043](../adrs/ADR-043.md) 후속 결정 참조.) STDIO의 `mcp_command_allowlist`·`mcp_cwd_allowlist`는 프로세스 샌드박스 경계이므로 그대로 유지한다.

## User Stories

사용자 스토리는 [US-17 — MCP HTTP endpoint allowlist 제거와 즉시 사용](../user_story/US-17.md)에 있다.

## Implementation Decisions

- **MCP transport 검증**: MCP HTTP 통합은 endpoint가 HTTPS이고 hostname이 있으면 host와 무관하게 등록·수정·연결할 수 있다. OAuth2 토큰 URL도 HTTPS 검증만 유지한다. STDIO command/cwd allowlist와 비-HTTP 종류의 기존 검증은 바꾸지 않는다.
- **SSRF 경계 유지**: 등록 후 도구 발견·호출과 OAuth2 토큰 요청은 기존 SSRF 목적지 검증을 거친다. 사설·루프백 주소는 `server.allow_private_network: true`를 명시한 경우에만 허용한다. (후속: MCP HTTP endpoint·OAuth2 토큰 URL은 [ADR-043](../adrs/ADR-043.md)에 따라 별도 설정 없이 사설·루프백 주소를 허용하고 metadata·link-local 차단을 유지한다.)
- **설정 스키마**: `server.mcp_http_allowlist`를 서버 설정 스키마에서 제거한다. 기존 설치 YAML에 남아 있는 이 키는 하위 호환을 위해 읽을 때 무시하고, 다음 저장 시 기록하지 않는다. `schema_version`은 1을 유지한다.
- **서버 구성**: 서버는 MCP 관리자에 HTTP allowlist를 전달하지 않는다. command/cwd allowlist, `allow_private_network`, transport factory의 SSRF validator 전달은 유지한다.
- **오류와 화면 문구**: `endpoint_not_allowed`는 HTTPS가 아닌 endpoint·OAuth2 토큰 URL에만 사용한다. 서버·화면 문구에서 "서버 설정을 확인" 안내를 제거하고 HTTPS 주소 확인으로 정리한다. 등록 후 발견 실패는 기존처럼 저장된 통합을 유지하고 안내한다.
- **문서 정합화**: FR-11, ADR-030, ADR-031, IA, SECURITY, README, auth-architecture의 MCP HTTP allowlist 서술을 갱신하고 결정을 ADR-039에 기록한다.

## Testing Decisions

- 좋은 테스트는 외부에서 관찰 가능한 동작을 확인한다. 내부 함수 이름이 아니라 "임의의 공인 HTTPS MCP endpoint가 allowlist 설정 없이 등록되는가", "HTTPS가 아닌 주소가 거부되는가", "SSRF 사설 주소 차단과 `allow_private_network` 동작이 유지되는가", "STDIO command/cwd allowlist가 유지되는가", "기존 YAML의 제거된 키가 무시되는가"를 본다.
- **Seam 1 — 통합 API 경계**: 기존 `/api/v1/integrations` API 테스트 seam을 그대로 쓴다. 임의 HTTPS endpoint·OAuth2 토큰 URL 등록 성공, HTTP endpoint·HTTP 토큰 URL 거부, STDIO command/cwd allowlist 거부 유지, 중복 label 충돌을 확인한다.
- **Seam 2 — MCP 관리자 단위 seam**: 기존 관리자 테스트 seam에서 임의 HTTPS host 등록·수정 성공, 비-HTTPS 거부, SSRF validator의 사설 주소 차단·`allow_private_network` 예외, command/cwd allowlist 유지, 비활성 전환 시 기존 통합 유지 동작을 확인한다.
- **Seam 3 — 설치 설정 로더**: 기존 설치 설정 테스트 seam에서 `server.mcp_http_allowlist`가 포함된 기존 YAML이 오류 없이 로드되고 다시 저장할 때 제거되는지 확인한다.
- **Seam 4 — 웹 단위·실서버 E2E**: 기존 웹 오류 매핑 테스트와 실제 서버 Playwright E2E를 갱신한다. HTTP 주소는 주소 오류를 표시하고, HTTPS 주소는 통합이 저장되며 발견 실패 시 저장 유지 안내를 표시하는지 확인한다.
- 새 테스트 seam을 만들지 않는다.

## Out of Scope

- STDIO `mcp_command_allowlist`·`mcp_cwd_allowlist` 제거 또는 완화.
- SSRF 목적지 검증과 `server.allow_private_network` 정책 변경. (MCP HTTP·OAuth2 토큰 URL의 사설·루프백 허용과 `server.allow_private_network` 의존 제거는 [ADR-043](../adrs/ADR-043.md) 후속 결정 참조.)
- MCP HTTP 인증 방식·write-only 비밀값 저장·OAuth2 흐름 변경.
- 연동 화면 레이아웃·인증 폼 재설계.
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2026-12-29 사용자 지시: 서버에 추가되는 캐릭터팩·MCP·Provider 등은 검증 대상이 아니며, 제품 운영은 종류를 불문하고 등록·설정·활성화 후 즉시 사용·테스트한다. MCP도 포함된다. STDIO command/cwd allowlist는 보안상 유지한다.
- FR-11 8행의 allowlist 문장은 2026-12-25 MCP 연동 화면 구현 커밋에서 추가된 예외 문장으로, 2026-12-25 23:14에 갱신된 FR-16·AGENTS.md의 즉시 사용 원칙과 편집 시간 기준으로 충돌한다. 결정은 ADR-039에 기록했다.
- 로컬 문서를 정본으로 하고 GitHub 이슈는 그 사본으로 관리한다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| FR-11 MUST "OAuth2 토큰 URL과 endpoint는 서버 allowlist를 통과해야 한다" | 공인 HTTPS endpoint 즉시 등록·사용, 비-HTTPS 거부 | FR-11, ADR-030, ADR-039 | 변경: hostname allowlist 제거, HTTPS + SSRF 검증 유지 (2026-12-29 사용자 지시) | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_manager_transport.py` |
| FR-11 MUST "작업 디렉터리는 설치 설정 YAML의 `server.mcp_cwd_allowlist` 경로만 허용한다" / STDIO 실행 파일 제한 | STDIO command/cwd allowlist 샌드박스 | FR-11, ADR-030 유지 | 유지 (2026-12-29 사용자 지시: 보안상 유지) | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
| ADR-030 OAuth2 "토큰 URL은 HTTPS여야 하며 MCP endpoint와 같은 서버 allowlist를 통과해야" | 토큰 URL HTTPS + SSRF 목적지 검증 | ADR-030, ADR-039 | 변경: hostname allowlist 제거 (2026-12-29 사용자 지시) | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
| ADR-031/IA "allowlist 거부와 검증 오류를 표시" | 거부·검증 오류를 원인 구분해 표시, 발견 실패 시 저장 유지 | ADR-031, IA | 변경: 주소 형식·SSRF 검증 오류 표시로 정리 | `apps/web/tests/integrations.test.ts`, `apps/web/e2e/integrations.spec.ts` |
| SECURITY SSRF "metadata/loopback/link-local/internal 차단, 관리자가 설정한 대상별 전용 allowlist에서만 접근" | 사설·내부 목적지 차단, 명시 설정 시 허용 | SECURITY, DEPLOYMENT | 변경: MCP HTTP는 `allow_private_network` 명시 설정으로 허용 (후속: MCP HTTP·OAuth2 토큰 URL은 [ADR-043](../adrs/ADR-043.md)에 따라 무설정 허용, metadata·link-local 차단 유지) | `tests/test_mcp_manager.py`, `tests/test_mcp_transports.py` |
| ADR-017/FR-16/ADR-006/AGENTS.md "등록·설정·활성화 후 즉시 사용·테스트", "사용자 직접 입력에 별도 정책 필터 없음" | 사용자 등록 MCP의 즉시 사용 | 유지·강화 | 유지 (2026-12-29 사용자 지시로 회복) | `tests/test_mcp_api.py`, `apps/web/e2e/integrations.spec.ts` |
