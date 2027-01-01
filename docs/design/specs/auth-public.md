# PDA 진입 · 인증 · 공개 화면 (`/setup`, `/login`, `/recover`, `/licenses`) 반응형 UI/UX 디자인 시안 및 아키텍처 명세

본 문서는 기존 프론트엔드 코드를 참조하지 않고 프로젝트 문서(`docs/IA.md`, `docs/SECURITY.md`, `docs/DEPLOYMENT.md`, `docs/COLOR_SCHEME.md`, `docs/srs/FR-12-26-27.md`, `docs/srs/FR-24-25-26.md`, `docs/srs/FR-13.md`, `docs/adrs/ADR-006/009/017/026/027/028`, `vendor/ASSET_MANIFEST.md`)와 Penpot `PDA` 프로젝트의 기존 디자인 언어(`Semantic Colors/Dark`, `Layout/Default`, `Pretendard` / `D2Coding`, `Desktop / Fold / Mobile`)를 기반으로 설계한 **단일 폼팩터 반응형 시안 5종(4개 라우트)**과 구현 가능한 UI/UX 아키텍처를 정리한다.

- **Penpot 위치**: `PDA` 파일 → `Auth & Public` 페이지 (단일 반응형 기준 캔버스 폭 `1440px`, 중앙 정렬 가변 컨테이너)

---

## 1. 반응형 디자인 시안 (4개 라우트 · 5개 보드)

### 1.1 `/setup` — 최초 설치 마법사 (2단계)

![Responsive / Setup — Step 1: 서버 연결 (/setup)](../imgs/auth/setup-step1.png)

![Responsive / Setup — Step 2: Passkey · Provider (/setup)](../imgs/auth/setup-step2.png)

- **Step 1 (`setup-step1.png`, 초기 설정 모드 · YAML 없음)**: 설치용 YAML(`deploy/config.yaml`)이 없을 때 서버가 DB 의존성 없이 초기 설정 모드로 기동해 제공하는 첫 단계다(`ADR-026`, `FR-24/25/26`).
  - 서버 표준 출력(STDOUT)에 출력된 일회용 `setup_token` 입력(파일 미저장, 재기동 시 재발급).
  - Canonical HTTPS `origin`과 **검색 가능한 드롭다운** `timezone` 입력(기본값은 브라우저 시스템 타임존).
  - PostgreSQL(`host`/`port`/`database`/`username`/`password`) 및 Redis(`host`/`port`/`db`/`password(선택)`)를 **개별 필드로 입력**(DSN/URL 문자열 금지).
  - `연결 검증` 통과 후 `YAML 저장 후 재기동` 시 `schema_version: 1`, `providers: []` 설치용 YAML을 원자적으로 기록하고 자동 재기동한다(`.env` 미사용).
- **Step 2 (`setup-step2.png`, 소유자 Passkey 등록 · Provider 테스트 및 설치 완료)**: 자동 재기동·마이그레이션 이후 이어지는 두 번째 단계다.
  - 일회용 Setup Token으로 소유자 Passkey를 등록(`userVerification: required`, `ADR-006`)하고, 등록 후 새로고침하더라도 인증된 소유자 세션에서 설치를 계속한다.
  - 이미 저장된 서버 연결 정보를 기본 재사용하되 필요 시 `서버 연결 확인 ▾` / `서버 연결 수정`으로 확장·검증한다.
  - 기본 AI Provider(`OpenAI-compatible`, Write-only API 키, `/models` 자동 발견, 단일 활성 슬롯 `1`)를 등록하고 **활성 Provider 1개 이상 마지막 테스트 통과** 조건을 충족해야 `설치 완료 및 YAML 저장`을 활성화한다.
  - 실패 시 기존 YAML을 보존하며 원인과 재시도 동작을 제공하고, 완료 시 `/setup`을 비활성화한다. 비밀값은 응답·로그·Git에 노출하지 않는다.

---

### 1.2 `/login` — 로그인

![Responsive / Login (/login)](../imgs/auth/login.png)

