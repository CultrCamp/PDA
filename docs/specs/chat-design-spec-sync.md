# 채팅 화면 디자인 스펙 정합화 — HEAD v2.0과 초안 v2.1 병합 스펙

- **출처**: 2026-12-26 사용자 지시(`@to-spec`) — HEAD에 없는 초안 내용을 충돌 해소와 함께 반영한다.
- **관련**: [chat.md](../design/specs/chat.md), [ADR-015](../adrs/ADR-015.md), [ADR-017](../adrs/ADR-017.md), [ADR-019](../adrs/ADR-019.md), [ADR-027](../adrs/ADR-027.md), [COLOR_SCHEME](../COLOR_SCHEME.md), [US-12](../user_story/US-12.md)
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

현재 HEAD의 [chat.md](../design/specs/chat.md)(v2.0)에는 `Normal`/`SFW` 화면 모드, 전송 대기 UI와 대화 영역의 `응답 중지` 버튼, `CONFIRM` 승인 요청 카드, degraded 콘솔 진단 로그 같은 최신 결정이 들어 있다. 별도 초안(v2.1)에만 있는 내용은 빠져 있다.

- 프론트엔드 컴포넌트 분해 계약(Atomic·Domain 컴포넌트와 `Widget/*` 구성)
- 브레이크포인트 수치와 컴포넌트 Variant 축(`Viewport=Stage|Compact`, `Layout=Desktop|Fold|Mobile`)
- [ADR-027](../adrs/ADR-027.md) 의미론적 색 토큰 매핑, 간격·반경, `Pretendard`/`D2Coding` 타이포그래피, WCAG 2.2 AA 접근성 기준
- 디자인 산출물(Penpot 페이지 구성, Figma 원본, 관련 ADR) 참조

또한 HEAD §4.1의 위젯 데이터 소스 설명은 2026-12-26 개정 전 [ADR-015](../adrs/ADR-015.md)의 typed widget payload·WebSocket 이벤트 서술에 머물러 있다. 개정 ADR-015의 JSONC 응답 봉투, `parts`, `chat.part` 이벤트, `WidgetPart` 저장·재생, 도구 실행 루프 한도와 맞지 않는다. 상대 링크 41개 중 33개도 `docs/design/specs/` 위치와 맞지 않는 `../../docs/...` 경로 때문에 깨져 있다.

초안 v2.1에는 최신 결정보다 오래된 계약도 섞여 있다. 전송 버튼을 `중단(Stop)`으로 바꾸는 규칙, `CONFIRM` 승인 요청 카드 제외, `Normal`/`SFW` 부재, 개정 전 위젯 데이터 소스가 예시다. 초안을 그대로 HEAD에 덮어쓰면 최신 결정이 되돌아간다. 디자이너와 개발자가 단일한 채팅 화면 디자인 명세를 읽을 수 있도록, HEAD의 최신 계약을 보존하면서 초안에만 있는 내용을 정해진 충돌 해소 기준으로 병합해야 한다.

## Solution

[chat.md](../design/specs/chat.md)를 v2.1로 갱신한다. 초안에만 있는 내용(컴포넌트 분해 계약, 브레이크포인트·Variant, ADR-027 토큰·타이포그래피·접근성, 디자인 산출물 참조)을 반영하되, 충돌 항목은 아래 기준으로 확정한다.

