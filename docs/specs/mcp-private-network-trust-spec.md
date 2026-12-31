# MCP HTTP 사설·루프백 주소 허용 스펙

- **출처**: 2026-12-30 사용자 지시(`@to-spec`) — 소유자가 직접 입력한 MCP HTTP endpoint와 OAuth2 토큰 URL은 사설·루프백 주소를 포함해 `server.allow_private_network` 설정 없이 사용한다. HTTPS·TLS 인증서 검증, 리다이렉트 금지, DNS pinning, metadata·link-local 차단은 유지한다. 코드·테스트 변경과 SRS/ADR/SECURITY/IA 문서 갱신을 포함한다.
- **관련**: [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-017](../adrs/ADR-017.md), [ADR-030](../adrs/ADR-030.md), [ADR-039](../adrs/ADR-039.md), [ADR-041](../adrs/ADR-041.md), [ADR-043](../adrs/ADR-043.md), [US-17](../user_story/US-17.md), [US-23](../user_story/US-23.md)
- **상태**: 구현 반영. 검증 명령·결과와 미검증 항목은 [작업 기록](../work-orders/mcp-private-network-trust/README.md)을 따른다. 설계 문서이며 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

소유자가 `/settings/integrations`에서 사설 LAN이나 루프백 주소로 해석되는 HTTPS MCP HTTP 서버를 등록하면, 통합은 저장되지만 도구 발견·도구 호출·재발견(refresh)과 OAuth2 토큰 요청이 `endpoint_not_allowed`로 실패한다. 사설·루프백 목적지는 `SafeDestinationValidator`가 차단하며, 이를 허용하려면 설치 설정 YAML의 `server.allow_private_network: true`를 직접 편집하고 서버를 재시작해야 한다. 제품 안에는 이 설정을 바꾸는 경로가 없다.

단일 사용자 제품에서 소유자가 곧 관리자이고, 사용자가 직접 입력·등록·활성화한 MCP는 별도 서버 설정 없이 즉시 사용·테스트할 수 있어야 한다는 [ADR-017](../adrs/ADR-017.md)의 즉시 사용 원칙과 충돌한다. 사설 주소를 사용하려면 YAML 편집과 재시작이 필요하다는 점은 [ADR-039](../adrs/ADR-039.md)가 hostname allowlist에서 제거한 마찰과 같고, 최신 [ADR-041](../adrs/ADR-041.md)이 파일 저장소 endpoint에 대해 “사용자가 입력한 주소는 별도 차단·허용 설정 없이 신뢰한다”고 정한 방향과도 어긋난다. 재발견 실패는 503 `discovery_failed`로 응답하고 서버 로그에 `code=endpoint_not_allowed cause=private_network_blocked` 같은 원인이 남는다.

## Solution

소유자가 입력한 MCP HTTP endpoint와 OAuth2 토큰 URL을 신뢰하는 주소로 취급한다. 사설·루프백 주소는 `server.allow_private_network` 설정 없이 등록·발견·도구 호출·재발견·OAuth2 토큰 요청에 사용할 수 있다.

다음 경계는 유지한다.

- MCP HTTP endpoint와 OAuth2 토큰 URL은 HTTPS여야 한다. 평문 HTTP는 계속 거부한다.
- HTTPS는 유효한 TLS 인증서를 검증하고, 인증서 검증을 끄는 설정이나 리다이렉트 추종을 허용하지 않는다.
- 목적지 DNS 검증과 검증된 IP pinning을 유지해 DNS rebinding을 막는다.
- metadata 주소, link-local 주소, unspecified·multicast·reserved·Teredo 주소는 계속 차단한다.
- STDIO command/cwd allowlist, write-only 비밀값 저장, 응답 크기·timeout·동시성 제한, 도구 정책과 불신 데이터 처리는 바꾸지 않는다.

`server.allow_private_network` 설정 필드는 다른 서버 구성 요소(Decision Provider 등)를 위해 유지하지만, MCP HTTP 전송과 MCP OAuth2 토큰 요청은 더 이상 이 설정에 의존하지 않는다. 기존 설치 YAML은 변경 없이 로드된다.

## User Stories

사용자 스토리는 [US-23 — MCP HTTP 사설·루프백 주소 허용과 즉시 사용](../user_story/US-23.md)에 있다.

