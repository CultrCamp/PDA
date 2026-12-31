# 미디자인 화면 목록 (Design TODO)

기준일: 2026-12-26 | 근거: [IA.md](../IA.md), [SRS.md](../SRS.md), [ADR 목록](../adrs/README.md)(ADR-001~033), [chat.md](specs/chat.md), [setting.md](specs/setting.md), [서버 타임존 설정 스펙](../specs/server-timezone-spec.md), Penpot `PDA` 파일

## 현재 디자인 완료 현황 (Penpot `PDA`)

| 화면 | Desktop (`1440×900`) | Fold (`1024×768`) | Mobile (`390×844`) | 비고 |
|---|---|---|---|---|
| 진입 · 인증 · 공개 (`/setup`, `/login`, `/recover`, `/licenses`) | 완료 (반응형 단일) | 반응형 공유 | 반응형 공유 | Penpot `Auth & Public` 페이지 · [auth-public.md](specs/auth-public.md) |
| 채팅 메인 (`/app`, `/app/chat/:conversationId`) | 완료 | 완료 | 완료 | 단일 Companion 레이아웃 · Normal/SFW/음성 어시스턴트 ([ADR-019](../adrs/ADR-019.md)) |
| 대화 이력 (`/app/history`) | 완료 | 완료 | 완료 | 검색·캐릭터·서버 타임존 날짜 필터, 원래 캐릭터·출처·TTL, 삭제·복구 상태 계약 · [history.md](specs/history.md) |
| 인박스 · 알림 상세 (`/app/inbox`, `/app/inbox/notifications/:id`) | 완료 | 완료 | 완료 | 등급·읽음·확인 필터, 미확인 CRITICAL 강조·재통지, 전달 이력, 일회성 승인 응답, 딥링크·상태 계약 · [inbox.md](specs/inbox.md) |
| 설정 — 캐릭터 · 음성 (`/settings/character`) | 완료 | 완료 | 완료 | 하위 모달·생성/이력·음성 평가 미디자인 |
| 설정 — 화면 설정 (`/settings/appearance`) | 완료 | 미완료 | 미완료 | 커스텀 스킴 모달·파생 토큰 초기화 상세 미디자인 |
| 설정 — AI Provider (`/settings/providers`) | 미완료 | 완료 | 미완료 | 소스 추가/편집 모달·Decision Provider 미디자인 |
| 설정 — 모바일 허브 (`/settings`) | — | — | 완료 | Mobile 전용 진입 허브 |
| 공통 디자인 시스템 (`Components`) | 완료 | 완료 | 완료 | Atomic / Domain 컴포넌트 |

---

## 1. 완전히 미디자인된 화면 (신규 디자인 필요)

### 1.1 진입 · 인증 · 정적 공개 화면 (4개 — 반응형 단일 시안 완료, [auth-public.md](specs/auth-public.md))

- [x] **`/setup` — 최초 설치 마법사** ([ADR-026](../adrs/ADR-026.md), [FR-24/25/26](../srs/FR-24-25-26.md))
  - 1단계(초기 설정 모드, YAML 없음): STDOUT Setup Token 입력, PostgreSQL·Redis 개별 연결 필드(`host`/`port`/`database`/`username`/`password`, DSN 금지), 서버 주소(`origin`), 검색 가능한 시간대(`timezone`) 드롭다운(기본값은 브라우저 시스템 타임존), YAML 저장·자동 재기동 안내
  - 2단계(소유자 등록 · Provider 설정): 일회용 Setup Token으로 Passkey 등록 → 인증 세션에서 서버 연결 확인·Provider 등록 및 연결 테스트 → 최종 YAML 저장 완료/실패 재시도
- [x] **`/login` — 로그인** ([FR-12/26/27](../srs/FR-12-26-27.md), [ADR-028](../adrs/ADR-028.md))
  - Passkey 로그인, 허용된 OIDC IdP 선택 및 콜백 오류 안내, `/recover` 복구 링크, `/licenses` 정적 진입 링크