- **스트리밍 중단**: HEAD 유지 — 전송 후 턴 성공까지 입력·첨부 유지, `전송` 버튼 비활성 + spinner, 중단은 대화 영역의 `응답 중지` 버튼. 전송 버튼을 `중단(Stop)`으로 전환하지 않는다.
- **승인 UI**: LLM의 외부 접근에 대한 승인 위젯(카드) 유지 — `Widget/ApprovalConfirm`(`승인 후 실행`/`거부`, 만료 타이머, 만료·승인 완료·거부 시 상태 갱신과 중복 실행 차단). 초안의 `CONFIRM` 승인 카드 제외 문구는 채택하지 않는다.
- **화면 모드**: HEAD 유지 — `Normal`/`SFW` 2종, `ChatTopBar` 전환 컨트롤, 기기별 저장, `SFW`에서 Live2D·TTS·음성 입력 비활성과 채팅 영역 확장.
- **색 토큰**: 초안 유지([ADR-027](../adrs/ADR-027.md) 적용) — 41개 의미론적 CSS 사용자 속성 계약과 디자인 시안 역할별 매핑 표, 간격·반경, 타이포그래피, WCAG 2.2 AA 접근성 기준으로 HEAD의 hex 팔레트 절을 대체한다.
- **위젯 데이터 소스**: 개정 [ADR-015](../adrs/ADR-015.md)(2026-12-26) 적용 — JSONC 봉투(`version`, `chat`, `voice`, `parts`), text/widget part, template·guideline·generated 모드, [ADR-019](../adrs/ADR-019.md) 정본의 WidgetRail 전용 표시와 placement 제거([ADR-038](../adrs/ADR-038.md)), 레거시 `placement` 입력 무시, `chat.delta`·`chat.voice`·`chat.part` 이벤트, parts 검증·폴백, `WidgetPart` 저장·다른 기기/이력 재생, 도구 실행 루프 한도(모델 시도 4회, 도구 호출 8회)를 반영한다.

상대 링크는 `docs/design/specs/` 위치 규칙(`../../SRS.md`, `../../adrs/ADR-019.md`, `../../srs/FR-06.md`, `../../../AGENTS.md` 등)으로 정리한다. 이 변경은 문서에 한정하며 런타임 코드, 프롬프트, DB 스키마, Penpot·Figma 디자인 파일은 수정하지 않는다.

## User Stories

사용자 스토리는 [US-12 — 채팅 화면 디자인 스펙 정합화](../user_story/US-12.md)에 있다.

## Implementation Decisions

