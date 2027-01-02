# 컬러 스킴과 의미론적 디자인 토큰

기준일: 2026-12-25 (KST), 구현 동기화: 2027-01-02 (KST). 이 문서는 [ADR-027](adrs/ADR-027.md)의 기술 설계와 `#125`–`#139` 구현 결과를 설명한다. 현재 구현 조사 결과, 토큰 인벤토리, 목표 계약, 마이그레이션, 내장 컬러 스킴, 접근성, UI, 테스트 전략을 담는다. §1은 v1 기준선과 구현 동기화된 현행 차이를 설명한다.

## 1. 현행 구현 분석

### 1.1 컬러 스킴 데이터 모델과 저장

- 타입과 상수는 `apps/web/src/appearance.ts`에 있다. `PALETTE_COLOR_KEYS`는 Catppuccin 26색 키(`rosewater`부터 `crust`까지)를 정의하고, `ColorSkin`은 `id`, `scheme`, `palette`, `brightness`, `colors`, `builtin`을 가진다.
- 내장 컬러 스킴은 6개 스킴 20개 외부 프리셋(`Day of Seoul` 4종: `Dawn`(dark), `Daylight`(light), `Sunset`(light), `Midnight`(dark); `Catppuccin` 4종: `Latte`, `Frappé`, `Macchiato`, `Mocha`; `Rosé Pine` 3종: `Dawn`, `Main`, `Moon`; `Flexoki` 2종: `Light`, `Dark`; `Tokyo Night` 4종: `Day`, `Night`, `Storm`, `Moon`; `Kanagawa` 3종: `Lotus`, `Wave`, `Dragon`)과 Penpot `PDA` 디자인 토큰을 옮긴 프로젝트 자체 정의 `Affection/Dark`다. `Day of Seoul` 4종이 내장 목록 최상단에 온다. 내장 목록은 `ALL_BUILTIN_SKINS`(v2 프리셋 20개 + `Affection/Dark`)로 제공한다. v1 `BUILTIN_SKINS`(Catppuccin 4종 + `Affection/Dark`, 26색 팔레트)는 레거시 호환을 위해 그대로 export한다. 기본 컬러 스킴은 `Catppuccin/Latte`다(2026-12-26 사용자 결정).
- 식별자는 `{SCHEME_NAME}/{PALETTE_NAME}` 형식이다. 예약 스킴 이름은 `ALL_BUILTIN_SKINS`에서 동적으로 파생한 `RESERVED_SCHEME_NAMES` 7개(`Day of Seoul`, `Catppuccin`, `Rosé Pine`, `Flexoki`, `Tokyo Night`, `Kanagawa`, `Affection`)다. 이름은 앞뒤 공백을 제거하고 `/`를 허용하지 않으며 최대 32자다.
- 색 값은 `normalizeHexColor`가 `#rrggbb` 또는 `rrggbb`를 소문자 `#rrggbb`로 정규화한다. 6자리 16진수만 허용하며 알파 채널은 저장할 수 없다.
- v2 사용자 정의 컬러 스킴은 `parseThemeDefinition`과 `validateThemeEditorInput`이 스킴·팔레트 이름, 밝기(`light`/`dark`), 필수 15토큰, 파생 25개 오버라이드, 중복 ID를 검증한다. `withCustomTheme`, `withoutCustomTheme`이 추가·수정·삭제를 처리하고, 활성 컬러 스킴을 삭제하면 기본 컬러 스킴으로 돌아간다. v1 `validateCustomSkin`, `withCustomSkin`, `withoutCustomSkin`은 레거시 호환용으로 유지한다.
- 저장 레코드는 `localStorage`의 `pda:appearance` 키에 `version: 2`, `layout`, `skin`, `customSkins`로 보관한다. 시작 시 `migrateStoredAppearanceToV2`가 v1 레코드를 v2로 변환하고 원본 v1 JSON을 `pda:appearance:v1-backup`에 보관한다. `parseAppearanceRecordV2`는 손상된 레코드, 알 수 없는 레이아웃·컬러 스킴을 기본값으로 폴백하고 유효한 사용자 컬러 스킴은 보존한다. 저장소 접근이 실패하면 메모리 상태로 동작한다.
- 같은 기기의 다른 탭에는 `pda:appearance` 사용자 정의 이벤트와 `storage` 이벤트로 변경을 전파한다. 현재 구현은 기기 로컬 `localStorage` 저장이며 서버 API, DB, 기기 간 동기화, 파일 가져오기·내보내기 UI는 없다. 목표 계약에서는 레이아웃 팩과 컬러 스킴을 서버 전역으로 저장·동기화한다(ADR-018, FR-13.15). 서버 전역 동기화는 백엔드 API 구현 전까지 미구현 상태다.
- 컬러 스킴 적용은 `useAppearance.ts`의 `applyAppearanceToRoot`가 `document.documentElement`에 `data-layout`, `style.colorScheme`, `resolvedThemeCssVariables` 결과(41개 토큰)를 CSS 사용자 속성으로 설정하고 `meta[name="theme-color"]`를 해석된 `bg` 값으로 갱신한다. `colorSchemeFor`는 `brightness`를 `light`/`dark`로 변환한다.

### 1.2 토큰 인벤토리 (v1 기준선)

v1 `deriveColorTokens`는 Catppuccin 26색에서 32개 `--color-*` 사용자 속성을 계산했다. 현행 v2 구현은 `resolveThemeTokens`가 필수 15개 + 파생 26개(파생 색상 25개 + 합성 `stage-bg` 1개) = 41개 `--color-*` 사용자 속성을 계산하고, `style.css`의 `:root`에는 같은 41개의 기본값(`Catppuccin/Latte` 값)이 선언되어 있다. v1 별칭(`--green`, `--muted`, `--line`, `--stage-bg`, `--panel`)은 제거되었다.

