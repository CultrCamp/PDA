# PDA — 멀티 디바이스 채팅 화면 UI/UX 디자인 스펙 (v2.2)

본 문서는 기존 프론트엔드 구현 코드에 의존하지 않고 [SRS](../../SRS.md), [IA](../../IA.md), [ADR-019](../../adrs/ADR-019.md), [ADR-015](../../adrs/ADR-015.md), [ADR-017](../../adrs/ADR-017.md), [ADR-018](../../adrs/ADR-018.md), [ADR-027](../../adrs/ADR-027.md), [COLOR_SCHEME](../../COLOR_SCHEME.md), [AGENT_SPEC](../../specs/AGENT_SPEC.md), [SECURITY](../../SECURITY.md), [DATA_MODEL](../../DATA_MODEL.md), [DEPLOYMENT](../../DEPLOYMENT.md)의 요구사항과 사용자 확정 결정을 데스크톱(16:9), 폴더블(4:3), 모바일 PWA(9:16) 채팅 화면(`/app/chat/:conversationId`)에 구체화한 디자인 명세다.

---

## 1. 확정 멀티 디바이스 채팅 화면 시안과 공통 스코프

![PDA — 확정 데스크톱 16:9 v2.0 (접이식 사이드바 · 스크롤형 LLM 위젯 · 순수 캐릭터 스테이지 · 화면 공유 입력창)](../imgs/chats/ai_companion_desktop_chat_refined_v2_1797992891246.jpg)
<!-- slide -->
![PDA — 확정 4:3 폴더블 v2.0 (갤럭시 폴드8 / 아이폰듀오 · 힌지 회피 2분할 · 순수 캐릭터 · 화면 공유)](../imgs/chats/ai_companion_foldable_v2_spec_final_1797993099381.jpg)
<!-- slide -->
![PDA — 확정 9:16 모바일 PWA v2.0 (미니멀 상단바 · 순수 캐릭터 히어로 · 스크롤형 위젯 시트 · 화면 공유)](../imgs/chats/ai_companion_mobile_pwa_v2_screen_1797993033980.jpg)

> [!IMPORTANT]
> **현 버전 멀티 디바이스 공통 스코프 확정 사항 (사용자 직접 승인 우선, [AGENTS.md §1](../../../AGENTS.md))**:
> - **단일 Companion 레이아웃과 Normal/SFW/음성 어시스턴트 모드**: 3개 폼팩터 모두 기존 5모드 스위처를 노출하지 않는다. `ChatTopBar`에 `Normal`/`SFW`/`음성` 전환 컨트롤을 두고 모드는 기기별로 저장한다. `SFW`에서는 Live2D·TTS·음성 입력을 끄고 채팅창이 Live2D 영역 전체를 차지한다. `음성 어시스턴트` 모드는 Companion 레이아웃과 Live2D·TTS·PTT를 유지하되 `ChatComposer`에 PTT만 남기고 텍스트·첨부·카메라·화면 공유·전송 입력을 표시하지 않는다.
> - **임시 대화 배제**: `임시 대화` 토글/흐름은 현 버전 UI 스코프에서 배제한다(향후 버전에서 [FR-10](../../srs/FR-10.md) / [IA](../../IA.md) 계약에 따라 재도입).
> - **순수 캐릭터 스테이지 & 미니멀 헤더**: 앱 로고·이름, 표현 상태(`Valence`/`Energy`) 미터, 캐릭터 위 `TTS 대기 · 립싱크 준비` 오버레이를 전 폼팩터에서 제거하고, 상단바는 30자 이내 대화 주제 + 최소 음소거 아이콘 + `Normal`/`SFW` 전환 컨트롤만 유지한다.
> - **멀티모달 확장**: 3개 폼팩터 입력창 모두에 `화면 공유` 버튼을 추가한다([FR-17](../../srs/FR-17.md)).
> - **위젯 및 실행 정책 정합화**:
>   - 위젯 영역(`WidgetRail`)은 [ADR-019](../../adrs/ADR-019.md)와 [ADR-038](../../adrs/ADR-038.md)에 따라 LLM이 반환한 모든 읽기 전용 structured 위젯(`parts`의 widget part)을 채팅 말풍선과 분리해 `WidgetRail`에만 순서대로 렌더링하며, 다음 위젯 데이터가 올 때까지 직전 위젯 상태를 유지(Sticky)하고 영역 내부에서 독립 세로 스크롤을 지원한다. 채팅 말풍선과 대화 이력 메시지 본문은 text part만 표시한다.
>   - AI(모델·에이전트)의 외부 접근·도구 실행은 [ADR-006](../../adrs/ADR-006.md)·[ADR-017](../../adrs/ADR-017.md)의 퍼미션 필터(`ALLOW`/`CONFIRM`/상위 `DENY`)를 따르며, `CONFIRM`/`ESCALATE` 승인 요청은 채팅의 승인 요청(`CONFIRM`) 카드로 표시한다. 사용자 등록·설정에 대한 운영 승인·확인 대기 UI는 두지 않으며, 서버 L2 읽기 전용 표시와 상위 `DENY`는 유지한다.

