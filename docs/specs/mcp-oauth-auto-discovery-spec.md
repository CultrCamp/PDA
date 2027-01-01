# MCP OAuth2 자동 설정과 CIMD 스펙

- **출처**: 2026-12-30 사용자 지시(`@to-spec`) — MCP HTTP 인증 입력을 전부 optional로 바꾸고 아코디언으로 접으며, 입력하지 않으면 서버가 자동으로 처리한다. 후속 확인으로 OAuth2 설정만 대상으로 하고 Client ID Metadata Documents(CIMD)도 지원한다.
- **관련**: [FR-11](../srs/FR-11.md), [ADR-030](../adrs/ADR-030.md), [ADR-031](../adrs/ADR-031.md), [ADR-039](../adrs/ADR-039.md), [IA](../IA.md), [DATA_MODEL](../DATA_MODEL.md), [SECURITY](../SECURITY.md), [US-22](../user_story/US-22.md)
- **후속**: OAuth2 Authorization Code 콜백의 인증 경계와 redirect URI 처리는 [MCP OAuth2 콜백 리디렉트 처리 스펙](mcp-oauth-callback-redirect-spec.md)과 [ADR-030](../adrs/ADR-030.md) 추가 승인에서 다룬다(2027-01-02 사용자 지시). 이 스펙의 자동 검색·CIMD·`iss` 검증 결정은 그대로다.
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

소유자가 `/settings/integrations`에서 OAuth2를 사용하는 MCP HTTP 서버를 등록할 때 `MCP HTTP 인증` 섹션의 토큰 URL, 인증 URL, 클라이언트 ID, 비밀값이 필수로 요구된다. 소유자는 IdP에 클라이언트를 미리 등록하고 여러 주소를 직접 입력해야 하며, OAuth2 설정을 쓰지 않을 때도 이 섹션이 항상 펼쳐져 등록 폼을 복잡하게 만든다.

MCP 서버는 OAuth 2.0 Protected Resource Metadata와 Authorization Server Metadata로 인증 서버와 엔드포인트를 알려주고, 최신 MCP 명세는 클라이언트 등록에 Client ID Metadata Documents(CIMD)를 우선 사용하도록 권장한다. 서버가 이 정보를 자동으로 검색·등록하지 않으면 소유자가 매번 수동으로 입력해야 한다.

## Solution

`MCP HTTP 인증` 섹션을 기본 접힘 아코디언으로 제공하고, OAuth2에 해당하는 입력(인증 흐름, 인증 URL, 토큰 URL, 클라이언트 ID, 권한 범위, 비밀값)을 선택 입력으로 바꾼다. OAuth2 항목이 비어 있으면 서버가 MCP endpoint의 OAuth 메타데이터를 자동 검색해 인증 URL·토큰 URL·권한 범위를 채우고, 클라이언트 ID는 사전 등록 값 → CIMD → Dynamic Client Registration 순으로 자동 확보한다. Authorization Code 흐름은 PKCE와 RFC 8707 `resource`, 검증된 issuer의 `iss` 검증을 적용한다.

OAuth2가 아닌 인증 방식(`none`, Bearer, 사용자 Header, 쿼리 파라미터)의 기존 필수 입력 검증과 동작은 바꾸지 않는다. 인증 방식 선택을 자동으로 추론하지 않으며, 소유자가 선택한 인증 방식만 처리한다.

## User Stories

사용자 스토리는 [US-22 — MCP OAuth2 자동 설정과 CIMD](../user_story/US-22.md)에 있다.

## Implementation Decisions