| Token | Role | Definition | Consumers | Dependencies | Derivation | Migration |
| --- | --- | --- | --- | --- | --- | --- |
| `--color-bg` | 최외곽 배경 | `style.css` `:root`; `appearance.ts` `deriveColorTokens` | `:root` 배경 | `crust` | 직접 매핑 | 유지, 필수 `bg` |
| `--color-base` | 기본 패널·캔버스 표면 | 같음 | 앱 셸, 내비, Companion, 입력, 인증 카드, 모달, 이력 카드, PWA 드로어, 활성 점 | `base` | 직접 매핑 | 유지, 필수 `base` |
| `--color-surface` | 카드·내비·모달 표면 | 같음 | 버튼, 내비, 배너, 캐릭터 카드, 정책 배너, 프로바이더 카드, 슬롯 패널, 이력 필터·사용자 메시지, 음성 도크 | `mantle` | 직접 매핑 | 유지, 필수 `surface` |
| `--color-surface-2` | 입력·보조 표면 | 같음 | 배지, 음성 출력 비활성, 음소거, 캐릭터 썸네일 | `surface0` | 직접 매핑 | 유지, 필수 `surface-2` |
| `--color-border` | 기본 테두리 | 같음 | 버튼, 내비, 입력, 프로바이더 폼, 이력 입력, 음성 출력 | `surface1` | 직접 매핑 | 유지, 필수 `border` |
| `--color-border-strong` | 강한 테두리 | 같음 | 인증 카드 | `surface2` | 직접 매핑 | 유지, 필수 `border-strong` |
| `--color-text` | 본문 텍스트 | 같음 | 앱 전반, 입력, 카드, 모달, 배지, 이력, 음성, 지식 | `text` | 직접 매핑 | 유지, 필수 `text` |
| `--color-text-muted` | 보조 텍스트 | 같음 | 연결 상태, 라벨, 메타, 설명, 빈 상태 | `subtext1` | 직접 매핑 | 유지, 필수 `text-muted` |
| `--color-primary` | 주요 강조색 | 같음 | 건너뛰기 링크, 활성 내비, 선택 칩, 전송 버튼, 주요 배지, 이력 제출 | `mauve` | 직접 매핑 | 유지, 필수 `primary` |
| `--color-on-primary` | 주요 강조 위 텍스트 | 같음 | 건너뛰기 링크, 활성 내비, 선택 칩, 전송 버튼, 주요 배지, 이력 제출 | `base` | 직접 매핑 | 유지, 필수 `on-primary` |
| `--color-primary-soft` | 주요 강조의 약한 배경 | 같음 | 선언만 있고 직접 소비처 없음 | `mauve`, `base` | `mix(mauve, base, 0.18)` | 유지, 파생 `primary-soft` |
| `--color-focus` | 포커스 표시 | 같음 | `:focus-visible` | `blue` | 직접 매핑 | 유지, 필수 `focus` |
| `--color-danger` | 위험·오류 | 같음 | 오류 입력 테두리, 오류 텍스트, 아바타 오류, 알림, 이력 실패, 상태 박스, 음성 녹음, 지식 경고 | `red` | 직접 매핑 | 유지, 필수 `danger` |
| `--color-danger-bg` | 오류 배경 | 같음 | 아바타 오류 코드, 알림, 이력 실패 배지, 오류·거부 상태 박스, 음성 활성 | `red`, `base` | `mix(red, base, 0.16)` | 유지, 파생 `danger-bg` |
| `--color-danger-border` | 오류 테두리 | 같음 | 오류·거부 상태 박스 | `red`, `base` | `mix(red, base, 0.45)` | 유지, 파생 `danger-border` |
| `--color-warning` | 경고 | 같음 | 연결 상태 점, 음성 음소거 상태 | `yellow` | 직접 매핑 | 유지, 필수 `warning` |
| `--color-warning-bg` | 경고 배경 | 같음 | 대비 경고, 저하 배너, 인증 경고, 취소 배지, 음소거 상태 | `yellow`, `base` | `mix(yellow, base, 0.22)` | 유지, 파생 `warning-bg` |
| `--color-warning-border` | 경고 테두리 | 같음 | 대비 경고 | `yellow`, `base` | `mix(yellow, base, 0.5)` | 유지, 파생 `warning-border` |
| `--color-success` | 성공·긍정 | 같음 | 연결 상태 점, 음성 출력 활성, 활성 캐릭터 점 | `green` | 직접 매핑 | 유지, 필수 `success` |
| `--color-success-bg` | 성공 배경 | 같음 | 프로바이더 알림, 이력 실행·대기 배지, PWA 업데이트 박스 | `green`, `base` | `mix(green, base, 0.18)` | 유지, 파생 `success-bg` |
| `--color-info` | 정보 | 같음 | 선언만 있고 직접 소비처 없음 | `blue` | 직접 매핑 | 유지, 필수 `info` |
| `--color-info-bg` | 정보 배경 | 같음 | 임시 대화 바, 임시 배지 | `blue`, `base` | `mix(blue, base, 0.16)` | 유지, 파생 `info-bg` |
| `--color-info-border` | 정보 테두리 | 같음 | 임시 대화 바 | `blue`, `base` | `mix(blue, base, 0.45)` | 유지, 파생 `info-border` |
| `--color-stage-bg` | 아바타 스테이지 배경 | 같음 | `.avatar-pane` | `base`, `surface0`, `mantle` | `radial-gradient(circle at 50% 24%, mix(base, surface0, 0.85) 0%, mantle 100%)` | 유지, 합성 파생 `stage-bg` |
| `--color-overlay-bg` | 오버레이 표면 | 같음 | 아바타 오버레이, 설정 오버레이 | `base` | `rgba(base, 0.92)` | 유지, 파생 `overlay-bg` |
| `--color-backdrop` | 모달·드로어 뒤 배경 | 같음 | 프로바이더 모달, PWA 드로어 | `crust` | `rgba(crust, 0.5)` | 유지, 파생 `backdrop` |
| `--color-shadow` | 그림자 | 같음 | 음성 피드백, 활성 캐릭터 점 | `crust` | `rgba(crust, 0.35)` | 유지, 파생 `shadow` |
| `--color-text-shadow` | 텍스트 그림자 | 같음 | 캡션, 빈 상태 제목 | `base` | `rgba(base, 0.85)` | 유지, 파생 `text-shadow` |
| `--color-input-bg` | 입력 배경 | 같음 | `.compose-row textarea` | `base` | `rgba(base, 0.55)` | 유지, 파생 `input-bg` |
| `--color-input-border` | 입력 테두리 | 같음 | `.compose-row textarea` | `overlay0` | `rgba(overlay0, 0.6)` | 유지, 파생 `input-border`; 레거시 오버라이드 필요 |
| `--color-scrim` | 스크림 시작 | 같음 | 캐릭터 썸네일 오버레이 | `crust` | `rgba(crust, 0.72)` | 유지, 파생 `scrim` |
| `--color-scrim-end` | 스크림 그라디언트 끝 | 같음 | 캐릭터 썸네일 오버레이 | `crust` | `rgba(crust, 0)` | 유지, 파생 `scrim-end` |

v1 별칭과 미선언 사용자 속성은 다음과 같다.

| Token | Role | Definition | Consumers | Dependencies | Derivation | Migration |
| --- | --- | --- | --- | --- | --- | --- |
| `--green` | 주요 강조 별칭 | `style.css` `:root` | 버튼, 내비 항목, PWA 피드백, 캐릭터 카드 hover | `--color-primary` | 별칭 | 제거, `--color-primary`로 치환 |
| `--muted` | 보조 텍스트 별칭 | 같음 | 연결 상태, 라벨, 메타, 설명, 빈 상태 등 다수 | `--color-text-muted` | 별칭 | 제거, `--color-text-muted`로 치환 |
| `--line` | 테두리 별칭 | 같음 | 레이아웃, 내비, 카드, 폼, 모달, 목록 등 다수 | `--color-border` | 별칭 | 제거, `--color-border`로 치환 |
| `--stage-bg` | 스테이지 배경 별칭 | 같음 | `.avatar-pane` | `--color-stage-bg` | 별칭 | 제거, `--color-stage-bg`로 치환 |
| `--panel` | 선언되지 않은 폴백 | 없음 | 음성 도크 버튼, 음성 피드백 | 없음 | `var(--panel, var(--color-surface))` | 제거, `--color-surface` 사용 |

### 1.3 하드코딩과 구조적 결함