- **Passkey 우선 로그인 (`ADR-006` 2026-12-25)**: 로그인(`login-options`)은 `userVerification: discouraged`로 요청하며, 등록된 기기나 보안 키의 터치 확인(UP-only)만으로 로그인할 수 있음을 `등록된 기기·보안 키의 터치 확인으로 로그인합니다.` 안내로 표시한다.
- **허용된 OIDC IdP 선택 (`FR-12/26/27`, `SECURITY.md §2.3`)**: 사전에 관리자가 등록하고 소유자 계정과 연결한 복수 IdP(`PKCE S256`, `state`/`nonce`, exact `redirect_uri`)를 버튼 목록으로 노출하며, `사전에 연결된 계정만 로그인할 수 있으며 공개 회원가입은 제공하지 않습니다.` 문구로 공개 회원가입 및 자동 계정 생성을 지원하지 않음을 명시한다.
- **장애·미연결 폴백 및 딥링크 복귀**: OIDC IdP 응답 실패 또는 미연결 계정 거부 시 등록된 Passkey나 일회성 복구 코드(`/recover`)로 우회할 수 있도록 색상·아이콘·텍스트가 결합된 경고 배너를 배치한다. 딥링크 진입 시 allowlisted same-origin 복귀 경로(`복귀: /app/inbox`)를 표시한다.
- **정적 공개 `/licenses` 진입 (`ADR-028`)**: 인증 전에도 카드 하단 고정 링크(`라이선스 · 출처 고지 /licenses`)로 이동할 수 있다. 외부 Access 보호 계층과 앱 인증의 독립성도 함께 고지한다.

---

### 1.3 `/recover` — 접근 복구 (일회성 복구 코드)

![Responsive / Recover (/recover)](../imgs/auth/recover.png)

- **2단계 인라인 복구 흐름 (`FR-12/26/27`, `SECURITY.md §2.2`)**: `1. 복구 코드 검증` → `2. 새 Passkey 등록 (UV 필수)` 순서를 상단 스텝 인디케이터로 명확히 제시한다.
- **일회성 복구 코드 입력**: 등폭(`D2Coding`) 입력창, `1회 사용 후 폐기` 경고 배지, 하이픈·대소문자 자동 정규화 및 반복 실패 시 시도 제한(rate limit) 안내를 제공한다.
- **새 기기 라벨 & 기존 세션 철회 옵션**: 복구 직후 등록할 새 Passkey의 기기 이름을 입력받고, 분실 기기 차단을 위해 `복구 완료 시 기존 다른 기기 세션 모두 종료`(기본 선택 권장) 체크박스를 제공한다.
- **후속 보안 안내**: 코드 즉시 무효화 및 로그인 후 보안 설정에서 분실 Passkey 철회·새 복구 코드 재발급 절차를 정보 콜아웃으로 안내한다.

---

### 1.4 `/licenses` — 라이선스 · 출처 고지 (인증 불필요 정적 공개 페이지)

![Responsive / Licenses (/licenses)](../imgs/auth/licenses.png)

