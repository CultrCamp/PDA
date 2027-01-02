# Information Architecture — PDA
버전 1.12 / 2027-01-02 KST | FR-03/04/06/07/10/11/13/15/17/18/21/23/24/25/26/27/28

캐릭터/CSI 화면은 [SRS](srs/README.md), [ADR-013](adrs/ADR-013.md), [ADR-014](adrs/ADR-014.md), [CSI 명세](specs/PDA_CSI_Research_Specification.md)를 따른다. Live2D·성격·음성 구성을 묶음으로 선택하며 서버 전체 활성 캐릭터 하나를 모든 기기에 표시한다. 이슈 참조는 2026-12-25에 확인했다. 아래 경로는 설계 제안이며 화면 구현 완료를 뜻하지 않는다.

## 1. 화면 구성

```text
/
├─ /setup                     [소유자 등록·서버 연결·Provider 테스트·설치용 YAML 생성]
├─ /login                     [Passkey / 허용된 OIDC]
├─ /recover                   [복구 코드]
├─ /licenses                  [프로젝트·라이브러리·컬러 스킴·번들 자산 라이선스 고지, 인증 불필요]
├─ /app                       [Normal / SFW / 음성 어시스턴트]
│  ├─ /chat/:conversationId
│  ├─ /history
│  ├─ /inbox
│  │  └─ /notifications/:id
│  ├─ /calendar
│  ├─ /tasks
│  ├─ /agentic-tasks          [자율 작업 목록·상세·타임라인]
│  │  └─ /agentic-tasks/:id
│  ├─ /infra
│  │  ├─ /infra/targets/:id
│  │  └─ /infra/incidents/:id
│  ├─ /memory
│  │  └─ /memory/:id
│  └─ /knowledge
└─ /settings
   ├─ /server                  [운영 중 서버 설정: PostgreSQL·Redis 연결 설정, 시간대, UI 언어]
   ├─ /character               [캐릭터 목록·생성·전환·설정 복제·패키지]
   │  ├─ /character/:id         [결합 버전·Live2D·성격·감정]
   │  └─ /character/:id/speech  [음성 구성·표현·바인딩·미리 듣기]
   ├─ /appearance              [레이아웃 팩·의미론적 토큰 기반 내장/커스텀 컬러 스킴]
   ├─ /providers               [AI 소스(OpenAI-compatible · CSI TTS Adapter · 번들 온디바이스 tinyasr STT) · LLM / STT / TTS / Embedding / Vision]
   ├─ /integrations            [MCP / native adapters]
   ├─ /permissions             [도구·역할·리소스]
   ├─ /monitoring              [대상·룰·주기·의존성]
   ├─ /automation              [행동·반복·방해금지]
   ├─ /notifications           [Firebase·Push(서버 설정 파일)·SMTP·Webhook·MQTT]
   ├─ /memory                  [TTL/임시/검색·삭제]
   ├─ /security                [Passkey/OIDC/기기/세션]
   ├─ /diagnostics            [진단 설정: 콘텍스트 캡처 설정·스트림별 조회·내보내기]
   ├─ /operations              [메트릭·큐·비용·감사]
   └─ /backup                  [상태·백업/복원·비상 관리]
```
경로는 권장 계약이며 SPA 라우터 기준, API 권한은 서버에도 동일하게 강제. 인박스와 작업 결과/장애는 딥링크 지원, 인증 후 원래 목적지 복귀(allowlisted same-origin path only).

## 2. 일반 사용 화면

데이터 화면(서버·인시던트·일정·할 일·인박스 등)과 대화 화면의 `WidgetRail`은 MCP가 제공한 Jinja2 템플릿 또는 가이드라인 기반 위젯으로 표시한다(ADR-015/016/019/038). 대화 응답의 모든 위젯 part는 채팅 말풍선과 분리된 `WidgetRail`에만 표시하고, 말풍선과 대화 이력의 메시지 본문은 텍스트만 표시한다. 위젯은 읽기 전용이며 상호작용이 필요한 모달은 별도 ADR로 결정한다. `WidgetRail`과 대화 이력의 위젯 영역은 각 위젯의 수동 닫기(`닫기`)와 보이는 위젯이 2개 이상일 때 현재 위젯 세트 전체 닫기(`모두 닫기`)를 제공한다. 닫힘 상태는 현재 위젯 세트에만 적용하고 텍스트만 있는 후속 턴에서는 유지하며, 새 위젯 세트·새로고침·대화 전환·다른 기기에서는 초기화한다(ADR-051). 데이터 화면 위젯의 구체적 배치·디자인과 `WidgetRail` 내부 레이아웃·디자인은 구현 시 정한다.