- `style.css`의 `:root` 기본값은 `Catppuccin/Latte`의 해석된 41개 토큰 값이다. 토큰 적용 전 초기 표시용이며, 스킴 팔레트 키를 직접 포함하지 않는다.
- `AppearanceSettings.tsx`의 `SkinOptionContent`는 `skinSwatchColors(skin)`로 해석된 `base`, `text`, `primary` 토큰을 스와치에 사용한다. 컴포넌트가 특정 스킴 색상 키에 의존하지 않는다.
- v1 `appearance.ts`의 `contrastWarnings`는 `text`/`base`, `subtext1`/`base`, `text`/`mantle`, `text`/`surface0`, `mauve`/`base`, `base`/`mauve`, `blue`/`base` 7개 조합만 검사했다. 현행 `themeContrastChecks`는 `CONTRAST_CHECK_DEFINITIONS` 41개 검사(필수 40 + 참고 1)를 sRGB 알파 합성(`compositeColorOver`) 결과로 계산하고, `themeContrastWarnings`는 필수 검사 실패만 경고로 노출한다.
- `index.html`의 `<meta name="theme-color" content="#dce0e8">`는 기본 `Catppuccin/Latte` 해석 `bg` 값과 일치하며 `applyAppearanceToRoot`가 활성 스킴의 해석된 `bg` 값으로 런타임 갱신한다. `public/manifest.webmanifest`의 `background_color` `#0e0d18`·`theme_color` `#161425`와 `public/icons/icon.svg`의 색은 컬러 스킴과 연동되지 않는 정적 값이다.
- `public/models/*/pack.json`의 `accent` 값은 캐릭터 모델 자산 메타데이터이며 UI 컬러 스킴과 별개다. 이번 전환 범위에서 제외한다.
- v1에서는 선언만 있고 소비처가 없는 토큰이 `--color-primary-soft`, `--color-info`였고 `--color-success-border`, `--color-on-*` 상태 전경, `--color-text-subtle`, `--color-text-disabled`, `--color-primary-hover`, `--color-primary-active`, `--color-secondary`가 없었다. 현행 v2 토큰 인벤토리(§3.1)에는 `secondary`를 제외한 41개 토큰이 모두 포함된다.

## 2. 목표 아키텍처

```mermaid
flowchart LR
  RP["Reference Palette<br/>스킴 원본 색상"] --> TD["Theme Definition v2"]
  TD --> TR["Token Resolver"]
  TR --> RT["Resolved Theme<br/>41개 토큰"]
  RT --> CL["Component Layer"]
  V1["Legacy v1 레코드"] --> LA["Legacy Adapter"] --> TD
  BP["내장 프리셋 20개"] --> TD
```

- **Reference Palette**는 내장 프리셋을 만들 때만 쓰는 원본 색상 데이터다. 런타임 컬러 스킴 계약의 필수 요소가 아니며 저장 레코드에 포함하지 않는다.
- **Theme Definition**은 컬러 스킴 제작자가 작성하는 v2 계약이다. 필수 의미론적 토큰, 선택적 파생 토큰 오버라이드, 밝기 구분, 출처·라이선스 메타데이터를 담는다.
- **Token Resolver**는 입력 검증, 오버라이드 적용, 파생 계산을 결정론적으로 수행하고 완전한 토큰 집합을 만든다.
- **Resolved Theme**는 렌더링에 필요한 41개 토큰이다. 컴포넌트는 이 토큰만 소비한다.
- **Component Layer**는 특정 컬러 스킴의 색상 이름, 팔레트 구조, 컬러 스킴 ID를 참조하지 않는다.

## 3. 의미론적 토큰 명세

### 3.1 토큰 목록

필수 토큰 15개다.

| 토큰 | CSS 사용자 속성 | 역할 | 소비 예 |
| --- | --- | --- | --- |
| `bg` | `--color-bg` | 최외곽 배경 | `:root`, 페이지 바탕 |
| `base` | `--color-base` | 기본 캔버스·패널 표면 | 앱 셸, 카드, 모달, 입력 |
| `surface` | `--color-surface` | 카드·내비·모달 표면 | 버튼, 내비, 카드, 드로어 |
| `surface-2` | `--color-surface-2` | 입력·보조 표면 | 배지, 비활성 음성, 썸네일 |
| `text` | `--color-text` | 본문 텍스트 | 전 화면 본문 |
| `text-muted` | `--color-text-muted` | 보조 텍스트 | 라벨, 메타, 설명 |
| `on-primary` | `--color-on-primary` | 주요 강조 위 전경 | 주요 버튼, 활성 내비, 선택 칩 |
| `primary` | `--color-primary` | 주요 강조색 | 주요 버튼, 활성 상태, 링크 |
| `focus` | `--color-focus` | 포커스 표시 | `:focus-visible`, 포커스 링 |
| `danger` | `--color-danger` | 위험·오류 | 오류 텍스트, 실패 상태 |
| `warning` | `--color-warning` | 경고 | 경고 텍스트, 경고 상태 |
| `success` | `--color-success` | 성공·긍정 | 연결 상태, 활성 표시 |
| `info` | `--color-info` | 정보 | 정보 상태, 임시 대화 |
| `border` | `--color-border` | 기본 테두리 | 카드, 입력, 구분선 |
| `border-strong` | `--color-border-strong` | 강한 테두리 | 인증 카드, 강조 경계 |

파생 토큰 26개다. `stage-bg`를 제외한 25개는 색상 토큰이며 오버라이드할 수 있다.

| 토큰 | CSS 사용자 속성 | 역할 | 계산식 |
| --- | --- | --- | --- |
| `text-subtle` | `--color-text-subtle` | 3차 텍스트·힌트 | `mix(text-muted, base, 0.72)` |
| `text-disabled` | `--color-text-disabled` | 비활성 텍스트 | `mix(text-muted, base, 0.45)` |
| `primary-hover` | `--color-primary-hover` | 주요 강조 hover | `mix(primary, text, 0.12)` |
| `primary-active` | `--color-primary-active` | 주요 강조 active | `mix(primary, text, 0.24)` |
| `primary-soft` | `--color-primary-soft` | 주요 강조 약한 배경 | `mix(primary, base, 0.18)` |
| `danger-bg` | `--color-danger-bg` | 오류 배경 | `mix(danger, base, 0.16)` |
| `danger-border` | `--color-danger-border` | 오류 테두리 | `mix(danger, base, 0.45)` |
| `on-danger` | `--color-on-danger` | 채워진 오류 위 전경 | `pickContrast(danger, [base, text, bg])` |
| `warning-bg` | `--color-warning-bg` | 경고 배경 | `mix(warning, base, 0.22)` |
| `warning-border` | `--color-warning-border` | 경고 테두리 | `mix(warning, base, 0.50)` |
| `on-warning` | `--color-on-warning` | 채워진 경고 위 전경 | `pickContrast(warning, [base, text, bg])` |
| `success-bg` | `--color-success-bg` | 성공 배경 | `mix(success, base, 0.18)` |
| `success-border` | `--color-success-border` | 성공 테두리 | `mix(success, base, 0.45)` |
| `on-success` | `--color-on-success` | 채워진 성공 위 전경 | `pickContrast(success, [base, text, bg])` |
| `info-bg` | `--color-info-bg` | 정보 배경 | `mix(info, base, 0.16)` |
| `info-border` | `--color-info-border` | 정보 테두리 | `mix(info, base, 0.45)` |
| `on-info` | `--color-on-info` | 채워진 정보 위 전경 | `pickContrast(info, [base, text, bg])` |
| `input-bg` | `--color-input-bg` | 입력 배경 | `alpha(base, 0.55)` |
| `input-border` | `--color-input-border` | 입력 테두리 | `alpha(mix(border-strong, text-muted, 0.50), 0.60)` |
| `overlay-bg` | `--color-overlay-bg` | 오버레이 표면 | `alpha(base, 0.92)` |
| `backdrop` | `--color-backdrop` | 모달·드로어 뒤 배경 | `alpha(bg, 0.50)` |
| `scrim` | `--color-scrim` | 스크림 시작 | `alpha(bg, 0.72)` |
| `scrim-end` | `--color-scrim-end` | 스크림 그라디언트 끝 | `alpha(scrim, 0)` |
| `shadow` | `--color-shadow` | 그림자 | `alpha(bg, 0.35)` |
| `text-shadow` | `--color-text-shadow` | 텍스트 그림자 | `alpha(base, 0.85)` |
| `stage-bg` | `--color-stage-bg` | 아바타 스테이지 배경(합성) | `radial-gradient(circle at 50% 24%, mix(base, surface-2, 0.85) 0%, surface 100%)` |

