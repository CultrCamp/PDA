# PDA 설정 화면(Settings) UI/UX 디자인 시안 및 아키텍처 명세

본 문서는 PDA 프로젝트의 문서(`docs/IA.md`, `docs/SRS.md`, `docs/COLOR_SCHEME.md`, `docs/DATA_MODEL.md`, `docs/SECURITY.md`, `docs/adrs/ADR-012~028`)와 Penpot `PDA` 프로젝트의 기존 디자인 언어(`Desktop / Fold / Mobile Chat`, `Components`)를 기반으로 설계한 **Desktop · Fold · Mobile 설정 화면 6종 시안**과 구현 가능한 UI/UX 아키텍처를 정리한다.

---

## 1. 디자인 시안 (6종)

### 1.1 Desktop (`1440×900`) — 3단 워크스페이스 (`AppSidebar` + `SettingsSubNav` + `DetailPane`)

![Desktop / Settings — Character & Speech (1440×900)](../imgs/settings/settings-desktop-character.png)

![Desktop / Settings — Appearance (1440×900)](../imgs/settings/settings-desktop-appearance.png)

- **`Desktop / Settings — Character & Speech`** ([`settings-desktop-character.png`](../imgs/settings/settings-desktop-character.png)): 서버 전체 단일 활성 캐릭터 1:1:1 결합(`Live2D + 성격 + CSI 음성`, `ADR-013`), 사용자 전용 핵심 고정 `system_prompt`와 중립 LLM의 성격 말투(`tone`) 전용 채우기(`ADR-020`, `style` 수동 입력 분리), 모델 독립 표현 프로파일 슬라이더 및 비언어 발성·대체 바인딩·DSP 기본 OFF(`ADR-014`)를 2열 카드 그리드로 구조화한다.
- **`Desktop / Settings — Appearance`** ([`settings-desktop-appearance.png`](../imgs/settings/settings-desktop-appearance.png)): 서버 전역 **레이아웃 팩 전환**, 서버 전역 내장·커스텀 **컬러 스킴** 관리(`ADR-018`, `ADR-027`, `docs/COLOR_SCHEME.md`), 15개 의미론적 필수 토큰 + 25개 결정론 파생 오버라이드, 실시간 컴포넌트 미리보기 및 WCAG 2.2 AA 대비 검증을 한 화면에서 완결한다.

---

### 1.2 Fold (`1024×768 · 4:3`) — 힌지 안전 2단 분할 (`x = 512px` 중앙 거터 분리)

![Fold / Settings — Character & Speech (1024×768 · 4:3)](../imgs/settings/settings-fold-character.png)

![Fold / Settings — Providers & MCP (1024×768 · 4:3)](../imgs/settings/settings-fold-providers.png)

- **`Fold / Settings — Character & Speech`** ([`settings-fold-character.png`](../imgs/settings/settings-fold-character.png)): 좌측 반구(`x = 0..496px`)에 `AppSidebar(200px)`와 `SettingsSubNav(280px)`를, 우측 반구(`x = 528..1008px`)에 1열 `DetailPane(480px)`을 배치해 중앙 폴드 힌지(`x = 512px`)를 가로지르는 텍스트·입력 필드·슬라이더가 없도록 구성한다. `DetailPane`에는 `말하기 스타일 (style · 수동 입력)`과 5축 표현 프로파일(`표현력`, `따뜻함`, `장난기`, `절제`, `발화 속도`)을 모두 수납한다.
- **`Fold / Settings — Providers & MCP`** ([`settings-fold-providers.png`](../imgs/settings/settings-fold-providers.png)): 단일 활성 LLM 슬롯과 공용 대기열·운영자 슬롯 해제(`ADR-003`, `ADR-024`), OpenAI-compatible 소스 설정·Write-only 암호화 참조·즉시 연결 테스트(`ADR-012`), TTS 음성·말하기 스타일의 캐릭터 설정 소유 안내(`ADR-013`), Soft 사용량 정책(`FR-23`)과 번들 3종 MCP(`시계`, `달력`, `일정`) 상태(`ADR-016`, `ADR-025`)를 우측 힌지 안전 패널에 배치한다. 번들 MCP 상태에는 번들 3종만 표시하고 메일 연동은 `/settings/integrations`로 분리한다.

