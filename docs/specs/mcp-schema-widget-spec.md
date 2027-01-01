# MCP 스키마 검증과 중립 모델 위젯 매칭 스펙

- **출처**: 2026-12-29 사용자 지시(`@to-spec`) — MCP 도구의 `inputSchema` 호출·검증, `inputSchema`/`outputSchema` 저장·출력 검증, `outputSchema` 기반 중립 모델 위젯 템플릿 생성과 도구 1:1 매칭, 위젯 없는 출력의 불신 데이터 처리. 2026-12-30 추가 지시 — 위젯 지원 옵션(`widget_enabled`) 제거, 등록·업데이트 시 위젯 지원 자동 판단.
- **관련**: [ADR-015](../adrs/ADR-015.md), [ADR-016](../adrs/ADR-016.md), [ADR-019](../adrs/ADR-019.md), [ADR-038](../adrs/ADR-038.md), [ADR-042](../adrs/ADR-042.md), [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [US-20](../user_story/US-20.md), [대화 응답 포맷 스펙](reply-format-spec.md), [WidgetRail 전용 위젯 표시 스펙](widget-rail-spec.md)
- **상태**: 구현 반영. 검증 명령·결과와 미검증 항목은 [작업 기록](../work-orders/mcp-schema-widget/README.md)을 따른다. 설계 문서이며 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

MCP 서버는 도구마다 `inputSchema`로 호출 인수의 구조를, 선택적으로 `outputSchema`로 구조화 출력의 구조를 선언한다. 그런데 현재 PDA는 모델에게 도구의 실제 `inputSchema`가 아니라 범용 `payload` 봉투를 도구 파라미터로 보여 준다. 모델은 스키마를 보지 못한 채 인수를 만들고, 서버는 객체 여부와 크기 같은 일반 형식만 검사한다. 스키마에 맞지 않는 인수가 MCP 서버로 전달되거나 늦게 실패한다.

MCP가 등록되거나 업데이트될 때 서버는 도구의 `inputSchema`와 `outputSchema`를 저장하지 않는다. `outputSchema`는 발견 응답에서 버려진다. 그래서 서버는 MCP가 약속한 출력 구조를 검증할 수 없고, 그 스키마를 이용해 위젯을 만들 수도 없다.

`outputSchema`가 있는 도구의 결과도 검증된 구조화 데이터로 표시되지 않는다. 모델이 매 턴 `widget.render`를 호출하거나 generated 위젯을 만들어야 하고, 도구와 위젯이 1:1로 연결되지 않아 같은 도구의 결과가 매번 다른 화면이 된다. 매칭된 위젯이 없으면 검증되지 않은 MCP 출력은 불신 데이터로만 모델에 전달되고 화면에는 구조화 표시가 없다. `widgets/list` 확장을 제공하지 않는 공개 MCP는 위젯을 아예 얻지 못한다.

연동마다 `widget_enabled` 위젯 지원 옵션을 사용자가 직접 켜고 꺼야 한다. 위젯은 이제 서버가 `widgets/list`와 `outputSchema`에서 자동으로 판단·생성할 수 있으므로 이 수동 옵션은 불필요하다. 옵션이 꺼져 있으면 MCP가 제공한 위젯도 보이지 않고, 공개 MCP처럼 위젯을 제공하지 않는 연동에서는 켜도 얻는 것이 없다.

## Solution

MCP 등록·업데이트·재발견(refresh) 때 도구별 `inputSchema`(필수)와 `outputSchema`(선택)를 검증해 저장한다.

모델은 도구의 `inputSchema`를 그대로 도구 파라미터로 받아 호출한다. 서버는 도구 호출 준비와 실행 단계에서 인수를 `inputSchema`로 검증하고, 맞지 않으면 MCP 서버를 호출하지 않고 거부한다.

`outputSchema`가 있는 도구는 실행 결과의 구조화 출력을 `outputSchema`로 검증한다. 통과한 결과만 검증된 구조화 데이터로 다룬다.

`outputSchema`가 있는 도구마다 중립 모델이 도구 설명·`inputSchema`·`outputSchema`를 입력으로 읽기 전용 위젯 템플릿을 만든다. 템플릿은 기존 위젯 템플릿 검증을 통과한 뒤 해당 도구와 1:1로 매칭해 저장한다. 검증된 도구 출력이 도착하면 서버가 매칭된 위젯을 렌더해 기존 WidgetRail 경로로 표시한다.

매칭된 위젯이 없으면(도구에 `outputSchema`가 없거나, 생성이 실패·대기 중이거나, 위젯이 제거된 경우) 도구 출력은 위젯으로 자동 렌더하지 않고 기존 `믿을 수 없는 데이터` 채널로만 취급한다.

`widget_enabled` 위젯 지원 옵션은 없앤다. 서버가 등록·업데이트·재발견 때 `widgets/list` 제공 여부와 `outputSchema` 도구 유무로 위젯 지원을 자동 판단하고, 지원되는 위젯을 저장·생성한다.

## User Stories

사용자 스토리는 [US-20 — MCP 스키마 검증과 중립 모델 위젯 매칭](../user_story/US-20.md)에 있다.

## Implementation Decisions

- **스키마 저장**: MCP 연동 도구 저장소(`integration_tool`)에 `input_schema`와 `output_schema`(JSONB)를 추가한다. 등록·업데이트·재발견 때 MCP `tools/list`의 `inputSchema`와 `outputSchema`(선택)를 받은 그대로 저장하고, `inputSchema`가 없으면 `{"type":"object"}` 기본값으로 저장한다(2027-01-01 사용자 지시, [MCP 스키마 소비와 사용자 MCP 결과 전달 스펙](mcp-schema-consume-result-delivery-spec.md)). 스키마 지문(해시)은 서버가 저장된 스키마에서 계산하고, 도구 정의 지문과 위젯 재생성 판단에 쓴다. MCP가 보낸 `schema_hash` 값만 믿지 않는다. 마이그레이션 직후 스키마가 없는 기존 행은 다음 refresh로 스키마가 채워질 때까지 모델 도구 목록에서 제외한다(fail closed).
- **스키마 소비와 인스턴스 검증**: MCP 스키마 문서는 외부 문서(OpenAPI 문서처럼)로 보고 검사·거부하지 않는다([ADR-017](../adrs/ADR-017.md)). 스키마가 선언한 제약 중 서버가 이해하는 키워드만 인수·출력 인스턴스 검증에 강제하고, 모르는 키워드·깨진 제약·원격/미해결 `$ref`는 무시하며 네트워크 참조를 해석하지 않는다. 검증 깊이·노드 한도를 넘으면 데이터를 거부하지 않고 검증만 중단한다. `resource_id` 예약 속성과 충돌하는 도구만 거부한다(`tool_schema_invalid`). 한 도구의 스키마 오류는 같은 연동의 다른 도구 발견을 막지 않는다.
- **모델 호출 인수**: MCP 도구의 모델 노출 파라미터(`LLMToolDefinition.parameters`)는 저장된 `inputSchema`다. 기존의 범용 `payload` 봉투는 없앤다. `resource_id`는 계속 서버가 주입하고 모델이 보낸 `resource_id`는 거부한다. Main 프롬프트는 도구 인수를 제공된 `inputSchema`에 맞춰야 한다고 명시한다. `widget.render` 같은 서버 native 도구의 스키마는 바꾸지 않는다.
- **인수 검증**: `ToolService`의 준비(prepare)와 실행(execute) 단계에서 모델 인수를 `inputSchema`로 검증한다. 실패하면 `invalid_arguments`로 거부하고 MCP 도구를 호출하지 않으며 감사에 남긴다. 준비 이후 스키마나 도구 정의가 바뀌면 기존처럼 `tool_definition_changed`로 실행을 거부한다. 인수 해시는 검증된 인수를 기준으로 계산한다. 인수 크기 상한(현재 16KB)은 유지한다.
- **출력 검증**: `outputSchema`가 있는 도구는 실행 결과의 표준 MCP `structuredContent`(전송 계층이 정규화한 구조화 결과)를 `outputSchema`로 검증한다. 통과한 결과만 정상 결과로 모델과 위젯 경로에 넘긴다. 실패하면 `tool_output_invalid` 도구 오류로 처리하고 자동 재시도하지 않으며, 결과를 검증된 데이터나 위젯 데이터로 넘기지 않는다. 감사에는 오류 코드와 결과 해시만 남기고 원문은 남기지 않는다. 쓰기 효과가 있는 도구는 기존 불명확 결과 규칙(자동 재실행 금지)을 유지한다. `outputSchema`가 없는 도구는 출력 검증을 하지 않고 기존처럼 불신 데이터로만 다룬다.
- **중립 모델 위젯 생성**: `outputSchema`가 있는 도구마다 중립 모델이 Jinja2 위젯 템플릿을 만든다. 입력은 도구 이름·설명·`inputSchema`·`outputSchema`다. 도구 설명과 스키마는 불신 데이터로 표시하고 그 안의 지시를 따르지 않게 한다. 호출은 기존 등록 LLM을 단일 Gateway/router/슬롯으로 쓰되 현재 캐릭터 페르소나·대화 이력·기억·감정/성격 엔진·도구를 컨텍스트에 넣지 않은 중립 컨텍스트다(ADR-013/020과 #12 계약의 중립 호출 방식). 프롬프트는 버전·역할·입출력 스키마 manifest를 가진 파일로 관리한다. 출력은 `template` 하나만 담은 엄격한 JSON이고 길이 상한을 둔다. 생성된 템플릿은 기존 위젯 템플릿 검증(샌드박스 파싱, 크기 상한)을 통과해야 저장한다.
- **생성 시점과 실패 처리**: 등록·업데이트 refresh에서 도구와 스키마를 저장한 뒤, `outputSchema`가 있고 스키마·설명 지문이 바뀌었거나 매칭 위젯이 없는 도구에 대해 생성을 시도한다. 생성은 최선 노력(best-effort)이며 기존 timeout·취소·사용량/비용 정책을 따른다. Gateway가 바쁘거나 LLM을 쓸 수 없거나 생성·검증이 실패해도 MCP 등록·업데이트와 도구 사용은 실패하지 않고 계속된다. 이 경우 위젯은 없고 해당 도구 출력은 불신 데이터로 취급한다. 다음 등록·업데이트·refresh에서 다시 시도한다. 주기적 백그라운드 재생성은 두지 않는다. 생성 시도와 결과(성공/실패 코드, 스키마·템플릿 해시, 사용량)를 감사에 기록하고 원문·비밀은 남기지 않는다.
- **1:1 매칭 저장**: 중립 모델이 만든 위젯은 `widget_registry`에 저장하되 도구와 1:1로 묶는다. `widget_registry`에 `tool_name`(nullable, 연동 내 unique), `origin`(`mcp`/`neutral`), `schema_fingerprint`를 추가한다. 생성 위젯은 `origin=neutral`, `mode=template`, 도구에서 결정적으로 파생한 `widget_id`, 도구당 최대 1개다. 스키마나 설명이 바뀌면 기존 매칭 위젯을 새 템플릿으로 교체하고 버전을 올린다. 새 템플릿 생성·검증이 실패하면 낡은 매칭 위젯을 제거해 오래된 템플릿이 쓰이지 않게 한다. 도구나 연동이 삭제되면 매칭 위젯도 삭제한다. MCP가 `widgets/list`로 제공하는 기존 위젯은 `origin=mcp`, `tool_name` 없음으로 저장한다. 중립 생성 위젯과 MCP 제공 위젯 모두 별도 capability 플래그 없이 자동으로 발견·저장된다. 비활성 연동의 도구는 노출되지 않으므로 위젯도 쓰이지 않는다.
- **위젯 지원 자동 판단과 `widget_enabled` 제거**: 연동 모델·생성/수정 API·연동 화면·DB에서 `widget_enabled` 옵션을 제거하고, 전방향 마이그레이션으로 `integration.widget_enabled` 컬럼을 삭제한다. 등록·업데이트·재발견 때 서버는 모든 활성 연동에 대해 `widgets/list`를 시도하고 `outputSchema`가 있는 도구의 중립 위젯을 생성한다. `widgets/list`를 지원하지 않거나 호출이 실패하면 MCP 제공 위젯이 없는 것으로 자동 판단하며 등록·업데이트를 실패시키지 않는다(결과만 기록). 반환된 위젯 정의는 개별 검증해 유효한 것만 저장하고 잘못된 정의는 건너뛴다. 위젯 지원 여부는 별도 토글이 아니라 저장된 위젯(MCP 제공·중립 생성)과 `outputSchema` 도구에서 파생한다. `GET /integrations/{id}/widgets`는 활성 연동의 저장된 위젯을 모두 반환한다. 기존 `widget_enabled=false` 연동도 다음 refresh부터 같은 자동 판단을 받는다. 연동 화면은 토글 대신 자동 판단된 위젯 지원 상태·목록을 표시하고, `widget_discovery_failed` 등록 실패 오류는 없앤다.
- **매칭 위젯 사용**: 도구 호출이 성공하고 출력이 `outputSchema` 검증을 통과했으며 매칭 위젯이 활성 상태면, 서버가 그 위젯을 검증된 구조화 결과를 `data`로 기존 `WidgetEngine` 샌드박스에서 렌더한다. 렌더 결과는 기존 위젯 part 저장·`chat.part` 발행·WidgetRail 표시·다른 기기/이력 재생 경로를 그대로 따른다. 턴의 도구 호출 순서대로 붙이고, 취소·세대 폐기 시 위젯 part를 내보내지 않는다. 렌더 실패·타임아웃 시 기존처럼 위젯만 생략하고 텍스트를 유지한다. 모델에는 기존처럼 도구 결과를 불신 데이터로 전달한다. 스키마 검증과 매칭 위젯이 데이터에 지시 권한이나 도구 권한을 부여하지 않는다.
- **위젯이 없을 때**: 매칭 위젯이 없으면(도구에 `outputSchema` 없음, 생성 실패·대기, 위젯 제거 등) 도구 출력을 자동으로 위젯으로 렌더하지 않는다. 기존 `untrusted_data: true` 도구 결과 채널로만 모델에 전달하고 기존 prompt injection 방어를 유지한다. 기존 ADR-015의 3경로(template·guideline·generated)와 `widget.render` 도구는 그대로 유지한다.
- **API·UI·문서**: 연동 도구 API는 저장된 `input_schema`와 `output_schema`를 반환한다(크기 상한 안). 위젯 목록 API는 매칭 위젯의 `tool_name`과 `origin`을 노출한다. 연동 화면에서 `widget_enabled` 토글을 제거하고 자동 판단된 위젯 지원 상태·목록을 표시한다. 스키마·생성 위젯 상세 표시는 이번 범위에서 최소화한다. 새 오류 코드(`tool_schema_invalid`, `tool_output_invalid`)의 한국어 안내를 추가한다. Alembic 전방향 마이그레이션으로 컬럼을 추가·제거하고 downgrade로 되돌린다. 기존 위젯과 메시지 part 데이터는 보존한다. FR-11·FR-06·AGENT_SPEC·DATA_MODEL·SECURITY·ADR(015/016 또는 신규 ADR) 정합화는 구현 작업에서 이 스펙을 기준으로 반영한다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 동작만 확인한다. "모델이 보는 도구 파라미터가 저장된 `inputSchema`와 같은가", "스키마에 맞지 않는 인수는 MCP 호출 전에 거부되는가", "`outputSchema`에 맞지 않는 결과는 오류로 처리되고 위젯이 생기지 않는가", "검증된 결과가 매칭 위젯으로 WidgetRail과 이력에 표시되는가", "위젯이 없으면 불신 데이터로만 전달되는가", "등록·업데이트가 생성 실패로 실패하지 않는가"를 본다. 내부 헬퍼 구조는 고정하지 않는다.
- **Seam 1 — MCP 등록·refresh·API 계약 (기존 manager/API seam)**: `MockMCPTransport` 또는 가짜 HTTP MCP와 가짜 중립 LLM(기존 provider store·HTTP mock 또는 주입한 생성기)을 쓴다. 기존 `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_mcp_postgres.py`, `tests/test_mcp_widgets.py`, `tests/test_mcp_manager_transport.py` 선례를 따른다. `inputSchema`/`outputSchema` 저장과 API 노출, 도구 변경 시 지문 갱신, `outputSchema` 도구에만 생성 시도, 1:1 저장·재생성·제거, 생성 실패·바쁨·타임아웃 시 등록·업데이트 성공, 스키마 그대로 저장·스키마 문서로 도구를 거부하지 않음·인스턴스 불일치 검출·`resource_id` 예약 속성 도구 거부, `widgets/list` 미지원·실패 시 등록·업데이트 성공과 MCP 위젯 없음, 잘못된 위젯 정의 건너뛰기, `widget_enabled` 옵션·컬럼 부재와 자동 판단을 확인한다. 연동 화면 토글 제거는 기존 `apps/web/tests/integrations.test.ts`, `apps/web/tests/integration-card.test.ts`, `apps/web/tests/ui-copy.test.ts` 선례를 따른다.
- **Seam 2 — 모델 도구 호출·정책·출력 검증·위젯 렌더 (기존 ToolService/채팅 루프 seam)**: 가짜 Main Provider와 가짜 MCP transport를 쓴다. 기존 `tests/test_mcp_tool_bridge.py`, `tests/test_chat_tool_loop.py`, `tests/test_chat_tool_boundaries.py`, `tests/test_chat_widget_tool.py`, `tests/test_chat_worker.py`, `tests/test_widget_persistence.py`, `tests/test_tool_policy.py` 선례를 따른다. LLM 도구 정의 `parameters`가 `inputSchema`와 일치하고 `payload` 봉투가 없는지, prepare/execute에서 인수 검증·`resource_id` 위조 거부·스키마 변경 시 거부, 출력 검증 실패 코드·무재시도·감사, 통과 결과의 자동 매칭 위젯 렌더·저장·`chat.part`·이력 재생(도구 재실행 없음), 위젯 없음·생성 실패 시 불신 데이터만 전달, 취소 시 위젯 미발행, 렌더 실패 폴백을 확인한다.
- **Seam 3 — 중립 위젯 생성 프롬프트·호출 (기존 중립 호출 seam)**: `tests/test_character_card_fill.py`의 가짜 router/transport·provider store·슬롯 저장소 선례를 따른다. 메시지가 중립 컨텍스트(캐릭터·대화 이력·기억·감정/성격·도구 없음)인지, 도구 설명·스키마가 불신 데이터로 표시되는지, 엄격한 JSON `template`만 파싱하는지, 템플릿 샌드박스·크기 검증 실패 시 위젯이 저장되지 않는지, 단일 Gateway 슬롯·타임아웃·취소·사용량 정책을 따르는지, 프롬프트 번들 manifest가 계약과 맞는지 확인한다. `tests/test_agent_manifest.py` 선례를 따른다.
- **Seam 4 — 마이그레이션·저장소**: 기존 `tests/test_migrations.py`, `tests/test_mcp_postgres.py` 선례를 따른다. Alembic 업그레이드·다운그레이드 왕복, 기존 행 보존과 스키마 없는 도구의 fail closed, 1:1 unique 제약, `integration.widget_enabled` 컬럼 제거, 기존 위젯·메시지 part 보존을 확인한다. 기준 스키마 fixture가 필요하면 함께 갱신한다.
- 새 테스트 seam은 만들지 않는다. 기존 API·manager, ToolService·채팅 루프, 중립 호출, 마이그레이션 seam을 확장한다. 매칭 위젯 표시는 기존 WidgetRail 경로를 그대로 쓰므로 새 브라우저 E2E는 두지 않고 기존 위젯 E2E·단위 테스트 회귀와 서버 계약 테스트로 확인한다. API 필드 추가가 프런트엔드 타입에 닿으면 기존 `apps/web/tests/integrations.test.ts`류 단위 테스트만 갱신한다.

## Out of Scope

- 표준 MCP JSON-RPC 전송(initialize 핸드셰이크, SSE, `Mcp-Session-Id` 등) 호환 작업은 [MCP 2026-07-28 표준 프로토콜 구현 스펙](mcp-protocol-standard-spec.md)과 [ADR-044](../adrs/ADR-044.md)에서 다룬다.
- 새 MCP 데이터소스 추가, 메일 MCP 위젯 제공, 소스 프로필 MCP의 `outputSchema` 추가.
- 마이그레이션 downgrade에서 과거 `widget_enabled` 값 복원. 컬럼만 기본값으로 되살린다.
- 위젯 상호작용(버튼·모달), WidgetRail 레이아웃·디자인, sanitize·CSP·샌드박스 정책 변경.
- native(비-MCP) 도구의 입출력 스키마 검증.
- 주기적 백그라운드 위젯 재생성, 스키마에서 샘플 데이터를 합성해 템플릿을 시험 렌더하는 기능.
- 실제 유료 LLM 호출과 실제 외부 MCP 연동 테스트(사용자 허용 범위에서만 수행).
- FR-11·FR-06·AGENT_SPEC·DATA_MODEL·SECURITY·ADR 정합화의 이번 스펙 작성 범위 외 편집(구현 작업에서 수행).
- GitHub 이슈 생성 또는 기존 이슈 변경(`to-spec` 규칙).

## Further Notes

- 2026-12-29 사용자 지시 원문:
  > "@to-spec 스펙을 업데이트한다. 모델이 MCP를 콜할때: 모델은 inputSchema를 이용해 call 해야 한다. inputSchema를 이용해 검증해야 한다. MCP가 등록되거나 업데이트 될 때: MCP의 inputSchema와 outputSchema를 저장한다. outputSchema가 제공되는 도구는 그 출력을 outputSchema를 이용해 검증해야 한다. outputSchema를 이용해 중립 모델이 위젯 템플릿을 만들고 도구와 1:1로 매칭해서 그 위젯을 사용해야 한다. 위젯이 없으면 `믿을 수 없는 데이터`로 취급한다."
- 2026-12-30 사용자 지시 원문:
  > "@to-spec 추가 스펙: 이 변경으로 위젯 지원 옵션은 필요 없어졌다. 등록시/업데이트시 자동으로 위젯 지원 여부를 판단한다."
- 구현 전 기준선(현재 코드): MCP 도구는 `MCPToolArguments`의 범용 `payload`로 모델에 노출되고, `IntegrationTool`은 `name`·`description`·`schema_hash`·`effect`만 저장하며 `inputSchema`/`outputSchema`는 저장하지 않는다. `MCPManager` refresh는 `outputSchema`를 버린다. 모델 도구 파라미터는 `argument_type`에서 만들고, 위젯 레지스트리는 MCP `widgets/list` 정의만 담는다. 연동마다 `widget_enabled` 수동 옵션이 있고 이 옵션이 켜져야만 `widgets/list`를 발견한다.
- 공개 MCP는 `widgets/list` 확장을 제공하지 않으므로 `widget_enabled`만으로는 위젯을 얻지 못한다. 이 스펙의 중립 모델 매칭 위젯은 표준 `tools/list`의 `outputSchema`만으로 동작한다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.
- 2027-01-01·2027-01-02 사용자 지시로 스키마 문서 검증(fail closed)과 사용자 등록 MCP 결과 redaction 부분이 [MCP 스키마 소비와 사용자 MCP 결과 전달 스펙](mcp-schema-consume-result-delivery-spec.md)으로 대체됐다. 중립 위젯 생성·1:1 매칭·자동 판단은 유지한다.
- 스펙 작성 단계에서는 런타임 코드·마이그레이션·테스트를 변경하지 않았다. 구현·검증은 [작업 기록](../work-orders/mcp-schema-widget/README.md)의 T1~T9에서 수행하고 결과를 기록한다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 사용자 지시 2026-12-29 "모델은 inputSchema를 이용해 call 해야 한다 / inputSchema를 이용해 검증해야 한다" | 모델 도구 파라미터는 저장된 `inputSchema`, 호출 전 인수 검증 | 이 스펙 "모델 호출 인수"·"인수 검증", FR-11 후속 | 신규 (2026-12-29 사용자 지시) | Seam 2 테스트: `tests/test_tool_schema.py`, `tests/test_mcp_schema_widgets.py`, `tests/test_mcp_tool_bridge.py`, `tests/test_chat_tool_loop.py` |
| 사용자 지시 "MCP가 등록되거나 업데이트 될 때 inputSchema와 outputSchema를 저장한다" | 등록·갱신 시 스키마 저장 | 이 스펙 "스키마 저장", DATA_MODEL 후속 | 신규 | Seam 1·4 테스트: `tests/test_mcp_manager.py`, `tests/test_mcp_postgres.py`, `tests/test_migrations.py` |
| 사용자 지시 "outputSchema가 제공되는 도구는 그 출력을 outputSchema를 이용해 검증해야 한다" | 출력 구조화 결과 검증과 실패 처리 | 이 스펙 "출력 검증", SECURITY 후속 | 신규 | Seam 2 테스트: `tests/test_mcp_schema_widgets.py`, `tests/test_tool_schema.py` |
| 사용자 지시 "outputSchema를 이용해 중립 모델이 위젯 템플릿을 만들고 도구와 1:1로 매칭해서 그 위젯을 사용해야 한다" | 중립 생성·1:1 매칭·자동 렌더 | 이 스펙 "중립 모델 위젯 생성"·"1:1 매칭 저장"·"매칭 위젯 사용" | 신규 | Seam 1·2·3 테스트: `tests/test_mcp_schema_widgets.py`, `tests/test_tool_widget_generation.py`, `tests/test_chat_tool_loop.py` |
| 사용자 지시 "위젯이 없으면 믿을 수 없는 데이터로 취급한다" | 매칭 위젯이 없을 때 불신 데이터 채널만 사용 | 이 스펙 "위젯이 없을 때", SECURITY §4 유지 | 신규 | Seam 2 테스트: `tests/test_mcp_schema_widgets.py`, `tests/test_chat_tool_loop.py` |
| 사용자 지시 2026-12-30 "위젯 지원 옵션은 필요 없어졌다. 등록시/업데이트시 자동으로 위젯 지원 여부를 판단한다" | `widget_enabled` 옵션·컬럼 제거, 등록·갱신 시 자동 판단 | 이 스펙 "위젯 지원 자동 판단과 `widget_enabled` 제거", DATA_MODEL·FR-11·IA 후속 | 변경: 수동 옵션 제거·자동 판단 (2026-12-30 사용자 지시) | Seam 1·4 테스트: `tests/test_mcp_manager.py`, `tests/test_mcp_api.py`, `tests/test_migrations.py`, 웹 연동 화면 테스트: `apps/web/tests/integrations.test.ts`, `apps/web/tests/ui-copy.test.ts` |
| [ADR-015](../adrs/ADR-015.md) 3경로 렌더·읽기 전용·샌드박스·sanitize·렌더 실패 폴백·저장/재생 | 위젯 보안과 표시 불변식 | ADR-015 유지, 이 스펙이 매칭 위젯 경로를 추가 | 유지 | 기존 위젯 테스트 + Seam 2 |
| [ADR-016](../adrs/ADR-016.md) MCP 관리자·`widget_enabled`·`widgets/list` 위젯 | 기존 MCP 위젯 발견과 사용 | 이 스펙 "위젯 지원 자동 판단과 `widget_enabled` 제거", ADR-016 후속 | 변경: `widget_enabled` 제거·자동 판단 (2026-12-30 사용자 지시) | 기존 MCP 위젯 테스트 + Seam 1·4 |
| [ADR-019](../adrs/ADR-019.md)/[ADR-038](../adrs/ADR-038.md) WidgetRail 전용·placement 없음 | 위젯 표시 위치 | 유지 | 유지 | 기존 위젯 E2E·단위 테스트 |
| [FR-11](../srs/FR-11.md) MCP 스키마·정책 검증·외부 응답 불신 | 스키마·정책·불신 데이터 | 이 스펙에서 구체화, FR-11 구현 시 동기화 | 유지·구체화 | Seam 1·2 |