---

## 2. 데스크톱(16:9, 기준 `1440×900`) 6대 영역 역할 및 상세 스펙

```text
<ChatShell> (1440×900)
├── <AppSidebar> (220px, collapsible)     # 메뉴 + 접기(<) + 하단 설정·Gateway 1/1·정상·WS (브랜드 미표시)
└── <MainShell> (flex-1)
    ├── <ChatTopBar> (56px)               # 현재 대화 주제(≤30자) + Normal/SFW/음성 + 우측 음소거 아이콘
    ├── <WorkspaceBody> (flex-1, row)
    │   ├── <WidgetRail> (340px)          # LLM structured 위젯 Sticky 유지 + 독립 세로 스크롤
    │   ├── <CompanionStage> (flex-1)     # 순수 Live2D 히어로 뷰포트 (오버레이 없음)
    │   └── <ChatDrawer> (388px)          # 단일 Main 인격 대화 목록 + 근거 칩 (접기 >)
    └── <ChatComposer> (dock)             # 입력창 + 상태 캡션 + 첨부·화면 공유·음성 PTT·전송 (음성 어시스턴트 모드에서는 PTT만)
```

| 영역 | 컴포넌트 | 확정 역할 및 UI 규칙 | 대응 FR / ADR / 보안 불변식 |
|---|---|---|---|
| **1. 왼쪽 사이드바** | `AppSidebar` | • 전역 내비게이션 메뉴 역할(`대화`, `대화 이력`, `인박스(2)`, `일정`, `할 일`, `작업(1)`, `서버`, `기억`, `지식`, `설정`)<br>• 상단 접기 버튼(`<`)으로 사이드바 접기/펼치기 가능(접힘 시 아이콘 전용 레일 또는 완전 수납, 기기별 상태 저장)<br>• **앱 로고 및 앱 이름 미표시**<br>• 하단 푸터에 **Gateway 슬롯 상태(`Gateway 1/1`)**와 **실시간 연결 상태(`정상 · WS`)**를 통합 표시 | FR-13, FR-14, [IA](../../IA.md), [ADR-003](../../adrs/ADR-003.md) (CoralBricks 동시 1요청 슬롯 상태 노출, API 키 미노출), [ADR-019](../../adrs/ADR-019.md) |
| **2. 메인 상단바** | `ChatTopBar` | • 좌측에 **현재 대화 주제를 30자 이내**로 간결하게 표시(초과 시 말줄임 + 툴팁, 예: `홈랩 점검 및 일정 정리`)<br>• **`임시 대화` 토글 제외** (현 버전 배제)<br>• **Normal/SFW/음성 어시스턴트 전환 컨트롤 배치** (기기별 저장, SFW에서 Live2D·TTS·음성 입력 비활성, 음성 어시스턴트에서 PTT만 입력)<br>• **Gateway/WS 상태 제외** (좌측 사이드바 하단으로 일원화)<br>• 우측 끝에는 오디오 출력 음소거 토글과 Normal/SFW/음성 전환 컨트롤만 최소 배치 | FR-06, [IA](../../IA.md) (음소거 접근성 유지), [ADR-019](../../adrs/ADR-019.md) |
| **3. 컴패니언 왼쪽 위젯 영역** | `WidgetRail` | • **표현 상태(감정 수치) 미표시**<br>• **LLM이 반환한 구조화 위젯 페이로드(`parts`의 모든 widget part)**를 채팅 말풍선과 분리해 `WidgetRail`에만 순서대로 렌더링하며, **다음 위젯 데이터가 수신될 때까지 직전 위젯 상태를 유지**(대화 턴이 바뀌어도 새 위젯 페이로드가 없으면 소거하지 않음)<br>• **위젯 영역 내부 독립 세로 스크롤** 지원(슬림 스크롤바 제공, 캐릭터 및 상단바 고정)<br>• 예시 렌더링 스택: ① `오늘 일정` (`CalDAV`), ② `homelab-02` `L2 읽기 전용` 진단(`확인된 사실`/`원인 추론` 분리 + 수동 명령 + `서버 변경 불가 (DENY)`), ③ `승인 요청 (CONFIRM)` (`Widget/ApprovalConfirm`: `04:42` 만료 타이머 + 정규화 작업/내용 + `승인 후 실행`/`거부`) | FR-01, FR-02, FR-07, FR-16, [AGENT_SPEC](../../specs/AGENT_SPEC.md), [SECURITY §3](../../SECURITY.md) (스키마 검증 통과 페이로드만 렌더, 서버 변경 UI 제공 금지, 일회성 바인딩 승인), [ADR-006](../../adrs/ADR-006.md), [ADR-015](../../adrs/ADR-015.md), [ADR-017](../../adrs/ADR-017.md), [ADR-019](../../adrs/ADR-019.md), [ADR-038](../../adrs/ADR-038.md) |
| **4. 중앙 컴패니언 영역** | `CompanionStage` | • 중앙 Live2D 캐릭터 히어로 스테이지(따뜻한 다크 스튜디오 백라이트, 프레임 박스 없음)<br>• **`TTS 대기 · 립싱크 준비` 플로팅 위젯 제거** — 캐릭터 실루엣과 표정을 어떤 오버레이도 가리지 않도록 순수 뷰포트 유지<br>• 캐릭터 줌/위치는 기기별 설정으로 보존([IA](../../IA.md))<br>• SFW 모드에서는 Live2D를 표시하지 않고 이 영역을 채팅창이 대신 차지한다 | FR-21, [ADR-002](../../adrs/ADR-002.md), [ADR-007](../../adrs/ADR-007.md), [ADR-009](../../adrs/ADR-009.md), [ADR-013](../../adrs/ADR-013.md), [ADR-014](../../adrs/ADR-014.md), [ADR-019](../../adrs/ADR-019.md) |
| **5. 우측 컴패니언 대화목록 영역** | `ChatDrawer` | • 기존 구성 유지: `대화` 헤더 + `접기 >` 접이식 패널 토글<br>• 사용자 말풍선(우측 정렬 + 시각) 및 단일 Main 인격 응답(원형 캐릭터 아바타 + 자연어 응답 + 클릭 가능한 근거 칩 `Prometheus` · `CalDAV` · `장기 기억`)<br>• 내부 전문 역할명·raw chain-of-thought 미노출<br>• SFW 모드에서는 Live2D 영역까지 확장된다 | [ADR-001](../../adrs/ADR-001.md), [AGENT_SPEC](../../specs/AGENT_SPEC.md), [ADR-019](../../adrs/ADR-019.md) |
| **6. 하단 채팅 입력 영역** | `ChatComposer` | • 기존 구성 유지: 텍스트 입력창(`메시지를 입력하세요...`), 상태 캡션(`마이크 꺼짐 · 원문 30일 보관`), `첨부` 버튼, `음성 · PTT` 버튼, `전송` 버튼<br>• `첨부` 버튼으로 파일을 선택하면 별도 동의 체크박스 없이 바로 업로드한다. 파일 선택 자체를 첨부·분석·전송 동의로 기록한다<br>• **`화면 공유` 버튼 추가**(`첨부`와 `음성 · PTT` 사이 배치): 사용자 명시적 클릭 및 브라우저 권한 승인 후에만 시작되며, 공유 활성 중에는 적색 활성 표시등 + 원클릭 `공유 중지` 상태로 전환(기본 프레임 단위 분석, 연속 영상 전송·영구 저장 기본 OFF)<br>• **전송 대기 상태**: 메시지 전송 후 새 응답이 도착(턴 성공)할 때까지 입력 메시지와 첨부를 유지하고, `전송` 버튼은 비활성 상태와 원형 진행 표시(spinner)로 대기 상태를 나타낸다. 응답 성공 시 입력·첨부를 초기화하고, 실패·취소 시에는 입력 메시지를 유지해 편집·재전송할 수 있게 한다. 응답 대기·작성 중 중단은 대화 영역의 `응답 중지` 버튼으로 제공하며 `전송` 버튼은 `중단(Stop)` 버튼으로 전환하지 않는다<br>• SFW 모드에서는 `음성 · PTT`와 TTS 관련 컨트롤을 비활성화한다<br>• **음성 어시스턴트 모드**: `ChatComposer`는 PTT 버튼만 입력 컨트롤로 남기고 텍스트 입력·첨부·카메라·화면 공유·민감영역 가림·전송 버튼을 표시하지 않는다. 모드 전환 시 대기 중인 첨부를 비우고 활성 캡처를 중지한다 | FR-06, FR-10, FR-13, FR-17, [IA](../../IA.md), [SECURITY §4](../../SECURITY.md), [ADR-019](../../adrs/ADR-019.md) |