- [x] **`/recover` — 접근 복구** ([FR-12/26/27](../srs/FR-12-26-27.md), [IA.md](../IA.md))
  - 일회성 복구 코드 입력 및 새 인증 수단 복구 흐름
- [x] **`/licenses` — 라이선스 · 출처 고지** ([ADR-028](../adrs/ADR-028.md), [FR-13](../srs/FR-13.md))
  - 인증 불필요 정적 공개 페이지, 분류별 고지(프로젝트 AGPL-3.0 + 소스 제공 안내, 웹/서버 런타임 라이브러리, 내장 컬러 스킴 5종/16프리셋, 번들 캐릭터 자산 3종, 업스트림·벤더), 라이선스 전문 펼치기, 외부 `https` 출처 링크, 고지 기준일

### 1.2 일반 사용 화면 `/app/*` (8개 도메인 · 12개 라우트)

> 일정·할 일·서버/인시던트는 MCP 위젯 엔진([ADR-015](../adrs/ADR-015.md)/[ADR-016](../adrs/ADR-016.md))으로 표시하되, 전용 화면 셸·필터·상세·비동기 상태 시안이 필요합니다. 인박스는 [inbox.md](specs/inbox.md)에서 완료했다.

- [x] **`/app/history` — 대화 이력** ([IA.md](../IA.md), [FR-10](../srs/FR-10.md), [FR-13](../srs/FR-13.md), [history.md](specs/history.md))
  - 검색·캐릭터·서버 타임존 날짜 기간 필터, 이전 대화 재열기/삭제, 원래 캐릭터·출처·원문 TTL 표시, 임시 대화 제외 안내
  - Desktop/Fold/Mobile 시안 완료(Penpot `PDA` · [history.md](specs/history.md)). 삭제 확인 모달과 비동기·미연결·복구 상태의 별도 정적 시안은 후속 범위
- [x] **`/app/inbox` · `/app/inbox/notifications/:id` — 인박스 및 알림 상세** ([IA.md](../IA.md), [FR-18](../srs/FR-18.md), [FR-28](../srs/FR-28.md), [inbox.md](specs/inbox.md))
  - 등급(`CRITICAL`/`HIGH`/`NORMAL`/`LOW`/`SILENT`)·읽음·확인 필터, 미확인 `CRITICAL` 강조·재통지, 기발송 전달 이력, 딥링크 상세, 자율 작업 일회성 승인 응답
  - Desktop/Fold/Mobile 시안 완료(Penpot `PDA` · [inbox.md](specs/inbox.md)). 목록과 알림 상세(승인 요청 대표 상태)를 포함하며, 상태별 별도 정적 시안은 후속 범위
- [ ] **`/app/calendar` — 일정** ([IA.md](../IA.md), [FR-02](../srs/FR-02.md), [FR-13](../srs/FR-13.md))
  - 일/주/월 뷰, 외부 일정, 등록/변경/삭제, 시간대·반복 일정·동기화 실패 상태
- [ ] **`/app/tasks` — 할 일** ([IA.md](../IA.md), [FR-02](../srs/FR-02.md), [FR-13](../srs/FR-13.md))
  - 목록, 완료 토글, 마감, 우선순위, 수정/삭제, 연동 출처 및 오류 상태
- [ ] **`/app/agentic-tasks` · `/app/agentic-tasks/:id` — 자율 작업 목록 및 상세·타임라인** ([ADR-029](../adrs/ADR-029.md), [FR-28](../srs/FR-28.md))
  - 목록: 상태(실행/대기/일시정지/실패/예산 소진/승인 대기), 서버 타임존 다음 트리거 시각, 마지막 실행, 폼 생성 및 내장/사용자 템플릿 선택
  - 상세: 정의·권한 편집(진행 중 버전 vs 다음 실행 버전 구분), 영속 작업 공간(진행 메모·발견·다음 단계·참조), 실행 타임라인(단계·도구 호출·auto-permission 판정과 이유·마일스톤·실행별/일일 예산), 일시정지/재개/취소/완료 후 재오픈, 일회성 승인 응답