- **대상 문서와 버전**: [chat.md](../design/specs/chat.md) 제목을 `v2.1`로 올리고 절 구성을 초안과 같이 정리한다. §1 확정 시안과 공통 스코프, §2 데스크톱 6대 영역과 컴포넌트 트리, §3 멀티 디바이스 반응형 적응 매트릭스, §4 프론트엔드 컴포넌트 분해 계약, §5 위젯 데이터 라이프사이클 및 상태 전이 계약, §6 디자인 토큰·타이포그래피·접근성 기준, §7 디자인 산출물 및 동기화 참조다.
- **공통 스코프**: HEAD의 `Normal`/`SFW`, 임시 대화 UI 배제, 순수 캐릭터 스테이지·미니멀 헤더, 멀티모달 `화면 공유` 항목을 유지한다. 여기에 초안의 위젯·실행 정책 정합화 항목을 더한다. AI(모델·에이전트) 외부 접근·도구 실행은 [ADR-006](../adrs/ADR-006.md)·[ADR-017](../adrs/ADR-017.md)의 퍼미션 필터(`ALLOW`/`CONFIRM`/상위 `DENY`)를 따르고, `CONFIRM`/`ESCALATE` 승인 요청은 채팅의 승인 요청 카드로 표시한다. 사용자 등록·설정에 대한 운영 승인·확인 대기 UI는 두지 않으며 서버 L2 읽기 전용 표시와 상위 `DENY`는 유지한다.
- **컴포넌트 분해 계약**: 초안의 Atomic Components(`Icon/*` 18종, `CompanionAvatar`, `Button`, `Badge`, `StatusChip`, `NavItem`, `MobileTabItem`)와 Domain Components(`AppSidebar`, `ChatTopBar`, `WidgetRail`, `CompanionStage`, `ChatDrawer`, `ChatMessage`, `ChatComposer`, `MobileTabBar`)를 반영한다. 승인 UI 유지 결정에 따라 `Widget/ApprovalConfirm`을 Domain Components의 `WidgetRail` 슬롯에 추가한다. `ChatTopBar`에는 `Normal`/`SFW` 전환 컨트롤을, `ChatComposer`에는 전송 대기·`응답 중지` 계약을 명시한다. 아이콘 18종과 33개 마스터 컴포넌트 수는 초안의 Penpot 컴포넌트 계약을 그대로 따른다.
- **브레이크포인트와 Variant**: Desktop `>= 1280px`(16:9, `1440×900`), Foldable/Tablet `768px–1279px`(4:3, `1024×768`), Mobile PWA `< 768px`(9:16, `390×844`)와 `AppSidebar` 폭(Desktop 220px, Fold 200px), `CompanionStage` `Viewport=Stage|Compact`, `ChatComposer` `Layout=Desktop|Fold|Mobile`, `MobileTabBar`를 반영한다. HEAD의 `Normal`/`SFW` 컬럼, SFW 안내, Fold 힌지 `x=512px` 좌우 `±16px` 거터와 Penpot 반영 현황은 유지한다.
- **위젯 데이터 소스와 이벤트**: [ADR-015](../adrs/ADR-015.md) 2026-12-26 추가 승인 절을 따르며, 위젯 표시 계약은 [ADR-019](../adrs/ADR-019.md)를 정본으로 [ADR-038](../adrs/ADR-038.md)에 따라 placement를 제거한다. 일반 채팅 응답은 JSONC 봉투 `{"version": 1, "chat": string, "voice": string, "parts": [...]}`이고 `parts`는 `text`와 `widget` content parts의 순서 있는 배열이다. widget part 모드는 template(`widget_id`, `data`), guideline(`widget_id`, `source`, `data`), generated(`template`, `data`)이며 표시 위치를 선택하지 않는다. 모든 widget part는 WidgetRail에 표시하고 레거시 `placement` 키는 입력에서 무시한다. text part는 `chat`과 함께 스트리밍하고 위젯 part는 렌더 완료 시 `chat.part`로 턴 종료 전에 한 번만 발행한다. parts는 버전 1 또는 미지정, 최대 16개이며 검증 실패 시 `chat` 기반 text-only로 폴백한다. 취소·barge-in 세대는 위젯 part와 지연 이벤트를 발행하지 않는다.
- **저장과 재생**: assistant 메시지 본문은 화면에 표시한 텍스트(`intermediate_chat + chat`)이고 part는 text part와 렌더 완료된 widget record다. widget record는 정제 HTML, 템플릿 해시, 위젯 버전, mode, widget_id를 가진 `WidgetPart`와 템플릿·가이드라인·`source`·`data`를 보존한다. 다른 기기와 이력은 저장된 part를 재생하며 도구를 다시 실행하지 않는다. 모델의 원본 JSONC 응답 원문은 대화 저장소에 저장하지 않고 선택적 채팅 로그에만 남긴다. 임시 대화는 영속 저장하지 않는다([ADR-011](../adrs/ADR-011.md)).
- **도구 실행 경계**: Main은 한 턴에서 최대 4번의 모델 시도와 최대 8번의 도구 호출을 실행한다. Provider 응답 종료로 단일 Gateway 슬롯을 반환한 뒤 도구를 순서대로 실행하고 다음 추론은 슬롯을 다시 얻어 시작한다. 도구 호출 전후의 사용자용 중간 문장과 최종 답변은 같은 텍스트 스트림으로 전달하고 중간 문장은 최종 저장 텍스트 앞에 붙인다. 도구 호출 조각과 내부 요청·결과 메시지는 채팅으로 내보내거나 이력에 저장하지 않는다.
- **승인 요청 카드 경계**: `Widget/ApprovalConfirm`은 LLM 외부 접근·도구 실행에 대한 `CONFIRM`/`ESCALATE` 승인 UI다. 만료(`expires_at`), 승인 완료(`consumed_at`), 거부 시 상태를 즉시 갱신해 재사용·중복 실행을 차단하고, 인박스·채팅·타임라인에서 같은 승인으로 처리한다([FR-28](../srs/FR-28.md), [ADR-029](../adrs/ADR-029.md)). 일반 structured 데이터 위젯의 읽기 전용 규칙([ADR-015](../adrs/ADR-015.md))과 서버 진단 위젯의 수동 명령·변경 불가(`DENY`) 경계는 그대로 둔다.
- **색 토큰·타이포그래피·접근성**: 프론트엔드 컴포넌트는 특정 컬러 스킴 팔레트 키나 16진수 색을 하드코딩하지 않고 [ADR-027](../adrs/ADR-027.md)의 41개 의미론적 CSS 사용자 속성(필수 15개 + 파생 26개)만 소비한다. 초안의 디자인 시안(다크 기준) 역할별 참조값과 의미 토큰 매핑 표, Spacing·Border Radius, `Pretendard`/`D2Coding ligature` 타이포그래피 기준을 반영한다. 접근성은 WCAG 2.2 AA(일반 텍스트 4.5:1, 큰 텍스트·비텍스트 UI 3:1, 알파 합성 검증), 색상 외 단서, 키보드 포커스 링(`focus`)·ARIA 레이블, `prefers-reduced-motion` 감속, 음성 없이 전 기능 조작 보장을 포함한다. 승인 요청 카드 버튼도 키보드·ARIA 기준에 포함한다.
- **디자인 산출물 참조**: 초안 §7의 Penpot `PDA` 페이지 구성(`Components`, `Desktop`, `Fold`, `Mobile`), 33개 마스터 컴포넌트·`Pretendard`/`D2Coding ligature` 적용, Figma 원본 링크, 관련 ADR 목록을 반영한다.
- **링크 정규화**: `docs/design/specs/` 위치 기준으로 모든 상대 링크를 고친다. `../../docs/...`는 `../../...`로, `../../AGENTS.md`는 `../../../AGENTS.md`로 바꾸고 줄 번호 앵커(`#L...`)는 파일 링크로 대체한다.
- **문서 범위**: 이번 변경은 [chat.md](../design/specs/chat.md), 이 스펙 문서, [US-12](../user_story/US-12.md), 사용자 스토리 목록, [docs/design/todo.md](../design/todo.md)만 다룬다. 런타임 코드·프롬프트·DB·Penpot/Figma 파일과 다른 디자인 스펙(`history.md`, `inbox.md`, `setting.md`, `auth-public.md`)은 수정하지 않는다. ADR-015·ADR-027은 이미 개정·승인된 상태이므로 다시 편집하지 않는다.
- **발행 규칙**: 프로젝트 규칙상 `to-spec`은 GitHub 이슈를 만들지 않는다. 이 스펙 문서가 설계 정본이며, 관련 GitHub 이슈 갱신은 이어지는 `to-tickets` 작업 범위다.