## Implementation Decisions

- **MCP HTTP 목적지 검증**: MCP HTTP transport는 endpoint URL을 SSRF 목적지 검증기로 검사할 때 사설·루프백 주소를 허용한다. 허용 대상은 loopback(`127.0.0.0/8`, `::1`), 사설(`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`), CGNAT(`100.64.0.0/10`) 같은 비공개 주소다. metadata(`100.100.100.200`, `fd00:ec2::254`, metadata 호스트 이름), link-local(`169.254.0.0/16`, `fe80::/10`), unspecified, multicast, reserved, Teredo는 계속 거부한다.
- **HTTPS·TLS·리다이렉트·DNS pinning 유지**: MCP HTTP endpoint는 HTTPS 형식을 요구하고, OAuth2 인증 URL·토큰 URL도 HTTPS여야 한다. HTTPS 요청은 유효한 TLS 인증서를 검증하고 `follow_redirects=False`, `trust_env=False`, 검증된 목적지 IP pinning을 유지한다. TLS 검증을 끄거나 리다이렉트를 따르는 옵션을 추가하지 않는다.
- **OAuth2 토큰 요청**: MCP OAuth2 Client Credentials 토큰 요청과 Authorization Code의 코드 교환·refresh 요청도 같은 신뢰 목적지 검증을 사용한다. 사설·루프백 토큰 URL은 별도 설정 없이 허용하고 metadata·link-local 등은 계속 차단한다.
- **MCP 인터페이스에서 `allow_private_network` 제거**: MCP 관리자, MCP HTTP transport, transport factory, MCP OAuth2 토큰 요청 함수에서 `allow_private_network` 옵션을 제거하고, MCP 경로는 항상 신뢰 목적지 검증을 사용한다. 서버 구성은 MCP 관리자와 MCP transport factory에 `server.allow_private_network`를 더 이상 전달하지 않는다.
- **설정 스키마 유지**: `server.allow_private_network` 필드는 서버 설정 스키마에 유지한다. 이 필드는 Decision Provider 등 다른 서버 발 요청의 사설 네트워크 허용 여부에 계속 사용한다. 기존 YAML에 값이 있거나 없어도 로드되며, MCP 동작은 이 값과 무관하다. DB 스키마·마이그레이션 변경은 없다.
- **오류·로그·화면**: HTTPS가 아닌 endpoint·토큰 URL, metadata·link-local 등 차단된 목적지, TLS 인증서 오류는 계속 `endpoint_not_allowed`(또는 기존 오류 코드)로 실패한다. 재발견 실패는 기존처럼 503 `discovery_failed`로 응답하고 서버 로그에 하위 전송 오류 코드와 원인 코드를 남긴다. 연동 화면의 기존 오류 안내와 저장 유지 동작은 그대로 둔다.
- **유지되는 샌드박스·정책**: STDIO의 `server.mcp_command_allowlist`·`server.mcp_cwd_allowlist`, write-only 비밀값 저장, OAuth2 인증 흐름, 응답 크기·timeout·동시성 제한, 도구 스키마·정책 검증, 불신 데이터 처리는 이 변경으로 완화하지 않는다.
- **문서 정합화**: [FR-11](../srs/FR-11.md), [ADR-030](../adrs/ADR-030.md), [ADR-039](../adrs/ADR-039.md), [SECURITY](../SECURITY.md), [IA](../IA.md), [DEPLOYMENT](../DEPLOYMENT.md), [README](../../README.md), [MCP HTTP endpoint allowlist 제거 스펙](mcp-http-endpoint-allowlist-spec.md), [US-17](../user_story/US-17.md)을 갱신하고 새 결정을 [ADR-043](../adrs/ADR-043.md), 사용자 스토리를 [US-23](../user_story/US-23.md)에 기록한다. 파일 저장소(S3)의 주소 신뢰 정책([ADR-041](../adrs/ADR-041.md))과 알림 채널·Web Push의 채널별 `allow_private_network` 정책은 바꾸지 않는다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 동작만 확인한다. 내부 함수 이름이 아니라 “사설·루프백 HTTPS MCP endpoint가 별도 설정 없이 등록·발견·호출·재발견되는가”, “OAuth2 토큰 URL이 사설·루프백이어도 토큰 요청이 동작하는가”, “metadata·link-local 주소는 요청 전에 거부되는가”, “HTTPS가 아닌 주소는 거부되는가”, “TLS 인증서 검증·리다이렉트 금지·DNS pinning이 유지되는가”, “STDIO command/cwd allowlist가 유지되는가”, “MCP는 `server.allow_private_network`와 무관하고 다른 구성 요소는 계속 이 설정을 따르는가”를 본다.
- **Seam 1 — MCP HTTP transport 경계 (기존 transport 테스트 seam)**: `tests/test_mcp_transports.py`를 확장한다. mock HTTP transport와 주소 매핑 validator로 사설·루프백 literal 주소 및 사설 IP로 해석되는 호스트가 허용되는지, metadata·link-local literal/해석 주소가 `endpoint_not_allowed`로 차단되고 요청이 나가지 않는지 확인한다. OAuth2 Client Credentials·Authorization Code 토큰 URL에도 같은 허용·차단을 적용한다. 기존 리다이렉트 금지·DNS pinning·응답 크기·timeout 테스트는 유지하고, TLS 인증서 검증을 끄는 옵션을 추가하지 않았으며 `httpx2.AsyncClient` 호출에 `verify` 비활성화가 전달되지 않음을 테스트로 확인한다.
- **Seam 2 — MCP 관리자·API 경계 (기존 manager/API 테스트 seam)**: `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_mcp_manager_transport.py`를 확장한다. 사설·루프백 HTTPS endpoint 등록·수정·재발견·도구 호출이 `allow_private_network` 옵션 없이 성공하는지, metadata·link-local 주소는 차단되는지, HTTPS가 아닌 endpoint·토큰 URL 거부와 STDIO command/cwd allowlist 거부가 유지되는지 확인한다.
- **Seam 3 — 서버 배선 경계 (기존 서버 구성 테스트 seam)**: `tests/test_providers_api.py`의 서버 배선 테스트에서 MCP 관리자·transport factory가 `server.allow_private_network`를 전달받지 않는지, Decision Provider·Provider 설정은 계속 이 값을 따르는지 확인한다. 기존 YAML 로더 테스트(`tests/test_install_config.py`)에서 `server.allow_private_network`가 있는/없는 설정이 그대로 로드되고 다시 저장해도 값이 보존되는지 확인한다.
- **Seam 4 — 웹 단위·실서버 E2E (기존 연동 화면 seam)**: `apps/web/tests/integrations.test.ts`와 `apps/web/e2e/integrations.spec.ts`의 기존 오류 매핑·저장 유지 시나리오를 새 목적지 정책에 맞게 갱신한다. 실서버 E2E는 도달 가능한 loopback HTTPS MCP 서버를 세우지 않으므로 허용 포트(443)의 loopback HTTPS endpoint(`https://127.0.0.2/mcp`)로 통합 저장 후 발견 실패 안내가 표시되는지 확인한다. 사설·루프백 목적지 허용 정책 자체는 transport·manager·API seam 테스트로 검증한다. HTTPS가 아닌 주소는 주소 오류를 표시하는지 확인하며 화면 문구·레이아웃 변경은 범위에 넣지 않는다.
- 새 테스트 seam을 만들지 않는다. 기존 transport, manager/API, 서버 배선, 웹 E2E seam을 확장한다.