`secondary`는 후보에서 제외한다. 현재 소비처가 없고, 주요 강조·포커스·정보·상태 색상으로 이미 표현 역할이 나뉘어 있다. 필요해지면 별도 결정으로 추가한다.

### 3.2 계산 규칙

- `mix(a, b, weightA)`는 sRGB 채널을 `a * weightA + b * (1 - weightA)`로 보간하고 채널별 반올림해 `#rrggbb`를 만든다. 가중치는 0~1로 제한한다. 이 규칙은 현행 `mixColors`와 같다.
- `alpha(color, alpha)`는 RGB를 유지하고 알파를 적용한 CSS 색을 만든다. 계산 결과는 `rgba(r, g, b, a)`로 출력할 수 있고, 스키마 오버라이드 입력은 `#rrggbbaa`를 정규화해 같은 색으로 해석한다.
- `pickContrast(background, candidates)`는 후보 중 `contrastRatio(후보, background)`가 가장 큰 값을 고른다. 동점이면 후보 순서 `base`, `text`, `bg`를 따른다. 대비 계산은 WCAG 2.2 상대 휘도 공식을 사용한다.
- 필수 토큰의 `bg`와 `base`는 불투명 `#RRGGBB`만 허용한다. 나머지 필수 토큰과 오버라이드는 `#RRGGBB` 또는 `#RRGGBBAA`를 허용한다.
- 해석 순서는 다음과 같다.
  1. 필수 토큰 15개를 검증·정규화한다.
  2. 의존성이 없는 파생 토큰을 계산하거나 오버라이드 값으로 대체한다.
  3. `scrim-end`처럼 다른 파생 토큰에 의존하는 토큰을 계산한다.
  4. 합성 토큰 `stage-bg`를 해석된 `base`, `surface-2`, `surface`로 계산한다.
- 오버라이드는 파생 토큰에만 허용한다. 필수 토큰과 같은 이름의 오버라이드, 알 수 없는 토큰 키, `stage-bg` 오버라이드는 검증 오류다.
- 의존 그래프는 정적이며 순환하지 않는다. 오버라이드는 값만 바꾸고 의존 관계를 바꾸지 않는다. 해석기는 순환 참조를 방지하기 위해 고정 순서로 계산하고, 그래프에 없는 키가 참조되면 오류를 낸다.
- 같은 입력은 항상 같은 Resolved Theme를 만든다. 계산에는 시간·난수·환경 값·외부 API를 사용하지 않는다.
- v2 파생 계산은 sRGB 보간을 사용한다. OKLCH/OKLab은 지각적으로 균일한 혼합을 제공하지만, v2에서는 기존 Catppuccin 파생 결과를 정확히 보존하고 런타임 의존성과 색 공간 변환 코드를 늘리지 않기 위해 채택하지 않는다. 새 프리셋 작성과 대비 분석에서는 OKLCH 값을 참고할 수 있다.

## 4. 컬러 스킴 스키마와 데이터 계약

### 4.1 Theme Definition v2

```json
{
  "schemaVersion": 2,
  "id": "Example/Dark",
  "scheme": "Example",
  "palette": "Dark",
  "displayName": "Example Dark",
  "brightness": "dark",
  "tokens": {
    "bg": "#101014",
    "base": "#16161d",
    "surface": "#1e1e28",
    "surface-2": "#282836",
    "text": "#e6e6f0",
    "text-muted": "#b0b0c4",
    "on-primary": "#16161d",
    "primary": "#a78bfa",
    "focus": "#7aa2f7",
    "danger": "#f7768e",
    "warning": "#e0af68",
    "success": "#9ece6a",
    "info": "#7dcfff",
    "border": "#3a3a4d",
    "border-strong": "#4a4a63"
  },
  "overrides": {
    "input-border": "#4a4a6399"
  },
  "source": {
    "scheme": "Example",
    "reference": "example/palette",
    "license": "MIT",
    "attribution": "Copyright (c) 2026 Example"
  }
}
```

- `schemaVersion`는 2만 허용한다. 값이 없거나 1이면 레거시 레코드로 판별하고 Legacy Adapter를 적용한다. 그 밖의 값은 지원하지 않는 버전으로 거부한다.
- `id`는 `{SCHEME_NAME}/{PALETTE_NAME}` 정규 형식이다. `scheme`, `palette`는 표시·그룹화와 원본 출처 메타데이터다. 스킴 구조를 표현하지 않는다.
- `displayName`은 선택 항목이며 없으면 `id`를 표시 이름으로 쓴다.
- `brightness`는 `light` 또는 `dark`다. 토큰 의미는 밝기에 따라 바뀌지 않는다.
- `tokens`는 필수 토큰 15개를 모두 포함해야 한다. 누락·추가 키·잘못된 색 형식은 오류다.
- `overrides`는 파생 색상 토큰 25개 중 선택한 키만 포함한다. 알 수 없는 키, 필수 토큰 키, `stage-bg` 키는 오류다.
- `source`는 선택 메타데이터다. `scheme`, `reference`, `license`, `attribution`은 일반 텍스트다. URL을 넣지 않는다. 저작자 정보는 사용자가 입력한 경우에만 저장하며 자동으로 추정하거나 채우지 않는다.
- 내장 프리셋의 출처 URL과 라이선스 전문은 코드가 소유하는 정적 고지 목록에 두고, 컬러 스킴 데이터에는 참조 텍스트만 둔다.

### 4.2 검증과 오류 처리