---

## 3. 멀티 디바이스 반응형 적응 매트릭스

| 영역 | Desktop (`>= 1280px`, 16:9, `1440×900`) | Foldable / Tablet (`768px–1279px`, 4:3, `1024×768`) | Mobile PWA (`< 768px`, 9:16, `390×844`) |
| --- | --- | --- | --- |
| **내비게이션 & 시스템 상태** | 좌측 접이식 `AppSidebar`(220px, 로고 없음, `<` 접기) + 하단 `Gateway 1/1` · `정상 · WS` | 좌측 접이식 `AppSidebar`(200px, 로고 없음, `<` 접기) + 하단 `Gateway 1/1` · `정상 · WS` | 하단 5탭 `MobileTabBar`(`대화`·`인박스(2)`·`일정`·`서버`·`더보기`); `Gateway`/`WS`·설정은 `더보기`에 수납 |
| **메인 상단바** | 30자 이내 대화 주제 + Normal/SFW/음성 전환 + 우측 음소거 아이콘 | 상태바 + 30자 이내 대화 주제 + Normal/SFW/음성 전환 + 우측 음소거 아이콘 | 상태바 + 30자 이내 대화 주제 + Normal/SFW/음성 전환 + 우측 음소거·연결 도트 |
| **Live2D 캐릭터 영역** | 중앙 순수 뷰포트(`CompanionStage` `Viewport=Stage`, 오버레이 없음) | 좌측 절반 순수 뷰포트(`Viewport=Stage`, 중앙 힌지 회피, 오버레이 없음) | 상단 순수 히어로 뷰포트(`Viewport=Compact`, `390×272`, 상반신/얼굴 중심 프레이밍, 오버레이 없음) |
| **LLM 위젯 & 대화 목록** | 좌측 독립 스크롤 `WidgetRail` + 우측 접이식(`접기 >`) `ChatDrawer` | 우측 패널 내부에 `ChatDrawer` + 독립 스크롤 `WidgetRail` 수직 통합 | 드래그 가능 하단 시트(`BottomSheet`) 내부에 최신 응답 + 독립 스크롤 `WidgetRail` 통합 |
| **채팅 입력 영역** | `ChatComposer` `Layout=Desktop` (`첨부`·`화면 공유`·`음성 · PTT`·`전송` + 상태 캡션, 음성 어시스턴트 모드에서는 `PTT`만) | 우측 하단 엄지 동선 `ChatComposer` `Layout=Fold` (`첨부`·`화면 공유`·`PTT`·`전송`, 음성 어시스턴트 모드에서는 `PTT`만) | 고정 하단 `ChatComposer` `Layout=Mobile` (첨부 아이콘·`화면 공유` 아이콘·`PTT`·`전송`, 음성 어시스턴트 모드에서는 `PTT`만) |