| 화면 | 정보/주요 동작 | 필수 상태 |
|---|---|---|
| 메인 | 활성 캐릭터·전환, 대화 입력, 음성 모드, 보이스 출력 토글(보이스 재생 ↔ 보이스 생성하지 않음), 첨부, 일시정지/취소, Normal/SFW/음성 어시스턴트 모드 전환, 임시 대화 | 연결/마이크/카메라/공유/응답·TTS, 전환 대기/실패·최신 버전, 음성 중단/텍스트 폴백, SFW(Live2D·TTS·음성 입력 비활성), 음성 어시스턴트(PTT만 입력, 텍스트·첨부·카메라·화면 공유 없음), 비상 모드 |
| 대화 이력 | 검색/캐릭터/기간 필터, 이전 대화, 삭제 | 원래 캐릭터·출처, 원문 TTL, 임시 대화 제외, 복구/미연결; 이력 열람이 활성 캐릭터/자동 recall을 바꾸지 않음 |
| 인박스 | 등급·읽음·확인·필터, 확인/관련 기록 | 미확인 CRITICAL, 이미 발송된 전달 이력 |
| 일정 | 일/주/월, 외부 일정, 등록/변경/삭제 | 시간대, 반복 일정/실행 상태, 동기화 실패 |
| 할 일 | 목록, 완료, 마감, 우선순위, 수정/삭제 | 연동 출처 및 오류 |
| 작업 | 작업 목록(상태·다음 트리거·마지막 실행), 채팅·폼 생성, 정의·권한 편집, 작업 공간, 실행 타임라인(단계·도구 호출·판정 이유·마일스톤·예산), 일시정지/재개·일회성 승인 응답, 템플릿 | 실행/대기/일시정지/실패/예산 소진, 권한 거부·승인 대기, 버전 고정, 템플릿 적용 |
| 서버 | 대상 건강, 최신 지표, 의존성·인시던트 | 정상/주의/장애/알 수 없음·마지막 수집 시간 |
| 인시던트 | 근거, 시간, 영향, AI 요약, 해결 제안 | 확인 사실과 원인 후보·신뢰도·미해결 질문, 수동 확인과 실제 복구 구분 |
| 기억 | 공유/캐릭터·영역/유형별 검색, 상세 출처/신뢰도, 고정·수정·삭제 | 현재 조회 범위·원래 캐릭터, 충돌/만료/인덱스 지연, 임시 모드 설정; 다른 캐릭터 자동 조회 기본 차단 |
| 지식 | 문서 등록/검색/출처, 색인 상태 | 보안·권한·최신성 |

### 대화와 이력 ([#7](https://github.com/CultrCamp/PDA/issues/7), [#8](https://github.com/CultrCamp/PDA/issues/8), [#9](https://github.com/CultrCamp/PDA/issues/9), [#13](https://github.com/CultrCamp/PDA/issues/13), [#33](https://github.com/CultrCamp/PDA/issues/33), [#34](https://github.com/CultrCamp/PDA/issues/34))

- 음성 입력을 켜기 전에 마이크 권한과 지원 모드를 보여 준다. 거부·철회 시 텍스트 입력을 유지한다. 모바일에서는 화면 잠금·백그라운드 마이크와 자동 재생 제한을 알린다. 번들 온디바이스 STT(tinyasr)가 선택되면 오디오는 서버로 보내지 않고 브라우저에서 전사하며, 컨테이너의 전체 언어 모델 중 사용자 언어 설정에 맞는 모델을 로드한다. 자동 설정은 영어를 초기 모델로 로드하고 `tinylid` 자동 감지로 확실한 언어 모델로 전환하며, VAD는 tinyasr 내장 Silero VAD를 항상 사용한다. 모델 로드·자동 감지·VAD 상태와 실패는 음성 입력 상태에 표시하고, 실패 시 텍스트 입력을 유지한다([ADR-047](adrs/ADR-047.md), [스펙](specs/tinyasr-stt-provider-spec.md)).
- 첨부 파일마다 형식·크기 제한과 만료·삭제 상태를 표시한다. 카메라와 화면 공유는 사용자가 직접 시작하며 사용 중에는 중지 버튼을 계속 표시한다.
- 이력은 서버 타임존의 날짜로 검색하고 이전 대화를 다시 열 수 있다. 임시 대화에서는 기존 기억 조회를 켜거나 끌 수 있고 외부 Provider의 보존 범위를 안내한다.

### 자율 작업 ([#153](https://github.com/CultrCamp/PDA/issues/153), [#155](https://github.com/CultrCamp/PDA/issues/155), [#159](https://github.com/CultrCamp/PDA/issues/159), [#160](https://github.com/CultrCamp/PDA/issues/160), [#161](https://github.com/CultrCamp/PDA/issues/161), [#162](https://github.com/CultrCamp/PDA/issues/162), [#164](https://github.com/CultrCamp/PDA/issues/164), [#165](https://github.com/CultrCamp/PDA/issues/165))

명시적인 지시는 채팅에 초안 카드로 보여 주고 바로 활성화한다. 트리거나 권한처럼 누락 시 위험한 항목만 한 번 묻는다. 반복 의도가 불분명하면 등록을 제안하고 사용자가 수락할 때 생성한다. 템플릿을 적용할 때는 권한과 트리거를 보여 준다.