- [ ] **`/app/infra` · `/app/infra/targets/:id` · `/app/infra/incidents/:id` — 서버 · 대상 상세 · 인시던트 상세** ([IA.md](../IA.md), [FR-01](../srs/FR-01.md), [FR-07](../srs/FR-07.md))
  - 대상 목록·건강 상태(정상/주의/장애/알 수 없음·마지막 수집 시각)·최신 지표·의존성(L2 읽기 전용)
  - 인시던트 상세: 근거, 시간, 영향, AI 요약, 확인 사실 vs 원인 후보(신뢰도)·미해결 질문, 권장 수동 조치, 수동 확인과 실제 복구 구분
- [ ] **`/app/memory` · `/app/memory/:id` — 기억 관리 목록 및 상세** ([IA.md](../IA.md), [FR-10](../srs/FR-10.md), [ADR-013](../adrs/ADR-013.md))
  - 공유(`owner_shared`)/캐릭터별 범위·영역/유형 검색, 상세 출처(provenance)·신뢰도, 고정/수정/삭제, 충돌·만료·색인 지연, 다른 캐릭터 자동 조회 기본 차단 안내
- [ ] **`/app/knowledge` — 지식 관리** ([IA.md](../IA.md), [FR-22](../srs/FR-22.md))
  - 문서 등록/검색/출처, 색인 상태, 보안·권한·최신성 표시

### 1.3 설정 화면 `/settings/*` (11개 + 하위 평가 화면 1개)

- [ ] **`/settings/integrations` — 연동 · MCP 관리** ([ADR-031](../adrs/ADR-031.md), [ADR-016](../adrs/ADR-016.md), [ADR-021](../adrs/ADR-021.md), [ADR-025](../adrs/ADR-025.md), [ADR-030](../adrs/ADR-030.md))
  - 목록 카드(번들 3종/사용자 구분, STDIO/Streamable HTTP/Native, endpoint/command·args·cwd, 인증·`has_secret`, 도구 권한 요약, 활성/위젯 capability 토글 — 비활성 시 위젯 잠금)
  - 등록 모달, 카드 내 편집 폼(write-only 비밀값), OAuth2 Authorization Code 인증 시작/콜백 안내, 도구·위젯(템플릿/가이드라인) 패널, 메일(SMTP/IMAP·수신자 허용 목록) 연동, 7종 비동기 상태
- [ ] **`/settings/permissions` — 권한 · 정책** ([ADR-006](../adrs/ADR-006.md), [ADR-017](../adrs/ADR-017.md), [IA.md](../IA.md))
  - role/tool/resource/policy 관리, AI 도구 퍼미션 필터(`ALLOW`/`CONFIRM`/상위 `DENY` 잠금), effect·감사 로그
- [ ] **`/settings/monitoring` — 모니터링 설정** ([IA.md](../IA.md), [FR-07](../srs/FR-07.md), [FR-16](../srs/FR-16.md))
  - 대상·유형·라벨·주기·임계치·의존성·SSH 제한 템플릿, 연결 검사 결과·마지막 시각(변경 도구 금지)
- [ ] **`/settings/automation` — 자동화 설정** ([IA.md](../IA.md), [FR-05](../srs/FR-05.md), [FR-11](../srs/FR-11.md))
  - 스케줄/시간대, 이벤트 트리거, 방해 금지 시간, 우선순위, 빈도 상한, 다음 실행 시각·반복/중지·재알림
- [ ] **`/settings/notifications` — 알림 설정** ([IA.md](../IA.md), [FR-12/26/27](../srs/FR-12-26-27.md), [FR-18](../srs/FR-18.md))
  - 기기별 Push 구독 관리, 등급별 전달 채널(Firebase/Push/SMTP/Webhook/MQTT)과 대체 경로, 테스트 발송, 영구 실패 비활성 구독 안내, 민감 내용 옵션
