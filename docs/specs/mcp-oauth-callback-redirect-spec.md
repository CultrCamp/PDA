# MCP OAuth2 콜백 리디렉트 처리 스펙

- **출처**: 2027-01-02 사용자 지시(`@to-spec`) — "MCP Oauth 인증 redirect 어떻게 잡아야해"로 시작한 확인에서 MCP OAuth2 Authorization Code 콜백이 owner 세션 인증 경계에 막혀 외부 IdP 리디렉트를 받지 못하는 문제를 확인하고, "코드 수정하고 @to-spec 문서 수정해" 지시로 수정과 설계 문서 갱신을 승인했다.
- **관련**: [FR-11](../srs/FR-11.md), [ADR-030](../adrs/ADR-030.md), [ADR-031](../adrs/ADR-031.md), [US-22](../user_story/US-22.md), [SECURITY](../SECURITY.md), [IA](../IA.md), [MCP OAuth2 자동 설정과 CIMD 스펙](mcp-oauth-auto-discovery-spec.md)
- **상태**: 구현 반영. 검증 명령·결과와 미검증 항목은 [작업 기록](../work-orders/mcp-oauth-callback-redirect/README.md)을 따른다. 설계 문서이며 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

소유자가 `/settings/integrations`에서 OAuth2 Authorization Code 통합의 `OAuth2 인증 시작`을 누르고 외부 IdP에서 인증을 마치면 IdP는 브라우저를 `https://<origin>/api/v1/integrations/oauth/callback?code=...&state=...`로 돌려보낸다. 그런데 기존 콜백 라우트는 일반 owner API와 같은 인증 의존성을 사용했다. IdP에서 돌아오는 top-level 리디렉트는 다른 사이트에서 시작된 이동이라 `Sec-Fetch-Site: cross-site`(또는 `same-site`) 헤더가 붙고, `SameSite=strict`인 세션 쿠키가 실리지 않으며, device-bound 세션의 `X-PDA-Device-Proof` 헤더도 붙지 않는다. 그래서 콜백은 `cross_site_rejected`(403) 또는 세션 없음·증명 없음(401)으로 끝나고 코드 교환과 토큰 저장까지 도달하지 못한다. 기존 API 테스트는 같은 출처의 TestClient 요청으로 `oauth_state_invalid` 분기만 확인해 이 경계를 타지 않았다.

`redirect_uri`도 요청의 `Origin` 헤더나 `request.base_url`로 만들었다. 설정된 origin과 다른 주소로 접속하면 CIMD 문서의 `redirect_uris`·Dynamic Client Registration에 등록된 주소와 인증 요청의 `redirect_uri`가 달라져 IdP가 거부할 수 있다.

## Solution

OAuth2 콜백을 owner 세션 인증 경계 밖의 공개 라우트로 옮기고, 서버가 보관한 단일 사용 pending state로 소유자·통합·PKCE verifier·redirect URI·issuer를 바인딩한다. 소유자는 콜백 요청의 세션이 아니라 pending state에서 정해진다. 콜백은 결과를 고정된 same-origin 설정 경로 `/settings/integrations`의 성공/실패 안내로만 리디렉트하고 토큰·비밀값을 URL에 싣지 않는다.

`redirect_uri`는 설정된 origin(`server.origin`)으로 고정해 CIMD 문서의 `redirect_uris`, 클라이언트 등록 값, 인증 요청 값이 항상 같게 한다.

다음 경계는 유지한다.

- state는 256-bit 무작위 값, 단일 사용, 600초 TTL이며 서버 프로세스 메모리에만 보관한다.
- PKCE S256과 서버 보관 verifier, RFC 8707 `resource`, 검증된 issuer의 `iss` 검증(서버가 `iss`를 광고하면 누락 거부)을 그대로 적용한다.
- 토큰 교환은 서버에서만 수행하고 HTTPS·SSRF 목적지 검증·IP pinning·리다이렉트 금지·응답 크기 제한을 유지한다.
- state가 없거나 만료·재사용·위조된 콜백은 토큰 요청을 보내지 않고 오류로 끝낸다.
- 다른 라우트의 owner 세션·CSRF·step-up·`Sec-Fetch-Site` 경계는 그대로 유지한다.

## User Stories

사용자 스토리는 [US-22 — MCP OAuth2 자동 설정과 CIMD](../user_story/US-22.md)에 추가한 US-22.27~US-22.31에 있다.

## Implementation Decisions

