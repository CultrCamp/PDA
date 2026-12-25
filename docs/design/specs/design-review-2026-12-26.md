# AI Companion — 디자인 정합성 검토 및 수정 스펙 (2026-12-26)

본 문서는 기존 프론트엔드 구현을 참조하지 않고 [IA.md](../../IA.md), [COLOR_SCHEME.md](../../COLOR_SCHEME.md), [ADR-018](../../adrs/ADR-018.md), [ADR-019](../../adrs/ADR-019.md), [ADR-020](../../adrs/ADR-020.md), [ADR-027](../../adrs/ADR-027.md), [FR-13](../../srs/FR-13.md), [AGENTS.md §0.2](../../../AGENTS.md), 기존 화면 스펙([chat.md](chat.md), [setting.md](setting.md), [history.md](history.md), [inbox.md](inbox.md), [auth-public.md](auth-public.md))을 기준으로 Penpot `PDA` 파일의 현재 디자인을 검토하고 Desktop · Fold · Mobile의 불일치를 수정한 결과를 기록한다.

시안은 Penpot `PDA` 파일의 `Desktop`, `Fold`, `Mobile`, `Auth & Public`, `Components` 페이지에 반영되어 있다. 시안의 데이터는 모두 합성 예시이며 실제 개인정보·자격증명을 포함하지 않는다.

---

## 1. 검토 범위와 기준

| 구분 | 기준 |
| --- | --- |
| 화면 구조·메뉴 | [IA.md](../../IA.md) v1.9 — `/app` 메뉴, `/settings` 16개 경로, Mobile 5탭 |
| 화면 모드 | [ADR-019](../../adrs/ADR-019.md) 추가 승인 — `Normal`/`SFW` 2종, `ChatTopBar` 전환 컨트롤, 기기별 저장 |
| 캐릭터·음성 | [ADR-013](../../adrs/ADR-013.md), [ADR-014](../../adrs/ADR-014.md), [ADR-020](../../adrs/ADR-020.md) — 5축 표현 프로파일, `style` 수동 입력, `tone`만 자동 채우기 |
| 컬러 스킴 | [ADR-018](../../adrs/ADR-018.md), [ADR-027](../../adrs/ADR-027.md), [COLOR_SCHEME.md](../../COLOR_SCHEME.md) — 용어 `컬러 스킴` 통일, 15개 필수 + 파생 25개 오버라이드, 서버 전역 동기화 |
| 최소 UI·Hug | [AGENTS.md §0.2](../../../AGENTS.md) — 기능 수행에 필요한 콘텐츠만, Hug/Flex auto layout, 구현·정책 설명 문구 제거 |

---

## 2. Penpot 보드 현황 (수정 반영)

| 폼팩터 | 페이지 | 주요 보드 |
| --- | --- | --- |
| Desktop (`1440×900`) | `Desktop` | Chat, Settings — Character & Speech, Settings — Appearance, History, Inbox, Inbox — Notification Detail |
| Fold (`1024×768`) | `Fold` | Chat, Settings — Character & Speech, Settings — Providers & MCP, History, Inbox, Inbox — Notification Detail |
| Mobile (`390×844`) | `Mobile` | Chat, Settings — Hub, Settings — Character & Speech, History, Inbox, Inbox — Notification Detail |
| 반응형 공개 | `Auth & Public` | Setup Step 1·2, Login, Recover, Licenses |
| 공통 컴포넌트 | `Components` | Atomic / Domain 컴포넌트, `ChatTopBar`, `AppSidebar`, `MobileTabBar` 등 |

---

## 3. 영역별 수정 내역

### 3.1 채팅 (`Desktop` · `Fold` · `Mobile`)

- **`ChatTopBar` 전환 컨트롤**: `Components`의 `ChatTopBar` 마스터에 `Normal`/`SFW` 세그먼트 컨트롤(`ModeToggle`)을 추가해 Desktop · Fold · Mobile 인스턴스에 반영했다. `Normal`이 활성 상태이며 기기별 저장 계약은 [ADR-019](../../adrs/ADR-019.md)를 따른다.
- **모바일 연결 도트**: `ChatTopBar`에 `ConnectionDot`을 추가하고 Mobile 인스턴스에서만 표시한다. Desktop · Fold 인스턴스에서는 숨김 오버라이드로 제거한다.
- **Fold 힌지 회피**: `FoldSplitWorkspace`의 중앙 힌지 축(`x = 512px`)을 피하도록 좌우 폭과 거터를 조정했다.
  - `CompanionStage`: `x = 216..496` (`280px`), 중앙 정렬된 Live2D 아트워크.
  - 힌지 안전 거터: `32px` (`x = 496..528`).
  - `ChatAndWidgetPane`: `x = 528..1008` (`480px`), 내부 위젯·메시지·입력창을 `456px` 폭에 맞춰 확장.