- [ ] **`/settings/memory` — 기억 · 보존 설정** ([IA.md](../IA.md), [FR-10](../srs/FR-10.md), [FR-19/20](../srs/FR-19-20.md))
  - 공유/캐릭터 범위, 원문·작업공간·이력 TTL, 임시 모드 recall, 보존·재색인, 내보내기/삭제(원문·추출 기억·설정 패키지·개인 백업 범위 분리)
- [ ] **`/settings/server` — 서버 설정** ([ADR-026](../adrs/ADR-026.md), [ADR-033](../adrs/ADR-033.md), [IA.md](../IA.md), [서버 타임존 설정 스펙](../specs/server-timezone-spec.md))
  - 운영 중 PostgreSQL·Redis 연결 설정 표시·검증(개별 필드)과 서버 전역 IANA 타임존 표시·변경(즉시 적용, YAML·DB 함께 저장), 초기 설정 완료 전 `초기 설정` 탭으로 `/setup` 이어가기, Provider 설정·설치용 YAML 생성은 `/setup`에서만 제공
- [ ] **`/settings/diagnostics` — 진단 설정** ([ADR-032](../adrs/ADR-032.md), [FR-13](../srs/FR-13.md))
  - 캡처 켜기·끄기, 보존 기간, 저장량 요약, 캡처 전체 삭제, 임시 대화 미캡처 안내, 스트림 목록(대화·작업 실행), 단계별 구성 요소 조회, 원본·가림 JSON 내보내기, 캡처 없음·잘림·저장소 불가 상태
- [ ] **`/settings/security` — 보안 · 인증 설정** ([IA.md](../IA.md), [FR-12/26/27](../srs/FR-12-26-27.md), [SECURITY.md](../SECURITY.md))
  - Passkey 등록/철회, OIDC IdP(Discovery/JWKS) 설정 및 계정 연결, 기기·세션 조회/폐기, 일회성 복구 코드 발급, 보안 변경 전 재인증 흐름, 인증 모드(`enforce`/`disabled` 경고)
- [ ] **`/settings/operations` — 운영 · 감사** ([IA.md](../IA.md), [FR-18](../srs/FR-18.md), [FR-23](../srs/FR-23.md), [ADR-024](../adrs/ADR-024.md))
  - Provider 지연/오류, 공용 큐(대기 건수·사용 슬롯·`QUEUE_FULL` 거부 수), 인시던트, 워커 상태, 사용량·추정 비용(과금 단위·가격표 버전), 감사 로그
- [ ] **`/settings/backup` — 백업 · 비상 관리** ([IA.md](../IA.md), [FR-19/20](../srs/FR-19-20.md), [ADR-008](../adrs/ADR-008.md))
  - 정기 백업 작업, 비상 스냅샷 경과 시각, 비상 상태(`EMERGENCY`/`DEGRADED_DB`), 복구/내보내기(복구 시점·소요 시간), 충돌·재동기화 뷰, 일반 설정 패키지 가져오기/내보내기
- [ ] **음성 블라인드 평가 (`Speech Evaluation`)** ([IA.md §4](../IA.md), [ADR-014](../adrs/ADR-014.md), [ROADMAP.md](../ROADMAP.md) Phase 2 CSI P5)
  - 기본 TTS / 캐릭터 기본 / 캐릭터+감정·의도 무작위 블라인드 비교, 지연 구간별 p50/p95·실험 버전·비용·미검증 표시

---

## 2. 일부 폼팩터 · 하위 흐름 보완 필요

- [ ] **`/settings/appearance` (화면 설정)** — Fold (`1024×768`), Mobile (`390×844`) 시안 + 커스텀 컬러 스킴 생성/편집 모달 및 파생 토큰 초기화 상세
- [ ] **`/settings/providers` (AI Provider)** — Desktop (`1440×900`), Mobile (`390×844`) 시안 + 소스 추가/편집 모달, Decision Provider(REST `/v1/decisions` · SystemOne, [ADR-022](../adrs/ADR-022.md)) 설정 UI
- [ ] **`/settings/character` (`/:id`, `/:id/speech`)** — 새 캐릭터 생성 폼, 설정 복제 확인, 패키지 가져오기/내보내기 preview 모달, 성격 이력(원문·보정안·적용 버전 비교 및 복원), Live2D 모델 선택(모델명·원작자·라이선스 표시)