- **적용 범위**: 자동 설정과 선택 입력은 `auth_type=oauth2`에만 적용한다. 인증 방식 선택은 명시적으로 유지하고 `auto` 인증 방식을 추가하지 않는다. Bearer·Header·Query는 비밀값과 Header/쿼리 이름 필수 검증을 그대로 유지한다.
- **아코디언 UI**: MCP HTTP 인증 설정은 기본 접힘 아코디언으로 제공하고, 요약에 현재 인증 방식을 표시한다. OAuth2 필드에는 HTML 필수 검증을 적용하지 않으며, OAuth2 항목을 비워두면 서버가 자동 설정한다는 안내를 표시한다. OAuth2가 아닌 인증 방식의 필수 입력은 기존처럼 브라우저와 서버에서 검증한다.
- **자동 검색 시점**: OAuth2 통합의 등록·수정·refresh·OAuth 시작 시 토큰 URL, Authorization Code의 인증 URL, 클라이언트 ID 중 필요한 값이 비어 있으면 자동 검색을 시도한다. 검색·등록 실패는 등록·수정을 막지 않으며 기존 발견 실패 처리와 오류 안내를 따른다. OAuth 시작은 구체적인 `oauth_discovery_failed`·`oauth_registration_failed` 오류를 반환한다.
- **Protected Resource Metadata 검색**: MCP HTTP endpoint에 대한 요청이 `401 Unauthorized`와 `WWW-Authenticate`를 반환하면 `resource_metadata` URL과 `scope`를 사용한다. 없으면 endpoint 경로를 포함한 well-known URL, 루트 well-known URL 순으로 시도한다. 문서의 `resource`는 MCP endpoint의 정규화 URI와 일치해야 하며, `authorization_servers`가 비어 있으면 거부한다.
- **Authorization Server Metadata 검색**: issuer URL에 경로가 있으면 `oauth-authorization-server` 경로 삽입, OpenID `openid-configuration` 경로 삽입, OpenID 경로 append 순으로 시도하고, 경로가 없으면 `oauth-authorization-server`와 `openid-configuration` 순으로 시도한다. 문서의 `issuer`가 요청한 issuer와 정확히 같지 않으면 사용하지 않는다. `token_endpoint`, `authorization_endpoint`, `registration_endpoint`는 HTTPS여야 한다.
- **권한 범위와 흐름**: 초기 scope는 `WWW-Authenticate` challenge의 `scope`를 우선하고, 없으면 Protected Resource Metadata의 `scopes_supported`를 사용하며, 둘 다 없으면 scope를 생략한다. Authorization Server Metadata의 `grant_types_supported`가 Client Credentials를 지원하지 않고 Authorization Code만 지원하면 Client Credentials 기본값을 Authorization Code로 전환한다.
- **클라이언트 등록 우선순위**: 사용자가 입력한 클라이언트 ID가 있으면 그대로 사용한다. 없으면 Authorization Code에서 Authorization Server가 `client_id_metadata_document_supported: true`를 제공하고 PDA가 유효한 HTTPS 클라이언트 메타데이터 URL을 가진 경우 CIMD를 사용한다. CIMD를 사용할 수 없고 `registration_endpoint`가 있으면 Dynamic Client Registration(RFC 7591)을 사용한다. 둘 다 없으면 클라이언트 ID를 비워 두고 OAuth 시작 시 등록 오류를 반환한다. Client Credentials는 공개 클라이언트 CIMD를 사용하지 않고 Dynamic Client Registration을 사용한다.
- **CIMD 문서**: PDA는 설정된 HTTPS origin의 공개 경로 `/api/v1/integrations/oauth/client-metadata`에서 클라이언트 메타데이터 문서를 제공한다. `client_id`는 문서 URL과 정확히 같고, `client_name`은 `PDA`, `client_uri`는 origin, `redirect_uris`는 OAuth 콜백 URL, `grant_types`는 `authorization_code`·`refresh_token`, `response_types`는 `code`, `token_endpoint_auth_method`는 `none`이다. `application_type`은 localhost·loopback이면 `native`, 그 외는 `web`이다. origin이 HTTPS가 아니면 문서를 제공하지 않는다. 문서에는 비밀이나 개인정보를 포함하지 않는다.
- **RFC 8707·issuer 검증**: Authorization Code 인증 URL과 코드 교환·refresh 토큰 요청, Client Credentials 토큰 요청에 MCP endpoint의 canonical URI를 `resource`로 포함한다. Authorization Code 시작 시 검증된 Authorization Server Metadata의 issuer와 `authorization_response_iss_parameter_supported`를 대기 상태에 기록하고, 콜백의 `iss`가 있으면 issuer와 정확히 비교하며, 서버가 `iss` 파라미터를 지원한다고 광고하면 `iss` 누락을 거부한다.
- **저장 계약**: 발견한 인증 URL·토큰 URL·scope·클라이언트 ID·흐름은 기존 통합 OAuth2 컬럼에 저장한다. 검증된 issuer와 issuer 필수 여부는 `config_schema.oauth_discovery`에 저장한다. CIMD 클라이언트 ID는 HTTPS URL을 수용하도록 최대 길이를 2048자로 허용한다. Dynamic Client Registration이 반환한 클라이언트 비밀값은 기존 write-only 암호화 비밀 저장소에 저장한다. DB 스키마 변경과 마이그레이션은 없다.
- **보안 경계**: 메타데이터·등록 응답은 불신 데이터로 취급한다. 모든 메타데이터 검색·클라이언트 등록·토큰 요청은 HTTPS와 기존 SSRF 목적지 검증(IP pinning, redirect 금지, 응답 크기 제한, `allow_private_network` 명시 허용)을 통과해야 한다. 메타데이터 안의 엔드포인트가 비-HTTPS이거나 안전하지 않은 목적지이면 거부한다.
- **오류 계약**: 자동 검색 실패는 `oauth_discovery_failed`, 자동 클라이언트 등록 실패는 `oauth_registration_failed`로 구분한다. 등록·수정 시 자동 설정 실패는 저장된 통합을 유지하고 기존 `discovery_failed` 안내 흐름을 따른다.
- **문서 정합화**: ADR-030 후속 결정, FR-11, IA, DATA_MODEL, SECURITY, US-22와 이 스펙을 함께 갱신한다.

## Testing Decisions