## Testing Decisions

- **좋은 테스트의 기준**: 외부에서 관찰 가능한 계약만 확인한다. 이 변경은 문서 작업이므로 개정된 디자인 명세가 참조하는 문서·링크·용어·토큰·계약이 실제 정본과 일치하는지 검증한다. 코드 변경이 없으므로 새 테스트 seam을 만들지 않는다.
- **문서 검증 seam (1회성 검증)**:
  - [chat.md](../design/specs/chat.md)와 이 스펙 문서의 상대 링크가 실제 파일을 가리키는지 확인한다. 깨진 링크 0건이어야 한다.
  - [docs/user_story/README.md](../user_story/README.md)와 [docs/USER_STORY.md](../USER_STORY.md)의 US-12 행이 [US-12](../user_story/US-12.md) 파일과 일치하고, 목록 행 수와 파일 수가 같은지 확인한다.
  - ADR-027 토큰 이름이 [ADR-027](../adrs/ADR-027.md)·[COLOR_SCHEME](../COLOR_SCHEME.md)의 41개 의미론적 토큰과 일치하는지 확인한다.
  - ADR-015/ADR-019/ADR-038 용어(`version`, `chat`, `voice`, `parts`, `chat.delta`, `chat.voice`, `chat.part`, `WidgetPart`, template/guideline/generated, WidgetRail 전용, 레거시 placement 입력 무시, 모델 시도 4회·도구 호출 8회)가 개정 [ADR-015](../adrs/ADR-015.md)와 [ADR-019](../adrs/ADR-019.md), [ADR-038](../adrs/ADR-038.md)에 일치하는지 확인한다.
  - 충돌 해소 5개 항목(스트리밍 중단 HEAD, 승인 UI 유지, 화면 모드 HEAD, ADR-027 색 토큰, 개정 ADR-015 위젯 소스)이 본문에 반영되고, 초안의 구 계약 문구가 남지 않았는지 확인한다.