---

## 3. 후속 스코프 · 횡단 상태

- [ ] **Normal/SFW 모드 전환·SFW 레이아웃** ([ADR-019](../adrs/ADR-019.md), [IA.md §3](../IA.md), [FR-13](../srs/FR-13.md)): 상단바 전환 컨트롤은 2026-12-26 반영됨. SFW 전용 정적 보드(채팅창이 Live2D 영역 전체 차지, TTS·음성 입력 비활성)는 후속 범위
- [ ] **음성 어시스턴트 모드 Penpot 시안** ([ADR-019](../adrs/ADR-019.md), [chat.md](specs/chat.md), [FR-13](../srs/FR-13.md), [음성 어시스턴트 모드 스펙](../specs/voice-assistant-mode-spec.md)): 2026-12-30 코드·문서 반영. `ChatTopBar` 3모드 전환과 PTT 전용 컴포저의 Penpot 정적 보드는 후속 범위
- [x] ~~**채팅 외 4개 UI 모드** (`Assistant`, `Dashboard`, `Mini`, `Ambient`)~~ — 2026-12-25 사용자 지시로 제거. 화면 모드는 `Normal`/`SFW` 2종으로 변경([ADR-019](../adrs/ADR-019.md))
- [x] **레이아웃 팩 적용** ([ADR-018](../adrs/ADR-018.md), [IA.md §4](../IA.md)): Penpot `PDA` 디자인 기반 `Affection` 레이아웃 팩을 기본·유일 레이아웃 팩으로 적용(2026-12-26). `topbar`/`split` 변형은 제거하고 추후 신규 레이아웃 팩은 `LAYOUT_IDS`에 추가한다.
- [ ] **횡단 상태 · 오버레이** ([IA.md §5–§6](../IA.md), [chat.md §5.2](specs/chat.md)): `EMERGENCY` / `DEGRADED_DB` / `AUTH_DISABLED` / 오프라인 PWA 배너, 마이크·카메라·화면 공유 권한 거부 및 활성 중지 인디케이터, 공통 비동기 상태(`loading`/`empty`/`error`/`denied`/`stale`/`degraded`)
- [ ] **인박스 일회성 승인 요청 카드** ([inbox.md](specs/inbox.md), [FR-28](../srs/FR-28.md), [ADR-029](../adrs/ADR-029.md)): 승인·자율 작업 백엔드 API 확정 후 `이번만 허용`·`거부` 카드와 만료·중복 응답 상태 구현(현재 API 부재로 보류)
- [ ] **`/login` OIDC IdP 목록** ([auth-public.md](specs/auth-public.md), [FR-12/26/27](../srs/FR-12-26-27.md)): OIDC RP 백엔드 API 확정 후 허용 IdP 버튼 목록·콜백 오류 안내 구현(현재 API 부재로 보류)

---

## 4. 문서 정합성 메모