- 이름: 앞뒤 공백 제거, 비어 있지 않음, `/` 불가, 최대 32자. 예약 스킴 이름은 `ALL_BUILTIN_SKINS`에서 동적으로 파생한 `RESERVED_SCHEME_NAMES` 7개(`Day of Seoul`, `Catppuccin`, `Rosé Pine`, `Flexoki`, `Tokyo Night`, `Kanagawa`, `Affection`)이며 사용자 정의 컬러 스킴에서 사용할 수 없다. 사용자 정의 컬러 스킴끼리 같은 ID는 중복 오류다.
- 색: `#RRGGBB` 또는 `#RRGGBBAA`만 허용한다. 입력 시 `#` 생략과 대소문자를 정규화한다. 6자리·8자리 외 길이, 색 이름, 함수 표기, CSS 식별자, 공백이 섞인 값은 거부한다.
- 알 수 없는 토큰 키와 지원하지 않는 스키마 버전은 오류다. 알 수 없는 최상위 메타데이터 필드는 읽을 때 무시하고 다시 직렬화하지 않는다. `__proto__`, `constructor`, `prototype` 키는 처리하지 않는다.
- 스키마 오류가 있으면 저장·적용을 거부한다. 접근성 기준 미충족은 경고만 표시하고 저장·선택을 허용한다.
- 저장 레코드는 `version: 2`, `layout`, `skin`, `customSkins`를 가진다. 레이아웃 선택은 `LayoutId`(`affection` 단일, 기본값 `affection`)을 사용하며 알 수 없는 값은 `affection`으로 폴백한다.
- 컬러 스킴 직렬화·역직렬화는 같은 검증기를 사용한다. 왕복 결과는 정규화된 값과 같은 토큰 집합을 유지해야 한다. 파일 가져오기·내보내기 UI는 이번 범위 밖이지만 향후 기능도 같은 검증 계약을 사용한다.
- 적용 실패, 손상된 레코드, 삭제된 활성 컬러 스킴은 기존 정상 컬러 스킴 또는 기본 컬러 스킴(`Catppuccin/Latte`)으로 복구한다. v1→v2 마이그레이션이 실패하면 원본 v1 레코드를 덮어쓰지 않고 기본 컬러 스킴으로 동작한다.

## 5. 기존 컬러 스킴 마이그레이션

### 5.1 Legacy Adapter

`version: 1` 레코드와 26색 Catppuccin 컬러 스킴을 v2 정의로 변환한다.

| 필수 v2 토큰 | 레거시 26색 키 |
| --- | --- |
| `bg` | `crust` |
| `base` | `base` |
| `surface` | `mantle` |
| `surface-2` | `surface0` |
| `text` | `text` |
| `text-muted` | `subtext1` |
| `on-primary` | `base` |
| `primary` | `mauve` |
| `focus` | `blue` |
| `danger` | `red` |
| `warning` | `yellow` |
| `success` | `green` |
| `info` | `blue` |
| `border` | `surface1` |
| `border-strong` | `surface2` |

- 현행 파생식과 v2 파생식이 같으므로 대부분의 파생 토큰은 추가 오버라이드 없이 같은 값이 나온다.
- `input-border`는 레거시에서 `rgba(overlay0, 0.6)`를 사용했다. `overlay0`은 필수 토큰에 없으므로 레거시 변환 시 `input-border`를 명시적 오버라이드로 저장한다.
- 컬러 스킴 ID, `scheme`, `palette`, `brightness`, `displayName`에 해당하는 표시 이름을 유지한다.
- `source`에는 원본 스킴 이름 `Catppuccin`과 라이선스 고지 참조를 기록할 수 있다. 사용자 정의 컬러 스킴에 저작자 정보가 없으면 비워 둔다.
- 내장 Catppuccin 4종도 같은 매핑으로 v2 프리셋을 만든다. 기존 외관과 기본 선택을 유지한다.

### 5.2 마이그레이션 절차와 복구

1. 레코드의 `version`과 컬러 스킴 항목의 `schemaVersion`을 확인한다. v2이면 아무것도 하지 않는다.
2. v1 레코드를 메모리에서 읽어 유효한 컬러 스킴을 변환한다.
3. 변환 결과를 검증한다. 모든 유효 컬러 스킴이 변환되면 v2 레코드를 쓴다. 쓰기 성공 후 원본 v1 JSON을 별도 키 `pda:appearance:v1-backup`에 보관한다.
4. 변환 또는 저장이 실패하면 원본 v1 레코드를 덮어쓰지 않는다. 활성 컬러 스킴이 유효하지 않으면 기본 컬러 스킴으로 복구한다.
5. 마이그레이션은 멱등하다. 다시 실행해도 같은 v2 레코드를 만들고 v1 백업을 중복 생성하지 않는다.

- 원본 v1 백업은 사용자가 기본값 복원 또는 저장소 정리로 지울 때까지 보존한다. 레거시 어댑터는 v1 데이터가 남아 있는 동안 읽기 호환을 유지한다.
- 레거시 스키마 지원 종료는 최소 2개 릴리스 이후 별도 결정으로 정한다.
- 기존 컬러 스킴 데이터 손실이나 의도하지 않은 색상 변경을 막기 위해, 마이그레이션 전후 4종 Catppuccin과 샘플 사용자 컬러 스킴의 32개 기존 토큰 값을 비교한다.

## 6. 내장 컬러 스킴 확장

### 6.1 지원 대상

| 컬러 스킴 | 지원 변형 | 개수 | 공식 출처 | 라이선스·고지 |
| --- | --- | --- | --- | --- |
| Day of Seoul | Dawn, Daylight, Sunset, Midnight | 4 | <https://cultr.camp/day_of_seoul/>, <https://github.com/CultrCamp/day_of_seoul> | MIT, Copyright (c) Cultr.Camp |
| Catppuccin | Latte, Frappé, Macchiato, Mocha | 4 | <https://catppuccin.com/palette/>, <https://github.com/catppuccin/catppuccin> | MIT, Copyright (c) 2021 Catppuccin |
| Rosé Pine | Dawn, Main, Moon | 3 | <https://rosepinetheme.com/palette/>, <https://github.com/rose-pine/rose-pine-theme> | MIT, Copyright (c) 2023 Rosé Pine |
| Flexoki | Light, Dark | 2 | <https://stephango.com/flexoki>, <https://github.com/kepano/flexoki> | MIT, Copyright (c) 2023 Steph Ango |
| Tokyo Night | Day, Night, Storm, Moon | 4 | <https://github.com/folke/tokyonight.nvim> | Apache-2.0, Copyright (c) Folke Lemaitre (ported from enkia/tokyo-night-vscode-theme); 라이선스 전문은 `themeLicenses.ts`·`BUILTIN_THEME_LICENSE_NOTICES` |
| Kanagawa | Lotus, Wave, Dragon | 3 | <https://github.com/rebelot/kanagawa.nvim> | MIT, Copyright (c) 2021 Tommaso Laurenzi |

총 6개 스킴 20개 외부 프리셋과 프로젝트 자체 정의 `Affection/Dark`다. `Day of Seoul`은 2027-01-02 확인 기준이며 확인한 원본은 `CultrCamp/day_of_seoul`의 `seoul-colors.json`이다. 나머지 출처와 라이선스는 2027-01-01 확인 기준이며, 확인한 업스트림 커밋은 `folke/tokyonight.nvim @ 5909510`, `rebelot/kanagawa.nvim @ bb85e4b`, `rose-pine/palette`, `kepano/flexoki`다. 2026-12-26 사용자 결정으로 프로젝트 자체 디자인 토큰 기반의 `Affection/Dark`(26색, 외부 라이선스 없음)를 내장 컬러 스킴으로 추가했다. 6개 외부 스킴의 출처·라이선스 고지는 `BUILTIN_THEME_LICENSE_NOTICES`로 설정 화면(`/settings/appearance`)에 표시하며, Tokyo Night는 귀속 고지와 Apache-2.0 전문을 `themeLicenses.ts`의 `APACHE_2_0_LICENSE_TEXT`로 포함한다. `/licenses` 페이지의 전체 고지 표시(ADR-028)는 아직 준비 중이다.