- **인증 불필요 · 오프라인 정적 표시 (`ADR-028`, `FR-13.19~13.25`)**: 로그인 여부와 무관하게 표시되며 인증 서비스·DB 장애 시에도 동작한다. 런타임 외부 네트워크 요청 없이 저장소 소유의 정적 매니페스트(`매니페스트 v1`, `기준일 2026-12-25`)와 로컬 원문 텍스트 자산만으로 렌더링한다. 상단 설명은 `프로젝트와 제3자 구성요소의 라이선스 고지입니다.`로 축약하고, 라이선스 원문 캡션은 `로컬 라이선스 원문 · 원문 무수정`으로 표시한다.
- **필수 5대 분류 전체 구성**:
  1. **프로젝트**: `PDA` — `AGPL-3.0`, 네트워크 서비스 운영 시 대응 소스 코드 제공 안내.
  2. **내장 컬러 스킴 (6개 스킴 · 20개 프리셋)**: `Day of Seoul`(MIT, `Copyright (c) Cultr.Camp`, 출처 <https://cultr.camp/day_of_seoul/>), `Catppuccin`(MIT), `Rosé Pine`(MIT), `Flexoki`(MIT), `Kanagawa`(MIT) 요약 카드 + **`Tokyo Night`(Apache-2.0)** 아코디언 펼침 상태(로컬 무수정 원문 일반 텍스트 렌더링, `rel="noopener noreferrer"` 외부 `https` 출처 링크). 사용자 정의 스킴은 `사용자 커스텀 컬러 스킴은 화면 설정에서 별도 표시`로 안내한다.
  3. **번들 캐릭터 자산 (3종)**: `하나카 하루 (Hanaka Haru)`, `iRUKA (이루카)`, `백순덕` — `CC-BY-NC-ND-4.0`, `Copyright fregmented`, 비상업·무변형 준수 안내.
  4. **업스트림 · 벤더 구성요소 (2종)**: `vendor/langcore-live2d-studio`(`e49a900`), `banana-live2d-player`(`v0.8.0`) — `AGPL-3.0-only`, `ASSET_MANIFEST` 기준 제외 자산 안내.
  5. **웹 · 서버 런타임 라이브러리**: 프로덕션 의존성(`전체`/`웹`/`서버` 필터, 개발 전용·테스트 합성 자산 제외) 2열 그리드.
- **탐색 및 보안**: 상단 `‹ 돌아가기`(`/login` 또는 `/settings` 복귀), 실시간 로컬 검색 입력(`이름 · 라이선스 검색...`)과 분류 점프 필을 제공한다. 모든 메타데이터와 원문은 HTML 해석 없이 일반 텍스트로 렌더링한다.

---

## 2. 단일 폼팩터 반응형 적응 계약

이 4개 화면은 앱 메인(`/app`)·설정(`/settings`)과 달리 좌측 사이드바나 하단 탭바를 사용하지 않는 **독립 중앙 정렬 셸**로 설계하므로, 폼팩터별 별도 화면을 두지 않고 하나의 반응형 레이아웃으로 Desktop(`1440px`) · Fold(`1024px`) · Mobile(`390px`) 전 구간을 수용한다.

| 라우트 | 컨테이너 최대 폭 (`max-width`) | `≥ 768px` (Desktop · Fold) | `< 640px` (Mobile PWA) |
|---|---|---|---|
| **`/setup`** (Step 1 · 2) | `680px` | Origin/Timezone 2열, PG Host+Port(2열) · DB/User/PW(3열), Redis 4열, 하단 액션 좌우 배치 | 모든 입력 필드 1열 수직 스택, 스텝퍼 텍스트 축약/줄바꿈, 하단 버튼 전체 폭 스택(`gap: 8px`) |
| **`/login`** | `460px` | 중앙 정렬 단일 카드(`pad: 24px`, `Elevation.Panel`), 하단 `/recover` · 복귀 경로 좌우 배치 | 좌우 여백 `16px` (`width: calc(100% - 32px)`), 카드 내부 패딩 `20px`, 터치 타깃 최소 높이 `44px` |
| **`/recover`** | `460px` | 중앙 정렬 단일 카드(`pad: 22px 24px`), 2단계 스텝 바 가로 배치 | 좌우 여백 `16px`, 2단계 스텝 바 수직 또는 축약 표시, 터치 타깃 최소 높이 `44px` |
| **`/licenses`** | `920px` (TopBar 내부 동일) | 내장 컬러 스킴·런타임 라이브러리 2열, 번들 자산/벤더 2열 동일 높이 정렬 | TopBar 메타 배지 2행 정리, 검색창 전체 폭, 카테고리 필 가로 스크롤 또는 줄바꿈, 모든 카드 그리드 1열 스택 |

---

## 3. 비동기 · 오류 · 보안 상태 계약 (`IA.md §6`, `SECURITY.md`)

| 화면 | 필수 처리 상태 | UI 표현 원칙 (색상 단독 전달 금지) |
|---|---|---|
| **`/setup`** | `initial_mode`(YAML 없음), `testing`(검증 중), `validation_error`(필드별 `aria-invalid` + 원인), `restarting`(YAML 저장 후 자동 재기동 대기), `passkey_pending`(UV 대기), `provider_test_failed`(기존 YAML 보존 + 재시도), `completed`(`/setup` 잠금 및 `/login` 이동) | 단계별 아이콘(`✓`/`▲`/`!`) + 텍스트 원인 + 명시적 재시도 버튼. 비밀값은 `Write-only`로 저장 후 재표시 금지. |
| **`/login`** | `idle`, `passkey_prompting`, `oidc_redirecting`, `oidc_callback_error`(서명/state/nonce/만료/미연결 계정 거부), `idp_unavailable`(Passkey/복구 폴백 안내), `auth_disabled_warning`(명시적 서버 `disabled` 설정 시 상단 경고 배너 유지) | OIDC 오류 시에도 일반화된 안전한 오류 문구 표시(토큰·내부 예외 미노출). `Enforce` / `Disabled` 모드를 도트+텍스트 배지로 명시. |
| **`/recover`** | `idle`, `submitting`, `invalid_or_used_code`(오류), `rate_limited`(대기 안내), `passkey_enrollment`(UV 필수 2단계 전환), `completed` | 시도 제한 시 카운트다운/대기 안내 표시. 복구 코드 입력은 자동완성 비활성(`autocomplete="off"`). |
| **`/licenses`** | `loaded`(로컬 정적 번들 즉시 렌더), `filtered_empty`(검색 결과 없음 + 초기화 버튼), `expanded`(개별 라이선스 전문 펼침) | 인증 API 실패·오프라인 상태에서도 오류 없이 정상 표시. 외부 링크는 `https://` 고정 허용 목록 + `target="_blank" rel="noopener noreferrer"`. |

---

## 4. 핵심 ADR · 요구사항 UI 반영 추적표

| 근거 문서 / ID | 설계 결정 및 요구사항 | UI 구체화 요소 |
|---|---|---|
| **`ADR-026` · `FR-24/25/26`** | 최초 기동 설정 `/setup` 일원화, PG/Redis 개별 필드(DSN 금지), 검색 가능 Timezone, STDOUT Setup Token(파일 미저장), 1단계 YAML 저장·자동 재기동, 2단계 Passkey + 활성 Provider 테스트 통과 후 최종 YAML 저장, `.env` 미사용 | `setup-step1.png`, `setup-step2.png` — 2단계 스텝퍼, STDOUT 토큰 입력, 개별 DB/Redis 필드, 검색 가능 Timezone, 저장 연결 재사용 토글, Provider 테스트 통과 체크리스트 |
| **`ADR-006` (2026-12-25) · `FR-12/26/27`** | Passkey 로그인 `userVerification: discouraged`(UP-only), 등록·복구 재등록 `userVerification: required`, 복수 OIDC RP(PKCE S256, 사전 연결만, 자동 생성 금지), 일회성 복구 코드·시도 제한·세션 폐기 | `login.png`, `recover.png`, `setup-step2.png` — 터치 확인 로그인 안내, 등록 시 `UV 필수` 명시, 사전 연결 OIDC 목록 및 폴백 배너, 기존 세션 일괄 종료 체크박스 |
| **`ADR-028` · `FR-13.19~13.25`** | 인증 불필요 정적 `/licenses`, `/login` 및 `/settings` 진입 링크, 단일 정적 매니페스트 + 로컬 무수정 원문, 5대 분류(AGPL-3.0, 내장 스킴 6/20(Day of Seoul MIT·Copyright (c) Cultr.Camp 포함)·Tokyo Night Apache-2.0, 번들 자산 3종 `fregmented`, 업스트림 2종, 런타임 라이브러리), 외부 요청 금지 | `licenses.png`, `login.png` — 상단 `인증 불필요 · 정적 페이지` 배지, 매니페스트 버전·기준일, 5대 분류 카드, Tokyo Night 원문 펼침 뷰어, `/login` 하단 진입 링크 |
| **`ADR-027` · `COLOR_SCHEME.md`** | 15개 필수 + 26개 파생 의미론적 디자인 토큰만 소비, 인증 카드 `--color-border-strong`, WCAG 2.2 AA 대비(본문 4.5:1 · 비텍스트 3:1), 색상 단독 상태 전달 금지, 키보드·모션 감소 지원 | 전 5종 시안 — Penpot `Semantic Colors/Dark` 매핑(`bg`/`base`/`surface`/`surface-2`/`border`/`border-strong`/`primary`/`danger`/`warning`/`success`/`info`), 아이콘+텍스트 상태 배지·콜아웃 |
| **`ADR-017`** | 사용자 직접 설정·등록·테스트 시 별도 심사 대기 없음(인증·검증·테스트 통과 조건만 유지) | `setup-step1.png`, `setup-step2.png` — 연결 검증/Provider 테스트 통과 시 즉시 저장·완료 |

---

## 5. Penpot 디자인 토큰 ↔ CSS 의미론적 토큰 매핑 (`ADR-027`)

| 역할 | Penpot 토큰 (`PDA` Dark 기준값) | CSS 의미론적 토큰 (`ADR-027`) |
|---|---|---|
| 최외곽 캔버스 | `color.bg.canvas` (`#0D1017`) | `--color-bg` |
| 상단 바 / 패널 카드 | `color.bg.sidebar` (`#11141D`) / `color.bg.panel` (`#141822`) | `--color-base` |
| 내부 서브카드 | `color.bg.card` (`#191E2B`) | `--color-surface` |
| 보조 버튼 / 배지 표면 | `color.bg.card-elevated` (`#1E2433`) | `--color-surface-2` |
| 입력창 / 코드·원문 박스 | `color.bg.code` (`#10141E`) | `--color-input-bg` / `--color-surface` |
| 기본 / 강조(인증 카드) 테두리 | `color.border.subtle` (`#242B3D`) / `color.border.strong` (`#323B52`) | `--color-border` / `--color-border-strong` |
| 본문 / 보조 / 미세 텍스트 | `color.text.primary` (`#F1F5F9`) / `secondary` (`#94A3B8`) / `muted` (`#64748B`) | `--color-text` / `--color-text-muted` / `--color-text-subtle` |
| 주요 강조 / 위 전경 | `color.bg.accent` (`#5E81F4`) / `color.text.on-accent` (`#FFFFFF`) | `--color-primary` / `--color-on-primary` |
| 상태 (정상/경고/오류/정보) | `status.ok` (`#34D399`), `warn` (`#F59E0B`), `danger` (`#F87171`), `info` (`#60A5FA`) + 각 `*-subtle` 배경 | `--color-success*`, `--color-warning*`, `--color-danger*`, `--color-info*` |
| 타이포그래피 | `Pretendard` (400/500/700), `D2Coding` (400: URL·호스트·포트·토큰·복구코드·SPDX·원문) | 시스템/로컬 번들 폰트 (외부 폰트 요청 없음) |

---

## 5.1 2026-12-26 수정 사항

- `/login`에 Passkey 터치 확인(UP-only) 안내와 사전 연결 계정·공개 회원가입 불가 안내를 추가했다.
- `/licenses`의 `커스텀 스킴` 표기를 `커스텀 컬러 스킴`으로 통일하고, 구현·정책 설명 문구를 최소 UI 기준으로 축약했다.
- 상세 수정 내역은 [design-review-2026-12-26.md](design-review-2026-12-26.md)를 따른다.

## 5.2 인증 아키텍처 변경(2026-12-26 제안)의 화면 영향

- 로그인(`/login`)의 Passkey UP-only 정책은 [ADR-006](../../adrs/ADR-006.md)에 따라 유지한다. 로그인 직후 세션은 디바이스 바인딩이 없는 제한 세션이며, 신규 디바이스 신뢰 등록은 WebAuthn UV와 디바이스 키 등록을 거치는 별도 단계다.
- 디바이스 등록·이름 변경·신뢰 상태·보증 수준·폐기는 `보안 · 인증` 설정 화면에 표시하고, 민감 작업은 최근 WebAuthn UV Step-up 뒤 수행한다. 전체 흐름은 [인증 아키텍처 재설계](auth-architecture.md)와 [IA](../../IA.md)를 따른다.
- 이 절은 설계 제안이며 화면 구현 완료를 뜻하지 않는다.

## 6. 보안 · 개인정보 보호 검증

- 시안에 사용된 모든 도메인(`https://assistant.example.test`, `https://id.example.test`, `https://sso.example.test`, `https://llm.internal.example/v1`), 호스트(`127.0.0.1`), 계정(`owner`), 복구 코드(`A7K9-M2P4-Q8R1-V5X3`), 기기명(`owner-desktop`, `보조 노트북`)은 합성 예시이며 실제 개인정보·자격증명·로컬 경로를 포함하지 않는다.
- `/licenses`의 컬러 스킴·번들 캐릭터 자산·업스트림 구성요소 출처와 저작권 고지는 `docs/COLOR_SCHEME.md`, `vendor/ASSET_MANIFEST.md`, 루트 `LICENSE`의 공식 고지 데이터와 일치한다.