- 좋은 테스트는 외부에서 관찰 가능한 동작만 확인한다. 내부 함수 이름이 아니라 "OAuth2 필드를 비워 등록하면 서버가 메타데이터를 찾아 채우는가", "CIMD를 지원하는 서버에서는 Dynamic Client Registration을 호출하지 않고 메타데이터 URL을 클라이언트 ID로 쓰는가", "issuer/resource 불일치와 사설 주소 메타데이터를 거부하는가", "OAuth2가 아닌 인증의 필수 검증이 유지되는가"를 본다.
- **Seam 1 — MCP 관리자·통합 API 경계**: 기존 MCP 관리자 및 `/api/v1/integrations` 테스트 seam을 사용한다. OAuth2 빈 필드 등록 시 자동 검색·클라이언트 등록, Authorization Code 흐름 전환, CIMD 우선 선택과 DCR fallback, `resource`·issuer 검증, SSRF·응답 크기 제한, OAuth2 외 인증 필수 검증 유지, CIMD 문서 API의 `client_id`·`redirect_uris`·`application_type`을 확인한다.
- **Seam 2 — OAuth 검색 단위 경계**: 기존 OAuth 전송 테스트 선례를 따라 well-known 후보 순서, `WWW-Authenticate` 파싱, resource/issuer 불일치 거부, issuer 경로별 메타데이터 URL 순서, CIMD URL 형식 검증을 확인한다.
- **Seam 3 — 웹 컴포넌트·실서버 E2E**: 기존 웹 UI 문구 테스트와 실제 서버 Playwright E2E seam을 사용한다. 인증 섹션이 기본 접힌 아코디언인지, OAuth2 필드를 비워도 제출되는지, OAuth2가 아닌 인증의 필수 입력이 유지되는지, 아코디언을 열어 OAuth2 설정을 편집할 수 있는지 확인한다.
- 새 테스트 프레임워크나 별도 테스트 서버를 만들지 않는다.

## Out of Scope

- 인증 방식 자체의 자동 감지와 `auto` 인증 방식 추가.
- Bearer·Header·Query 인증의 필수 입력 검증·동작 변경.
- Client Credentials에서의 CIMD·`private_key_jwt` 클라이언트 인증.
- CIMD 문서의 사용자 편집 UI나 외부 호스팅.
- OAuth2 step-up scope 갱신, 도구별 세분화 scope 관리.
- 실제 외부 MCP 서버·IdP 대상 검증과 ARM64·컨테이너 검증.
- DB 스키마·마이그레이션 변경.
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2026-12-30 사용자 지시: 처음에는 MCP HTTP 인증 입력 전체를 선택 입력·아코디언으로 요청했고, 후속 확인에서 대상은 OAuth2 설정만이며 CIMD도 지원한다고 확정했다. OAuth2 외 인증 방식의 기존 필수 검증은 유지한다.
- 구현과 검증 결과는 [ROADMAP](../ROADMAP.md)의 2026-12-30 변경 기록에 남긴다.
- 로컬 문서를 정본으로 하고 GitHub 이슈는 사본으로 관리한다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 2026-12-30 사용자 지시 "이거 입력을 전부 optional로 바꾸고 아코디언으로 접어놔. 입력 안하면 서버에서 자동으로 하게 만들어" + "OAuth2의 설정만 작업하는게 맞다" | OAuth2 입력만 선택·자동, `MCP HTTP 인증` 아코디언, OAuth2 외 인증 검증 유지 | FR-11, ADR-030 후속, IA, 이 스펙 | 변경: OAuth2 한정 선택 입력·자동 검색 (2026-12-30 사용자 지시) | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_oauth_discovery.py`, `apps/web/tests/ui-copy.test.ts`, `apps/web/e2e/integrations.spec.ts` |
| 2026-12-30 사용자 지시 "CIMD도 지원" | CIMD 문서 제공, AS 광고 시 CIMD 우선, 미지원 시 DCR fallback | FR-11, ADR-030 후속, 이 스펙, US-22 | 추가: CIMD 지원 (2026-12-30 사용자 지시) | `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_mcp_oauth_discovery.py` |
| ADR-030 "인증 방식이 `none`이 아니면 비밀값이 있어야 한다… `oauth2`는 토큰 URL과 Client ID가 필요하다" | OAuth2 필드 선택·자동 설정, 비밀값은 계속 write-only 암호화 | ADR-030 후속, FR-11 | 변경: OAuth2 필드 선택 입력으로 완화 (2026-12-30 사용자 지시). OAuth2 외 인증의 비밀값·이름 필수는 유지 | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
| ADR-030 "동적 클라이언트 등록과 protected resource metadata 자동 검색은 아직 범위 밖" | 메타데이터 자동 검색·CIMD·DCR 지원 | ADR-030 후속, 이 스펙 | 변경: 범위 안으로 포함 (2026-12-30 사용자 지시) | `tests/test_mcp_oauth_discovery.py`, `tests/test_mcp_manager.py` |
| ADR-030 OAuth2 HTTPS·SSRF 목적지 검증 | 메타데이터·등록·토큰 요청의 HTTPS와 SSRF 검증 유지 | FR-11, SECURITY, 이 스펙 | 유지·확장 | `tests/test_mcp_oauth_discovery.py`, `tests/test_mcp_manager.py` |
| ADR-030 write-only 비밀값·API 비노출 | DCR 클라이언트 비밀값도 write-only 암호화, 응답·로그 비노출 | DATA_MODEL, ADR-030 유지 | 유지 | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