- **콜백 라우트 공개**: `GET /api/v1/integrations/oauth/callback`은 owner 세션·CSRF·device proof 의존성을 요구하지 않는다. `code`·`state`·`error`·`iss` 쿼리만 받는다.
- **소유자 결정**: MCP 관리자의 pending authorization이 `owner_id`, `integration_id`, PKCE verifier, `redirect_uri`, issuer, `issuer_required`, 만료 시각을 보관한다. 콜백 완료는 `state` 하나로 pending을 소비하고 pending의 `owner_id`·`integration_id`로 통합을 조회한다. 완료 API는 호출자의 owner ID를 인자로 받지 않는다.
- **state 오류 처리**: 없거나 만료·재사용된 state는 `oauth_state_invalid`로 거부한다. pending의 통합이 그 사이 삭제됐으면 `integration_missing`으로 오류 안내한다. 어느 경우에도 토큰 URL로 요청을 보내지 않는다.
- **issuer·PKCE 유지**: 기존 `iss` 검증, PKCE S256 verifier 교환, RFC 8707 `resource`를 그대로 적용한다.
- **리디렉트 결과**: 성공은 `/settings/integrations?oauth=success`, 사용자가 IdP에서 거부하거나 `code`·`state`가 없으면 `/settings/integrations?oauth=error`, 코드 교환·state 오류는 `/settings/integrations?oauth=error&reason=<코드>`로 303 리디렉트한다. 리디렉트 대상은 항상 고정 same-origin 경로이며 쿼리로 받은 주소를 사용하지 않는다. `reason`에는 내부 오류 코드만 URL 인코딩해 싣는다.
- **redirect URI 고정**: 인증 시작은 요청 헤더가 아니라 설정된 origin(`server.origin`)으로 `redirect_uri`를 만든다. 설정 origin이 없는 테스트 앱에서만 기존처럼 요청 `Origin` 또는 base URL로 폴백한다. CIMD 문서의 `redirect_uris`와 같은 주소가 된다.
- **변경 범위**: API 라우트와 MCP 관리자의 완료 메서드 시그니처만 바꾼다. pending state 저장소(프로세스 메모리, TTL 600초), DB 스키마, 마이그레이션, 프론트엔드 UI·문구, 토큰 저장 형식은 바꾸지 않는다.
- **문서 정합화**: [FR-11](../srs/FR-11.md), [ADR-030](../adrs/ADR-030.md) 추가 승인 섹션, [SECURITY](../SECURITY.md), [US-22](../user_story/US-22.md), [MCP OAuth2 자동 설정과 CIMD 스펙](mcp-oauth-auto-discovery-spec.md) 후속 표기, [ROADMAP](../ROADMAP.md) 변경 기록을 갱신한다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 동작만 확인한다. 내부 함수 이름이 아니라 "세션 쿠키 없는 익명 요청이 `Sec-Fetch-Site: cross-site` 헤더와 함께 유효한 state·code 콜백을 보내면 토큰을 교환하고 303 성공으로 리디렉트하는가", "잘못·재사용·만료 state나 `error` 응답은 토큰 요청 없이 오류로 리디렉트하는가", "issuer 불일치·누락은 기존처럼 거부하는가", "인증 시작의 redirect URI가 설정 origin과 CIMD 문서 `redirect_uris`와 같은가"를 본다.
- **Seam 1 — MCP 관리자 경계 (기존 manager 테스트 seam)**: `tests/test_mcp_manager.py`의 기존 OAuth2 Authorization Code 테스트를 새 완료 시그니처로 갱신한다. 단일 사용 state, issuer 검증, PKCE 교환, 토큰 저장·refresh 검증은 유지한다.
- **Seam 2 — 통합 API 경계 (기존 API 테스트 seam)**: `tests/test_mcp_api.py`에 익명 클라이언트 + `Sec-Fetch-Site: cross-site` 콜백 성공·오류 시나리오와 설정 origin redirect URI·CIMD 일치 시나리오를 추가한다. 기존 같은 출처 테스트의 `oauth_state_invalid` 확인은 유지한다.
- 새 테스트 seam을 만들지 않는다. 브라우저 E2E와 실제 외부 IdP 검증은 추가하지 않는다.

## Out of Scope