---

### 1.3 Mobile (`390×844 · PWA`) — 2단계 드릴다운 (`더보기` 탭 진입)

![Mobile / Settings — Hub (390×844 · PWA)](../imgs/settings/settings-mobile-hub.png)

![Mobile / Settings — Character & Speech (390×844 · PWA)](../imgs/settings/settings-mobile-character.png)

- **`Mobile / Settings — Hub`** ([`settings-mobile-hub.png`](../imgs/settings/settings-mobile-hub.png)): 모바일 하단 `더보기` 탭에서 진입하는 설정 허브다. 상단에 전역 활성 캐릭터 요약과 `Gateway 1/1 · 정상 · WS` 텔레메트리(`ADR-019`) 및 활성 컬러 스킴 상태(`Tokyo Night/Night` 등 정규 표기)를 표시하고, 4개 도메인 그룹의 16개 IA 경로(`서버 설정`·`진단 설정` 포함)와 인증 불필요 `/licenses`(`ADR-028`)를 모두 노출한다.
- **`Mobile / Settings — Character & Speech`** ([`settings-mobile-character.png`](../imgs/settings/settings-mobile-character.png)): 상단 `‹ 설정` 뒤로가기와 `전역 활성 · v3` 상태 배지를 두고, 1열 터치 친화 카드로 캐릭터 전환·중립 LLM 말투 채우기(`ADR-020`)·`말하기 스타일 (style · 수동 입력)`·5축 CSI 음성 슬라이더(`ADR-014`)·하단 `미리 듣기 / 저장`을 제공한다.

---

## 2. 멀티 디바이스 반응형 레이아웃 및 레이아웃 팩 아키텍처

### 2.1 기본 레이아웃 팩 기준 멀티 디바이스 구조

| 뷰포트 | 캔버스 크기 | 내비게이션 셸 | 콘텐츠 컬럼 구조 | 힌지 · 터치 안전 규칙 |
|---|---|---|---|---|
| **Desktop** | `1440×900` | `AppSidebar (220px)` + `SettingsSubNav (248px)` | `DetailPane (972px)` — TopBar(`58px`) + 1~2열 카드 그리드(`pad 24px`, `gap 16px`) | `AppSidebar`는 기존 `Chat`과 동일(최신 IA 메뉴, 앱 로고 없음, `작업` 포함); 서브 네비에 16개 IA 경로(`서버 설정`·`진단 설정` 포함) + 하단 `/licenses` 고정 |
| **Fold (4:3)** | `1024×768` | `StatusBar (28px)` + `AppSidebar (200px)` + `SettingsSubNav (280px)` | `HingeSafeGutter (32px, x=496..528, 중앙 x=512)` + `DetailPane (480px, 1열 카드)` | 중앙 힌지 축(`x=512px`) 좌우 `±16px` 비침범; 모든 폼·슬라이더·버튼을 우측 반구(`x=528..1008`)에 수납 |
| **Mobile PWA** | `390×844` | `StatusBar (32px)` + `MobileTopBar (46px)` + `MobileTabBar (74px, 더보기 활성)` | 2단계 드릴다운 (`Hub` → `Detail`, 본문 `390×692`, 내부 카드폭 `362px`) | 채팅 상단 대신 설정 허브에 `Gateway/WS` 텔레메트리 배치(`ADR-019`); 터치 친화 단일 컬럼 드릴다운 |

