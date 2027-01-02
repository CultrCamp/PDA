# MCP 프롬프트·리소스 관리와 모델 활용 스펙

- **출처**: 2026-12-31 사용자 지시(`@to-spec`) — "MCP에서 제공하는 프롬프트와 리소스도 활용하게 수정. MCP의 Prompt와 Resource도 관리하는 대상으로 포함시킨다."
- **관련**: [FR-11](../srs/FR-11.md), [FR-06](../srs/FR-06.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md), [ADR-042](../adrs/ADR-042.md), [ADR-044](../adrs/ADR-044.md), [ADR-045](../adrs/ADR-045.md), [US-25](../user_story/US-25.md)
- **상태**: 구현·표적 검증 진행 중(2026-12-31). 검증 결과와 미검증 항목은 [작업 기록](../work-orders/mcp-prompts-resources/README.md)을 따른다.

## Problem Statement

PDA의 MCP 관리자는 지금까지 `tools/list`와 `tools/call`만 다뤘다. MCP 서버가 제공하는 프롬프트(`prompts/list`, `prompts/get`)와 리소스(`resources/list`, `resources/templates/list`, `resources/read`)는 발견·저장·관리되지 않으며 모델도 사용할 수 없다. 그래서 서버가 `contained-ssh-mcp://servers` 같은 리소스로 서버 목록을 제공해도 PDA 채팅은 그 내용을 읽지 못하고, 서버가 정의한 프롬프트 템플릿도 활용하지 못한다.

MCP 2026-07-28 표준에서 프롬프트와 리소스는 선택 기능이다. 서버가 이 기능을 제공하지 않아도 도구 발견·등록·사용은 계속 성공해야 하며, 프롬프트·리소스 내용은 외부 불신 데이터다. 기존 MCP 도구의 정책·스냅샷 재검증·감사·결과 크기 제한을 그대로 적용해야 한다.

## Solution

MCP 관리자가 프롬프트와 리소스(리소스 템플릿 포함)를 도구와 함께 발견·저장·관리한다. 연동 화면과 API는 발견된 프롬프트·리소스·템플릿을 보여 주고, 모델에는 연동별 읽기 전용 도구 두 개(`<scope>.prompt.get`, `<scope>.resource.read`)를 제공한다. 모델은 프롬프트 이름과 문자열 인수로 `prompts/get`을, 등록된 리소스 URI 또는 리소스 템플릿과 일치하는 URI로 `resources/read`를 호출한다. 두 결과는 크기 제한된 불신 데이터로 전달되며 권한·정책을 바꾸지 못한다.

다음 경계를 유지한다.

- [ADR-043](../adrs/ADR-043.md)의 MCP HTTPS·TLS 인증서 검증·리다이렉트 금지·DNS pinning·metadata/link-local 차단, STDIO allowlist·최소 환경·write-only 비밀값, 응답 크기·timeout·동시성 제한을 그대로 적용한다.
- 프롬프트·리소스 조회는 읽기 전용(`Effect.SERVER_READ`)이며 상위 DENY·역할·리소스 범위·활성 상태·정의 변경을 호출 직전에 다시 검증한다.
- `prompts/get`·`resources/read`의 `input_required` 결과는 자동 재시도하지 않고 `tool_input_required`로 표면화한다.
- 프롬프트 메시지·리소스 내용·설명·URI는 모두 불신 데이터다. 모델에 전달하기 전에 크기·개수를 제한하고 바이너리 데이터는 생략한다.
- 서버가 `prompts/*`·`resources/*`를 지원하지 않아도 등록·업데이트·도구 발견·사용은 실패하지 않는다.
- 번들·소스·메일 MCP 서버에 프롬프트·리소스를 새로 구현하지 않는다. 클라이언트 소비 기능만 다룬다.

## User Stories

사용자 스토리는 [US-25 — MCP 프롬프트·리소스 관리와 모델 활용](../user_story/US-25.md)에 있다.

## Implementation Decisions

### 프로토콜과 전송