- **완료된 정리 (2026-12-26)**:
  - Penpot `PDA` 파일의 Desktop·Fold·Mobile·Auth & Public·Components 디자인을 웹 프로젝트에 `Affection` 레이아웃 팩으로 적용하고, `Affection/Dark` 내장 컬러 스킴을 추가함(기본 스킴 `Catppuccin/Latte`, 기기 로컬 저장).
  - 채팅(`ChatTopBar`·`WidgetRail`·`CompanionStage`·`ChatDrawer`·`ChatComposer`), 대화 이력, 인박스(목록·상세), 설정 허브·서브내비, 인증 화면을 Affection 셸·컴포넌트로 재구성함.
  - `ChatTopBar`에 `Normal`/`SFW` 전환 컨트롤을 추가하고 Mobile 연결 도트를 반영함(Desktop · Fold · Mobile). Fold Chat은 중앙 힌지 32px 거터(`x=496..528`)와 `CompanionStage 280px` + `ChatAndWidgetPane 480px`로 조정함.
  - Desktop · Fold `SettingsSubNav`와 Mobile 설정 허브에 `서버 설정(/settings/server)`·`진단 설정(/settings/diagnostics)`을 추가해 IA 16개 경로를 모두 노출함.
  - 화면 설정(Appearance)의 `컬러 스킨` 표기를 `컬러 스킴`으로 통일하고, `{COLOR_SCHEME_LICENSE}` 플레이스홀더와 구현 설명 문구를 제거함.
  - Fold · Mobile 캐릭터 화면에 `말하기 스타일(style · 수동 입력)` 필드와 5축 표현 프로파일(`장난기`, `발화 속도` 포함)을 추가하고, Mobile 상단바에 `전역 활성 · v3` 배지를 반영함.
  - Fold Providers의 번들 MCP 상태에서 `이메일 R/W · 위젯` 칩을 제거함(번들 MCP 3종만 표시).
  - History Desktop 상세에 `대화 삭제`·삭제 안내·`변경되지 않음`·위젯 저장 결과 안내를 추가하고, 세 폼팩터에 임시 대화·불변식 안내 카드를 추가함. History 필터·대화 카드를 Flex/Hug 레이아웃으로 정리함.
  - `/login` Passkey UP-only·사전 연결 계정 안내와 `/licenses` 용어·문구 정리를 반영함. 상세 내역은 [specs/design-review-2026-12-26.md](specs/design-review-2026-12-26.md).
  - [specs/chat.md](specs/chat.md)를 v2.1로 정합화해 컴포넌트 분해 계약, 브레이크포인트·Variant, ADR-027 의미 토큰·타이포그래피·접근성, 개정 ADR-015 위젯 계약, LLM 외부 접근 승인 요청(`Widget/ApprovalConfirm`) 카드, 디자인 산출물 참조를 반영하고 상대 링크를 정리함. 정합화 스펙은 [chat-design-spec-sync.md](../specs/chat-design-spec-sync.md), 사용자 스토리는 [US-12](../user_story/US-12.md)에 있다.
- **완료된 정리 (2026-12-25)**:
  - 화면 모드 구분을 기존 `Companion`/`Assistant`/`Dashboard`/`Mini`/`Ambient` 5모드에서 `Normal`/`SFW` 2종으로 변경하고 4개 모드를 제거함([ADR-019 추가 승인](../adrs/ADR-019.md)).
  - [ADR-019](../adrs/ADR-019.md)의 디자인 기준을 Figma에서 Penpot `PDA` 파일로 대체함.
  - Penpot `AppSidebar` 메뉴를 최신 [IA.md](../IA.md) 기준(`대화 → 대화 이력 → 인박스 → 일정 → 할 일 → 작업 → 서버 → 기억 → 지식`, 하단 `설정`)으로 갱신하고, `SettingsSubNav`의 `화면 설정`(`전역 동기화`)·`연동 · MCP`(`번들 3`) 메타를 최신 문서에 맞춤.
  - Penpot Fold·Mobile 설정 화면을 업데이트된 Desktop 설정 화면 기준(장황한 ADR·설명 배지/문구 제거, `자동으로 말투 채우기` 통일)으로 동기화함.
  - `/app/history` Desktop·Fold·Mobile 시안과 [history.md](specs/history.md) 명세를 추가함(검색·원래 캐릭터·서버 타임존 날짜 필터, 원래 캐릭터·출처·원문 TTL, 삭제·복구·미연결 상태 계약).
  - `/app/inbox` · `/app/inbox/notifications/:id` Desktop·Fold·Mobile 시안과 [inbox.md](specs/inbox.md) 명세를 추가함(등급·읽음·확인 필터, 미확인 CRITICAL 강조·재통지, 기발송 전달 이력, 딥링크 인증 복귀, 자율 작업 일회성 승인 응답·멱등 재개, 상태 계약).
  - [setting.md](specs/setting.md)의 운영 설정 경로를 `/settings/operations`로 통일하고, 설정 경로 목록을 IA의 16개 경로(서버 설정·진단 설정 포함)에 맞춤.