> **SFW 모드**: 3개 폼팩터 모두 Live2D 영역을 채팅창이 대신 차지하고, TTS 합성·재생과 음성 입력(PTT/STT)을 비활성화한다. 모드는 기기별로 저장한다.
>
> **음성 어시스턴트 모드**: 3개 폼팩터 모두 Companion 레이아웃과 Live2D·TTS·PTT를 유지하고, `ChatComposer`에는 PTT 버튼만 남긴다. 텍스트·첨부·카메라·화면 공유·전송 입력은 표시하지 않으며, 모드 전환 시 대기 첨부를 비우고 활성 캡처를 중지한다. 마이크·STT를 사용할 수 없으면 상단바에서 `Normal`로 전환해 텍스트를 입력한다.
>
> **Penpot 반영 현황**: `Components`의 `ChatTopBar` 마스터에 `Normal`/`SFW` 세그먼트 컨트롤을 추가해 Desktop · Fold · Mobile 인스턴스에 반영했고, Mobile 인스턴스에만 연결 도트를 표시한다. Fold 채팅은 중앙 힌지(`x = 512px`) 좌우 `±16px` 거터를 비우고 `CompanionStage (280px)` + `ChatAndWidgetPane (480px)`로 분할한다. `SFW` 전용 정적 보드와 `음성 어시스턴트` 모드 정적 보드는 후속 스코프다.

---

## 4. 프론트엔드 컴포넌트 분해 계약

디자인 시스템(`Penpot` / `Figma`)과 프론트엔드(`apps/web`)는 동일한 컴포넌트 경계와 변형(Variant) 축을 공유한다.