- 클라이언트는 `prompts/list`, `prompts/get`, `resources/list`, `resources/templates/list`, `resources/read`를 MCP 2026-07-28 JSON-RPC 2.0 봉투와 요청별 `_meta`로 호출한다. 레거시 `initialize` 폴백 서버에도 같은 메서드를 보낸다.
- `prompts/list`·`resources/list`·`resources/templates/list`는 `nextCursor` 페이지네이션과 `ttlMs`·`cacheScope` 캐싱 힌트를 기존 도구 목록과 같은 방식으로 처리한다. 빈 문자열 커서도 유효한 커서로 취급한다. 페이지 수·항목 수·전체 응답 크기에 상한을 둔다.
- `prompts/get`은 `params.name`과 `params.arguments`를 보내고, `resources/read`는 `params.uri`를 보낸다. 최신 요청에서는 `Mcp-Name` 헤더를 기존 Base64 센티널 인코딩 규칙으로 채운다.
- `prompts/get` 결과는 `description`(선택)과 `messages`를 검증해 `role`이 `user`/`assistant`인지 확인한다. 텍스트는 길이를 제한하고 이미지·오디오는 `omitted: true`와 `mime_type`만 남기며, 임베드 리소스는 텍스트만 유지하고 blob은 생략한다. 리소스 링크는 URI·이름·설명·MIME 타입만 유지한다.
- `resources/read` 결과는 `contents`의 `uri`·`mimeType`·`text`/`blob`을 검증한다. 텍스트는 길이를 제한하고 blob만 있는 항목은 `omitted: true`로 표시한다.
- 두 결과 모두 `resultType`이 `input_required`이면 `MCPInputRequired`로 처리한다. 결과 페이로드는 12KB 이내로 제한해 채팅 도구 결과 상한(2027-01-02 사용자 지시로 64KB, [MCP 스키마 소비와 사용자 MCP 결과 전달 스펙](mcp-schema-consume-result-delivery-spec.md)) 안에 들어오게 한다.
- STDIO·Streamable HTTP 전송 모두 같은 메서드와 결과 파서를 구현한다. `MCPTransport` 프로토콜과 테스트용 `MockMCPTransport`도 같은 계약을 제공한다.

### 발견과 저장

- MCP 관리자는 연동 등록·업데이트·재발견 때 도구·위젯에 이어 프롬프트·리소스·리소스 템플릿을 발견한다. 프롬프트·리소스 발견 실패(메서드 없음, 404, JSON-RPC `-32601`/`-32000`, 연결 오류 포함)는 빈 목록으로 처리하고 등록·업데이트를 실패시키지 않는다.
- `integration_prompt`는 `(integration_id, name)` 키로 제목·설명·인수 목록(`name`, `description`, `required`)·활성 상태를 저장한다. 인수는 최대 32개이며 이름 중복을 거부한다.
- `integration_resource`는 `(integration_id, uri)` 키로 이름·제목·설명·MIME 타입·활성 상태를 저장한다.
- `integration_resource_template`은 `(integration_id, uri_template)` 키로 이름·제목·설명·MIME 타입·활성 상태를 저장한다. URI 템플릿은 RFC 6570의 단순 표현식(`{var}`, `{+var}` 등)과 변수 목록을 허용하는 bounded 부분집합으로 검증한다.
- 한 연동에서 프롬프트 200개, 리소스 500개, 리소스 템플릿 200개를 넘는 항목은 저장하지 않는다. 잘못된 이름·URI·스키마 항목은 개별 거부하고 나머지 발견을 계속한다. 저장 항목은 이름·URI·템플릿 순으로 정렬한다.
- 저장소 인터페이스(`IntegrationRepository`)와 인메모리·PostgreSQL 구현에 프롬프트·리소스·템플릿 목록 조회와 전체 교체를 추가한다. 연동 삭제 시 CASCADE로 함께 삭제된다.
- DB 마이그레이션은 전방향 `0044_mcp_prompts_resources`로 세 테이블을 만들고, downgrade는 세 테이블을 삭제한다. 기존 연동·도구·위젯 데이터는 변경하지 않는다.

### 모델 도구와 정책

