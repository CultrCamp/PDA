# WidgetRail 전용 위젯 표시와 placement 제거 스펙

- **출처**: 2026-12-27 사용자 지시(`@to-spec`) — [ADR-019](../adrs/ADR-019.md)를 정본으로 [ADR-015](../adrs/ADR-015.md)를 정비하고 구현을 맞춘다.
- **관련**: [ADR-015](../adrs/ADR-015.md), [ADR-019](../adrs/ADR-019.md), [ADR-038](../adrs/ADR-038.md), [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [FR-13](../srs/FR-13.md), [US-14](../user_story/US-14.md), 스펙 이슈 [#293](https://github.com/CultrCamp/PDA/issues/293)
- **상태**: 설계 문서 및 구현 기준. 구현 이슈 #294–#297과 후속 정리 #369에서 코드·문서·테스트를 반영했고, 검증 증거는 아래 Testing Decisions와 요구사항 보존 대응표에 기록한다.

## Problem Statement

대화 화면에서 모델이 만든 위젯이 WidgetRail(위젯 스테이지)이 아니라 채팅 말풍선 안에 표시되고, WidgetRail은 비어 있다. 실제 모델 응답 로그의 widget part는 1건이며 `placement` 필드가 없다. 그런데도 위젯이 말풍선에 나타나고 WidgetRail은 사용되지 않는다.

- 서버는 widget part에 `placement`가 없으면 `inline`을 기본값으로 채운다.
- 프론트엔드는 `screen`이 아닌 widget part를 말풍선 안에 렌더링하고, WidgetRail은 `screen`만 받는다.
- 모델 프롬프트와 `widget.render` 도구는 placement를 요구하지 않고, 번들 MCP 위젯 템플릿도 전부 `inline`이라 실제 운영에서 `screen`을 만드는 경로가 없다.
- [ADR-019](../adrs/ADR-019.md)는 LLM structured widget을 대화 말풍선과 분리해 WidgetRail에 Sticky로 표시하는 것을 정본 계약으로 정하고 있다. 제품에는 "대화 인라인 위젯"이나 placement로 표시 위치를 고르는 개념이 없다.

## Solution

[ADR-019](../adrs/ADR-019.md)를 정본으로 위젯 표시 계약을 정리하고 구현을 맞춘다.

- 모든 채팅 widget part는 WidgetRail에만 표시한다. 채팅 말풍선과 대화 이력의 메시지 본문은 text part만 표시한다.
- widget part의 `placement`(`inline`/`screen`) 개념을 모델 응답, 프롬프트, `widget.render` 도구, 위젯 엔진, MCP 위젯 스펙·레지스트리, 저장 레코드, API·이벤트 payload, 프론트엔드 타입, 연동 설정 UI에서 제거한다.
- WidgetRail은 현재 응답의 모든 widget part를 표시하고, 새 위젯 payload가 올 때까지 직전 위젯 세트를 유지(Sticky)하며 독립 스크롤한다. 부분 응답(`chat.part`), 완료 응답, 새로고침·이력 재생, 다른 기기 표시가 같은 계약을 따른다.
- 기존 위젯의 정제 HTML·템플릿·가이드라인·source·data는 보존하고, DB의 placement 컬럼은 전방향 마이그레이션으로 제거한다.

## User Stories

사용자 스토리는 [US-14 — 대화 위젯의 WidgetRail 전용 표시와 placement 제거](../user_story/US-14.md)에 있다.

## Implementation Decisions

- **정본 결정**: [ADR-019](../adrs/ADR-019.md)를 정본으로 한다. [ADR-015](../adrs/ADR-015.md)의 2026-12-27 추가 승인 절과 [ADR-038](../adrs/ADR-038.md)이 placement 관련 이전 서술을 대체한다. 위젯 읽기 전용, 3경로 렌더(template·guideline·generated), JSONC 응답 봉투, parts 검증·텍스트 폴백, `chat.part` 이벤트 순서, 저장·재생, 도구 실행 루프, 보안은 유지한다.
- **표시 표면**: 채팅 화면에서 LLM structured widget을 표시하는 곳은 WidgetRail 하나다. 말풍선·ChatDrawer 본문·대화 이력 메시지 본문은 text part만 렌더한다. WidgetRail은 현재 응답의 모든 widget part를 순서대로 표시한다.
- **Sticky/재생**: WidgetRail은 새 widget part 세트가 도착할 때까지 마지막 위젯 세트를 유지한다. 텍스트만 있는 후속 턴은 기존 위젯을 유지하고, 새 widget part 세트가 오면 교체한다. 대화 전환 시 비운다. 부분 응답 `chat.part`, 완료 응답, 새로고침·이력 재생, 다른 기기 표시가 같은 계약을 따른다.
- **placement 제거**: widget part 응답 스키마, Main 프롬프트, `widget.render` 입력·결과, 위젯 엔진 요청·렌더 결과, MCP 위젯 스펙·레지스트리, 번들 위젯 템플릿, 저장 widget record, API 응답, `chat.part` payload, 프론트엔드 타입, 연동 설정 위젯 목록 UI에서 placement를 제거한다.
- **레거시 호환**: 외부 MCP 템플릿이나 이전 모델 출력이 레거시 `placement` 키를 보내더라도 위젯을 잃지 않도록 입력에서는 무시한다. 새 출력·저장·API 응답에는 placement를 포함하지 않는다.
- **저장과 마이그레이션**: 위젯 레코드는 정제 HTML, 템플릿 해시, 위젯 버전, mode, widget_id, 템플릿·가이드라인·source·data를 계속 보존한다. Alembic 전방향 마이그레이션으로 `widget_instance.placement`와 `widget_registry.placement` 컬럼 및 체크 제약을 제거한다. 기존 위젯 내용은 보존하고 이력 재생이 계속 동작해야 한다.
- **UI 정리**: 연동 설정의 위젯 목록에서 "화면/인라인" placement 배지를 제거한다. 모드·버전·활성 상태 표시는 유지한다.
- **문서 정합화**: [ADR-015](../adrs/ADR-015.md)와 [ADR-038](../adrs/ADR-038.md), 이 스펙, [US-14](../user_story/US-14.md)를 이번 작업에서 작성·갱신한다. 남은 SRS·IA·디자인/응답 명세의 placement·inline·screen 서술은 구현 이슈에서 이 계약에 맞춰 정리한다. 역사적 사용자 스토리(US-05.5, US-11.16)는 보존하고 US-14가 대체한다.
- **범위 밖**: WidgetRail 레이아웃·시각 디자인·브레이크포인트, 승인 카드 상호작용, 위젯 sanitize·CSP·샌드박스 정책, `근거` 배지·근거 칩 의미.

## Testing Decisions

- 좋은 테스트는 외부에서 관찰 가능한 동작을 확인한다. 내부 필터 구현이 아니라 "위젯이 어디에 표시되고 어디에 표시되지 않는가", "placement 없이도 위젯이 보존되는가", "이력·다른 기기에서 같은가"를 본다.
- **Seam 1 — 브라우저 E2E(최상위 seam)**: 기존 채팅 E2E의 스크립트 모델 응답(`/widget`, `/widget-single`, `/widget-legacy`, `/widget-slow`) seam을 그대로 쓴다. 새 seam을 만들지 않는다. `/widget`은 placement 없는 generated 위젯 2건이 말풍선이 아닌 WidgetRail에 표시되는 것을 두 기기 동기화·새로고침·이력 상세에서 확인한다. `/widget-single`은 로그 사례와 같은 placement 없는 generated 위젯 1건 회귀 시나리오를 확인한다. `/widget-legacy`는 레거시 `placement`(`inline`·`screen`)가 포함된 응답이 단일 페이지의 WidgetRail에 표시되고 말풍선에는 widget이 없음을 확인한다. `/widget-slow`는 단일 기기에서 취소·중단 턴(US-14.20) 후 위젯이 남지 않는 시나리오를 확인한다.
- **Seam 2 — 서버 계약 테스트**: 기존 parts 검증, 위젯 엔진, chat worker, chat widget tool, widget persistence 테스트 seam을 사용한다. placement 없는 widget part의 검증·렌더·저장·`chat.part` payload, 레거시 placement 무시, 3경로·폴백·취소 동작을 확인한다.
- **Seam 3 — 마이그레이션·레지스트리 테스트**: 기존 PGlite/PostgreSQL 마이그레이션·persistence·MCP manager/API 테스트 선례를 따른다. 마이그레이션 전후 위젯 내용 보존, placement 컬럼 제거, placement 없는 번들/외부 위젯 발견·렌더, 연동 위젯 목록 UI를 확인한다.
- **단위 테스트**: 프론트엔드 위젯 파트 헬퍼와 실시간 이벤트 추적 테스트를 placement 없는 위젯 기준으로 갱신한다. 연동 화면 테스트에서 placement 배지가 사라졌는지 확인한다.
- 기존 테스트 fixture가 `screen` placement를 주입해 통과하던 공백을 없애고, placement가 없는 실제 모델 응답을 기준으로 한다.

## Out of Scope

- WidgetRail의 레이아웃·시각 디자인·브레이크포인트·토큰 변경.
- 승인 요청 카드 등 상호작용형 위젯의 상호작용 모델 변경.
- 위젯 sanitize·CSP·샌드박스·읽기 전용 정책 변경.
- `근거` 배지·근거 칩의 의미 변경.
- 새 MCP 데이터소스나 위젯 템플릿 추가.
- 과거 사용자 스토리(US-05.5, US-11.16) 문장 수정. US-14가 대체 사실을 기록한다.

## Further Notes

- 2026-12-27 사용자 지시: ADR-019를 정본으로 ADR-015를 업데이트하고, ADR-019에 맞춰 구현을 바꾸는 이슈를 만든다. "위젯은 한 건이며 inline 위젯이란 개념은 없다."
- 근거 로그(2026-12-27 구현 전): `chat_response`의 widget part는 `generated` 1건이고 `placement`가 없다. 구현 전 코드는 placement 누락 시 `inline`을 채우고, 프론트엔드는 `inline` 위젯을 말풍선에 렌더링하며 WidgetRail은 `screen`만 받았다. 번들 MCP 위젯 템플릿 3종도 모두 `inline`이었고 모델 프롬프트·`widget.render` 도구 설명은 placement를 요구하지 않았다.
- 구현 이슈: [#294](https://github.com/CultrCamp/PDA/issues/294) WidgetRail 전용 표시, [#295](https://github.com/CultrCamp/PDA/issues/295) 모델·도구·저장 계약 placement 제거, [#296](https://github.com/CultrCamp/PDA/issues/296) MCP 레지스트리·번들·연동 화면 정리, [#297](https://github.com/CultrCamp/PDA/issues/297) DB 컬럼 제거·데이터 모델 갱신 — 2026-12-28 기준 반영 완료. 후속 정리: [#369](https://github.com/CultrCamp/PDA/issues/369) 잔존 레이블·문서·E2E·이력 조회 검증 보강.
- 이 스펙 발행 자체는 구현·검증 완료를 뜻하지 않으며, 구현 상태와 검증 증거는 위 상태와 Testing Decisions, 요구사항 보존 대응표에 기록한다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| [ADR-015](../adrs/ADR-015.md) 2026-12-22 결정 "대화 인라인과 전용 화면 양쪽 표시, placement 메타데이터" | 위젯 표시 위치와 표시 계약 | ADR-015 2026-12-27 추가 승인, [ADR-038](../adrs/ADR-038.md) | 변경: WidgetRail 전용, placement 제거 (2026-12-27 사용자 지시) | `apps/web/tests/widgets.test.ts`, `apps/web/e2e/chat.spec.ts` |
| [ADR-019](../adrs/ADR-019.md) 2026-12-23 결정 3 `WidgetRail` | LLM structured widget을 대화 말풍선과 분리해 WidgetRail에서 Sticky·독립 스크롤 | ADR-019 유지, [ADR-038](../adrs/ADR-038.md) | 유지·정본 | `apps/web/tests/widgets.test.ts`, `apps/web/e2e/chat.spec.ts` |
| [ADR-015](../adrs/ADR-015.md) 2026-12-26 추가 승인 placement(`inline` 기본, `screen`) | widget part 검증·저장·렌더 위치 | ADR-015 2026-12-27 추가 승인, [ADR-038](../adrs/ADR-038.md) | 변경: placement 제거, 레거시 입력 무시 | `tests/test_widget_persistence.py`, `tests/test_widget_engine.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_api.py` |
| [ADR-015](../adrs/ADR-015.md) 2026-12-22·26 읽기 전용, 3경로 렌더, JSONC 응답 봉투, parts 검증·폴백, `chat.part` 순서, 저장·재생, 도구 루프, 보안 | 위젯 계약의 나머지 불변식 | ADR-015 유지 | 유지 | `tests/test_widget_persistence.py`, `tests/test_widget_engine.py`, `apps/web/tests/widgets.test.ts` |
| [US-05.5](../user_story/US-05.md), [US-11.16](../user_story/US-11.md) placement 표시 요구 | 위젯 표시 위치 | [US-14](../user_story/US-14.md) | 대체: 원문 보존, US-14가 대체 사실 기록 (2026-12-27 사용자 지시) | US-14 및 위 E2E·단위 테스트 |
| [FR-06](../srs/FR-06.md) "대화 인라인·전용 화면에 표시할 수 있다", [FR-13](../srs/FR-13.md)·[IA](../IA.md) "대화 인라인" | 위젯 표시 위치 요구 | #294, #295 | 변경 완료: WidgetRail 전용으로 정리(FR-06·FR-13·IA 갱신) | `apps/web/e2e/chat.spec.ts`, `apps/web/tests/widgets.test.ts`, 서버 계약 테스트 |
| [DATA_MODEL](../DATA_MODEL.md) `widget_registry.placement`, `widget_instance.placement` | 위젯 저장 스키마 | #297 | 변경 완료: 컬럼·제약 제거, Alembic `0038_drop_widget_placement` 반영 | `tests/test_migrations.py`(0038 업그레이드·다운그레이드 왕복), `tests/test_widget_persistence.py` |