### 4.1 Atomic Components
- `Icon/*` (18종 벡터 아이콘: `Chat`, `History`, `Inbox`, `Calendar`, `Tasks`, `Server`, `Memory`, `Knowledge`, `Approval`, `Settings`, `ChevronLeft`, `ChevronRight`, `Speaker`, `Paperclip`, `ScreenShare`, `Mic`, `Clock`, `More`)
- `CompanionAvatar` (대화 말풍선용 원형 컴패니언 아바타)
- `Button` (`Variant=Primary|Secondary|Ghost|Danger`, `Size=Md|Sm`)
- `Badge` (`Tone=Neutral|Success|Info|Warning|Danger`)
- `StatusChip` (`State=Normal|Degraded|Offline`)
- `NavItem` (`State=Default|Active`, 선택적 카운트 배지/알림 점)
- `MobileTabItem` (`State=Default|Active`, 선택적 알림 점)

### 4.2 Domain Components
- `AppSidebar` (접기 버튼 `<` + 메뉴 리스트 + 하단 `설정` 및 `Gateway 1/1` / `StatusChip`)
- `ChatTopBar` (30자 이내 주제 + 음소거 버튼 + `Normal`/`SFW`/`음성` 전환 컨트롤)
- `WidgetRail` + `ADR-015`/`ADR-019`/`ADR-038` 읽기 전용 위젯 렌더러 슬롯:
  - `Widget/ScheduleSummary` (일정 요약 카드)
  - `Widget/InfraL2Diagnostic` (`L2 읽기 전용` · `변경 불가 (DENY)` · `확인된 사실`/`원인 추론` 분리 · 수동 명령 코드 블록)
  - `Widget/ApprovalConfirm` (LLM 외부 접근 승인 요청 카드: 헤더·요약·`승인 후 실행`/`거부` 버튼, 만료 타이머, 정규화 작업/내용)
- `CompanionStage` (`Viewport=Stage|Compact`) — `packages/live2d-adapter` 캔버스 슬롯
- `ChatDrawer` (`대화` 헤더 + `접기 >` + 메시지 스크롤 영역)
- `ChatMessage` (`Role=User|Assistant`, `Assistant`는 원형 아바타 + 본문 + 근거 칩 슬롯 포함)
- `ChatComposer` (`Layout=Desktop|Fold|Mobile`, `첨부`·`화면 공유`·`음성 PTT`·`전송`(전송 대기 중 비활성+spinner), 중단은 대화 영역 `응답 중지` 버튼. 음성 어시스턴트 모드에서는 `음성 PTT`만 표시)
- `MobileTabBar` (5탭 고정 하단 내비게이션 + Home Indicator 안전 영역)

---

## 5. 위젯 데이터 라이프사이클 및 상태 전이 계약

### 5.1 LLM 위젯 영역 (`WidgetRail`) 렌더링 계약
1. **데이터 소스**: Main의 일반 채팅 응답은 JSONC 봉투 `{"version": 1, "chat": string, "voice": string, "parts": [...]}`다. `chat`은 화면과 이력에 표시하는 마크다운 또는 평문이고, `voice`는 `chat`을 TTS 발음형으로 바꾼 텍스트다. `parts`는 순서 있는 버전된 content parts 배열(`text`, `widget`)이다. 서버가 parts를 검증·렌더하며, 렌더 실패·타임아웃·미지원 part는 텍스트로 폴백하고 위젯 영역을 깨뜨리지 않는다([ADR-015](../../adrs/ADR-015.md), [FR-06](../../srs/FR-06.md)).
   - text part는 `{"type":"text","text":...}`이고 `chat`과 함께 스트리밍한다. widget part는 서버가 완료 시 렌더링하며 모드별 payload는 template(`widget_id`, `data`), guideline(`widget_id`, `source`, `data`), generated(`template`, `data`)이다. widget part는 표시 위치를 선택하지 않으며 모든 widget part를 `WidgetRail`에 순서대로 표시한다. 레거시 `placement` 키는 입력에서 무시한다.
   - 위젯 part는 렌더 완료 시 한 번에 전송한다. 렌더할 수 없거나 데이터가 없는 위젯은 생략하고 텍스트 답변을 유지한다.
