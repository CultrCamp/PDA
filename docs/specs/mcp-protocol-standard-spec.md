# MCP 2026-07-28 표준 프로토콜 구현 스펙

- **출처**: 2026-12-30 사용자 지시(`@to-spec`) — "ModelContextProtocole 최신 표준을 정확히 구현하도록 @to-spec 문서 업데이트한다." 앞선 MCP HTTP 진단에서 PDA 클라이언트가 비표준 메시지 형식으로 `tools/list`를 보내고 JSON-RPC 오류를 빈 도구 목록으로 해석하는 문제가 확인됐다.
- **관련**: [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md), [ADR-025](../adrs/ADR-025.md), [ADR-030](../adrs/ADR-030.md), [ADR-039](../adrs/ADR-039.md), [ADR-042](../adrs/ADR-042.md), [ADR-043](../adrs/ADR-043.md), [ADR-044](../adrs/ADR-044.md), [US-17](../user_story/US-17.md), [US-20](../user_story/US-20.md), [US-23](../user_story/US-23.md), [US-24](../user_story/US-24.md)
- **상태**: 구현 완료 · 표적 통합 검증 통과 (브라우저 E2E·실제 외부 MCP·ARM64 미검증)(2026-12-30, #437·#438~#447). 검증 결과와 미검증 항목은 [작업 기록](../work-orders/mcp-protocol-standard/README.md)을 따른다. DB 스키마·마이그레이션·YAML 설정 변경은 없다.

## Problem Statement

PDA의 MCP 클라이언트와 내장 서버는 MCP 표준 메시지를 사용하지 않는다. HTTP·STDIO 클라이언트는 `{"method": "tools/list"}`처럼 `jsonrpc`와 `id`가 없는 메시지를 보내고, HTTP 요청에는 `Accept: application/json`만 붙인다. `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` 헤더와 요청별 `_meta`는 보내지 않는다. 응답 처리도 JSON-RPC 규격을 따르지 않는다. HTTP 200 응답 안의 JSON-RPC `error`를 확인하지 않고, `_items()`가 결과 필드가 없을 때 빈 목록으로 대체한다. 그래서 표준 서버가 JSON-RPC 오류를 돌려주면 PDA는 실패 대신 `list of available tools: []`를 기록한다. 도구 호출도 `result`가 없으면 오류 본문을 정상 결과처럼 돌려준다.

현재 구현은 MCP 2026-07-28 표준의 나머지 계약도 지원하지 않는다. `server/discover`와 프로토콜 버전 협상, `resultType`, `tools/list` 페이지네이션과 캐싱 힌트(`ttlMs`, `cacheScope`), `tools/call`의 `content`·`structuredContent`·`isError`, SSE 응답 스트림, STDIO 줄 구분 JSON-RPC 프레이밍과 영속 프로세스, `notifications/cancelled`, MRTR `input_required` 결과 처리가 없다. 번들 MCP(`pda-bundle-mcp`)와 소스 프로필(`pda-source`)의 STDIO·HTTP 서버는 레거시 `initialize` 핸드셰이크와 PDA 전용 프레임을 받지만, 최신 표준의 `_meta`·헤더·`server/discover`·`resultType`·캐시 힌트를 구현하지 않는다.

MCP 최신 표준은 2026-07-28 개정이다. 이 개정은 `initialize` 핸드셰이크와 프로토콜 세션을 없애고 요청별 `_meta`로 버전·클라이언트 기능을 전달한다. Streamable HTTP는 GET 스트림과 `Mcp-Session-Id`, `Last-Event-ID` 재개를 제거했고, 서버는 `server/discover`를 반드시 구현해야 한다. 반면 기존 MCP 서버 상당수는 `initialize` 핸드셰이크를 사용하는 레거시 개정(`2025-11-25` 이하)에 머물러 있다. PDA는 최신 표준 서버와 레거시 서버를 모두 지원해야 한다.

## Solution

PDA의 MCP 클라이언트와 서버를 2026-07-28 표준에 맞춘다. 클라이언트는 최신 표준을 먼저 시도하는 듀얼 에라(dual-era) 클라이언트로 구현하고, 상대가 레거시 서버로 확인되면 `initialize` 핸드셰이크 경로로 폴백한다. 번들 MCP, 소스 프로필 MCP, 메일 MCP는 최신 표준 요청과 레거시 클라이언트 요청을 모두 처리한다.

다음 경계는 유지한다.

- MCP HTTP endpoint와 OAuth2 토큰 URL의 HTTPS 요구, TLS 인증서 검증, 리다이렉트 금지, DNS pinning, metadata·link-local·unspecified·multicast·reserved·Teredo 차단은 [ADR-043](../adrs/ADR-043.md)대로 유지한다.
- STDIO command·cwd allowlist, 최소 환경 변수와 격리된 홈 디렉터리, write-only 비밀값, 응답 크기·timeout·동시성 제한을 유지한다.
- MCP 스키마 검증, 도구 효과 분류, 정책·감사, 불신 데이터 처리, `outputSchema` 검증과 중립 위젯 매칭은 [ADR-042](../adrs/ADR-042.md)대로 유지한다.
- 기존 인증 방식(none, Bearer, Header, Query, OAuth2 Client Credentials·Authorization Code)과 401 시 OAuth2 토큰 갱신 1회 재시도는 유지한다.
- 실패·시간 초과·불명확 결과 뒤 도구 호출을 자동 재시도하지 않는다. `input_required` 결과도 자동 재시도하지 않는다.
- `widgets/list`는 MCP 표준에 없는 PDA 전용 확장으로 남긴다. 서버가 이 메서드를 지원하지 않아도 등록·업데이트·도구 발견은 성공해야 한다.
- 설정 YAML, DB 스키마, 마이그레이션은 바꾸지 않는다. 기존 연동과 기존 도구·위젯 데이터는 그대로 사용한다.

## User Stories

사용자 스토리는 [US-24 — MCP 2026-07-28 표준 프로토콜 구현과 레거시 호환](../user_story/US-24.md)에 있다.

## Implementation Decisions

### JSON-RPC 2.0 봉투와 결과 타입

- 모든 MCP 요청·응답·알림은 JSON-RPC 2.0 메시지다. 요청은 `jsonrpc: "2.0"`, `id`(문자열 또는 정수, `null` 금지), `method`, 선택적 `params`를 가진다. 응답은 같은 `id`와 `result` 또는 `error`를 가진다. 알림은 `id`를 넣지 않는다.
- 클라이언트는 요청하지 않은 응답을 보내지 않고, 서버는 클라이언트 요청에 대한 응답만 보낸다. 한 번에 미해결 상태인 요청끼리 `id`가 겹치지 않게 발급한다. 재시도는 새 `id`를 쓴다.
- 성공 결과는 `resultType`을 포함한다. `"complete"`는 최종 결과, `"input_required"`는 추가 입력이 필요한 `InputRequiredResult`다. 클라이언트는 `resultType`이 없는 레거시 응답을 `"complete"`로 취급하되, 알 수 없는 `resultType` 값은 잘못된 응답으로 거부한다.
- JSON-RPC `error` 응답은 성공 결과로 변환하지 않는다. `error.code`와 `error.message`를 확인해 실패로 처리하고, 도구 목록 조회에서는 빈 목록으로 대체하지 않는다. `error.data`와 `error.message`는 불신 데이터이므로 원문을 로그·화면에 그대로 남기지 않는다.
- 프로토콜 오류 코드는 표준 의미를 따른다. `-32020`(`HeaderMismatch`), `-32021`(`MissingRequiredClientCapability`), `-32022`(`UnsupportedProtocolVersion`)는 MCP 예약 코드다. `-32601`(메서드 없음), `-32602`(잘못된 인수), `-32603`(내부 오류)를 사용하고, 새 구현은 레거시 구현 코드 범위 `-32000`~`-32019`를 내보내지 않는다. 레거시 서버가 보내는 `-32002`(리소스 없음)는 클라이언트가 받아들일 수 있다.

### 요청별 `_meta`와 기능 선언

- 클라이언트는 모든 요청의 `params._meta`에 `io.modelcontextprotocol/protocolVersion`과 `io.modelcontextprotocol/clientCapabilities`를 반드시 넣고, `io.modelcontextprotocol/clientInfo`(이름·버전)를 가능한 한 넣는다. `protocolVersion`은 요청에 사용하는 버전 문자열과 같아야 한다.
- PDA의 `clientCapabilities`는 실제로 지원하는 기능만 선언한다. 현재 PDA는 `roots`, `sampling`, `elicitation`을 지원하지 않으므로 빈 객체 `{}`를 선언한다. 확장 기능은 `capabilities.extensions`에 식별자와 설정을 명시한 경우에만 선언한다.
- 서버는 요청의 필수 `_meta` 필드가 없거나 형식이 잘못되면 `-32602`(Invalid params)로 거부한다. HTTP에서는 상태 코드 `400 Bad Request`를 함께 반환한다. 서버는 클라이언트가 선언하지 않은 기능을 요구하지 않으며, 필요한 기능이 없으면 `-32021`과 `data.requiredCapabilities`를 반환한다.
- 서버 결과의 `_meta.io.modelcontextprotocol/serverInfo`는 가능한 한 포함한다. `clientInfo`와 `serverInfo`는 자기 보고 값이므로 표시·로그·디버깅에만 쓰고 보안 결정에 쓰지 않는다.
- `_meta` 키 이름은 MCP 규칙을 따른다. 예약 접두어(`io.modelcontextprotocol/`, `dev.mcp/` 등)를 임의로 쓰지 않고, PDA 전용 키는 충돌하지 않는 역DNS 접두어를 사용한다. `traceparent`, `tracestate`, `baggage`는 OpenTelemetry 형식으로만 사용한다.

### 버전 협상과 `server/discover`

- PDA 클라이언트가 선호하는 최신 버전은 `2026-07-28`이다. 서버는 `server/discover`를 반드시 구현한다. 클라이언트는 첫 요청으로 `server/discover`를 호출해 `DiscoverResult`의 `supportedVersions`, `capabilities`, `_meta.serverInfo`, 선택적 `instructions`를 읽는다.
- 서버가 요청 버전을 지원하지 않으면 HTTP 상태 `400`과 JSON-RPC 오류 `-32022`를 반환한다. `data.supported`에는 서버가 지원하는 버전 목록, `data.requested`에는 요청 버전을 넣는다. 클라이언트는 `supported`에서 상호 지원 버전을 고르고 새 `id`로 요청을 다시 보내거나, 호환 버전이 없으면 오류를 사용자에게 표시한다.
- HTTP 요청 헤더 `MCP-Protocol-Version` 값은 본문 `_meta.io.modelcontextprotocol/protocolVersion` 값과 같아야 한다. 서버는 둘이 다르거나 헤더가 없으면 `400`과 `-32020`을 반환한다. `Mcp-Method`는 모든 요청에, `Mcp-Name`은 `tools/call`·`resources/read`·`prompts/get` 요청에 필수다. 값이 본문의 `method`·`params.name`·`params.uri`와 다르면 같은 오류로 거부한다.
- 서버는 모르는 메서드에 HTTP `404 Not Found`와 JSON-RPC `-32601`을 반환한다. 이 응답은 레거시 HTTP+SSE 서버의 404와 구분하기 위해 JSON-RPC 오류 본문을 포함한다.
- 클라이언트는 서버의 에라(최신/레거시)를 HTTP origin 또는 STDIO 프로세스 단위로 캐시할 수 있다. 캐시한 가정이 실패하면 다시 탐색한다. 에라 캐시는 프로세스 메모리에만 두며 DB에 저장하지 않는다.

### Streamable HTTP 클라이언트

- 클라이언트는 모든 JSON-RPC 요청과 알림을 MCP endpoint에 대한 새 HTTP POST로 보낸다. 본문은 JSON-RPC 메시지 하나만 담는다. JSON-RPC 배치나 클라이언트 응답을 보내지 않는다.
- 요청 헤더에는 `Content-Type: application/json`, `Accept: application/json, text/event-stream`, `MCP-Protocol-Version`, `Mcp-Method`를 넣는다. `tools/call`에는 `Mcp-Name`을 넣는다. 최신 요청에는 `params._meta`를 반드시 넣는다.
- 도구의 `inputSchema`에 `x-mcp-header`가 붙은 파라미터는 `tools/call` 요청에서 `Mcp-Param-{Name}` 헤더로 미러링한다. 값은 문자열·정수·불리언만 허용하고, 헤더로 안전하게 표현할 수 없는 값(비ASCII, 제어 문자, 앞뒤 공백, Base64 센티널과 같은 문자열)은 `=?base64?{UTF-8 Base64}?=` 형식으로 인코딩한다. 값이 `null`이거나 인수에 없으면 헤더를 생략한다. 제약을 위반한 `x-mcp-header` 도구 정의는 도구 목록에서 제외하고 경고를 남긴다. `Mcp-Name`도 같은 인코딩 규칙을 적용한다.
- 서버가 `400`과 `-32020`(HeaderMismatch)으로 거부하면 클라이언트는 `tools/list`로 도구 스키마 변경을 확인한 뒤 새 헤더로 원래 요청을 한 번 다시 보낼 수 있다. 서버가 요청을 처리하기 전에 거부한 경우이므로 부작용은 없다. 다른 이유의 도구 호출 재시도는 금지한다.
- 서버는 요청에 대해 `Content-Type: application/json`의 단일 JSON 객체 또는 `Content-Type: text/event-stream`의 SSE 스트림으로 응답한다. 클라이언트는 두 형식을 모두 처리한다. JSON 응답은 요청 `id`와 일치하는 JSON-RPC 응답이어야 한다. SSE 응답은 `data:` 이벤트를 파싱하고 `:`로 시작하는 주석·keep-alive 줄을 무시한다. 요청과 관련된 `notifications/progress`·`notifications/message`는 받을 수 있지만 원문을 저장·표시하지 않는다. 최종 JSON-RPC 응답이 오면 스트림을 종료한다. 최종 응답 없이 스트림이 끝나면 잘못된 응답으로 실패한다.
- 최신 표준의 Streamable HTTP에서 서버는 SSE 스트림에 독립 JSON-RPC 요청을 보내지 않는다. 클라이언트는 SSE에서 받은 JSON-RPC 요청을 처리하지 않는다. 서버→클라이언트 상호작용은 `input_required` 결과의 `inputRequests`로만 온다.
- 클라이언트는 GET 스트림, `Mcp-Session-Id`, `Last-Event-ID` 재개를 사용하지 않는다. 최신 서버는 GET·DELETE 요청에 `405 Method Not Allowed`를 반환하고 `Mcp-Session-Id`·`Last-Event-ID`를 무시한다. 서버가 보낸 세션 ID를 저장하거나 다른 요청에 붙이지 않는다.
- 클라이언트는 SSE 응답 스트림을 닫아 요청을 취소한다. 스트림을 닫은 뒤 같은 요청을 자동 재시도하지 않는다. 스트림 전체와 개별 메시지 크기에 기존 응답 크기 상한을 적용하고, 상한을 넘으면 스트림을 닫고 실패 처리한다. 요청 timeout은 연결·헤더·본문·SSE 스트림 전체에 적용한다.
- HTTP 상태 코드 `401`은 기존 OAuth2 Client Credentials 흐름에서 토큰 캐시를 비우고 한 번 재시도한다. 그 밖의 `4xx`·`5xx`는 JSON-RPC 오류 본문을 확인해 실패로 처리한다. `401`·`403` 인증 오류는 프로토콜 에라 판단의 근거로 쓰지 않는다.

### 레거시 폴백과 듀얼 에라 클라이언트

- HTTP 클라이언트는 최신 요청(`server/discover`)을 먼저 보낸다. 응답이 `DiscoverResult`이거나 인식 가능한 최신 MCP 오류(`-32020`, `-32021`, `-32022`)이면 최신 서버로 판단한다. `-32022`이면 서버가 알려준 `supported` 버전으로 다시 시도한다. `400`·`404`·`405` 등 응답이 비어 있거나 인식 가능한 최신 MCP 오류가 아니면 레거시 서버로 판단하고 `initialize` 핸드셰이크로 폴백한다. 폴백 판정을 특정 오류 코드 하나에만 묶지 않는다.
- HTTP 레거시 폴백은 `initialize` 요청으로 시작한다. 클라이언트는 `protocolVersion`으로 `2025-06-18`을 제안하고, 서버가 `2025-06-18` 또는 `2025-11-25`를 협상 결과로 반환하면 그 버전으로 계속한다. 그 밖의 버전이면 실패를 표면화한다. 이어서 `notifications/initialized` 알림을 보내고 `202 Accepted`(본문 없음)를 확인한다. 서버가 `Mcp-Session-Id` 헤더를 반환하면 이후 요청에 그대로 붙인다. 이후 요청에는 협상한 `MCP-Protocol-Version` 헤더를 붙인다. 레거시 요청에는 최신 전용 헤더(`Mcp-Method`, `Mcp-Name`, `Mcp-Param-*`)를 요구하지 않는다.
- 레거시 HTTP 응답도 JSON 또는 SSE일 수 있으므로 같은 응답 파서를 사용한다. 레거시 응답에는 `resultType`이 없을 수 있으므로 없는 값을 `"complete"`로 취급한다. `tools/list`의 `nextCursor` 페이지네이션과 `tools/call`의 `content`·`structuredContent`·`isError`는 2025-06-18 이후 형식을 함께 처리한다.
- 2024-11-05의 폐기된 HTTP+SSE 전송(GET endpoint 이벤트로 시작하는 방식)은 폴백 대상에 넣지 않는다. 해당 서버만 지원하면 명확한 오류로 실패하고 GET 스트림을 열지 않는다.
- STDIO 클라이언트는 첫 요청으로 `server/discover`를 보낸다. `DiscoverResult`이면 최신 서버로 판단하고 `supportedVersions`에서 버전을 고른다. `-32020`·`-32021`·`-32022` 같은 인식 가능한 최신 오류면 최신 서버로 판단하고 `-32022`의 `supported` 버전을 사용한다. 그 밖의 오류나 응답 timeout이면 레거시 서버로 판단해 `initialize` 핸드셰이크로 폴백한다. 폴백을 특정 오류 코드 하나에만 묶지 않는다.
- 에라 판정은 서버 프로세스나 HTTP origin의 속성이다. 같은 연동의 후속 요청은 캐시한 에라를 따르고, 실패하면 다시 탐색한다. `server/discover`가 성공한 최신 서버에서 후속 요청이 `-32022`를 반환하면 `supported`에서 버전을 다시 고른다.

### STDIO 전송

- STDIO 클라이언트는 허용된 실행 파일을 셸 없이 자식 프로세스로 실행하고, 자식의 `stdin`·`stdout`으로 줄바꿈으로 구분된 JSON-RPC 메시지를 주고받는다. 메시지 하나는 한 줄이며 내장 줄바꿈을 포함하지 않는다. 클라이언트는 자식 `stdin`에 JSON-RPC 요청·알림만 쓰고 응답을 쓰지 않는다. 서버는 `stdout`에 유효한 MCP 메시지만 쓰고 JSON-RPC 요청을 쓰지 않는다.
- 클라이언트는 연동별로 자식 프로세스를 유지하고 요청 사이에 재사용한다. 요청 ID로 응답을 구분하고, 같은 프로세스에서 알림과 응답이 섞여 와도 해당 요청의 최종 응답만 결과로 사용한다. 서버 `stderr`는 프로토콜로 파싱하지 않고 로그로 남기지 않으며, 파이프가 막히지 않게 읽어 버린다.
- 요청 취소는 `notifications/cancelled`에 취소할 `requestId`를 담아 보낸다. timeout이나 취소 뒤 서버가 응답하지 않으면 기존처럼 프로세스를 종료하고 정리한다. 취소된 요청의 결과는 버린다.
- 종료는 자식 `stdin`을 닫고 정상 종료를 기다린 뒤, 제한 시간 안에 끝나지 않으면 프로세스를 종료하는 순서로 한다. 자식 프로세스가 예기치 않게 종료되면 진행 중 요청을 실패 처리하고 다음 요청에서 새 프로세스를 시작한다. 실패한 도구 호출을 자동으로 다시 보내지 않는다.
- 격리된 임시 홈 디렉터리, 최소 환경 변수, `server.mcp_command_allowlist`·`server.mcp_cwd_allowlist` 검증, STDIO 동시성 1, 응답 크기 상한을 유지한다. 줄 길이 상한은 설정된 응답 크기 상한을 수용해야 하며, 입력 요청 줄과 전체 응답 크기에도 상한을 둔다.
- 번들·소스 서버의 STDIO 프로세스는 EOF까지 요청을 처리하는 영속 루프를 사용한다. 기존의 한 요청 후 종료하는 PDA 전용 프레임은 전송 계층에서 제거한다.

### 도구 목록: 페이지네이션과 캐싱

- 클라이언트는 `tools/list` 응답의 `nextCursor`가 있을 때 같은 메서드에 `cursor`를 넣어 다음 페이지를 요청하고, `nextCursor`가 없을 때 목록을 끝낸다. 커서는 불투명 토큰으로 취급해 파싱·수정하지 않는다. 빈 문자열 커서도 유효한 커서이므로 끝으로 판단하지 않는다. 페이지 수·도구 수·전체 응답 크기에 상한을 두고, 상한을 넘으면 실패 처리한다. 잘못된 커서는 `-32602`로 처리한다.
- 서버는 `tools/list`와 `server/discover`의 `resultType: "complete"` 결과에 `ttlMs`(0 이상 정수, 밀리초)와 `cacheScope`(`"public"` 또는 `"private"`)를 포함한다. `ttlMs`가 없으면 0으로, 음수면 0으로 취급한다. 클라이언트는 응답 수신 시각 기준 `now < received_at + ttlMs` 동안만 신선한 캐시로 사용하고, 만료되면 다시 조회한다. TTL을 백그라운드 폴링 주기로 쓰지 않는다.
- 캐시 키는 메서드와 결과에 영향을 주는 요청 파라미터(예: `cursor`)다. 다른 메서드·파라미터의 요청에 캐시 응답을 재사용하지 않는다. `cacheScope: "private"` 결과는 같은 인증 컨텍스트에서만 재사용하고 다른 토큰·자격 증명과 공유하지 않는다. `inputResponses`·`requestState`를 담은 MRTR 재시도 결과는 캐시하지 않는다. 페이지별로 독립적으로 캐시한다.
- 명시적인 연동 등록·업데이트·재발견은 캐시를 우회해 서버에서 도구 목록을 다시 가져온다. 서버가 `tools/list`를 단일 페이지로 반환해도 클라이언트는 정상 처리한다. PDA 서버는 `nextCursor`를 생략한 단일 페이지를 반환할 수 있고, 커서가 제공되면 `-32602`로 거부한다.
- 서버는 `tools/list` 결과의 도구를 결정적 순서로 반환하도록 노력한다. 클라이언트는 도구 이름·설명·스키마를 불신 데이터로 계속 검증한다. `x-mcp-header` 제약을 위반한 도구는 목록에서 제외한다.

### 도구 호출 결과와 오류

- 클라이언트는 `tools/call` 요청에 `params.name`과 `params.arguments`를 넣고, `params._meta`와 `Mcp-Method`·`Mcp-Name` 헤더를 붙인다. 응답은 `resultType`에 따라 `CallToolResult` 또는 `InputRequiredResult`로 해석한다.
- `CallToolResult`는 `content` 배열을 가진다. 선택적 `structuredContent`는 JSON 값 전체(객체·배열·문자열·숫자·불리언·null)일 수 있고, 선택적 `isError`는 기본 `false`다. 도구에 `outputSchema`가 있으면 서버는 `structuredContent`를 스키마에 맞게 제공해야 하고, 클라이언트는 `structuredContent`를 `outputSchema`로 검증한다. `structuredContent`가 없거나 검증에 실패하면 기존처럼 `tool_output_invalid`로 처리하고 자동 재시도하지 않는다.
- PDA 내부 도구 결과 계약은 `structuredContent`의 JSON 값을 보존하도록 확장한다. 기존 위젯·정책 경로는 객체 결과를 그대로 사용하고, 비객체 구조화 결과도 검증·전달할 수 있어야 한다. 구조화 결과가 없으면 제한된 `content` 블록을 도구 결과로 전달하고, 임의의 텍스트를 구조화 데이터로 파싱하지 않는다. `content` 블록과 `structuredContent`는 모두 불신 데이터로 표시하고 크기 상한을 적용한다.
- 프로토콜 오류(알 수 없는 도구, 잘못된 요청, 서버 내부 오류)는 JSON-RPC `error`로 처리한다. 도구 실행 오류(API 실패, 입력 검증 실패, 비즈니스 로직 오류)는 `isError: true` 결과로 처리하고, 제한된 오류 내용을 모델이 볼 수 있는 도구 오류 결과로 전달한다. `isError: true`는 전송 실패나 결과 불명확이 아니므로 자동 재시도하지 않는다. 감사에는 결과 코드와 해시만 남기고 원문을 남기지 않는다.
- 도구가 `outputSchema`를 제공하면 서버는 구조화 결과와 함께 같은 JSON을 텍스트 `content` 블록에도 담도록 노력한다. 클라이언트는 `outputSchema` 검증에 `content` 텍스트를 사용하지 않는다.
- 도구 이름·설명·`icons`·`annotations`·스키마는 불신 데이터다. 클라이언트는 `annotations`를 도구 사용 결정의 신뢰 근거로 쓰지 않는다. PDA는 서버 아이콘을 렌더하지 않는다.

### MRTR과 `input_required`

- 서버는 `prompts/get`, `resources/read`, `tools/call` 요청에 `resultType: "input_required"` 결과를 반환할 수 있다. 다른 요청에는 이 결과를 반환하지 않는다. `InputRequiredResult`는 `inputRequests`와 `requestState` 중 하나 이상을 포함한다. `requestState`는 서버만 해석하는 불투명 문자열이고, 클라이언트는 내용을 검사·수정·저장하지 않는다.
- PDA 클라이언트는 `elicitation`, `sampling`, `roots` 기능을 선언하지 않는다. 서버는 클라이언트가 선언하지 않은 기능의 `inputRequests`를 보내면 안 된다. PDA는 `input_required` 결과를 받으면 도구 호출을 자동으로 재시도하지 않는다. `inputRequests`가 있으면 사용자 입력 경로가 없으므로 `tool_input_required` 오류로 표면화하고, `requestState`만 있더라도 부작용 중복을 막기 위해 자동 재시도하지 않는다.
- `requestState`는 요청 처리 중에만 메모리에서 다루고 로그·감사·DB에 저장하지 않는다. `inputRequests`와 `requestState`의 원문도 로그에 남기지 않는다.
- 번들·소스 서버는 현재 클라이언트 입력이 필요한 도구를 제공하지 않으므로 `input_required`를 반환하지 않는다. 나중에 이 결과를 반환하려면 `inputRequests`·`requestState` 규칙과 클라이언트 기능 선언 확인을 구현해야 한다.

### 번들·소스·메일 MCP 서버

- 번들 MCP(`pda-bundle-mcp`)와 소스 프로필(`pda-source`)의 STDIO·Streamable HTTP 서버는 JSON-RPC 2.0 메시지와 `_meta` 검증, `server/discover`, `resultType`, `tools/list`의 `ttlMs`·`cacheScope`, `tools/call`의 `CallToolResult`(`content`, 선택적 `structuredContent`, 선택적 `isError`)를 구현한다. 기존 `initialize`·`notifications/initialized` 핸드셰이크도 레거시 클라이언트용으로 유지한다. `server/discover`의 `supportedVersions`는 `["2026-07-28", "2025-06-18"]`를 포함한다.
- 번들·소스 HTTP 서버는 POST만 받고 GET·DELETE에는 `405`를 반환한다. 요청 알림을 받으면 `202 Accepted`와 빈 본문을 반환한다. 요청에는 JSON 응답(`application/json`)을 반환하며, 클라이언트는 서버가 SSE를 선택하는 경우도 처리한다. Origin 헤더가 있으면 허용 목록에 있는 경우에만 받고, 기본 허용 목록은 비어 있어 브라우저 Origin 요청을 `403`으로 거부한다.
- 번들·소스 HTTP 서버는 `MCP-Protocol-Version`과 `_meta.io.modelcontextprotocol/protocolVersion` 일치, `Mcp-Method`·`Mcp-Name` 일치, 필수 `_meta` 필드를 검증한다. 실패는 `400`과 `-32020` 또는 `-32602`로 반환한다. 지원하지 않는 버전은 `400`과 `-32022`(`data.supported`, `data.requested`)로 반환한다. 모르는 메서드는 `404`와 `-32601`로 반환한다. 최신 요청에서 `Mcp-Session-Id`와 `Last-Event-ID`는 무시하고 세션을 만들지 않는다.
- 번들·소스 서버의 `tools/call`은 도구 결과를 `content` 텍스트 블록(JSON 직렬화)과 `structuredContent`에 담는다. 잘못된 인수·범위 거부·도구 실행 실패는 `isError: true` 결과로 반환하고, 알 수 없는 도구·잘못된 요청 형식은 JSON-RPC `-32602`로 반환한다. 내부 오류는 `-32603`으로 반환하며 레거시 `-32000`을 새로 쓰지 않는다.
- 번들·소스 서버가 도구 정의에 포함하는 PDA 전용 효과 필드는 표준 Tool 필드가 아니므로 `_meta`의 PDA 전용 키로 옮기거나 서버 소유 `config_schema["tool_effects"]`로 판정한다. `schema_hash`는 서버가 저장 스키마에서 계산하므로 전송하지 않는다. 표준 클라이언트는 이 필드 없이도 도구를 사용할 수 있어야 한다.
- 메일 MCP(`pda-mail-mcp`)는 FastMCP 4.2.11을 사용한다. 2026-12-30 확인한 FastMCP 4.2.11 소스에서 2026-07-28 modern era(`server/discover`, 요청별 `_meta`, MRTR)와 레거시 핸드셰이크 지원을 확인했다. 구현 단계에서 실제 STDIO·HTTP 프로세스로 최신·레거시 클라이언트 양쪽 상호운용을 검증한다. FastMCP 버전을 바꾸면 공식 문서와 소스에서 대상 버전의 프로토콜 지원을 다시 확인한다.

### 오류·로그·화면

- 전송 계층은 HTTP 상태, JSON-RPC `error.code`, 응답 형식 오류를 구분해 기존 `TransportUnavailable`·`TransportTimeout`과 오류 코드로 매핑한다. 재발견 실패는 기존처럼 API에서 `503 discovery_failed`로 응답하고 서버 로그에 하위 오류 코드와 원인 코드를 남긴다. 원문 오류 메시지·`error.data`·`requestState`·도구 결과 원문은 로그에 남기지 않는다.
- `widgets/list` 호출이 HTTP `404`·JSON-RPC `-32601`·레거시 `-32601`/`-32000`을 반환하면 MCP 제공 위젯이 없는 것으로 처리하고 등록·업데이트·도구 발견을 실패시키지 않는다. 다른 위젯 정의 오류는 기존처럼 개별 건너뛰기 규칙을 따른다.
- 연동 화면의 문구·레이아웃·상태 계약은 바꾸지 않는다. 기존 `loading`·`empty`·`error`·`denied`·`stale`·`degraded` 상태와 저장 유지 동작을 그대로 사용한다. 프로토콜 오류는 기존 발견 실패 오류 안내로 표시하고 원인은 서버 로그 코드로 확인한다.

### 보안·호환·마이그레이션

- 요청 헤더에 들어가는 도구 이름·파라미터 값은 Base64 센티널 규칙으로 인코딩해 CRLF·제어 문자 주입을 막는다. 서버는 인코딩된 `Mcp-Name`·`Mcp-Param-*` 값을 디코딩한 뒤 본문 값과 비교한다.
- SSE 스트림과 JSON 응답의 크기·이벤트 수·줄 길이·전체 시간을 제한한다. 서버가 보낸 알림과 오류 메시지는 불신 데이터로 다루고, 스트림을 닫아 취소한 요청의 늦은 메시지를 결과로 사용하지 않는다.
- STDIO 자식 프로세스는 기존 격리 환경과 allowlist를 유지하고, 영속 프로세스로 바뀌어도 요청 사이에 자격 증명·홈 디렉터리를 재사용하지 않는다. 프로세스 종료·재시작 시 임시 홈을 정리한다.
- 인증 방식과 OAuth2 흐름은 [ADR-030](../adrs/ADR-030.md)을 유지한다. MCP OAuth 2.1 인증 규격의 Protected Resource Metadata·동적 클라이언트 등록·클라이언트 ID 메타데이터 문서는 이 스펙에서 바꾸지 않는다.
- DB 스키마·마이그레이션·설치 YAML 변경은 없다. 기존 연동 행, 저장된 도구·위젯, 비밀값 참조는 그대로 동작한다. 기존 레거시 서버는 자동 폴백으로 계속 사용할 수 있다.
- 롤백은 코드 되돌리기로 가능하다. 되돌리면 최신 표준 서버와의 도구 발견·호출이 다시 실패할 수 있고, 번들·소스 서버를 표준 형식으로 바꾼 변경도 함께 되돌려야 한다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 프로토콜 동작을 확인한다. 내부 함수 이름이나 구현 구조를 고정하지 않는다. "표준 서버에 보내는 메시지가 JSON-RPC 2.0 봉투와 필수 `_meta`·헤더를 갖는가", "JSON-RPC 오류가 빈 도구 목록이 아니라 발견 실패로 나타나는가", "레거시 서버는 `initialize` 폴백으로 계속 동작하는가", "최신 서버와 레거시 서버 양쪽에서 도구 발견·호출이 되는가", "JSON과 SSE 응답을 모두 처리하는가", "페이지네이션으로 모든 도구를 모으는가", "`structuredContent`·`isError`·`input_required`를 구분하는가", "번들·소스 서버가 최신 요청을 표준대로 검증·응답하는가"를 본다.
- **Seam 1 — MCP 전송 경계 (기존 `tests/test_mcp_transports.py`)**: mock HTTP transport로 요청 캡처·JSON/SSE 응답을 반환한다. JSON-RPC 봉투와 고유 `id`, 요청별 `_meta` 필수 필드, `Accept: application/json, text/event-stream`, `MCP-Protocol-Version`·`Mcp-Method`·`Mcp-Name` 헤더, Base64 센티널 인코딩, `x-mcp-header`의 `Mcp-Param-*` 미러링과 잘못된 도구 정의 제외를 확인한다. JSON 응답과 SSE 응답(주석 무시, 요청 관련 알림, 최종 응답 종료, 최종 응답 없는 스트림 실패), JSON-RPC 오류의 실패 처리, `server/discover`와 `-32022` 버전 협상, 레거시 폴백(최신 오류면 폴백 안 함, 비최신 4xx·빈 본문이면 `initialize`·`notifications/initialized`·`202`·`Mcp-Session-Id` 에코), 레거시 JSON-RPC `tools/list` 성공, `widgets/list` 미지원 처리, `nextCursor` 페이지네이션(빈 문자열 커서 포함), `ttlMs`·`cacheScope`, `resultType` 없음·`complete`·`input_required`·미지원 값, `isError`·`structuredContent`·`outputSchema` 검증, `input_required` 자동 재시도 금지, 기존 응답 크기·timeout·pinning·redirect·TLS 검증 회귀를 확인한다.
- **Seam 1b — STDIO 전송 경계 (기존 `tests/test_mcp_transports.py`·`tests/test_source_stdio.py`·`tests/test_mail_mcp_transport.py`)**: 실제 자식 프로세스와 가짜 STDIO 서버로 줄 구분 JSON-RPC 프레이밍, 여러 요청·알림의 `id` 상관, `server/discover` 최신 탐색과 레거시 `initialize` 폴백, `notifications/cancelled`, timeout·취소 시 프로세스 종료, 예기치 않은 종료 뒤 재시작과 도구 호출 비재시도, stderr 무시, 격리 환경·allowlist·응답 크기 상한을 확인한다. FastMCP 4.2.11 기반 메일 MCP 프로세스와의 STDIO·HTTP 상호운용도 기존 seam에서 확인한다.
- **Seam 2 — MCP 관리자·API 경계 (기존 `tests/test_mcp_manager.py`·`tests/test_mcp_manager_transport.py`·`tests/test_mcp_api.py`)**: 최신 서버와 레거시 서버 각각에서 등록·수정·재발견·도구 호출이 성공하는지, JSON-RPC 오류가 `503 discovery_failed`와 원인 로그 코드로 나타나고 빈 도구 목록으로 성공하지 않는지, 페이지네이션으로 모든 도구가 저장되는지, `widgets/list` 미지원·실패가 등록을 막지 않는지, `isError`·`input_required`·`outputSchema` 실패가 도구 결과·오류로 구분되는지, 기존 연동 화면·오류·저장 유지 계약이 유지되는지 확인한다.
- **Seam 3 — 번들·소스 서버 경계 (기존 `tests/test_bundled_clock_mcp.py`·`tests/test_bundled_calendar_mcp.py`·`tests/test_bundled_schedule_mcp.py`·`tests/test_source_stdio.py`)**: 최신 요청의 `_meta`·헤더 검증과 `400`/`-32020`/`-32602` 응답, `server/discover`, `resultType`, `ttlMs`·`cacheScope`, `tools/list` 단일 페이지, `tools/call`의 `content`·`structuredContent`·`isError`, `202` 빈 본문 알림, GET·DELETE `405`, Origin `403`, 지원하지 않는 버전 `400`/`-32022`, 모르는 메서드 `404`/`-32601`, 레거시 `initialize` 호환, 영속 STDIO 줄 구분 루프를 확인한다.
- **Seam 4 — 웹·배포 회귀 (기존 `apps/web/tests/integrations.test.ts`·`apps/web/e2e/integrations.spec.ts`·설치 설정 테스트)**: 화면 문구·레이아웃 변경이 없으므로 기존 연동 오류·저장 유지·재발견 시나리오가 그대로 통과하는지 확인한다. 설정 YAML·DB 스키마 변경이 없으므로 기존 YAML 로더·마이그레이션 테스트를 회귀 실행한다. 실제 서버 기반 E2E는 기존 시나리오를 유지한다.
- 새 테스트 seam을 만들지 않는다. 기존 전송, 관리자·API, 번들·소스 서버, 웹 회귀 seam을 확장한다. 실제 외부 MCP 서버 대상 검증은 사용자 허용 범위에서만 별도 수행한다.

## Out of Scope

- MCP OAuth 2.1 인증 규격 전환(Protected Resource Metadata RFC 9728, 클라이언트 ID 메타데이터 문서, 동적 클라이언트 등록, 리소스 지표). 기존 [ADR-030](../adrs/ADR-030.md) 인증 방식을 유지한다.
- 2024-11-05 폐기 HTTP+SSE 전송 폴백(GET endpoint 이벤트).
- `resources/*`·`prompts/*` 서버 구현, `subscriptions/listen` 장기 알림 스트림, `sampling`·`elicitation`·`roots` 클라이언트 기능. 클라이언트의 프롬프트·리소스 소비는 [MCP 프롬프트·리소스 관리와 모델 활용 스펙](mcp-prompts-resources-spec.md)과 [ADR-045](../adrs/ADR-045.md)에서 다룬다.
- MRTR 입력 UI와 `tools/call` 자동 재시도. PDA는 `input_required`를 오류로 표면화한다.
- `widgets/list`의 표준 확장 승격·이름 변경, 서버 아이콘 렌더, 도구 `annotations` 기반 UI.
- [ADR-043](../adrs/ADR-043.md)의 목적지 신뢰·TLS·리다이렉트·DNS pinning·metadata/link-local 차단 정책 변경, STDIO allowlist·비밀값·스키마·정책·위젯 매칭 정책 변경.
- 메일 MCP의 기능·도구·저장 구조 변경. FastMCP 버전 업그레이드는 프로토콜 상호운용에 필요할 때만 공식 문서와 소스 확인 후 수행한다.
- 실제 외부 MCP 서비스·사설 MCP 서버 대상 테스트(사용자 허용 범위에서만 수행).
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2026-12-30 사용자 지시 원문:
  > "ModelContextProtocole 최신 표준을 정확히 구현하도록 @to-spec 문서 업데이트한다."
- 최신 표준 확인: 2026-12-30 Context7의 `/websites/modelcontextprotocol_io_specification_2026-07-28` 문서와 `modelcontextprotocol/modelcontextprotocol` 저장소 `2026-07-28` 태그(commit `5f5440bb26a62e2cf3440b92da5a667efa03b267`)를 확인했다. 확인한 문서는 `basic/index.mdx`, `basic/versioning.mdx`, `basic/transports/streamable-http.mdx`, `basic/transports/stdio.mdx`, `server/discover.mdx`, `server/tools.mdx`, `server/utilities/pagination.mdx`, `server/utilities/caching.mdx`, `basic/patterns/mrtr.mdx`, `schema/2026-07-28/schema.ts`다. 레거시 비교는 `2025-11-25` 전송 문서를 참고했다.
- 진단 근거: 앞선 MCP HTTP 진단에서 PDA 클라이언트가 `jsonrpc`·`id`·`_meta` 없는 `tools/list`를 보내고, 레거시 서버가 HTTP 200 JSON-RPC 오류를 반환하면 `_items()`가 이를 빈 도구 목록으로 해석하는 것을 확인했다. 같은 서버에 JSON-RPC `tools/list`를 보내면 도구 목록이 정상 반환됐다. 이 스펙은 그 원인을 표준 메시지·오류 처리·레거시 폴백으로 해결한다.
- 현재 코드 기준선: `packages/mcp/src/pda_mcp/transports.py`의 HTTP·STDIO 전송은 비표준 `{"method": ...}` 메시지와 `Accept: application/json`만 사용한다. `packages/mcp/src/pda_mcp/manager.py`의 `_refresh`는 도구 목록 조회 실패를 `discovery_failed`로 처리하지만, 전송 계층이 JSON-RPC 오류를 빈 목록으로 돌려주면 성공으로 처리한다. `packages/mcp/src/pda_mcp/bundled/http.py`, `bundled/__main__.py`, `sources/__main__.py`는 레거시 핸드셰이크와 PDA 전용 프레임을 함께 받는다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다. 런타임 코드·테스트·마이그레이션은 변경하지 않았다. 구현과 검증은 별도 작업에서 수행한다.
- `docs/specs/mcp-private-network-trust-spec.md`, `docs/specs/mcp-schema-widget-spec.md`, `docs/adrs/ADR-042.md`, `docs/adrs/ADR-043.md`의 범위 밖 항목 중 표준 MCP JSON-RPC 전송 호환을 제외한 부분은 이 스펙과 [ADR-044](../adrs/ADR-044.md)가 다룬다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| FR-11 "STDIO, Streamable HTTP, 원격 인증, 연동 등록/활성/삭제/도구 검색, 스키마 및 정책 검증" | MCP 전송·인증·등록·도구 검색·스키마·정책 | FR-11, ADR-016, ADR-030, ADR-042, ADR-044 | 유지·구체화(표준 2026-07-28과 레거시 폴백 추가) | Seam 1~4, `tests/test_mcp_*`, `tests/test_bundled_*`, `tests/test_source_stdio.py` |
| FR-11 "STDIO는 실행 파일과 고정 인수·작업 디렉터리·비밀 접근을 제한" | STDIO allowlist·격리 환경·비밀 비노출 | FR-11, ADR-006, ADR-030, ADR-043, ADR-044 | 유지 | `tests/test_mcp_transports.py`, `tests/test_source_stdio.py` |
| FR-11 "MCP HTTP endpoint·OAuth2 토큰 URL의 HTTPS·SSRF 목적지 검증, 사설·루프백 허용, TLS 검증·리다이렉트 금지·DNS pinning·metadata/link-local 차단" | MCP HTTP 목적지 신뢰 경계 | FR-11, ADR-039, ADR-043, ADR-044 | 유지 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| FR-11 "MCP HTTP 인증 방식 none/Bearer/Header/Query/OAuth2와 write-only 비밀값" | 기존 인증·비밀값 저장·401 재시도 | FR-11, ADR-030, ADR-044 | 유지 | `tests/test_mcp_transports.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| FR-11 "도구별 inputSchema/outputSchema 검증, 스키마 지문, fail closed, 중립 위젯 매칭, widgets/list 자동 판단" | 스키마·위젯·정책 계약 | FR-11, ADR-042, ADR-044 | 유지·`structuredContent` 정규화와 `widgets/list` 미지원 처리 구체화 | `tests/test_mcp_schema_widgets.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| FR-11 "결과가 불명확하면 자동 재실행하지 않는다", ADR-006/017 | 도구 호출 비재시도·정책 | FR-11, ADR-006, ADR-017, ADR-044 | 유지·`input_required`에도 적용 | `tests/test_mcp_manager.py`, `tests/test_chat_tool_boundaries.py` |
| ADR-043/FR-11 "표준 MCP JSON-RPC 전송 호환은 범위 밖" | MCP 표준 프로토콜 구현 | 새 스펙(이 문서), ADR-044, FR-11 | 변경: 새 스펙으로 이관(2026-12-30 사용자 지시) | 이 스펙 Testing Decisions |
| ADR-030 "동적 클라이언트 등록·protected resource metadata 자동 검색은 범위 밖" | 기존 OAuth2 입력 방식 | ADR-030, ADR-044 | 유지 | 이 스펙 Out of Scope |
| US-17·US-23 "공인·사설·루프백 MCP 즉시 사용, 연동 화면 오류·저장 유지" | 즉시 사용·화면 계약 | US-17, US-23, US-24, ADR-043, ADR-044 | 유지 | `apps/web/tests/integrations.test.ts`, `apps/web/e2e/integrations.spec.ts` |
| 2026-12-30 사용자 지시 "ModelContextProtocole 최신 표준을 정확히 구현" | MCP 2026-07-28 클라이언트·서버 구현과 레거시 호환 | 이 스펙, ADR-044, US-24, FR-11 | 신규 추가 | 구현·검증 완료(2026-12-30). 증거는 [작업 기록](../work-orders/mcp-protocol-standard/README.md) |