### 2.2 레이아웃 팩(Layout Pack) 및 컬러 스킴(Color Scheme) 전환 계약
- **레이아웃 팩 교체 원칙**: `/settings/appearance`의 레이아웃 변경은 기존 화면의 CSS 배치 모양만 부분 조정하는 것이 아니라, **레이아웃 팩(Layout Pack) 자체를 교체**한다. 레이아웃 팩을 전환하면 앱 셸 구조, 내비게이션 패턴, 영역 구획 및 화면 레이아웃 구성 전체가 선택된 레이아웃 팩의 정의에 따라 바뀐다.
- **컬러 스킴과의 독립성**: 레이아웃 팩과 컬러 스킴(의미론적 디자인 토큰, `ADR-027`)은 서로 독립적으로 조합되며, 모든 레이아웃 팩은 동일한 의미론적 디자인 토큰 계약을 소비한다. 컬러 스킴은 팔레트 종류·개수나 이름 형식에 불필요한 제한을 두지 않고 내장·커스텀 컬러 스킴을 추가·수정·삭제해 선택할 수 있다.
- **저장 · 적용 · 폴백 (2026-12-26 사용자 결정)**: **레이아웃 팩**과 **컬러 스킴** 선택·정의는 기기 로컬(`localStorage`, 키 `pda:appearance`)에 저장되며 선택 즉시 적용된다. 서버 전역 동기화는 이번 범위에 포함하지 않는다. 저장된 식별자가 없거나 손상되었거나 삭제된 항목을 가리키면 기본값으로 안전하게 폴백한다.
- **적용된 레이아웃 팩·내장 컬러 스킴 (2026-12-26)**: Penpot `PDA` 디자인을 옮긴 `Affection`을 기본이자 유일한 레이아웃 팩으로 적용한다(`LAYOUT_IDS = ["affection"]`, 이전 `default`/`topbar`/`split` 값은 `affection`으로 폴백). 내장 컬러 스킴은 Catppuccin 4종과 `Affection/Dark`이며 기본값은 `Catppuccin/Latte`다. `Affection`은 `Catppuccin`과 함께 사용자 정의 스킴 예약 이름이고, 토큰은 기존 32개 `--color-*`만 사용한다. 상세는 [ADR-018](../../adrs/ADR-018.md) 후속 결정과 [COLOR_SCHEME.md](../../COLOR_SCHEME.md)를 따른다.
- **공통 제약**: 어떤 레이아웃 팩·컬러 스킴이 활성화되더라도 키보드 접근성, 모션 감소(Reduced Motion) 존중, AI 도구 퍼미션 필터 및 상위 보안 정책(`DENY`), `/licenses` 정적 진입 경로는 동일하게 유지된다.

---

## 3. 정보 구조(IA) 매핑 및 범위 분리 원칙

### 3.1 `/settings` 16개 경로 + `/licenses` 그룹화 (`docs/IA.md`)

| 그룹 | 항목 (라우트) | 우측 상태 메타 예시 | 적용 범위 | 근거 문서 |
|---|---|---|---|---|
| **컴패니언 & 화면** | 캐릭터 · 음성 (`/settings/character`, `/:id`, `/:id/speech`) | `아리아 v3` | **서버 전역 (모든 기기 동기화)** | `ADR-013`, `ADR-014`, `ADR-020`, `FR-03`, `FR-21` |
| | 화면 설정 (`/settings/appearance`) | `전역 동기화` | **서버 전역 (레이아웃 팩 · 컬러 스킴)** | `ADR-018`, `ADR-027`, `ADR-028`, `COLOR_SCHEME.md`, `FR-13` |
| **AI & 연동** | AI Provider (`/settings/providers`) | `1/1 정상` | 서버 전역 (Write-only 비밀 참조) | `ADR-003`, `ADR-012`, `ADR-024`, `FR-23` |
| | 연동 · MCP (`/settings/integrations`) | `번들 3` / `번들 3 · 위젯` | 서버 전역 (개별 `enabled`, 위젯 지원 자동 판단) | `ADR-016`, `ADR-025`, `ADR-030`, `ADR-039`, `FR-10`, `FR-16` |
| | 권한 · 정책 (`/settings/permissions`) | `DENY 잠금` | 서버 전역 (AI 도구 퍼미션 필터 · `ALLOW`/`CONFIRM`/상위 `DENY` 잠금) | `ADR-006`, `SECURITY.md`, `FR-18` |
| **자동화 & 데이터** | 모니터링 (`/settings/monitoring`) | `L2 읽기` | 서버 전역 (읽기 전용 / 수동 액션 분리) | `FR-07`, `FR-16` |
| | 자동화 (`/settings/automation`) | `하트비트` | 서버 전역 | `FR-11` |
| | 알림 (`/settings/notifications`) | `규칙 2` | 서버 전역 + 기기 구독 | `FR-05`, `FR-12` |
| | 기억 · 보존 (`/settings/memory`) | `TTL 30일` | 서버 전역 (보존 TTL · 내보내기) | `FR-19`, `FR-20`, `DATA_MODEL.md` |
| **보안 & 운영** | 서버 설정 (`/settings/server`) | `연결 확인` | 서버 전역 (PostgreSQL·Redis 연결 설정, 시간대) | `ADR-026`, `ADR-033`, `IA.md` |
| | 보안 · 인증 (`/settings/security`) | `Enforce` | 서버 전역 (단일 소유자 인증/패스키) | `SECURITY.md`, `FR-18` |
| | 진단 설정 (`/settings/diagnostics`) | `캡처 7일` | 서버 전역 (콘텍스트 캡처·스트림 내보내기) | `ADR-032`, `FR-13` |
| | 운영 · 감사 (`/settings/operations`) | `로그 · 알림` | 서버 전역 (감사 로그 · 알림 채널) | `FR-18`, `SECURITY.md` |
| | 백업 · 비상 (`/settings/backup`) | `내보내기` | 서버 전역 (비밀 제외 패키지 · 비상 정지) | `ADR-013`, `SECURITY.md` |
| **하단 고정** | 라이선스 · 출처 고지 (`/licenses`) | `/licenses` | **정적 공개 (인증 불필요)** | `ADR-028` |