- **컴포저**: Desktop `첨부 · 화면 공유 · 음성 · PTT · 전송`, Fold `첨부 · 화면 공유 · PTT · 전송`, Mobile `첨부 · 화면 공유 · PTT · 전송` 구성을 유지한다.
- **SFW 상태**: 정적 SFW 전용 보드는 이번 수정 범위에 포함하지 않았으며 `docs/design/todo.md`의 후속 스코프로 유지한다. `Normal`/`SFW` 전환 컨트롤과 `ChatTopBar` 계약은 반영했다.

### 3.2 설정 공통 (`Desktop` · `Fold` · `Mobile`)

- **설정 메뉴 16개 경로 반영**: `SettingsSubNav`와 Mobile 설정 허브에 누락된 두 경로를 추가했다.
  - `서버 설정` (`/settings/server`) — 메타 `연결 확인`
  - `진단 설정` (`/settings/diagnostics`) — 메타 `캡처 7일`
- **보안 & 운영 그룹 순서**: `서버 설정 → 보안 · 인증 → 진단 설정 → 운영 · 감사 → 백업 · 비상`.
- **메타 표기 정리**: `화면 설정` 메타 `전역 동기화`, `연동 · MCP` 메타 `번들 3`을 유지하고 노드 이름도 실제 표시값과 일치시켰다.
- **Mobile 설정 허브**: `보안 & 운영` 카드에 두 행을 추가하고 카드 간격·행 높이·패딩을 압축해 `ScrollBody (692px)` 안에 16개 경로와 `/licenses`가 모두 표시되도록 조정했다. 활성 컬러 스킴 표시는 `Tokyo Night/Night`로 정규 표기를 사용한다.

### 3.3 캐릭터 · 음성 (`Desktop` · `Fold` · `Mobile`)

- **말하기 스타일(`style`) 수동 입력**: Desktop의 `말하기 스타일 (style · 수동 입력)` 필드를 Fold · Mobile `성격 · 캐릭터 카드`에도 추가해 세 폼팩터가 같은 편집 항목을 제공하도록 맞췄다. `자동으로 말투 채우기`는 `tone`만 채우며 `style`은 수동 입력 전용이다([ADR-020](../../adrs/ADR-020.md)).
- **5축 표현 프로파일**: Fold · Mobile CSI 음성 카드에 누락된 `장난기 (Playfulness · 경고 시 자동 억제)`(`0.28`)와 `발화 속도 (Speaking Rate)`(`1.00x`) 슬라이더를 추가했다. 순서는 `표현력 → 따뜻함 → 장난기 → 절제 → 발화 속도`로 Desktop과 동일하다.
- **Mobile 상단바 상태**: `MobileDetailTopBar`에 `전역 활성 · v3` 배지를 추가했다.
- **레이아웃 수용**: Fold `DetailPane`과 Mobile `ScrollBody` 안에 5축 슬라이더와 `style` 필드가 모두 들어오도록 카드 패딩·간격·슬라이더 행 높이를 조정했다.
- **Fold Providers**: 번들 MCP 상태에서 번들 MCP 3종(`시계`, `달력`, `일정`)이 아닌 `이메일 R/W · 위젯` 칩을 제거했다. 메일 연동은 `/settings/integrations`의 메일 연동 범위다.

### 3.4 화면 설정 (`Desktop` Appearance)

- **용어 통일**: `컬러 스킨` → `컬러 스킴`으로 모든 표시 문구를 통일했다(`내장 · 커스텀 컬러 스킴`, `+ 커스텀 컬러 스킴 추가`).
- **출처·라이선스 표시**: `{COLOR_SCHEME_LICENSE}` 플레이스홀더를 활성 스킴 기준 `출처·라이선스: Tokyo Night · Apache-2.0`으로 교체했다.
- **구현·정책 문구 제거**:
  - `보조 텍스트와 상태 배지가 현재 해석된 41개 토큰으로 렌더링됩니다.` 제거
  - `모바일 폭에서는 선택과 무관하게 하단 내비게이션을 유지합니다.` 제거
  - `Dark · color-scheme` → `밝기 · Dark`
  - `파생 오버라이드: input-border = #4A4A6399 (sRGB 결정론 파생)` → `파생 오버라이드: input-border = #4A4A6399`
- **유지 항목**: 레이아웃 팩 3종(`default`, `topbar`, `split`), 내장 5개 스킴·16개 프리셋, 필수 토큰 15개, 파생 25개 오버라이드, 미리보기, WCAG 2.2 AA 5개 대비 지표, 기본값 복원.

### 3.5 대화 이력 (`Desktop` · `Fold` · `Mobile`)