### 6.2 매핑 원칙

- 원본 팔레트의 의미와 대비 관계를 유지해 의미론적 토큰으로 직접 매핑한다. Catppuccin 26색을 경유하지 않는다.
- 원본에 대응 색이 없는 토큰은 필수 토큰이나 다른 파생 토큰에서 계산한다. 임의의 새 원본 색을 만들지 않는다.
- 주요 강조색을 특정 색조로 강제하지 않는다. 스킴마다 원본의 대표 강조색을 `primary`로 쓰고, 포커스·정보·상태 색은 원본의 역할에 맞춰 고른다.
- 원본 색상이 WCAG 2.2 AA 기준을 충족하지 않으면 프리셋에서 조정하거나 명시적 오버라이드를 둔다. 조정한 색, 이유, 기준 대비를 프리셋 메타데이터와 문서에 기록한다. 다만 2027-01-02 사용자 추가 요청으로 `Day of Seoul`은 원본 16진수 값을 조정 없이 보존하며, 그 대비 미달은 §6.4와 §7.1처럼 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 동결해 §7.2 예외 승인 대기 중이다.
- 내장 프리셋은 정적 번들 데이터로 제공하고 런타임 외부 API를 호출하지 않는다.
- 라이선스 고지와 출처 링크를 설정 화면과 앱 내 라이선스·출처 고지 페이지(ADR-028)에 보존한다. Apache-2.0인 Tokyo Night는 라이선스 전문과 귀속 고지를 포함한다.

### 6.3 스킴별 역할 참고

| 스킴 | 배경·표면 참고 | 텍스트 참고 | 강조·상태 참고 |
| --- | --- | --- | --- |
| Day of Seoul | `bg`/`base`/`surface`/`surface-2` | `text`/`text-muted` | `primary`, `focus`, `danger`, `warning`, `success`, `info` |
| Catppuccin | `crust`/`mantle`/`base`/`surface0..2` | `text`/`subtext1` | `mauve`, `blue`, `red`, `yellow`, `green` |
| Rosé Pine | `base`, `surface`, `overlay` | `text`, `subtle`, `muted` | `iris`, `foam`, `love`, `gold`, `pine`, `rose` |
| Flexoki | `paper`/`base-50`/`base-100`/`base-150`/`base-200`/`base-300`, dark `black`/`base-950`/`base-900`/`base-850`/`base-800` | `black`/`base-600`/`base-500`/`base-300`, dark `base-200`/`base-500`/`base-700` | 600 계열(light), 400 계열(dark): `red`, `orange`, `yellow`, `green`, `cyan`, `blue`, `purple`, `magenta` |
| Tokyo Night | `bg`, `bg_dark`, `bg_highlight`, `bg_sidebar` | `fg`, `fg_dark`, `comment` | `blue`, `cyan`, `red`, `yellow`, `green`, `magenta`, `purple` |
| Kanagawa | `sumiInk*`/`dragonBlack*`/`lotusWhite*` | `fujiWhite`/`dragonWhite`/`lotusInk*` | `oniViolet`, `crystalBlue`/`waveAqua*`, `waveRed`/`dragonRed`, `carpYellow`/`dragonYellow`, `springGreen`/`dragonGreen*` |

위 표는 매핑 방향을 정하기 위한 참고이며, 실제 값은 2027-01-01 공식 팔레트 파일로 다시 확인해 확정했다. 라이트·다크 변형 모두에서 모든 필수 토큰이 채워지고 대비 검사를 통과해야 한다. 다만 `Day of Seoul`은 2027-01-02 사용자 추가 요청에 따라 `seoul-colors.json`의 16진수 값을 조정 없이 그대로 보존하므로, 원본에서 발생하는 필수 대비 미달(파생 상태 `*-bg` 쌍 `danger/danger-bg`, `warning/warning-bg`, `success/success-bg`, `info/info-bg`와 `text-subtle` 포함)을 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 동결하며 §7.2 예외 승인 대기 중이다.

### 6.4 WCAG 2.2 AA 조정 기록

내장 외부 프리셋은 §7.1의 텍스트·상태·포커스 검사 쌍을 통과하도록 실패한 토큰만 원래 색상 계열 안에서 최소로 조정했다. 조정 근거와 조정 전후 대비는 `appearance.ts`의 프리셋 주석과 `appearance.test.ts`의 §7.1 검사 행렬에 기록되어 있다. `Day of Seoul`은 2027-01-02 사용자 추가 요청에 따라 `seoul-colors.json`의 16진수 값을 그대로 보존하며 토큰을 조정하지 않는다(조정 토큰 0개). 원본에서 발생하는 필수 대비 미달(파생 상태 `*-bg` 쌍 `danger/danger-bg`, `warning/warning-bg`, `success/success-bg`, `info/info-bg`와 `text-subtle` 포함)은 정확한 검사 ID 목록으로 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 동결하며 §7.2 예외 승인 대기 중이다.

| 스킴 | 조정 토큰 수 | 조정 요약 |
| --- | --- | --- |
| Day of Seoul | 0 | `seoul-colors.json` 16진수 값을 그대로 사용한다. 파생 상태 `*-bg` 쌍과 `text-subtle`을 포함한 원본 대비 미달 검사 ID는 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 동결하며 §7.2 예외 승인 대기 중이다 |
| Rosé Pine | 11 | Dawn 7개(`text-muted`, `primary`, `focus`, `info`, `danger`, `warning`, `success`), Main 1개(`success`), Moon 3개(`text-muted`, `danger`, `success`) |
| Flexoki | 10 | Light 5개(`text-muted`, `primary`, `danger`, `warning`, `success`), Dark 5개(`text-muted`, `danger`, `warning`, `success`, `info`)를 같은 계열의 공식 shade로 이동 |
| Tokyo Night | 9 | Night는 공식 팔레트 그대로(0개), Day 7개(`text`, `text-muted`, `primary`, `danger`, `warning`, `success`, `info`), Storm 1개(`danger`), Moon 1개(`text-muted`) |
| Kanagawa | 6 | Lotus 4개(`danger`, `warning`, `success`, `info`), Wave 1개(`danger`), Dragon 1개(`danger`) |
| Catppuccin | 0 | 공식 팔레트를 그대로 사용한다. 기존 v1 대비 결과를 보존하며 `border`, `border-strong`, `text-subtle`, `*-border` 미달은 §7.2 예외 기준선으로 추적한다 |

## 7. 접근성과 대비 검증

기준은 WCAG 2.2 AA다. 일반 텍스트는 4.5:1, 큰 텍스트와 비텍스트 UI 요소는 3:1을 적용한다. 기준값은 반올림하지 않고 비교한다.

### 7.1 검사 대상