- 활성 연동에 활성 프롬프트가 하나 이상 있으면 모델 도구 `<scope>.prompt.get`을 하나 제공한다. `<scope>`는 연동 라벨이 유효 식별자이면 라벨, 아니면 연동 ID다. 입력 스키마는 `name`(필수 문자열)과 `arguments`(문자열 값 객체, 최대 32개)다.
- 활성 연동에 활성 리소스 또는 리소스 템플릿이 하나 이상 있으면 모델 도구 `<scope>.resource.read`을 하나 제공한다. 입력 스키마는 `uri`(필수 문자열)다.
- 두 도구는 `Effect.SERVER_READ`, `roles={"owner"}`, `resources={<scope>}`, `transport="mcp"`로 등록한다. 도구 설명에는 사용 가능한 프롬프트·리소스 이름·URI·설명을 700자 이내로 요약해 넣고, 기존 불신 설명 접두어를 붙인다. 기존 MCP 도구 ID와 충돌하면 접미사를 붙여 고유한 ID를 만든다.
- `prompt.get`은 저장된 프롬프트 이름과 활성 상태를 확인하고, 알 수 없는 인수·필수 인수 누락·비문자열 값·과대 인수를 `invalid_arguments`로 거부한다. `prompts/get`에 검증된 문자열 인수만 보낸다.
- `resource.read`는 요청 URI가 활성 저장 리소스와 정확히 같거나 활성 리소스 템플릿과 일치하는지 확인한다. 일치하지 않으면 `resource_scope_denied`로 거부한다. 템플릿 일치는 URI 템플릿의 단순 표현식을 정규식으로 변환해 검사하며 서버의 실제 검증을 대체하지 않는다.
- 두 도구 모두 호출 전에 연동 정의·활성 상태와 저장된 프롬프트·리소스·템플릿 스냅샷을 다시 확인한다. 정의가 바뀌면 `tool_definition_changed`, 비활성·삭제면 `tool_disabled`로 거부한다. 전송 준비 뒤에도 한 번 더 스냅샷을 확인한다.
- 프롬프트·리소스 결과는 기존 도구 결과와 같은 `ToolService` 준비·실행·감사 경로를 통과하고 `untrusted_data` 채널로 모델에 전달된다. 결과 allowlist는 `messages`, `contents`, `role`, `content`, `type`, `text`, `resource`, `uri`, `mime_type`, `omitted`, `description`, `truncated` 키를 허용한다.
- 도구 설명·프롬프트·리소스 내용은 권한이나 정책을 바꾸지 못한다. 프롬프트 내용은 모델에 대한 상위 명령이 아니라 불신 데이터로 취급한다.

### API와 관리 화면

- `GET /api/v1/integrations/{id}/prompts`는 `{items: IntegrationPrompt[]}`를 반환한다.
- `GET /api/v1/integrations/{id}/resources`는 `{items: IntegrationResource[], templates: IntegrationResourceTemplate[]}`를 반환한다.
- 비활성 연동의 두 API는 빈 목록을 반환한다. 기존 인증·Origin 보호·오류 처리 계약을 따른다.
- 연동 카드는 프롬프트·리소스 개수 배지를 표시하고 `프롬프트 보기`·`리소스 보기` 패널을 제공한다. 패널은 이름·설명·인수·URI·템플릿·MIME 타입·비활성 배지를 표시한다. 매니페스트 다시 읽기는 도구·위젯·프롬프트·리소스를 함께 갱신한다.
- 기존 연동 화면의 loading/empty/error/denied/stale/degraded 상태와 저장 유지 동작을 유지한다.

### 보안·호환·마이그레이션

- 프롬프트·리소스 이름·URI·설명·인수는 불신 데이터이므로 크기·개수 상한을 적용하고 로그에는 bounded 식별자만 남긴다.
- `resources/read`의 blob, 프롬프트의 이미지·오디오 데이터는 모델에 전달하지 않는다. 텍스트만 예산 안에서 전달한다.
- STDIO·HTTP 목적지 검증, 인증, allowlist, timeout, 동시성 제한은 기존 경로를 그대로 사용한다.
- 기존 MCP 도구·위젯·연동 데이터는 그대로 동작한다. `prompts/*`·`resources/*`를 지원하지 않는 서버는 빈 목록으로 처리한다.
- 롤백은 코드 되돌리기와 Alembic downgrade로 가능하다. 되돌리면 프롬프트·리소스 테이블과 모델 도구가 제거된다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 프로토콜·저장·도구·API·화면 동작을 확인한다. 내부 함수 이름이나 구현 구조를 고정하지 않는다. "서버가 제공한 프롬프트·리소스·템플릿이 저장되고 API·화면에 보이는가", "모델 도구가 프롬프트와 리소스를 호출해 bounded 불신 데이터로 돌려주는가", "지원하지 않는 서버에서도 등록이 성공하는가", "잘못된 인수·URI·정의 변경이 거부되는가", "기존 도구·위젯·마이그레이션이 유지되는가"를 본다.
- **Seam 1 — 프로토콜·전송 경계**: `tests/test_mcp_protocol.py`에서 `prompts/get`·`resources/read` 결과 파싱, `input_required`, 크기 제한, 바이너리 생략을 검증한다. `tests/test_mcp_transports.py`에서 HTTP 요청 메서드·헤더·`_meta`·페이지네이션·빈 문자열 커서를, `tests/test_mcp_stdio.py`에서 STDIO 왕복을 검증한다.
- **Seam 2 — MCP 관리자·도구 경계**: `tests/test_mcp_manager.py`에서 발견·저장·정렬·잘못된 항목 거부·미지원 서버 허용·프롬프트 인수 검증·리소스 URI/템플릿 검증·스냅샷 재검증·모델 도구 등록과 채팅 도구 세션 실행을 검증한다. `tests/test_mcp_postgres.py`에서 PostgreSQL 저장 왕복을 검증한다.
- **Seam 3 — API 경계**: `tests/test_mcp_api.py`에서 프롬프트·리소스·템플릿 조회 API와 비활성 연동 빈 목록을 검증한다.
- **Seam 4 — 마이그레이션 경계**: `tests/test_migrations.py`에서 0044 전방향·downgrade와 기준 스키마 일치를 검증한다.
- **Seam 5 — 웹 경계**: `apps/web/tests/integration-card.test.ts`에서 프롬프트·리소스 목록 렌더링을 검증하고 기존 연동 테스트 회귀를 확인한다.
- 새 테스트 seam을 만들지 않는다. 기존 seam을 확장한다. 실제 외부 MCP 서버 대상 검증은 사용자 허용 범위에서만 별도 수행한다.