## Out of Scope

- STDIO `mcp_command_allowlist`·`mcp_cwd_allowlist` 제거 또는 완화.
- Decision Provider·AI Provider·Web Push·알림 채널의 `allow_private_network` 정책 변경.
- MCP HTTP endpoint·OAuth2 토큰 URL의 평문 HTTP 허용.
- TLS 인증서 검증 비활성화, 리다이렉트 추종 허용.
- metadata·link-local·unspecified·multicast·reserved·Teredo 주소 허용.
- `server.allow_private_network` 설정 필드의 스키마 제거 또는 마이그레이션.
- 표준 MCP JSON-RPC 전송(initialize 핸드셰이크, SSE, `Mcp-Session-Id` 등) 호환 작업은 [MCP 2026-07-28 표준 프로토콜 구현 스펙](mcp-protocol-standard-spec.md)과 [ADR-044](../adrs/ADR-044.md)에서 다룬다.
- 실제 외부 MCP 서비스 대상 테스트(사용자 허용 범위에서만 수행).
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2026-12-30 사용자 지시 원문:
  > "@to-spec 사설·루프백 허용, allow_private_network 설정 의존 제거. HTTPS·TLS 인증서 검증, 리다이렉트 금지, DNS pinning, metadata/link-local 차단은 유지. 코드·테스트 변경 필요, SRS/ADR/SECURITY/IA 문서갱신."