### 3.2 전역 vs. 기기 로컬 스코프 시각화 규칙
- **서버 전역 동기화** 항목(`캐릭터 · 음성`, `레이아웃 팩`, `컬러 스킴`, `AI Provider` 등)은 녹색 계열 배지(`전역 동기화`)로 명시해 모든 연결 기기에 반영됨을 예고한다.
- **이 기기 로컬 전용** 항목(`모션 감소(Reduced Motion)`, `캐릭터 위치/줌`)은 정보 계열 배지(`이 기기 전용 저장`)로 명시해 타 기기 상태를 변경하지 않음을 구분한다.

---

## 4. 핵심 ADR · 요구사항 UI 반영 추적표

| 설계 결정 / 요구사항 | UI 구현 구체화 | 반영 시안 |
|---|---|---|
| **`ADR-013` 캐릭터 1:1:1 결합** | `Live2D + 성격 + CSI 음성`을 단일 묶음 카드로 관리; 전환 시 원자적 적용 및 기존 기억 보존; 복제 시 경험(감정·대화·기억) 제외, 패키지에 비밀 제외 안내; TTS 음성 소유권이 Provider가 아닌 캐릭터에 있음을 양쪽 화면에 상호 안내 | Desktop #1, Fold #1/#2, Mobile #1/#2 |
| **`ADR-014` CSI 음성 표현 모델** | 주 바인딩(`QwenCloud Adapter`) + 대체 바인딩(`Best Effort → 텍스트`), `원문 단어 보존` 배지, `후처리 DSP 음향 효과 (기본 OFF)` 토글, 모델 독립 5축 슬라이더(`표현력·따뜻함·장난기·절제·발화 속도`), 비언어 발성 종류별 제약 칩(`웃음·일상만`, `한숨·OFF`, `추임새·제한`), `미리 듣기` / `블라인드 평가` / `저장 (다음 발화 적용)` | Desktop #1, Fold #1, Mobile #2 (5축 모두) |
| **`ADR-020` 중립 LLM 성격 채우기** | `캐릭터 카드 (system_prompt)`는 사용자 전용 핵심 고정으로 표시하고, `중립 LLM으로 말투 채우기` 버튼은 **성격 말투(`tone`)만 채움**을 명시. `말하기 스타일(style)`은 `#87` 연구 완료 전까지 `수동 입력 전용`으로 분리 | Desktop #1, Fold #1, Mobile #2 (수동 입력 필드 포함) |
| **`ADR-006` / `ADR-017` 권한 및 제어 경계** | `AppSidebar`의 `승인` 진입점과 `/settings/permissions`의 AI 도구 퍼미션 필터(`ALLOW`/`CONFIRM`/상위 `DENY` 잠금)를 유지하며 승인 대상 AI 작업은 반드시 사용자 승인을 거친다. 사용자 직접 등록·설정·활성화·테스트는 대상 종류를 불문하고 즉시 반영한다 | 전 6종 시안 |
| **`ADR-018` / `ADR-027` / `ADR-028`** | 레이아웃 팩 단위 전환(서버 전역) + 내장·커스텀 컬러 스킴(서버 전역, 불필요한 제한 없음) + 15개 필수 의미론적 토큰 & 25개 파생 오버라이드 + WCAG 2.2 AA 5개 대비 지표 + 인증 불필요 `/licenses` 고정 링크 | Desktop #2, 전 시안 서브네비/허브 |
| **`ADR-019` UI 크롬 정리** | `AppSidebar`에서 앱 로고 헤더를 제거하고 내비게이션을 최상단부터 배치. 모바일에서는 채팅 상단바를 비우고 `Gateway 1/1 · 정상 · WS`를 `더보기` 설정 허브 상단 카드에 배치 | 전 6종 시안 |
| **`ADR-003` / `ADR-012` / `ADR-024` / `ADR-025`** | 단일 활성 LLM 슬롯(`1/1 유휴`), 공용 큐 대기열·`QUEUE_FULL` 거부 지표, 운영자 `슬롯 해제`, OpenAI-compatible Endpoint(SSRF 검증) + Write-only 암호화 참조(`secret://provider/main`), 4기능 모델 매핑(`LLM/STT/TTS/Embed`), 번들 MCP 3종 상태 칩 | Fold #2 |