- **삭제 동작**: Desktop `DetailPanel`에 `대화 삭제` 버튼과 `삭제 시 원문·파생 자료가 함께 정리되며 복구할 수 없습니다.` 안내를 추가했다. Fold · Mobile은 기존 카드의 `⋯` 메뉴에서 삭제 동작을 제공한다.
- **비변경 불변식**: Desktop 상세의 현재 활성 캐릭터 표시를 `현재 활성 캐릭터: 아리아 v3 · 변경되지 않음`으로 보완했다.
- **임시 대화·불변식 안내**: Desktop · Fold `FilterRail`과 Mobile 목록 상단에 `임시 대화는 저장되지 않습니다.` / `이력 열람은 활성 캐릭터와 자동 기억 조회를 바꾸지 않습니다.` 안내 카드를 추가했다.
- **위젯 저장 결과**: Desktop 상세에 `위젯은 저장된 결과를 표시하며 도구를 다시 실행하지 않습니다.` 안내를 추가했다.
- **Hug 레이아웃**: Desktop · Fold의 검색·캐릭터·기간 필터 카드와 세 폼팩터의 대화 카드를 Flex auto layout 기반 카드로 재구성해 제목/미리보기/메타 정보가 내용에 맞춰 세로로 확장되도록 했다.

### 3.6 진입 · 인증 · 공개 (`Auth & Public`)

- **`/login`**: Passkey 로그인 버튼 아래에 `등록된 기기·보안 키의 터치 확인으로 로그인합니다.` 안내를 추가하고, OIDC 목록 아래에 `사전에 연결된 계정만 로그인할 수 있으며 공개 회원가입은 제공하지 않습니다.` 문구를 추가했다.
- **`/licenses`**: `사용자 커스텀 스킴` → `사용자 커스텀 컬러 스킴`, 라이선스 원문 캡션을 `로컬 라이선스 원문 · 원문 무수정`으로 정리하고, 상단 설명 문구를 `프로젝트와 제3자 구성요소의 라이선스 고지입니다.`로 축약했다. 페이지 루트의 불필요한 텍스트 노드(`/`)를 제거했다.

---

## 4. 레이아웃·토큰·접근성 기준

- **Hug / Flex**: 카드·배지·칩·버튼·목록 항목은 콘텐츠 높이에 맞춰 `auto`로 확장한다. 화면 프레임, 사이드바, 상단바, 하단 탭 바, 스크롤 뷰포트는 고정 크기를 유지한다.
- **Fold 힌지**: 중앙 축 `x = 512px` 좌우 `±16px`(`x = 496..528`)를 비워 텍스트·입력·버튼을 배치하지 않는다.
- **의미론적 토큰**: 화면별 색상 하드코딩 대신 `Semantic Colors/Dark` 토큰(`bg`, `base`, `surface`, `surface-2`, `border`, `border-strong`, `primary`, `text`, `text-muted`, 상태 토큰)을 사용한다.
- **접근성**: 상태를 색상만으로 전달하지 않고 텍스트·아이콘·테두리를 함께 사용한다. Mobile 터치 목표와 키보드 포커스, 모션 감소를 존중한다.

---

## 5. 요구사항·결정 추적

| 근거 | 수정 반영 |
| --- | --- |
| [ADR-019](../../adrs/ADR-019.md) · [FR-13.26~13.29](../../srs/FR-13.md) | `ChatTopBar` `Normal`/`SFW` 컨트롤, Mobile 연결 도트, Fold 힌지 회피 |
| [IA.md](../../IA.md) 설정 경로 | Desktop · Fold `SettingsSubNav`와 Mobile 허브에 `서버 설정`·`진단 설정` 추가 |
| [ADR-013](../../adrs/ADR-013.md) · [ADR-014](../../adrs/ADR-014.md) · [ADR-020](../../adrs/ADR-020.md) | Fold · Mobile `style` 수동 입력, 5축 표현 프로파일, Mobile 활성 배지 |
| [ADR-018](../../adrs/ADR-018.md) · [ADR-027](../../adrs/ADR-027.md) · [COLOR_SCHEME.md](../../COLOR_SCHEME.md) | `컬러 스킴` 용어 통일, 출처·라이선스 표시, 구현 문구 제거 |
| [FR-10](../../srs/FR-10.md) · [history.md](history.md) | 이력 삭제 동작, 비변경 불변식, 임시 대화 안내, 위젯 저장 결과 안내 |
| [ADR-006](../../adrs/ADR-006.md) · [auth-public.md](auth-public.md) | Passkey UP-only 안내, 사전 연결 계정·가입 불가 안내 |
| [AGENTS.md §0.2](../../../AGENTS.md) | 최소 UI 문구, Flex/Hug 카드, 구현·정책 설명 문구 제거 |

---

## 6. 검증과 한계

- Penpot Plugin API로 각 페이지의 텍스트·레이아웃 치수·위치·컴포넌트 인스턴스 반영 여부를 확인했다.
- PNG export 시 한글 폰트 렌더링이 두부(□)로 표시되는 환경 현상이 있었으며, 사용자 확인에 따라 실제 인스턴스 렌더링을 기준으로 한다. 시각 스크린샷은 `docs/design/imgs`의 기존 이미지가 이전 리비전 기준이므로 Penpot `PDA` 파일을 최신 기준으로 본다.
- 이 문서는 디자인 스펙이며 프론트엔드 구현·E2E 검증 완료를 뜻하지 않는다.
- 후속 범위: `SFW` 전용 정적 보드, `/settings/appearance` Fold·Mobile, `/settings/providers` Desktop·Mobile, 모달·비동기 상태 정적 보드.