- 콜백 전용 `SameSite=Lax` 브라우저 바인딩 쿠키. state가 시작 세션에서 발급되어 단일 사용·TTL·PKCE verifier·issuer와 묶여 있고, 유효한 state를 얻으려면 owner 세션·CSRF·step-up을 통과해야 하므로 이번 범위에는 넣지 않는다.
- pending state의 다중 프로세스 공유 저장소(Redis·PG). 서버가 단일 프로세스로 동작하고 재시작 시 진행 중 인증을 다시 시작한다는 현재 전제를 유지한다.
- 다른 라우트의 인증 경계·CSRF·`Sec-Fetch-Site` 정책 변경.
- UI 문구·레이아웃 변경.
- 실제 외부 MCP 서버·IdP 대상 검증(사용자 허용 범위에서만 수행).
- OIDC RP 콜백(범위 제외 유지).
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2027-01-02 사용자 지시 원문:
  > "MCP Oauth 인증 redirect 어떻게 잡아야해"
  > "? 씨발 Oauth callback이 인증을 해야 접근 가능하다고?"
  > "코드 수정하고 @to-spec 문서 수정해"
- 문제 확인 근거: 콜백 라우트가 `Depends(authorize)`를 사용했고, 인증 서비스의 `boundary`가 `Sec-Fetch-Site`의 `cross-site`·`same-site`를 403 `cross_site_rejected`로 거부했으며, 세션 쿠키는 `SameSite=strict`, device-bound 세션은 `X-PDA-Device-Proof` 헤더를 요구했다. 기존 API 테스트는 같은 출처 TestClient 요청으로 `oauth_state_invalid` 분기만 확인했다.
- [연구 문서](../research/multi-user-saas-scaleup-assessment.md)는 OAuth 콜백을 인증 전 공개 경로로 분류하고 state·owner 바인딩 검증을 요구한다. 이 스펙은 그 방향을 현재 단일 사용자 구조에 맞게 반영한다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.
- 구현·검증 결과는 [작업 기록](../work-orders/mcp-oauth-callback-redirect/README.md)과 [ROADMAP](../ROADMAP.md) 변경 기록에 남긴다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| ADR-030 "Authorization Code는 인증 URL로 PKCE(S256)·단일 사용 state를 포함한 리다이렉트를 시작하고, 콜백에서 코드를 토큰으로 교환해 암호화 비밀 저장소에 access·refresh 토큰과 Client Secret을 함께 저장한다" | PKCE·단일 사용 state·콜백 코드 교환·토큰 저장 | ADR-030 추가 승인, FR-11 | 유지·명확화: 콜백은 owner 세션 대신 state로 소유자를 바인딩 (2027-01-02 사용자 지시) | `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| FR-11 MUST "MCP HTTP 인증은 none, Bearer, 사용자 Header, 쿼리 파라미터, OAuth2(Client Credentials·Authorization Code/PKCE)를 지원한다 … OAuth2 토큰 URL과 endpoint는 HTTPS여야 하며 서버의 SSRF 목적지 검증을 통과해야 한다" | OAuth2 인증 방식·HTTPS·SSRF 검증 | FR-11 | 유지 + 콜백 공개·state 바인딩 문장 추가 (2027-01-02 사용자 지시) | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
| ADR-031 "콜백 결과는 설정 화면의 성공/실패 안내로 표시하며 비밀값·토큰을 URL에 싣지 않는다" | 고정 설정 경로 성공/실패 안내, 토큰 비노출 | ADR-031(유지), 이 스펙 | 유지 | `tests/test_mcp_api.py`(리디렉트 위치) |
| US-22.13 "CIMD 문서의 redirect URI가 실제 OAuth 콜백 주소와 같길 원한다" | CIMD redirect URI와 콜백 주소 일치 | US-22.13 유지, 이 스펙 | 유지·강화: redirect URI를 설정 origin으로 고정 | `tests/test_mcp_api.py`의 `test_oauth_authorize_redirect_uri_uses_configured_origin_and_matches_cimd` |
| US-22.15·US-22.16 "콜백 `iss`가 검증된 issuer와 다르면 거부… 광고하면 `iss` 누락 거부" | 콜백 issuer 검증 | US-22.15·US-22.16 유지 | 유지 | `tests/test_mcp_manager.py` issuer 테스트 |
| SECURITY "Authorization Code는 PKCE·RFC 8707 `resource`·콜백 `iss` 검증을 적용한다" | OAuth2 Authorization Code 보안 경계 | SECURITY §4, 이 스펙 | 유지 + 콜백 공개 경로·state 바인딩·고정 리디렉트 문장 추가 | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
| 인증 경계: owner API는 세션·CSRF·step-up·`Sec-Fetch-Site` 거부 | 다른 라우트의 인증 경계 | 변경 없음 | 유지 | 기존 auth·API 테스트 |