---

## 5. Penpot 디자인 토큰 정합성

- **Surface 계층**: Canvas `#0D1017` → Sidebar `#11141D` → Panel `#141822` → Card `#191E2B` → Card Elevated `#1E2433` → Code/Input `#10141E`
- **Accent & Semantic**: Primary `#5E81F4` / Soft `#232C46`, Border Subtle `#242B3D` / Strong `#323B52`, OK `#34D399`/`#14332A`, Warn `#F59E0B`/`#342817`, Danger `#F87171`/`#381C23`, Info `#60A5FA`/`#1A2B45`
- **Typography**: 본문 `Pretendard` (400/500/700), 코드·수치·경로 `D2Coding` (400)
- **Radius & Spacing**: `r = 6, 10, 14, 18, 999`, `spacing = 4, 6, 8, 12, 16, 20, 24`

---

## 5.1 최소 UI · Hug · 용어 정합성 (2026-12-26)

- 카드·배지·칩·버튼·목록 항목은 Flex auto layout과 콘텐츠 Hug 크기를 사용하고, 화면 프레임·사이드바·상단바·하단 탭 바·스크롤 뷰포트만 고정 크기를 유지한다.
- 화면 설정의 표시 용어는 `컬러 스킴`으로 통일한다(`컬러 스킨` 미사용). `{COLOR_SCHEME_LICENSE}` 같은 플레이스홀더와 `41개 토큰으로 렌더링`, `sRGB 결정론 파생`, `color-scheme` 같은 구현 설명 문구는 UI에 노출하지 않는다.
- 설정 메뉴와 Mobile 허브는 IA의 16개 경로(`서버 설정`, `진단 설정` 포함)를 모두 노출한다.
- 상세 수정 내역과 검증은 [design-review-2026-12-26.md](design-review-2026-12-26.md)를 따른다.

## 6. 보안 · 개인정보 보호 검증
- 시안에 사용된 모든 캐릭터명(`아리아`, `노아`), 엔드포인트(`https://llm.internal.example/v1`), 비밀 참조(`secret://provider/main`), 모델·컬러 스킴 명칭은 문서 명세 또는 합성 예시이며 실제 개인정보·자격증명·로컬 환경 경로를 포함하지 않는다.