목록과 상세에는 서버 타임존의 다음 실행 시각을 표시한다. 상세에서 진행 메모·발견·다음 단계·참조를 열고 타임라인과 함께 실행별·일일 예산 사용량을 확인한다. 예산이 소진되면 일시정지 이유와 증액·재개 방법을 안내한다. 채팅에서도 최근 실행을 조회하거나 작업을 멈추고 재개할 수 있다. 편집 화면은 진행 중인 버전과 다음 실행에 적용할 버전을 구분한다. 사용자는 실행을 취소하거나 완료 근거를 확인한 뒤 작업을 다시 열 수 있다([#154](https://github.com/CultrCamp/PDA/issues/154)). 인박스·채팅·타임라인에서 같은 요청에 응답하면 다른 화면에도 응답과 재개 결과를 표시한다([#158](https://github.com/CultrCamp/PDA/issues/158)). 보고 등급과 채널은 작업별로 지정한다([#156](https://github.com/CultrCamp/PDA/issues/156)).

## 3. 모드별 표시 계약
| 모드 | 데스크톱 | 모바일 |
|---|---|---|
| Normal | 기존 Companion 6대 영역 레이아웃. 캐릭터 위(응답)·아래(내 발화/입력) 오버레이, 상·하단 크롬 바와 수동 표정 선택 없음, 메시지 입력줄 항상 표시. 접속 상태는 좌측 사이드바 하단, 우상단 고정 `설정` 오버레이 버튼으로 설정 화면(보안·Provider·캐릭터) 진입. Live2D 캐릭터, TTS, 음성 입력(PTT/STT) 사용. `ChatTopBar`에 Normal/SFW 전환 컨트롤 표시. | 모바일 Companion 레이아웃. 모델 중심 + 하단 입력, 동일 오버레이(상·하단 크롬 바 없음). 접속 상태는 하단 네비게이션 바에 표시. Live2D 캐릭터, TTS, 음성 입력(PTT/STT) 사용. `ChatTopBar`에 Normal/SFW 전환 컨트롤 표시. |
| SFW | 캐릭터 Live2D 미표시·미실행, TTS 합성·재생과 음성 입력(PTT/STT) 비활성. `ChatDrawer`가 `CompanionStage` 영역까지 확장되어 채팅창이 Live2D 영역 전체를 차지한다. 나머지 영역(`AppSidebar`, `ChatTopBar`, `WidgetRail`, `ChatComposer`)은 유지한다. | 동일 원칙. Live2D 영역을 채팅이 차지하고 TTS·음성 입력을 비활성화한다. |
| 음성 어시스턴트 | Companion 레이아웃과 캐릭터 Live2D, TTS, PTT 음성 입력을 유지한다. `ChatComposer`에는 PTT 버튼만 입력 컨트롤로 남기고 텍스트 입력·첨부·카메라·화면 공유·전송 버튼을 표시하지 않는다. 대화 목록과 `WidgetRail`은 유지한다. | 동일 원칙. 모바일에서도 PTT만 남기며, 마이크·STT를 사용할 수 없으면 상단바에서 Normal로 전환해 텍스트를 입력한다. |

`Normal`/`SFW`/음성 어시스턴트 모드는 `ChatTopBar`에서 전환하고 기기별로 저장한다. 서버 전역 동기화나 다른 기기 전파는 하지 않으며, 저장값이 없거나 알 수 없으면 Normal로 동작한다. SFW 요청에서는 서버가 TTS 합성을 생략한다. 음성 어시스턴트 모드는 TTS를 유지하므로 턴 요청과 PTT 음성 세션을 기존 `normal` 모드로 전달하고, 전환 시 대기 중인 첨부를 비우고 활성 카메라·화면 공유를 중지한다. 두 모드 모두 표현·입력 계층에만 적용하며 대화 이력·기억·감정 상태·활성 캐릭터 선택은 바꾸지 않는다. `Assistant`/`Dashboard`/`Mini`/`Ambient` 모드는 제거한다(ADR-019 추가 승인).

기본 레이아웃 팩 `Affection`에서 PC는 좌측 네비게이션(접속 상태 포함) + 주 패널, 모바일은 주요 화면 하단 네비게이션(접속 상태 포함) 및 더보기. 레이아웃 팩과 컬러 스킴(6개 스킴 20종 내장 프리셋(Day of Seoul 4·Catppuccin 4·Rosé Pine 3·Flexoki 2·Tokyo Night 4·Kanagawa 3)·`Affection/Dark`, `{SCHEME_NAME}/{PALETTE_NAME}` 커스텀 컬러 스킴)은 설정의 `/settings/appearance`에서 고르며 즉시 적용한다. 컬러 스킴은 의미론적 디자인 토큰 계약을 따르고 41개 `--color-*` 의미론적 토큰(필수 15·파생 26)으로 적용한다(ADR-018, ADR-027). 모션 감소·캐릭터 위치/줌·Normal/SFW/음성 어시스턴트 모드는 기기별 저장한다. 2026-12-26 사용자 결정으로 레이아웃 팩(`Affection` 단일)·컬러 스킴 선택도 기기 로컬(`localStorage`)에 저장하며 서버 전역 동기화는 포함하지 않는다. 활성 캐릭터 선택은 서버 전체에 전역 적용한다(ADR-018). 음성과 표정·동작·립싱크는 같은 검증된 발화 계획과 기능 손실 정보를 사용하고 실제 오디오 재생 클록에 맞춘다. 라이선스·출처 고지 페이지 `/licenses`는 로그인 화면과 설정 메뉴에서 진입하고 인증 없이 표시한다(ADR-028).

## 4. 관리 화면 요구사항
| 기능 | 입력 및 행동 | 검증/피드백 |
|---|---|---|
| Character | 고정 ID의 캐릭터 생성/전환/설정 복제, Live2D·성격·음성 1:1:1 결합/버전, 모션 감소, 패키지 import/export, 캐릭터 카드 기반 성격 말투·Voice Style Description 채우기 | 원작자·라이선스/형식/preview·필수 자산, 현재 전역 활성·충돌/실패, 핵심 인격 편집은 사용자만; 복제에 경험 미포함; 카드 채우기는 성격 말투와 Voice Style Description만, 말하기 스타일(`style`)은 수동 입력 |
| Appearance | 레이아웃 팩, 내장·커스텀 컬러 스킴 선택·추가·수정·삭제, 파생 토큰 오버라이드, 기본값 복원 | 즉시 적용·전역 저장 및 동기화·잘못된 값 기본값 폴백·`{SCHEME_NAME}/{PALETTE_NAME}` 표기·입력 검증·WCAG 2.2 AA 대비 경고·키보드/모바일 |
| Licenses | 프로젝트·웹/서버 런타임 라이브러리·내장 컬러 스킴·번들 캐릭터 자산·업스트림 고지 조회, 라이선스 전문 펼치기, 출처 링크 열기 | 인증 서비스 장애 시에도 정적 표시·런타임 외부 요청 없음·매니페스트와 의존성/자산 정합성·키보드/모바일/컬러 스킴 토큰 |
| Character Speech | 표현력·따뜻함·장난기·절제·속도·비언어 발성 빈도/종류별 OFF, 감정별 보정, 주/대체 바인딩, 고급 매핑 | 모델 독립 항목과 검증된 선언형 매핑, 원문 보존·DSP 기본 OFF·손실/필수 조건, 즉시 적용·선택적 미리 듣기, 일반 수정은 다음 발화 |
| Speech Evaluation | 같은 음성/문장의 기본 TTS·캐릭터 기본·캐릭터+감정/의도를 무작위 순서로 블라인드 비교, 한국어/한영 혼용·숫자·약어 | 사용자 캐릭터성 판단·자연스러움/의미 보존, 지연 구간별 p50/p95·실험 버전·비용, 미검증 표시; 파일럿 후 합격 수치 확정 |
| Providers | OpenAI-compatible 소스, 독립 CSI TTS 소스, Decision Provider(REST `/v1/decisions`·SystemOne `/typesafe/v1/systemone`) 등록(endpoint/write-only 키), 번들 온디바이스 tinyasr STT(자동 등록, 컨테이너 전체 언어 모델, 영어 기본 초기 모델·자동 감지, 활성/비활성·인식 언어 설정만), AI 기능(LLM/STT/TTS/Embedding/Vision)별 모델 선택, capability test, fallback, Unlimited/Soft/Hard 및 단위 | 비밀 write-only, 명시적 테스트, 1-request 슬롯 상태·운영자 해제(검색/날씨는 MCP, 알림은 서버 설정 파일로 분리). Decision Provider 연결 검사는 어댑터 설정 검증과 Base URL 연결 확인이며 판정 평가 호출은 아니다. 번들 STT는 `번들`·`온디바이스`·`자동 감지`·`VAD` 배지와 활성 토글·인식 언어 선택만 제공하고 편집·검사·삭제·YAML 기록 대상이 아니며 초기 설정 Provider 검사 통과로 계산하지 않는다 |
| Integrations | 데이터소스별 MCP(일반/번들 구분), STDIO/HTTP/Native, command/작업 디렉터리 allowlist(서버 설정, 화면은 안내와 거부 오류 표시), MCP 2026-07-28 표준(요청별 `_meta`, `server/discover`, JSON/SSE, STDIO 줄 구분)과 레거시 `initialize` 핸드셰이크 호환, MCP HTTP endpoint·OAuth2 토큰 URL은 HTTPS와 SSRF 목적지 검증(사설·루프백 주소는 별도 설정 없이 허용, metadata·link-local 등 차단, TLS 인증서 검증·리다이렉트 금지·DNS pinning 유지), write-only 비밀값 입력과 인증 방식(none/Bearer/Header/Query/OAuth2 Client Credentials·Authorization Code), OAuth2 항목은 기본 접힘 `MCP HTTP 인증` 아코디언의 선택 입력과 서버 자동 메타데이터 검색·CIMD·Dynamic Client Registration, enabled, 자동 판단된 위젯 지원 상태, tools·위젯 템플릿/가이드라인·프롬프트·리소스·리소스 템플릿. 번들 MCP(시계·달력·일정)는 기본 제공·등록 불필요, 활성/비활성만 | 등록→발견→활성화→즉시 사용; 비밀값은 저장 후 미표시; OAuth2 빈 항목은 서버가 자동 설정하고 실패 시 원인 안내; 위젯 지원 자동 판단(별도 토글 없음)과 자동 반영된 템플릿/가이드라인·도구 권한 요약 표시; 프롬프트·리소스 개수 배지와 이름·설명·인수·URI·템플릿·MIME 타입·비활성 배지 패널, 매니페스트 새로고침 시 함께 갱신; OAuth2 Authorization Code 인증 시작·콜백 결과 안내; loading/empty/error/denied/stale/degraded 상태; 번들 MCP는 기본 목록에 표시 |
| Permissions | role/tool/resource/policy | 상위 DENY 잠금, effect/감사 로그 |
| Monitoring | target, type, labels, interval, threshold, deps, SSH 제한 template | 연결 검사 결과·마지막 시각, 상태 변경 도구 제공 금지 |
| Automation | schedule/timezone, events, quiet hours, priorities, caps | 다음 실행 시간, 반복/중지, 재알림 |
| Notification | 기기별 구독 등록·갱신·삭제, 등급별 전달 채널과 대체 경로 | 테스트 발송, 영구 실패로 비활성화된 구독, 민감내용 옵션 |
| Memory | 공유/캐릭터 범위, TTL, 임시 mode recall, retention, search/reindex, export/delete | 삭제 범위·원문/기억·설정 패키지/개인 백업 분리, 출처 접근권·충돌 확인 |
| Security | Passkey 등록/철회(BE/BS 종류 표시), OIDC IdP Discovery/JWKS 및 연결, 디바이스 등록·이름 변경·신뢰·폐기, session revoke, recovery | 보안 변경 전 WebAuthn UV 재인증, 미연결 계정 거부, IdP 장애 시 등록된 Passkey·복구 안내, 인증 모드 표시와 disabled 경고, 디바이스 보증 수준·신뢰 만료·키 상태 표시(원문 키·토큰 비노출) |
| Operations | provider latency/errors, job queue, incident, worker, usage, quota, audit | 정량 데이터와 estimated cost 구분, 비밀/원문 미표시 |
| Backup | backup job, snapshot age, emergency state, restore/export, conflict view | 비상 스냅샷과 정기 백업별 복구 시점·소요 시간, 충돌·실패와 재동기화 상태 |
| Diagnostics | 캡처 켜기·끄기, 보존 기간, 저장량, 캡처 전체 삭제, 스트림 목록(대화·작업 실행), 단계별 구성 요소 조회, 원본·가림 JSON 내보내기 | 캡처 없음과 이유, 잘림, 임시 대화 미캡처 안내, 저장소 불가·비어 있음 상태, 내보내기 감사 기록 |

### 설정 화면 세부 동작

- **서버 설정** 초기 설정이 완료되기 전에는 `초기 설정` 탭으로 `/setup`을 이어간다. 초기 설정이 완료되면 운영 중 설정 화면의 `서버 설정` 탭에서 PostgreSQL·Redis 연결 설정을 표시·검증하고, 서버 전역 IANA 타임존과 UI 언어를 표시·변경한다. 시간대와 UI 언어 변경은 설치용 YAML과 DB에 함께 저장하고 재시작 없이 적용한다. Provider 설정과 설치용 YAML 생성·완료는 `/setup` 초기 설정 화면에서만 제공한다([ADR-026](adrs/ADR-026.md), [ADR-033](adrs/ADR-033.md), [ADR-034](adrs/ADR-034.md)).
- **캐릭터** ([#10](https://github.com/CultrCamp/PDA/issues/10), [#11](https://github.com/CultrCamp/PDA/issues/11), [#12](https://github.com/CultrCamp/PDA/issues/12), [#56](https://github.com/CultrCamp/PDA/issues/56), [#87](https://github.com/CultrCamp/PDA/issues/87)) 모델 선택 항목에 모델명·원작자·라이선스를 함께 표시한다. 등록·상세에서 캐릭터 카드와 성격 말투를 따로 편집한다. 카드로 채우면 성격 말투(`tone`)와 영문 자연어 음성 스타일 설명(`Voice Style Description`)을 함께 채우고, 사용자가 확인·수정한 뒤 저장한다([ADR-052](adrs/ADR-052.md)). `Voice Style Description`은 여러 줄 텍스트로 편집하고 클립보드로 복사할 수 있으며 TTS Provider 음성 구성과 독립적으로 저장된다. 음성과 말하기 스타일(`style`)은 캐릭터 음성 설정에서 직접 선택·입력한다([ADR-020](adrs/ADR-020.md) 유지). 성격 이력에서 원문·보정안·적용 버전을 구분하고 복원할 수 있다.
- **화면 설정** ([#83](https://github.com/CultrCamp/PDA/issues/83), [#85](https://github.com/CultrCamp/PDA/issues/85), [#131](https://github.com/CultrCamp/PDA/issues/131)) Penpot `PDA` 디자인을 옮긴 `Affection` 레이아웃 팩 하나를 제공한다. PC는 왼쪽 탐색 메뉴와 주 패널, Fold는 중앙 힌지 32px 거터를 비운 2단, 모바일은 하단 5탭과 설정 허브 드릴다운 구조다. 알 수 없는 레이아웃·이전 저장값(`default`/`topbar`/`split`)은 `affection`으로 폴백한다. 내장 컬러 스킴은 6개 스킴 20종 내장 프리셋(Day of Seoul 4·Catppuccin 4·Rosé Pine 3·Flexoki 2·Tokyo Night 4·Kanagawa 3)과 `Affection/Dark`, 기본값은 `Catppuccin/Latte`다. 스킴별로 팔레트를 묶고 커스텀 컬러 스킴 추가·수정·삭제, 필수 15토큰 편집·25 파생 오버라이드·미리보기·대비 경고·6개 스킴 출처/라이선스 고지를 제공한다. 중복·예약 이름(`Day of Seoul`, `Catppuccin`, `Rosé Pine`, `Flexoki`, `Tokyo Night`, `Kanagawa`, `Affection`)은 해당 입력에 연결하고 형식 오류는 저장을 막는다. 선택과 커스텀 정의는 기기 로컬(`localStorage`)에 저장한다(2026-12-26 사용자 결정, 서버 전역 동기화 미포함). 설정 화면 라벨은 `캐릭터 · 음성`, `화면 설정`, `AI Provider`, `연동 · MCP`, `권한 · 정책`, `보안 · 인증`, `운영 · 감사`, `백업 · 비상` 등 디자인 명칭을 사용한다.
- **메일** ([#92](https://github.com/CultrCamp/PDA/issues/92)) 연동 설정에서 계정별 SMTP·IMAP 사용 여부와 활성 상태, 읽기·쓰기 설정을 조회·수정한다. 수신자 허용 목록이 비면 발송할 수 없다고 안내한다. 저장된 비밀번호는 표시하지 않는다. 메일 MCP 통합은 여러 개를 등록·활성화할 수 있으며, 각 통합은 이름·활성 상태·계정 범위를 독립적으로 가진다.
- **MCP 연동** ([#182](https://github.com/CultrCamp/PDA/issues/182)) 목록 카드는 제공 방식(번들/사용자), 전송 방식, endpoint 또는 command·args·작업 디렉터리, 인증 방식과 비밀값 저장 여부, 도구 권한 요약, 활성 상태와 자동 판단된 위젯 지원을 표시한다. MCP 클라이언트·서버는 2026-07-28 표준과 레거시 핸드셰이크를 함께 지원하며 화면 문구·상태 계약은 바뀌지 않는다. 등록 모달과 카드 내 편집 폼에서 비밀값을 직접 입력(write-only)하고 인증 방식을 고른다. `MCP HTTP 인증`은 기본 접힌 아코디언으로 제공하고 요약에 현재 인증 방식을 표시하며, OAuth2 항목은 비워두면 서버가 메타데이터 검색·CIMD·Dynamic Client Registration으로 자동 설정한다. OAuth2가 아닌 인증 방식의 필수 입력 검증은 유지한다. OAuth2 Authorization Code 통합은 `OAuth2 인증 시작`으로 인증 URL을 열고 콜백 결과를 설정 화면에 표시한다. 번들 MCP는 활성/비활성만 전환한다. 비활성 통합의 위젯 패널은 활성화 후 사용할 수 있다고 안내하고, 도구·위젯 패널은 발견 결과와 자동 반영된 템플릿·가이드라인을 표시한다. 등록 후 발견 실패 시 저장된 통합을 유지하고 오류를 안내한다. 목록 로드 실패는 재시도, 인증 거부는 재시도 차단, 오프라인·갱신 실패는 마지막 목록 유지(stale)로 구분한다.
- **운영** ([#41](https://github.com/CultrCamp/PDA/issues/41), [#108](https://github.com/CultrCamp/PDA/issues/108)) Provider별 대기 건수와 사용 중인 슬롯 수, 큐 포화로 거부한 요청 수를 구분한다. 비용은 과금 단위·가격표 버전과 함께 표시한다.
- **라이선스** ([#142](https://github.com/CultrCamp/PDA/issues/142)) 고지 기준일과 프로젝트 소스 제공 안내를 표시한다.
- **진단 설정** ([#193](https://github.com/CultrCamp/PDA/issues/193), [ADR-032](adrs/ADR-032.md)) 모델에 보낸 입력을 단계별로 보고 스트림별로 내보낸다. 본문 가림 내보내기는 길이와 해시만 담는다. 임시 대화는 캡처하지 않는다. 캡처된 원문은 단계를 열 때만 불러온다.

## 5. 주요 흐름
1. 최초 설치([#120](https://github.com/CultrCamp/PDA/issues/120), [#121](https://github.com/CultrCamp/PDA/issues/121))에서는 설치용 YAML이 없으면 서버가 초기 설정 모드로 기동해 `/setup` 1단계에서 STDOUT의 Setup Token으로 보호된 PostgreSQL·Redis 연결(개별 필드), 서버 주소, 시간대(검색 가능한 드롭다운, 기본값은 브라우저 시스템 타임존), UI 언어(기본값은 브라우저 로케일을 지원 언어로 매핑한 값), `파일 저장소` 영역에서 `시스템 파일 I/O`(`system_file_io`)와 `S3 호환`(`s3_compatible`) 중 하나를 선택해 입력받고 서버 연결 정보와 함께 YAML에 원자적으로 저장한 뒤 다시 시작한다. `시스템 파일 I/O`는 루트를 입력하고, `S3 호환`은 선택 시에만 endpoint·region·bucket·prefix·액세스 키 ID·시크릿 액세스 키·경로 방식 주소 사용(path_style) 필드를 조건부로 표시하며 시크릿 액세스 키는 쓰기 전용(write-only)으로 다시 표시하지 않는다. S3 endpoint에는 별도 허용 목록이나 사설 네트워크 허용 UI를 두지 않는다. 파일 저장소는 선택한 어댑터로 실제 쓰기·읽기·삭제 가능성을 검증(probe)하며, 검증·저장에 실패하면 기존 YAML을 보존하고 초기 설정을 완료하지 않는다. UI 언어 선택을 바꾸면 화면에 즉시 적용되고 저장된 언어는 재시작 뒤에도 유지되며 운영 중 서버 설정에서도 바꿀 수 있다([ADR-034](adrs/ADR-034.md)). 이어서 일회용 토큰으로 Passkey를 등록하고, 등록 후 새로고침하면 인증된 세션에서 서버 연결 정보 확인과 Provider 테스트를 이어간다. 2단계는 파일 저장소를 편집하지 않고 1단계에서 저장한 `file_storage` 설정과 S3 비밀값을 노출하지 않고 보존한다. [설치 조건](srs/FR-24-25-26.md)을 충족하면 서버에 YAML을 저장한다. 실패하면 원인과 재시도 동작을 표시한다. 성공하면 초기 설정을 닫고 파일 내용이나 키를 노출하지 않는다. 초기 설정 완료 전에는 `초기 설정` 탭으로 `/setup`을 이어가고, 완료 후 운영 중 설정 화면의 `서버 설정` 탭은 PostgreSQL·Redis 연결 설정을 표시·검증하고 서버 타임존과 UI 언어를 표시·변경하며 `/setup`의 Provider 설정·설치용 YAML 생성과 중복되는 항목을 두지 않는다([ADR-026](adrs/ADR-026.md), [ADR-033](adrs/ADR-033.md), [ADR-034](adrs/ADR-034.md)). 번들 온디바이스 STT Provider는 초기 설정 YAML에 기록하지 않고 Provider 연결 검사 통과 조건으로 계산하지 않으며, 검사를 통과한 사용자 Provider가 하나 이상 있어야 초기 설정을 완료할 수 있다([ADR-047](adrs/ADR-047.md)). 재기동 후 로그인해 일반 설정에서 OIDC 연결, 캐릭터와 음성 구성, 모니터링·MCP 설정과 Push 테스트를 진행한다.
2. 로그인·디바이스: Passkey 또는 선택 OIDC redirect→callback 검증→기존 계정 연결 확인→제한 세션 생성→목적지. 신규 디바이스는 로그인만으로 신뢰하지 않고 `이 기기 등록`에서 WebAuthn UV와 디바이스 키 등록을 거쳐 신뢰 디바이스가 된다. 신뢰 디바이스는 유휴·절대 만료 후 소유 증명으로 무로그인 세션을 재개하고, 디바이스 신뢰 만료·키 손실·저장소 초기화 시 재등록한다. 민감 작업은 최근 WebAuthn UV Step-up을 거친다. 실패 시 복구 링크·다른 등록 인증 방식. CF Access는 외부 진입 계층으로 별도 처리.
3. 대화: 활성 캐릭터/설정 버전 고정→입력 모드 선택→메시지 생성→검증된 문장/자연스러운 구절→감정 엔진 상태와 Director 계획→stream/표정/음성→취소 또는 완료→원래 캐릭터의 일반 대화 이력/기억 정책. 임시 모드는 헤더에 지속 표시, 공유/캐릭터 영역 모두 장기 학습 금지.
4. 도구([#22](https://github.com/CultrCamp/PDA/issues/22), [#168](https://github.com/CultrCamp/PDA/issues/168), [#177](https://github.com/CultrCamp/PDA/issues/177))는 실행 대상·영향과 결과를 표시한다. 내부 호출 조각과 도구 원문은 대화에서 숨긴다. 도구 비활성·미등록, 범위 초과·정책 거부, 잘못된 입력, 시간 초과, 도구 연동 장애, 모델 응답 실패와 호출 한도 초과를 구분해 후속 행동을 안내한다. 취소하면 미완성 답변을 지우고 취소 상태를 표시한다. 위젯은 답변이 끝나기 전에 `WidgetRail`에 한 번 표시하고 이력을 다시 열 때 저장한 결과를 사용한다.
5. 장애: sensor rule→인시던트→즉시 기본 알림→AI 분석 예약→관련 화면 업데이트→확인/복구.
6. 장애 모드: 배너와 제한 목록, 마지막 동기화 및 복구 단계, 기존 대화/기기에서 가능한 기능만. 인증 자동 해제 없음.
7. 데이터 관리: 검색→기억 상세→수정/삭제/고정→저장 성공/실패→색인 상태. 원문 삭제와 별개 기억 삭제 범위를 안내.
8. 캐릭터 전환: 대상 묶음 선택→사전 검증/로딩→서버 전역 활성화를 원자적 적용→기존 답변·음성·연출 중단/지연 이벤트 폐기→모든 기기 resync→새 캐릭터 다음 발화. 실패하면 기존 묶음 유지·이유 표시. 기존 경험을 삭제/덮어쓰거나 외부 업무를 자동 재실행하지 않는다.
9. 설정 수정/복제: 대상 캐릭터 확인→표현/바인딩/매핑 검증→저장·선택적 미리 듣기→다음 발화부터 새 버전. 설정 복제는 새 ID와 초기 경험을 만들고, 기존 경험 복제를 제공하지 않는다. 모델 파일만 업데이트할 때는 같은 ID/기억을 유지한다.
10. 패키지: 기억·경험·자격 증명 없는 설정과 권한 확인 자산/참조만 내보내기→가져오기 검사/preview→명시 적용. 기본 패키지를 개인 데이터 백업/복원으로 표시하지 않는다.
11. 작업: 채팅 또는 폼으로 작업 정의·트리거·권한·예산 설정→활성화→수동·스케줄·이벤트 트리거→durable job 실행→도구 호출마다 auto-permission 판정과 이유 기록→단계 건너뛰기·일회성 승인은 인박스·채팅·타임라인에서 응답→마일스톤·완료 시 장기기억 저장과 보고→타임라인·알림으로 확인.

12. 일반 설정을 가져올 때는 버전과 호환성을 검사하고 비밀값을 가린 변경 내역을 보여 준다. 적용 결과와 오류를 표시하며 설치용 YAML 및 개인 백업과 구분한다([#35](https://github.com/CultrCamp/PDA/issues/35)).
13. MCP 연동([#182](https://github.com/CultrCamp/PDA/issues/182)): 전송 방식·인증·비밀값 입력으로 등록→도구·프롬프트·리소스 발견→활성화→도구·위젯·프롬프트·리소스 확인→사용. OAuth2 항목을 비워두면 서버가 메타데이터 검색·클라이언트 자동 등록(CIMD 우선, Dynamic Client Registration fallback)을 수행한다. OAuth2 Authorization Code는 인증 시작→IdP 콜백→토큰 저장→도구 재발견. 발견 실패·주소 형식(HTTPS) 오류·인증 필요는 원인을 구분해 표시하고 저장된 통합은 유지한다.

## 6. UI 상태 및 접근성
모든 비동기 기능은 loading/success/empty/error/permission denied/stale/degraded 상태를 제공. `WidgetRail`의 위젯 part는 렌더 완료 전까지 로딩 상태를 표시하고 렌더 실패·타임아웃 시 위젯을 생략한 텍스트만 표시한다. 위젯 닫기 컨트롤은 키보드로 조작할 수 있고 접근성 이름을 제공한다. 음성 없이 모든 기능 접근 가능. 음성 어시스턴트 모드는 선택적 입력 모드이며, 마이크·STT를 사용할 수 없으면 키보드로 Normal 모드로 전환해 텍스트 입력으로 모든 기능을 사용할 수 있어야 한다. 키보드 탐색, focus, 명도 대비, 버튼 레이블, 모션 감소와 음소거 지원. 스트리밍 partial과 최종을 명확히 구분, 연결 끊김 시 재접속·재생/재실행 중복 방지.
채팅 전송 후 새 응답이 도착할 때까지 입력 메시지와 첨부를 유지하고, 전송 버튼은 비활성 상태와 원형 진행 표시로 대기 상태를 나타낸다. 응답 성공 시 입력·첨부를 초기화하고, 실패·취소 시에는 입력 메시지를 유지해 편집·재전송할 수 있게 한다. 서버가 degraded 또는 unavailable 상태이면 원인을 서버·브라우저 콘솔에 비밀값·대화 원문 없이 기록한다.
보이스 출력 토글은 "보이스 재생" ↔ "보이스 생성하지 않음" 두 상태를 표시하며, 텍스트 입력 턴과 음성 턴에 동일하게 적용한다. 토글 상태는 세션 범위로 유지하고 새로고침 시 기본 "보이스 재생"으로 돌아간다. "보이스 생성하지 않음"으로 끄면 진행 중인 재생과 현재 턴의 남은 음성 합성을 즉시 중지하고, 이후 턴은 서버가 TTS 생성을 건너뛴다. SFW 모드에서는 이 토글과 음성 입력(PTT/STT)을 비활성화하고 서버 TTS 합성을 생략한다. 음성 어시스턴트 모드에서는 이 토글과 PTT를 Normal과 동일하게 사용한다. 텍스트 턴의 음성은 해당 응답의 실시간 이벤트 스트림으로 임시 전달되며 대화 이력·커서 재생·백업에 포함하지 않는다(오디오 비영속).
응답 텍스트의 LaTeX 수식($...$, $$...$$)은 KaTeX로 렌더링하고, 잘못된 수식은 원문을 표시한다.
PWA service worker는 민감 API 응답과 비밀을 캐시하지 않음, 신규 버전 stale cache 파기, 알림 거부 시 인박스 사용. 설치/Push 기능이 브라우저 환경에서 지원되지 않으면 제한 표시.

설정과 미리 듣기에서는 모델·음성·언어·리전 조합별로 문서 근거, 실측 여부, 미확인 항목을 구분한다. 적용·근사·생략한 표현과 매핑 버전을 표시한다([#47](https://github.com/CultrCamp/PDA/issues/47), [#48](https://github.com/CultrCamp/PDA/issues/48)). 필수 조건 미충족이나 음성 중단은 대화 화면에도 표시한다. 설정된 대체 음성이 없으면 텍스트를 제공한다. 일부 재생 실패 후 전체 문장을 자동 반복하지 않는다. 재접속/재시작 시 일시 음성·연출을 이력에서 재생하지 않는다. 캐릭터 선택/전환/종류별 발성 OFF/평가도 키보드로 조작 가능해야 한다. 실제 합성·미리 듣기에는 사용자 허용 범위와 Provider 예산을 적용한다.