2. **스트리밍과 이벤트 순서**: `chat`은 `chat.delta`, `voice`는 `chat.voice`로 스트리밍한다. 렌더를 마친 위젯은 턴 종료 이벤트 전에 `chat.part`로 한 번만 보내고, 완료와 같은 트랜잭션에서 저장·발행한다. 취소·barge-in으로 폐기한 세대는 위젯 part와 지연 이벤트를 발행하지 않으며, 이미 발행한 텍스트는 화면에서 제거하고 뒤늦게 도착한 텍스트·위젯·도구 이벤트를 무시한다([ADR-007](../../adrs/ADR-007.md), [ADR-013](../../adrs/ADR-013.md), [FR-06](../../srs/FR-06.md)).
3. **검증과 폴백**: parts는 버전 1 또는 미지정만 허용하고 최대 16개다. text part의 연결 문자열이 `chat`과 다르거나 알려진 part가 스키마에 맞지 않으면 위젯을 모두 버리고 `chat` 기반 text-only로 폴백한다. 알 수 없는 part 타입은 문자열 `text` 필드가 있으면 그 텍스트를 보존하고 없으면 버린다. text part 없이 widget part만 있으면 `chat` text part를 맨 앞에 삽입한다. widget 모드별 필수·금지 필드와 템플릿 길이 상한(65,536자)을 검증한다.
4. **유지(Sticky) 정책**: 위젯 영역은 **새로운 위젯 페이로드가 도착할 때까지 마지막으로 렌더링된 위젯 목록을 유지**한다. 일반 텍스트 대화만 오가는 후속 턴에서는 기존 위젯이 유지되며, 새 위젯 세트가 도착하면 안전하게 교체된다.
5. **만료/무효화 예외**: `CONFIRM` 승인 요청 카드(`Widget/ApprovalConfirm`)는 만료(`expires_at`), 승인 완료(`consumed_at`), 또는 거부 시 즉시 상태를 갱신(비활성/결과 배지)하여 재사용·중복 실행을 차단한다([SECURITY §3](../../SECURITY.md)). 승인·거부 응답은 인박스·채팅·타임라인에서 같은 승인으로 처리된다([FR-28](../../srs/FR-28.md), [ADR-029](../../adrs/ADR-029.md)).
6. **빈 상태 & 스크롤**: 초기 세션에서 아직 수신된 위젯이 없을 경우 위젯 컬럼은 레이아웃 공간을 비워 캐릭터 중심 여백을 유지하며, 위젯 높이가 뷰포트를 초과할 경우 위젯 영역 내부에서만 독립 스크롤된다.
7. **저장과 재생**: 저장되는 assistant 메시지 본문은 화면에 표시한 텍스트(`intermediate_chat + chat`)이고 part는 text part와 렌더 완료된 widget record다. widget record는 정제 HTML, 템플릿 해시, 위젯 버전, mode, widget_id를 가진 `WidgetPart`와 템플릿·가이드라인·`source`·`data`를 모두 보존한다. 다른 기기와 이력은 저장된 part를 재생하며 도구를 다시 실행하지 않는다. 모델의 원본 JSONC 응답 원문은 대화 저장소에 저장하지 않고 선택적 채팅 로그가 켜져 있을 때만 요청·응답 원문을 로그에 남긴다. 임시 대화는 영속 저장하지 않는다([ADR-011](../../adrs/ADR-011.md)).
8. **도구 실행 경계**: Main은 한 턴에서 최대 4번의 모델 시도와 최대 8번의 도구 호출을 실행한다. Provider 응답이 끝나 단일 Gateway 슬롯을 반환한 뒤 도구를 순서대로 실행하고 다음 추론은 슬롯을 다시 얻어 시작한다. 도구 실행 중에는 슬롯을 점유하지 않는다. 도구 호출 전후의 사용자용 중간 문장과 최종 답변은 같은 텍스트 스트림으로 전달하고 중간 문장은 최종 저장 텍스트 앞에 붙인다. 도구 호출 조각과 내부 요청·결과 메시지는 채팅으로 내보내거나 이력에 저장하지 않는다.
9. **권한 및 읽기 전용 경계**: 일반 structured 위젯은 읽기 전용이며, 서버 진단 위젯은 읽기 전용 수동 명령 예시만 제공하고 서버 상태 변경(재시작·쓰기) 액션을 렌더링하지 않는다([ADR-006](../../adrs/ADR-006.md), [ADR-015](../../adrs/ADR-015.md), [ADR-017](../../adrs/ADR-017.md)). `Widget/ApprovalConfirm` 승인 요청 카드는 LLM 외부 접근·도구 실행에 대한 `CONFIRM`/`ESCALATE` 승인 UI이며, 일반 읽기 전용 데이터 위젯과 구분해 [ADR-006](../../adrs/ADR-006.md)·[ADR-017](../../adrs/ADR-017.md)의 퍼미션 필터와 사용자 승인 정책을 표현한다.