- **기존 구현 경계 확인 (코드 변경 없음)**:
  - 웹: `apps/web/tests/widgets.test.ts`, `apps/web/tests/chat-turn.test.ts`, `apps/web/tests/appearance.test.ts`, `apps/web/e2e/chat.spec.ts`, `apps/web/e2e/appearance.spec.ts`, `apps/web/e2e/pwa-history.spec.ts`가 위젯 part 렌더, 전송 대기·`응답 중지`, Normal/SFW, 의미론적 토큰 적용의 기존 동작을 확인한다.
  - 서버: `tests/test_reply_format.py`, `tests/test_parts.py`, `tests/test_widget_engine.py`, `tests/test_widget_persistence.py`, `tests/test_chat_worker.py`, `tests/test_chat_tool_loop.py`, `tests/test_chat_widget_tool.py`, `tests/test_chat_tool_boundaries.py`가 개정 ADR-015의 응답 봉투·parts 검증·위젯 저장·도구 루프 경계를 확인한다.
- **수동 검증**: HEAD(커밋 `674f2e4`)의 chat.md와 초안 v2.1을 대조해 초안에만 있는 절이 모두 반영됐는지 확인하고, 충돌 5개 항목이 사용자 지시대로 처리됐는지 diff로 확인한다. 실행한 검증 명령과 결과, 미실행 범위는 작업 요약에 남긴다.

## Out of Scope

- 런타임 코드·프롬프트·DB 스키마·마이그레이션·테스트 코드 변경.
- Penpot `PDA`·Figma 디자인 파일 수정과 새 시안 제작.
- `Normal`/`SFW`, 전송 대기·`응답 중지`, 승인 요청 카드 유지 결정을 넘어서는 화면 동작 변경.
- ADR-015·ADR-027·ADR-019·ADR-017 본문 개정이나 새 ADR 작성.
- 다른 디자인 스펙(`history.md`, `inbox.md`, `setting.md`, `auth-public.md`, `design-review-2026-12-26.md`)과 `IA.md`, `COLOR_SCHEME.md`, SRS 수정.
- `to-spec`에 의한 GitHub 이슈 생성. 관련 이슈 갱신은 `to-tickets`에서 다룬다.
- 초안의 `Icon/*` 18종·33개 마스터 컴포넌트 목록을 재검증하거나 변경하는 일.