| 검사 조합 | 최소 비율 | 적용 |
| --- | --- | --- |
| `text` / `base`, `surface`, `surface-2` | 4.5:1 | 본문 |
| `text` / `overlay-bg`를 `base` 또는 `surface` 위에 합성한 배경 | 4.5:1 | 오버레이 텍스트 |
| `text` / `scrim`을 `surface-2` 또는 `base` 위에 합성한 배경 | 4.5:1 | 스크림 텍스트 |
| `text-muted` / `base`, `surface`, `surface-2` | 4.5:1 | 보조 텍스트 |
| `text-subtle` / `base`, `surface` | 4.5:1 | 3차 텍스트 |
| `on-primary` / `primary`, `primary-hover`, `primary-active` | 4.5:1 | 주요 버튼 |
| `danger` / `danger-bg`, `warning` / `warning-bg`, `success` / `success-bg`, `info` / `info-bg` | 4.5:1 | 상태 텍스트 |
| `on-danger` / `danger`, `on-warning` / `warning`, `on-success` / `success`, `on-info` / `info` | 4.5:1 | 채워진 상태 |
| `focus` / `base`, `surface`, `surface-2`, `primary-soft` | 3:1 | 포커스 표시 |
| `border` / `base`, `surface`; `border-strong` / `base`; `input-border` / `input-bg`를 `base` 위에 합성한 배경 | 3:1 | 입력·컴포넌트 경계 |
| `danger-border` / `base`, `danger-bg`; `warning-border` / `base`, `warning-bg`; `success-border` / `base`, `success-bg`; `info-border` / `base`, `info-bg` | 3:1 | 상태 경계 |

- 현행 구현의 `CONTRAST_CHECK_DEFINITIONS`는 이 표의 39개 검사에 v1 동등성 검사 `primary`/`base` 4.5:1을 더해 필수 40개 검사와 참고 검사 1개(`text-disabled`/`base`)를 고정한 41개 검사 행렬을 사용한다. 모든 검사는 전경·배경 토큰의 투명도를 불투명 배경(`effectiveBaseToken`) 위에 sRGB 알파 합성(`compositeColorOver`)한 결과로 WCAG 2.2 대비를 계산한다.
- `themeContrastWarnings`는 필수 검사 실패만 경고로 노출하고 참고 검사(`text-disabled`/`base`)는 경고에서 제외한다.
- 내장 프리셋과 `Affection/Dark`의 기존 대비 미달 항목(주로 Catppuccin 계열의 `border`, `border-strong`, `text-subtle`, `*-border`, 그리고 `Day of Seoul`의 파생 상태 `*-bg` 쌍 `danger/danger-bg`, `warning/warning-bg`, `success/success-bg`, `info/info-bg`와 `text-subtle` 미달)은 `appearance.test.ts`의 동결된 기준선 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 정확한 검사 ID 목록으로 기록되어 있다. `Day of Seoul`은 `seoul-colors.json`의 16진수 값을 그대로 보존하며(토큰 조정 0개), 원본에서 발생하는 필수 대비 미달을 같은 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 동결한다. 이 기준선은 기존 동작을 회귀 방지용으로 고정한 것이며, `Day of Seoul`을 포함한 §7.2의 내장 프리셋 예외 승인은 아직 완료되지 않아 §7.2 예외 승인 대기 중이며, 승인 전까지 새 미달이나 기준선 변경을 허용하지 않는다.
- `text-disabled`는 비활성 컴포넌트의 전경이므로 WCAG 1.4.3·1.4.11의 필수 검사에서 제외한다. 필요하면 경고만 표시한다.
- 큰 텍스트 3:1 예외는 글자 크기와 굵기가 WCAG의 큰 텍스트 조건을 충족할 때만 적용한다. 이 앱의 일반 본문은 4.5:1을 기준으로 한다.
- 투명한 전경·배경은 실제 배경에 합성한 결과로 계산한다. 예를 들어 `overlay-bg`는 `base` 위에, `input-border`는 `input-bg`와 `base` 위에 합성한다.
- `scrim` 그라디언트는 끝에서 알파가 0이 된다. 임의의 Live2D·썸네일 이미지 위 텍스트 대비를 보장할 수 없으므로, 텍스트가 놓이는 영역은 충분한 스크림 불투명도 또는 단색 배경을 확보하고 검사한다. `text-shadow`는 대비 보장 수단으로 인정하지 않는다.
- 상태 전달은 색상만으로 하지 않는다. 텍스트 라벨, 아이콘, 테두리, 패턴을 함께 사용한다.

### 7.2 정책 구분

| 상황 | 처리 |
| --- | --- |
| 스키마 오류(필수 토큰 누락, 잘못된 색 형식, 알 수 없는 토큰·버전) | 저장·적용 거부 |
| 접근성 기준 미충족 | 경고 표시, 저장·선택 허용(사용자 책임, ADR-017) |
| 내장 프리셋 배포 | 모든 필수 검사 통과 필수. 예외가 필요하면 근거를 문서화하고 별도 승인 |
| 사용자 정의 컬러 스킴 저장 | 스키마 검증 통과 후 저장. 대비 경고는 차단하지 않음 |
| 저장된 컬러 스킴이 검증 실패 | 해당 컬러 스킴 건너뛰기, 기존 정상 컬러 스킴 유지 또는 기본 컬러 스킴 폴백 |

## 8. 사용자 인터페이스 요구사항

기존 `/settings/appearance` 화면과 설정 메뉴 구성을 유지하면서 컬러 스킴 편집을 의미론적 역할 중심으로 바꾼다.

- **기본 편집**: 필수 토큰 15개를 배경·표면, 텍스트, 강조·포커스, 상태, 테두리 묶음으로 표시한다. 각 항목은 색상 선택기와 16진수 입력을 제공하고 레이블·키보드 조작을 지원한다.
- **고급 설정**: 파생 토큰 25개의 계산값을 보여 주고, 항목별 오버라이드 입력과 초기화 버튼을 제공한다. 오버라이드가 있으면 계산값과 다른 값임을 텍스트로 표시한다. 전체 오버라이드 초기화도 제공한다.
- **미리보기**: 현재 입력으로 해석한 토큰을 사용해 버튼, 텍스트, 상태, 입력, 카드의 미리보기를 보여 준다. 미리보기는 컬러 스킴 적용 전에도 실제 해석 결과를 사용한다.
- **대비 검사**: 미리보기와 저장된 컬러 스킴에 대해 검사 결과와 경고를 표시한다. 경고는 저장·선택을 막지 않는다. 색상만으로 경고를 구분하지 않고 텍스트와 아이콘을 함께 쓴다.
- **밝기 구분**: `light`/`dark`를 선택하고 `color-scheme`에 반영한다.
- **내장 컬러 스킴 기반 생성**: 내장 프리셋을 복사해 사용자 정의 컬러 스킴의 초기 값으로 사용할 수 있다. 복사한 컬러 스킴은 사용자 정의 이름 규칙을 따른다.
- **기존 컬러 스킴 편집**: v1에서 마이그레이션된 사용자 컬러 스킴도 같은 편집기에서 열고 수정·삭제할 수 있다. 내장 프리셋은 읽기 전용이다.
- **이름·그룹**: `{SCHEME_NAME}/{PALETTE_NAME}` 표기, 스킴별 그룹, 중복·예약어 오류 안내를 유지한다.
- **초기화**: 개별 오버라이드 초기화, 컬러 스킴 편집 취소, 전체 화면 설정 기본값 복원을 제공한다.
- **저장·동기화**: 선택과 편집은 즉시 적용하고 서버 전역으로 저장해 모든 연결 기기에 동기화한다(ADR-018, FR-13.15).
- **접근성**: 모든 입력에 레이블과 오류 연결(`aria-describedby`, `aria-invalid`)을 제공하고, 키보드만으로 모든 조작이 가능해야 하며, 모션 감소 설정을 존중한다.