### 5.2 비동기·미디어·비상 상태 전이
- **화면 공유 / 마이크 활성 ([FR-06](../../srs/FR-06.md), [FR-17](../../srs/FR-17.md), [IA](../../IA.md))**:
  - 비활성 시 중립 스타일 + `마이크 꺼짐`, 권한 거부 시 인라인 `권한 거부됨` 안내 제공.
  - 활성 시 해당 버튼(`화면 공유` 또는 `음성 · PTT`)이 적색 활성 상태 + `중지` 토글로 전환되며, 하단 상태 캡션에도 활성 매체(`화면 공유 중` / `마이크 활성`)를 명시.
  - SFW 모드에서는 마이크·PTT 입력과 TTS를 비활성화하고, 화면 공유 버튼은 기존 명시적 시작·중지 계약을 유지한다.
  - 음성 어시스턴트 모드에서는 PTT·TTS·보이스 출력 토글을 `Normal`과 동일하게 사용하고, `ChatComposer`에 PTT만 남긴다. 텍스트·첨부·카메라·화면 공유·전송 컨트롤은 표시하지 않으며 대기 첨부와 활성 캡처를 정리한다.
- **스트리밍 및 Barge-in ([ADR-007](../../adrs/ADR-007.md), [ADR-019](../../adrs/ADR-019.md))**:
  - 메시지를 전송하면 새 응답이 도착(턴 성공)할 때까지 입력 메시지와 첨부를 입력 영역에 유지한다. 대기 중에는 입력·첨부 컨트롤과 `전송` 버튼을 비활성화하고, `전송` 버튼에 원형 진행 표시(spinner)를 붙여 상태를 나타낸다.
  - 응답 대기·작성 중 중단은 대화 영역의 `응답 중지` 버튼으로 제공하며, `전송` 버튼은 `중단(Stop)` 버튼으로 전환하지 않는다. 부분 응답(partial) 실패 시 완료 상태로 저장된 것처럼 표시하지 않고 오류 및 재시도 상태를 분리 표시한다.
  - 응답이 성공적으로 도착하면 입력과 첨부를 초기화한다. 턴이 실패하거나 취소되면 대기 상태만 해제하고 입력 메시지는 유지해 편집·재전송할 수 있게 한다.
- **비상/저하 모드 ([DEPLOYMENT §5–§6](../../DEPLOYMENT.md))**:
  - `DEGRADED_DB` / `EMERGENCY` / `AUTH_DISABLED` 발생 시 메인 상단바 바로 아래 전체 폭 상태 배너를 노출하고, 좌측 사이드바 하단 `정상 · WS` 칩을 `비상 · SQLite` 또는 `재연결 중`으로 전환. 인증 자동 해제 금지.
  - 서버가 degraded 또는 unavailable 상태이면 화면의 제한 모드 배너와 별도로, 워커 heartbeat 상태·불명확/차단 LLM 슬롯·Redis wakeup·진단 API 503 등 원인을 서버 콘솔과 브라우저 콘솔에 기록한다. 비밀값과 대화 원문은 기록하지 않는다.

---

## 6. 디자인 토큰 · 타이포그래피 · 접근성 기준

### 6.1 색 토큰 계약 ([ADR-027](../../adrs/ADR-027.md), [COLOR_SCHEME](../../COLOR_SCHEME.md))
- 프론트엔드 컴포넌트는 특정 컬러 스킴의 팔레트 키를 직접 참조하거나 16진수 색을 하드코딩하지 않고, [ADR-027](../../adrs/ADR-027.md)이 정의한 **41개 의미론적 CSS 사용자 속성(필수 15개 + 파생 26개)**을 소비한다.
- 의미론적 토큰은 필수 15개(`bg`, `base`, `surface`, `surface-2`, `text`, `text-muted`, `on-primary`, `primary`, `focus`, `danger`, `warning`, `success`, `info`, `border`, `border-strong`)와 파생 26개(`text-subtle`, `text-disabled`, `primary-hover`, `primary-active`, `primary-soft`, `danger-bg`, `danger-border`, `on-danger`, `warning-bg`, `warning-border`, `on-warning`, `success-bg`, `success-border`, `on-success`, `info-bg`, `info-border`, `on-info`, `input-bg`, `input-border`, `overlay-bg`, `backdrop`, `scrim`, `scrim-end`, `shadow`, `text-shadow`, `stage-bg`)다.
- 아래 표는 디자인 시안(다크 기준)의 역할별 참조값과 `ADR-027` 의미 토큰 매핑이다.