- 이 변경은 [ADR-017](../adrs/ADR-017.md)의 소유자 책임·즉시 사용 원칙과 [ADR-041](../adrs/ADR-041.md)의 사용자 입력 주소 신뢰 방향을 MCP HTTP endpoint·OAuth2 토큰 URL에 적용하는 결정이다. [ADR-039](../adrs/ADR-039.md)의 SSRF 경계 유지 중 MCP HTTP 사설·루프백 차단과 `server.allow_private_network` opt-in 부분을 대체한다.
- 구현 전 기준선(현재 코드): MCP HTTP transport와 MCP OAuth2 토큰 요청은 `allow_private_network` 값(서버 구성은 `server.allow_private_network`)을 `SafeDestinationValidator`에 전달하며, 기본값 `false`에서 사설·루프백 주소가 `endpoint_not_allowed`로 차단된다. 서버 배선 테스트는 MCP 관리자·transport factory가 이 설정을 전달받는지 확인한다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.
- 스펙 작성 단계에서는 런타임 코드·마이그레이션·테스트를 변경하지 않았고, 2026-12-30 사용자 지시로 구현·검증을 별도 작업에서 수행해 결과를 [작업 기록](../work-orders/mcp-private-network-trust/README.md)에 기록했다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| FR-11 MUST "OAuth2 토큰 URL과 endpoint는 HTTPS여야 하며 서버의 SSRF 목적지 검증(사설·내부 주소 차단, `server.allow_private_network` 명시 허용 시 예외)을 통과해야 한다" | MCP HTTP endpoint·OAuth2 토큰 URL의 HTTPS·SSRF 목적지 검증 | FR-11, ADR-030, ADR-039, ADR-043 | 변경: 사설·루프백 허용, `server.allow_private_network` 의존 제거, metadata·link-local 차단과 HTTPS/TLS/redirect/pinning 유지 (2026-12-30 사용자 지시) | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| US-17.6·US-17.7 "loopback·사설 주소 기본 차단, `server.allow_private_network: true`로 허용" | 사설 MCP 사용 통제 | US-17(원문 보존 + 후속 표기), US-23, ADR-043 | 변경: 사설·루프백 무설정 허용으로 대체, 원문은 US-17에 보존 | US-23, `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py` |
| ADR-039 "SSRF 경계 유지: loopback·사설·링크 로컬·메타데이터 주소는 계속 차단, `server.allow_private_network: true` 명시 시 허용" | MCP HTTP 사설 주소 차단·opt-in | ADR-039(추가 승인 섹션), ADR-043, mcp-http-endpoint-allowlist-spec 후속 표기 | 변경: MCP HTTP·OAuth2 토큰 URL에 한해 사설·루프백 허용, metadata·link-local 차단은 유지 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py` |
| SECURITY SSRF "metadata/loopback/link-local/internal 차단 … `allow_private_network`에서만 접근" | metadata·link-local 등 위험 목적지 차단, 명시 설정 접근 | SECURITY, DEPLOYMENT, README | 변경: MCP HTTP·OAuth2 토큰 URL은 사설·루프백 무설정 허용, metadata·link-local·기타 위험 주소 차단 유지 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py` |
| FR-11 "STDIO는 실행 명령·작업 디렉터리 allowlist로 제한" | STDIO command/cwd 샌드박스 | FR-11, ADR-030, ADR-039 | 유지 | `tests/test_mcp_api.py`, `tests/test_mcp_manager.py` |
| ADR-017/FR-16 "등록·설정·활성화 후 즉시 사용·테스트" | 사용자 직접 입력 MCP의 즉시 사용 | ADR-017, ADR-043, US-23 | 유지·강화 (사설·루프백 주소에도 적용) | `tests/test_mcp_api.py`, `apps/web/e2e/integrations.spec.ts` |