## 9. 테스트 전략

- **스키마 검증**: 필수 토큰 누락, 필수 토큰 외 추가 키, 잘못된 16진수·알파 형식, 이름 규칙(공백, `/`, 예약어, 중복, 길이), 지원하지 않는 `schemaVersion`, 알 수 없는 메타데이터 처리.
- **보안**: CSS 주입 문자열, `url()`, `var()`, `calc()`, 선언문, HTML·스크립트 문자열, 프로토타입 오염 키 입력 거부.
- **해석기 결정론**: 같은 입력의 반복 계산이 같은 Resolved Theme를 만드는지, 의존 순서, 오버라이드 우선순위, 오버라이드된 토큰을 참조하는 하위 토큰 계산, 순환 방지.
- **투명도**: `#rrggbbaa` 정규화, 알파 합성, `scrim-end` 계산, 대비 계산에서 합성 배경 사용.
- **마이그레이션**: v1→v2 변환, 멱등성, 원본 백업, 변환 실패 시 롤백, 활성 컬러 스킴 삭제 폴백. Catppuccin 4종과 샘플 사용자 컬러 스킴의 기존 32개 토큰 값 스냅샷 비교.
- **프리셋**: 20개 프리셋의 필수 토큰 완전성, 출처·라이선스 메타데이터, 필수 대비 검사 통과(`Day of Seoul`은 `BUILTIN_REQUIRED_CONTRAST_GAPS`에 동결한 미달 제외), 라이트·다크 변형의 토큰 의미 일관성.
- **직렬화**: 컬러 스킴 정의와 저장 레코드의 저장·로드 왕복, 손상된 레코드에서 유효 항목 보존.
- **UI/E2E**: 기본·고급 편집, 오버라이드 초기화, 미리보기, 대비 경고, 내장 컬러 스킴 복사, 키보드 조작, 서버 전역 저장·다중 기기 동기화, v1 저장 데이터 마이그레이션.
- **시각 회귀**: 기존 Catppuccin 4종으로 주요 화면(대화, 이력, 기억, 지식, 설정, 인증)을 전환 전후 비교한다. 토큰 수준은 정확히 일치해야 한다. 스크린샷은 동적 아바타·애니메이션을 고정한 테스트 환경에서 비교하고 허용 오차는 구현 환경에서 확정한다(초안: 픽셀 차이 0.2% 이하, 색 차이 채널당 2/255 이하).

## 10. 구현 이슈와 의존 관계

상위 이슈와 14개 하위 구현 이슈는 GitHub `CultrCamp/PDA`에 등록한다. 이슈 번호는 등록 결과를 따른다.

```mermaid
flowchart TD
  I1["1. 토큰 인벤토리·스키마 정의"] --> I2["2. 데이터 모델·검증기"]
  I1 --> I3["3. Token Resolver"]
  I2 --> I3
  I2 --> I4["4. Legacy Adapter·마이그레이션"]
  I3 --> I4
  I3 --> I5["5. CSS 토큰 생성·컴포넌트 전환"]
  I4 --> I5
  I2 --> I6["6. 사용자 컬러 스킴 편집 UI"]
  I3 --> I6
  I4 --> I6
  I5 --> I6
  I2 --> I7["7. Catppuccin 프리셋 전환"]
  I3 --> I7
  I4 --> I7
  I7 --> I8["8. Rosé Pine 프리셋"]
  I7 --> I9["9. Flexoki 프리셋"]
  I7 --> I10["10. Tokyo Night 프리셋"]
  I7 --> I11["11. Kanagawa 프리셋"]
  I3 --> I12["12. 접근성·대비 검증"]
  I6 --> I12
  I7 --> I12
  I8 --> I12
  I9 --> I12
  I10 --> I12
  I11 --> I12
  I4 --> I13["13. 마이그레이션·회귀·시각 테스트"]
  I5 --> I13
  I6 --> I13
  I7 --> I13
  I8 --> I13
  I9 --> I13
  I10 --> I13
  I11 --> I13
  I12 --> I13
  I6 --> I14["14. 사용자 문서·라이선스 고지"]
  I7 --> I14
  I8 --> I14
  I9 --> I14
  I10 --> I14
  I11 --> I14
  I12 --> I14
```

ADR-027은 2026-12-24 사용자 승인됐다. 구현 이슈는 승인된 결정을 따른다.

## 11. 미해결 사항과 위험

- 스크림 그라디언트 끝의 알파가 0인 현재 구조에서는 임의 이미지 위 텍스트 대비를 보장할 수 없다. 구현 시 텍스트 영역의 스크림 불투명도나 단색 배경을 조정해야 한다.
- 외부 프리셋의 WCAG 2.2 AA 조정 값과 근거는 §6.4에 기록했다. 기존 Catppuccin 계열의 `border`, `border-strong`, `text-subtle`, `*-border` 미달과 `Day of Seoul`의 파생 상태 `*-bg` 쌍(`danger/danger-bg`, `warning/warning-bg`, `success/success-bg`, `info/info-bg`)·`text-subtle` 미달을 포함한 내장 프리셋의 미달은 `BUILTIN_REQUIRED_CONTRAST_GAPS` 기준선으로 동결되어 §7.2 예외 승인 대기 중이다.
- `index.html`의 `theme-color`는 런타임 갱신을 구현했으며 `public/manifest.webmanifest`의 색상은 정적 값이다. manifest 색상의 런타임 연동 방식은 별도 결정이 필요하다.
- `secondary` 토큰이 정말 불필요한지는 UI 확장(위젯, 새 컴포넌트)에서 다시 검토할 수 있다.
- 기기 간 동기화는 서버 전역 저장으로 포함한다(FR-13.15, ADR-018). 백업은 이번 범위 밖이다.
- Legacy Adapter 지원 종료 시점은 별도 릴리스 결정이 필요하다.

## 12. 참고 자료

- [ADR-027](adrs/ADR-027.md)
- [ADR-028](adrs/ADR-028.md)
- [ADR-018](adrs/ADR-018.md)
- [FR-13](srs/FR-13.md), [NFR-14](srs/NFR.md)
- [IA](IA.md)
- WCAG 2.2: <https://www.w3.org/TR/WCAG22/> (2026-12-24 확인)
- CSS Color 5: <https://www.w3.org/TR/css-color-5/> (2026-12-24 확인)
- DTCG Format 2025.10: <https://www.designtokens.org/tr/2025.10/format/> (2026-12-24 확인)
- Day of Seoul: <https://cultr.camp/day_of_seoul/>, <https://github.com/CultrCamp/day_of_seoul>
- Catppuccin: <https://catppuccin.com/palette/>, <https://github.com/catppuccin/catppuccin>
- Rosé Pine: <https://rosepinetheme.com/palette/>, <https://github.com/rose-pine/rose-pine-theme>
- Flexoki: <https://stephango.com/flexoki>, <https://github.com/kepano/flexoki>
- Tokyo Night: <https://github.com/folke/tokyonight.nvim>
- Kanagawa: <https://github.com/rebelot/kanagawa.nvim>