| 시각 역할 | 다크 시안 참조값 | `ADR-027` 의미 토큰 매핑 |
| --- | --- | --- |
| 캔버스 배경 (`Desktop`/`Fold`/`Mobile` 루트) | `#0D1017` | `bg` |
| 사이드바 / 기본 영역 배경 | `#11141D` | `base` |
| 패널 / 드로어 / 입력창 배경 | `#141822` / `#171C28` | `surface`, `input-bg` |
| 위젯 카드 / 상승 카드 배경 | `#191E2B` / `#1F2638` | `surface-2` |
| 코드 블록 배경 | `#10141E` | `bg` (또는 `surface` 파생) |
| 기본 / 강조 테두리 | `#242B3D` / `#323B52` | `border`, `border-strong`, `input-border` |
| 기본 / 보조 / 미세 텍스트 | `#F1F5F9` / `#94A3B8` / `#64748B` | `text`, `text-muted`, `text-subtle` |
| 주요 강조 / 강조 위 전경 | `#5E81F4` / `#FFFFFF` | `primary`, `on-primary`, `focus` |
| 정상·사실 / 경고·제안 / 정보·추론 / 위험·DENY | `#34D399` / `#F59E0B` / `#60A5FA` / `#F87171` | `success`, `warning`, `info`, `danger` (+ 각 `*-bg`, `*-border`, `on-*`) |

### 6.2 간격 · 반경 · 타이포그래피
- **Spacing**: `4`, `6`, `8`, `12`, `16`, `20`, `24` (px)
- **Border Radius**: `sm: 6`, `md: 10`, `lg: 14`, `xl: 18`, `full: 999` (px)
- **Typography (Penpot 디자인 기준)**:
  - **UI 본문 / 제목 / 버튼 / 배지**: `Pretendard` (`Regular 400`, `Medium 500`, `Bold 700`)
    - `TopBar` (`18 / 700`), `Section` (`15 / 700`), `Card` (`14 / 700`), `Nav` (`14 / 500`), `Body Default` (`13 / 400`), `Body Medium` (`13 / 500`), `Button` (`13 / 500`), `Badge` (`11 / 500`), `Caption` (`11 / 400`)
  - **코드 / 명령어 / 타임스탬프 / 텔레메트리**: `D2Coding ligature` (`Regular 400`, 선택 `Bold 700`)
    - `Inline Mono` (`11–12 / 400`)

### 6.3 접근성 기준 ([ADR-027](../../adrs/ADR-027.md), [IA](../../IA.md))
- **WCAG 2.2 AA**: 일반 텍스트 4.5:1 이상, 큰 텍스트 및 비텍스트 UI 요소 3:1 이상(알파 포함 색상은 실제 배경에 합성해 검증).
- **색상 외 단서**: 상태(`정상`/`저하`/`오프라인`, `확인된 사실`/`원인 추론`, `DENY`, `화면 공유 중`)는 색상만으로 전달하지 않고 텍스트·아이콘·테두리를 함께 사용한다.
- **키보드 & 모션**: 사이드바 접기, 대화 패널 접기, 위젯 스크롤, 화면 모드 전환, 첨부·화면 공유·음성 PTT·전송 버튼, 승인 요청 카드의 `승인 후 실행`·`거부` 버튼 모두 키보드 포커스 링(`focus` 토큰)과 ARIA 레이블을 제공하고, `prefers-reduced-motion` 시 Live2D 및 패널 전환을 감속한다. 음성 없이 전 기능을 조작할 수 있어야 한다. 음성 어시스턴트 모드에서 마이크·STT를 사용할 수 없으면 키보드로 `Normal` 모드로 전환해 텍스트 입력을 사용한다.

---

## 7. 디자인 산출물 및 동기화 참조

- **Penpot 파일 (`PDA`)**:
  - `Components` 페이지: `Design System — Atomic Components` + `Design System — Domain Components` (33개 마스터 컴포넌트, `Pretendard` / `D2Coding ligature` 적용)
  - `Desktop` 페이지: `Desktop / Chat (1440×900)`
  - `Fold` 페이지: `Fold / Chat (1024×768 · 4:3)`
  - `Mobile` 페이지: `Mobile / Chat (390×844 · PWA)`
- **Figma 원본 파일**: https://www.figma.com/design/u02npeAI4fEc4z7jJ8YDXl/PDA
- **관련 ADR**: [ADR-015](../../adrs/ADR-015.md), [ADR-017](../../adrs/ADR-017.md), [ADR-018](../../adrs/ADR-018.md), [ADR-019](../../adrs/ADR-019.md), [ADR-027](../../adrs/ADR-027.md)