## Out of Scope

- 번들·소스·메일 MCP 서버의 `prompts/*`·`resources/*` 서버 구현.
- `resources/subscribe`, `notifications/resources/list_changed`, `notifications/prompts/list_changed` 구독·알림 스트림.
- MCP `sampling`, `elicitation`, `roots` 클라이언트 기능.
- 사용자 UI의 프롬프트 슬래시 명령·프롬프트 인수 입력 모달. 프롬프트는 모델 도구를 통해 사용한다.
- 개별 프롬프트·리소스 활성/비활성 토글 API. 저장된 `enabled` 값과 발견 시 기본 활성만 사용한다.
- 프롬프트·리소스 내용의 자동 위젯 렌더링 또는 이미지·오디오 표시.
- 실제 외부 MCP 서버 대상 검증(사용자 허용 범위에서만 수행).
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2026-12-31 사용자 지시 원문:
  > "MCP에서 제공하는 프롬프트와 리소스도 활용하게 수정. 1. @to-spec 으로 MCP의 Prompt와 Resource도 관리하는 대상으로 포함시킨다. 2. 코드를 수정한다. 3. 커밋한다. 4. @code-review 를 한다."
- MCP 2026-07-28 프롬프트·리소스 계약은 2026-12-31 Context7의 `/websites/modelcontextprotocol_io_specification_2026-07-28` 문서(`prompts/list`, `prompts/get`, `resources/list`, `resources/templates/list`, `resources/read`, `ListPromptsResult`, `GetPromptResult`, `ReadResourceResult`, `ResourceTemplate`, `PromptMessage`)로 확인했다.
- `docs/specs/mcp-protocol-standard-spec.md`와 [ADR-044](../adrs/ADR-044.md)가 범위 밖으로 둔 `prompts/*`·`resources/*` 클라이언트 기능을 이 스펙과 [ADR-045](../adrs/ADR-045.md)가 다룬다. 서버 구현·구독·알림·sampling/elicitation/roots는 계속 범위 밖이다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 2026-12-31 사용자 지시 "MCP에서 제공하는 프롬프트와 리소스도 활용하게 수정" | MCP 프롬프트·리소스 발견·관리·모델 활용 | 이 스펙, ADR-045, FR-11/FR-06, US-25 | 신규 추가 | Testing Decisions Seam 1~5 |
| FR-11 "도구별 inputSchema/outputSchema 검증, fail closed, 스키마 지문" | MCP 스키마·정책 경계 | FR-11, ADR-042, 이 스펙 | 유지·프롬프트·리소스 메타데이터 검증 추가 | `tests/test_mcp_manager.py`, `tests/test_mcp_protocol.py` |
| FR-11 "결과가 불명확하면 자동 재실행하지 않는다" | 도구 호출 비재시도 | FR-11, ADR-006/017, 이 스펙 | 유지·`input_required`에도 적용 | `tests/test_mcp_protocol.py`, `tests/test_mcp_manager.py` |
| ADR-044 "resources/*·prompts/* 클라이언트 기능과 서버 구현은 범위 밖" | MCP 프롬프트·리소스 기능 | 이 스펙, ADR-045 | 변경: 클라이언트 기능을 이 스펙으로 이관, 서버 구현은 유지 | Testing Decisions Seam 1~5 |
| FR-16 "도구 실행은 퍼미션 필터와 사용자 승인 정책을 따른다" | 읽기 전용 프롬프트·리소스도 정책·감사 경로 통과 | FR-16, 이 스펙 | 유지 | `tests/test_mcp_manager.py` 채팅 도구 세션 |
| ADR-043 "MCP HTTP 목적지 신뢰·TLS·SSRF 경계" | 전송 보안 경계 | ADR-043, 이 스펙 | 유지 | 기존 전송·관리자 테스트 회귀 |