## Further Notes

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| [chat.md](../design/specs/chat.md) v2.0 §1~§3 (Normal/SFW, 임시 대화 배제, 순수 캐릭터, 멀티모달, 6대 영역, 반응형 매트릭스) | `Normal`/`SFW` 전환·기기별 저장·SFW 비활성, 6대 영역 역할, 3종 폼팩터 적응 | chat.md §1~§3 | 유지·구체화 (2026-12-26 사용자 지시: 화면 모드 HEAD 유지) | diff 대조, 상대 링크 검사 |
| chat.md v2.0 §2 `승인 요청 (CONFIRM)`·§4.1 만료/무효화 예외 | `CONFIRM` 승인 요청 카드(`승인 후 실행`/`거부`, 만료 타이머, 만료·승인 완료·거부 시 상태 갱신, 중복 실행 차단) | chat.md §1, §2, §4.2 `Widget/ApprovalConfirm`, §5.1, §6.3 | 유지·구체화 (사용자 지시: LLM 외부 접근 승인 위젯/카드 유지) | diff 대조 |
| chat.md v2.0 §4.2 전송 대기·`응답 중지`·degraded 콘솔·화면 공유/마이크·SFW | 턴 성공까지 입력·첨부 유지, 전송 버튼 비활성+spinner, 대화 영역 `응답 중지`, 비밀값·원문 없는 콘솔 진단 | chat.md §2, §5.2 | 유지 (사용자 지시: 스트리밍 중단 HEAD 유지) | diff 대조, 기존 E2E `chat.spec.ts`·`auth.spec.ts`·`pwa-history.spec.ts` |
| chat.md v2.0 §4.1 typed widget payload(JSON Schema, WebSocket 이벤트) | 위젯 데이터 소스·전송·저장 계약 | chat.md §5.1 | 변경: 개정 ADR-015 적용 (사용자 지시: 새로운 ADR-015 내용으로 적용) | ADR-015 2026-12-26 추가 승인 절 대조, `test_reply_format.py`·`test_parts.py`·`test_widget_persistence.py` |
| chat.md v2.0 §5 hex 팔레트·간단 접근성 | 색·타이포·접근성 기준 | chat.md §6.1~§6.3 | 변경·구체화 (사용자 지시: 색 토큰 adr 초안 유지, ADR-027 적용) | ADR-027·COLOR_SCHEME 토큰 목록 대조, `appearance.test.ts` |
| 초안 v2.1 §3 브레이크포인트/Variant, §4 컴포넌트 분해 계약, §6 토큰·타이포·접근성, §7 산출물 참조 | HEAD에 없던 컴포넌트·Variant·토큰·타이포·접근성·산출물 계약 | chat.md §3, §4, §6, §7 | 추가 (사용자 지시: HEAD에 없는 내용 반영) | diff 대조 |
| 초안 v2.1 §1 `CONFIRM` 승인 카드 제외 문구 | 초안은 ADR-017에 따라 `CONFIRM` 승인 카드 등 운영 승인 UI를 제외한다고 서술 | chat.md §1 위젯·실행 정책 정합화로 대체 | 미채택: 사용자 지시 "승인 UI: LLM 외부 접근에 대한 승인 위젯(카드) 유지" | diff 대조 |
| 초안 v2.1 §2·§5.2 전송 버튼 `중단(Stop)` 전환 | 스트리밍 중 전송 버튼이 중단 버튼으로 전환 | chat.md §2·§5.2 HEAD 계약 유지 | 미채택: 사용자 지시 "스트리밍 중단: HEAD 유지" | diff 대조 |
| 초안 v2.1 (Normal/SFW 없음) | 화면 모드 2종과 SFW 비활성 계약 | chat.md §1~§3 HEAD 계약 유지 | 미채택: 사용자 지시 "화면 모드: HEAD 유지" | diff 대조 |
| 초안 v2.1 §5.1 ADR-015 structured content parts 설명 | JSONC 봉투·parts·이벤트·저장·도구 루프 계약 | chat.md §5.1 | 갱신: 개정 ADR-015 적용 (사용자 지시) | ADR-015 대조 |
| chat.md v2.0 상대 링크 33개 깨짐 | 문서 내 상대 링크가 실제 파일을 가리켜야 함 | chat.md 전체 | 수정: `docs/design/specs/` 기준 경로로 정규화 | 링크 검사 0 broken |

### 참고

- 기준 HEAD: `674f2e4`(2026-12-26 06:25, chat.md v2.0 최신 변경). 개정 ADR-015는 `96de909`(2026-12-26 15:53)에 반영돼 있다.
- 초안 v2.1은 git 이력에 없는 미커밋 문서다. 이 스펙에서는 초안의 절 구성을 따르되 최신 계약과 충돌하는 문구는 채택하지 않았다.
- `Widget/ApprovalConfirm`은 [inbox.md](../design/specs/inbox.md)가 참조하는 승인 요청 카드 컴포넌트와 같은 시각 언어를 사용한다.
- 개정 ADR-015의 원문 대응표와 구현 근거는 [reply-format-spec.md](reply-format-spec.md)에 있다.
- 검증 기록: 실행한 링크·목록 검사 명령과 결과는 작업 요약에 남긴다.
