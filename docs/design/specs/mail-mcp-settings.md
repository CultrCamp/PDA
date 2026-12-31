# 메일 MCP 설정·추가 UI와 다중 활성화 설계

기준일: 2026-12-27 | 관련 문서: [IA §4 메일](../../IA.md), [mail-mcp-spec](../../specs/mail-mcp-spec.md), [FR-11](../../srs/FR-11.md), [FR-16](../../srs/FR-16.md), [ADR-016](../../adrs/ADR-016.md), [ADR-021](../../adrs/ADR-021.md), [ADR-025](../../adrs/ADR-025.md), [ADR-030](../../adrs/ADR-030.md), [setting.md](setting.md)

## 1. 문제

`/settings/integrations` 화면에서 메일 MCP를 설정하거나 추가할 수 없다. 메일 계정과 수신자 화이트리스트를 관리하는 API는 이미 있지만 연동 화면에 이를 다루는 UI가 없고, 일반 MCP 등록만으로는 서버가 해석한 `pda-mail-mcp` 실행 파일과 설치 설정 경로를 지정할 수 없다. 또한 MCP 전송 계층이 FastMCP 기반 메일 MCP의 표준 JSON-RPC STDIO 핸드셰이크와 호환되지 않고, 서버 실행 allowlist에도 메일 MCP 실행 파일이 포함되지 않는다.

사용자는 메일 계정을 등록하고 수신자 화이트리스트를 설정한 뒤 메일 MCP를 추가해 즉시 도구를 발견·사용할 수 있어야 한다. 메일 MCP 통합은 하나로 제한되지 않으며, 여러 개를 등록해 동시에 활성화할 수 있어야 한다.

## 2. 해결 방향

`/settings/integrations`의 "연동 · MCP" 화면에 **메일 MCP** 섹션을 추가한다. 이 섹션은 메일 계정, 수신자 화이트리스트, 메일 MCP 통합 추가를 한곳에서 다룬다.

### 2.1 화면 구성

화면은 기존 연동 화면의 `.provider-section` 카드 흐름을 따른다. 일반 MCP 목록 위에 메일 MCP 섹션을 두고, 다음 세 영역을 세로로 배치한다.

1. **메일 계정**
   - 제목 줄: `메일 계정` + `+` 버튼(`새 메일 계정 추가`).
   - 계정 목록: 계정별 카드에 이름, 모드(`SMTP+IMAP`, `SMTP만`, `IMAP만`), 활성 상태, 읽기·쓰기 접근, SMTP/IMAP 호스트·포트·TLS·자격 증명 저장 여부를 표시한다. 비밀번호와 사용자 이름 원문은 표시하지 않는다.
   - 카드 동작: 활성 체크박스로 즉시 활성 상태를 바꾸고, `수정`·`삭제` 버튼을 제공한다.
   - 빈 상태: `등록된 메일 계정이 없습니다. + 버튼으로 메일 계정을 추가해 주세요.`
2. **수신자 화이트리스트**
   - 화이트리스트가 비면 `화이트리스트가 비어 있어 메일을 보낼 수 없습니다.` 경고를 표시한다.
   - 주소 목록과 삭제 버튼, 주소 추가 입력·버튼을 제공한다. 이 목록은 알림 설정의 메일 화이트리스트와 같은 서버 목록을 사용한다.
3. **메일 MCP 통합**
   - 제목 줄: `메일 MCP` + `메일 MCP 추가` 버튼.
   - 등록된 메일 MCP 수와 활성 수를 요약한다(예: `메일 MCP 통합 2개 · 활성 2개`).
   - 메일 MCP 통합은 일반 MCP 통합 목록에도 표시하며, `메일 MCP` 배지로 구분한다.
   - 여러 메일 MCP 통합을 등록할 수 있고, 각 통합은 독립적으로 활성·비활성할 수 있다. 하나를 비활성화하거나 삭제해도 다른 메일 MCP 통합에는 영향을 주지 않는다.

### 2.2 메일 계정 추가·수정 모달

모달은 기존 `.provider-modal` 패턴과 `useModalFocusTrap`을 사용한다. 제목은 `메일 계정 추가` 또는 `메일 계정 수정`이다.

- 입력 항목: 이름(필수, 최대 64자), 모드(`SMTP+IMAP`·`SMTP만`·`IMAP만`), 활성, 읽기, 쓰기.
- 모드에 SMTP가 포함되면 SMTP 입력 묶음(호스트, 포트 기본 587, TLS 기본 켜짐, 사용자 이름, 비밀번호)을 표시한다. 호스트는 필수다.
- 모드에 IMAP이 포함되면 IMAP 입력 묶음(호스트, 포트 기본 993, TLS 기본 켜짐, 사용자 이름, 비밀번호)을 표시한다. 호스트는 필수다.
- 수정 시 비밀번호 입력은 빈 값으로 시작하고 `변경 시에만 입력`으로 안내한다. 비밀번호를 비워 두면 기존 값을 유지한다. 저장된 비밀번호는 조회·표시하지 않는다.
- 저장 성공 시 모달을 닫고 계정 목록을 갱신하며 상태 메시지를 표시한다. 이름 중복·입력 오류는 모달 안에 표시한다.
- 취소·Escape·배경 클릭으로 닫고, 닫을 때 원래 포커스를 복원한다.

### 2.3 메일 MCP 추가·수정 모달

- 제목: `메일 MCP 추가` 또는 `메일 MCP 수정`.
- 입력 항목: 이름(필수, 기본값은 기존 메일 MCP 수를 고려한 고유 제안 이름), 계정 범위(기본 `모든 메일 계정`, 필요 시 특정 메일 계정 선택), 활성(기본 켜짐).
- 메일 MCP는 위젯을 제공하지 않으므로 위젯 capability를 노출하지 않는다. 생성되는 통합의 위젯 capability는 꺼진 상태다.
- `메일 MCP 추가`는 서버가 해석한 로컬 메일 MCP 실행 파일과 설치 설정을 사용한다. 사용자는 실행 명령·인수·설정 경로를 입력하지 않는다.
- 여러 번 추가해 고유 이름의 메일 MCP 통합을 여러 개 만들 수 있다. 이름이 중복되면 서버 오류를 모달에 표시한다.
- 등록 직후 도구 발견을 실행한다. 발견에 실패하면 통합은 저장된 상태로 두고, 목록을 갱신한 뒤 `통합은 저장되었지만 도구 발견을 완료하지 못했습니다` 안내를 표시한다.
- 메일 MCP 통합 카드의 `편집`은 일반 명령·인수 편집 폼 대신 이 모달을 열어 이름·계정 범위·활성을 수정한다. 도구 보기, 활성·비활성, 삭제는 기존 MCP 카드 동작을 따른다.

### 2.4 상태·접근성·반응형

- 메일 섹션도 기존 연동 화면과 같은 loading/empty/error/denied/offline(stale) 상태를 제공한다.
- 모든 입력에 레이블을 연결하고 오류는 `aria-invalid`·`aria-describedby`로 연결한다. 모달은 포커스 트랩, Escape 닫기, 배경 클릭 닫기, 닫힘 후 포커스 복원을 지킨다.
- 버튼·배지·입력·카드는 기존 공용 컴포넌트와 정렬 규칙(`settings-field-row`, `settings-check-row`)을 재사용한다. 고정 높이·절대 위치로 내용을 자르지 않고 콘텐츠 크기에 맞춘다.
- Desktop·Fold·Mobile에서 가로 넘침 없이 한 열로 재배치되며, 키보드만으로 계정·화이트리스트·메일 MCP를 모두 조작할 수 있어야 한다.
- 비밀번호·자격 증명·메일 본문은 화면·DOM·오류·로그에 노출하지 않는다.

## 3. 사용자 스토리

전체 목록은 [US-15](../../user_story/US-15.md)에 둔다.

## 4. 구현 결정

### 4.1 기존 메일 API와 데이터 모델

- 메일 계정 CRUD와 수신자 화이트리스트는 기존 `/api/v1/mail/accounts`, `/api/v1/mail/allowlist` 계약을 그대로 사용한다. 스키마 변경과 마이그레이션은 없다.
- 메일 계정은 여러 개 등록할 수 있고, 계정마다 모드·활성·읽기/쓰기 접근을 독립적으로 가진다.
- 화이트리스트는 알림 설정과 같은 서버 목록을 공유한다. 공용 클라이언트·컴포넌트로 중복 구현을 줄인다.

### 4.2 MCP STDIO 표준 JSON-RPC 전송

- STDIO 전송은 MCP 2026-07-28 최신 요청(`_meta`, `server/discover`, 줄 구분 JSON-RPC 영속 프로세스)을 먼저 시도하고, 레거시 서버는 `initialize` → `notifications/initialized` 핸드셰이크로 폴백한다(ADR-044).
- 번들 MCP(`pda-bundle-mcp`), 소스 프로필(`pda-source`), 메일 MCP(`pda-mail-mcp`, FastMCP 4.2.11)는 최신·레거시 JSON-RPC를 함께 처리하므로 공통 전송으로 통합한다.
- `tools/call` 결과의 `structuredContent`·`content`·`isError`와 JSON-RPC 오류를 구분해 안전한 오류 코드로 변환하고, `input_required`는 자동 재시도하지 않는다.
- 요청 전체에 타임아웃을 적용하고 타임아웃·취소 시 `notifications/cancelled`를 보내고 필요하면 자식 프로세스를 종료한다. 자식 환경은 최소 환경 변수와 격리된 홈 디렉터리만 전달한다.

### 4.3 로컬 메일 MCP 실행 파일·설정 해석

- 서버는 현재 환경의 신뢰된 스크립트 디렉터리에서 `pda-mail-mcp` 실행 파일을 해석해 MCP 관리자 command allowlist에 추가한다. 사용자가 임의 명령을 지정할 수 없다.
- 설치 설정 YAML 경로를 절대 경로로 해석해 메일 MCP 인수에 전달한다. 메일 MCP는 같은 PostgreSQL과 암호화 키 설정을 사용한다.
- 작업 디렉터리는 지정하지 않는다. 실행 파일과 설정 경로는 절대 경로만 사용한다.
- 실행 파일이나 설정 경로를 사용할 수 없으면 메일 MCP 추가 요청을 안전한 오류 코드로 거부하고 화면에 안내한다.

### 4.4 메일 MCP 통합 계약

- 메일 MCP 통합은 일반 MCP 통합 저장소를 그대로 사용한다. 단일 메일 MCP만 허용하는 제약은 두지 않는다.
- 메일 MCP 통합 등록·수정은 `/api/v1/mail/mcp`(`POST`)와 `/api/v1/mail/mcp/{integration_id}`(`PATCH`)를 사용한다. 목록·조회·활성/비활성·삭제·도구/위젯 조회는 기존 `/api/v1/integrations` 계약을 공유한다.
- 등록 요청 본문은 `{label, account_ids, enabled}`이고 `account_ids`가 빈 배열이면 소유자의 모든 메일 계정을 뜻한다. 수정 요청은 보낸 필드만 바꾸며, `account_ids`를 보내면 빈 배열도 모든 계정으로 반영한다.
- 등록·수정 요청은 이름, 계정 범위, 활성 여부만 받는다. 서버가 STDIO 종류, 실행 파일, 인수, 도구 효과 분류를 채운다. 메일 MCP 통합의 명령·인수·실행 설정은 서버가 소유하며, 일반 `/api/v1/integrations/{id}` PATCH로 이 필드를 바꾸려는 요청은 안전한 오류 코드로 거부한다. `widget_enabled` 옵션은 제거되었고 위젯 지원은 서버가 자동 판단한다(ADR-042).
- 통합의 설정 메타데이터에 `mail_mcp` 표시, 계정 범위, 도구 효과 매핑을 저장한다. `mail_list_accounts`·`mail_search`·`mail_get`·`mail_mark_read`는 `email_read`, `mail_send`는 `email_write`로 분류한다.
- 등록 후 즉시 도구 발견을 실행한다. 이름 중복은 기존 MCP 이름 충돌 오류(409)로 거부한다.
- 메일 MCP 통합의 이름·계정 범위·활성 수정 시 서버가 인수를 다시 계산하고, 활성 상태이면 도구를 다시 발견한다.
- 메일 MCP 통합은 일반 MCP 카드에서 `메일 MCP` 배지로 표시하고 별도 위젯 토글을 제공하지 않는다. 위젯 지원은 서버가 자동 판단한다.
- 계정 범위를 지정하면 서버는 반복 가능한 `--account-id` 인수로 범위를 `pda-mail-mcp`에 전달한다. 메일 MCP 프로세스는 지정된 계정만 목록에 노출하고, 범위 밖 계정의 도구 호출을 `mail_account_access_denied`로 거부한다. 범위를 지정하지 않으면 소유자의 모든 메일 계정을 대상으로 한다.
- 서버 도구 실행 경로도 통합 메타데이터의 계정 범위를 다시 검증한다. `account_id` 인수를 받는 메일 도구 호출은 서버 정책 계층에서 범위를 재확인해 범위 밖 계정이면 `mail_account_access_denied`로 거부한다. 이 검증은 MCP 프로세스에 범위를 전달하는 것과 별개로 수행한다.
- 발견된 메일 도구는 기존 MCP 도구 카탈로그를 통해 채팅에 노출된다. 여러 메일 MCP 통합이 동시에 활성화되어도 도구 ID가 충돌하지 않아야 하며, 기존 계정별 R/W·화이트리스트·읽음 상태 보존 정책을 그대로 강제한다.
- 도구 효과·권한·자격 증명 비노출·상위 DENY 완화는 하지 않는다.

## 5. 테스트 결정

- **최고 이음새 우선**: 백엔드는 FastAPI API 경계(`/api/v1/mail/*`, `/api/v1/integrations`)와 실제 `pda-mail-mcp` STDIO 프로세스(PGlite·설치 설정 YAML)를 사용한다. 웹은 React SSR·fetch 스텁 단위 테스트와 실제 서버(`python -m pda_api.server`) 기반 Playwright E2E를 사용한다.
- **외부 동작만 검증**: 내부 함수 구현이 아니라 계정 CRUD, 화이트리스트, 메일 MCP 등록·발견·활성화·비활성화·삭제, 다중 활성화, 계정 범위 거부, 도구 효과·정책을 검증한다.
- **백엔드**:
  - STDIO 전송 테스트: 최신 `server/discover`·`_meta`와 레거시 `initialize` 핸드셰이크, `tools/list` 페이지네이션, `tools/call`의 `structuredContent`·`isError`, JSON-RPC 오류, 잘못된 응답, 타임아웃·취소 시 취소 알림과 프로세스 종료.
  - 실제 메일 MCP STDIO 통합 테스트: PGlite·설치 설정 YAML로 `pda-mail-mcp`를 기동해 도구 발견과 `mail_list_accounts` 호출, 자격 증명 비노출 확인.
  - API 테스트: 계정 CRUD·화이트리스트 기존 계약 유지, 메일 MCP 통합 2개 생성·동시 활성화, 이름 중복 409, 실행 파일/설정 누락 안전 오류, 계정 범위 필터와 범위 밖 계정 거부, 수정·비활성·삭제 격리, 일반 통합 PATCH의 실행 설정 변경 거부, 인증·CSRF·Origin 검사.
  - 서버 경계 테스트: 메일 MCP 프로세스의 응답과 별개로 서버 도구 wrapper가 통합 계정 범위를 재검증해 범위 밖 `account_id` 호출을 `mail_account_access_denied`로 거부한다.
  - 정책·카탈로그 회귀 테스트: 발견된 메일 도구의 효과 분류, 다중 활성 통합의 도구 ID 비충돌, 계정 R/W·화이트리스트·읽음 상태 보존.
- **웹**:
  - 단위/SSR 테스트: 메일 계정 폼 검증·비밀번호 비표시·편집 시 빈 비밀번호 유지, 화이트리스트 빈 경고·정규화, 메일 MCP 추가·수정 모달·중복 오류·다중 통합 요약.
  - 실제 서버 Playwright E2E: 계정 2개 등록(SMTP+IMAP/SMTP만 등)·수정·삭제, 화이트리스트 추가·삭제·빈 경고, 메일 MCP 2개 추가·동시 활성화·도구 발견·배지·위젯 토글 미제공·계정 범위 수정·하나 비활성화·삭제, 새로고침 후 유지, 모바일·Fold 레이아웃과 키보드 접근성, 화면 증거.
- **선행 사례**: `tests/test_mail_api.py`, `tests/test_mail_mcp_transport.py`, `tests/test_mcp_transports.py`, `tests/test_mcp_api.py`, `tests/test_tool_policy.py`, `apps/web/tests/server-timezone.test.ts`, `apps/web/tests/integrations.test.ts`, `apps/web/e2e/integrations.spec.ts`, `apps/web/e2e/notification-settings.spec.ts`.

## 6. 범위 밖

- 외부 Streamable HTTP 메일 MCP 서버의 표준 MCP 프로토콜 지원 검증(이번 범위는 서버가 해석한 로컬 STDIO 메일 MCP 등록).
- 메일 MCP 위젯 템플릿·가이드라인 제공.
- 메일 OAuth2/XOAUTH2, 첨부 다운로드·분석, 메일 삭제·이동, HTML 메일 렌더링.
- 메일 MCP를 번들 MCP로 시딩하는 것(ADR-025에 따라 일반 MCP로 사용자가 등록).
- 기존 알림 설정 화면의 알림 정책·채널·라우팅 구조 변경(화이트리스트 공용화 외).
- UI 다국어(#238)와 기존 무관 설정 화면의 리팩터링.

## 7. 추가 메모

- 2026-12-27 사용자 지시: 메일 MCP는 여러 개를 활성화할 수 있어야 한다. 이 요구사항은 이 문서와 [IA §4 메일](../../IA.md)에 보존하며, 메일 MCP 등록 API·UI·테스트가 단일 통합 제약을 두지 않도록 한다.
- 기존 `docs/specs/mail-mcp-spec.md`와 ADR-021의 계정별 R/W·화이트리스트·읽음 상태 보존·자격 증명 비노출 불변식을 유지한다. 메일 MCP 통합 수와 관계없이 같은 정책을 적용한다.
- 로컬 문서를 정본으로 하고 GitHub 이슈는 그 사본으로 관리한다.

## 8. 요구사항 대응표

| 원문·요구사항 | 담당 이슈 | 검증 기준·증거 |
| --- | --- | --- |
| US-15.1~15.13, 15.30~15.31, 15.35 (메일 계정 CRUD, 화이트리스트 공용 목록, 상태·접근성·반응형) | [#303](https://github.com/CultrCamp/PDA/issues/303), [#305](https://github.com/CultrCamp/PDA/issues/305) | SSR/단위 테스트, 실제 서버 Playwright E2E, 화면 증거 |
| US-15.14~15.19, 15.25~15.28 (실행 파일·설정 해석, 메일 MCP 추가·수정, 중복·발견 실패, 배지, 위젯 미제공) | [#300](https://github.com/CultrCamp/PDA/issues/300), [#301](https://github.com/CultrCamp/PDA/issues/301), [#302](https://github.com/CultrCamp/PDA/issues/302), [#304](https://github.com/CultrCamp/PDA/issues/304) | STDIO 전송 테스트, 실제 `pda-mail-mcp` STDIO 테스트, API 테스트, 웹 단위/SSR 테스트 |
| US-15.16~15.17, 15.22~15.24 (다중 등록·동시 활성화·독립 활성/비활성/삭제·수정) | [#302](https://github.com/CultrCamp/PDA/issues/302), [#304](https://github.com/CultrCamp/PDA/issues/304), [#305](https://github.com/CultrCamp/PDA/issues/305) | API 다중 활성화·격리 테스트, UI 테스트, 실제 서버 E2E |
| US-15.20~15.21, 15.33~15.34 (계정 범위·범위 밖 거부·계정 R/W·화이트리스트·읽음 상태 보존) | [#301](https://github.com/CultrCamp/PDA/issues/301), [#302](https://github.com/CultrCamp/PDA/issues/302), [#305](https://github.com/CultrCamp/PDA/issues/305) | 실제 `pda-mail-mcp` 계정 범위 테스트, 정책·카탈로그 회귀 테스트, E2E |
| US-15.15, 15.29, 15.32 (즉시 도구 발견, 새로고침·다기기 유지, 채팅 도구 구분) | [#300](https://github.com/CultrCamp/PDA/issues/300), [#302](https://github.com/CultrCamp/PDA/issues/302), [#305](https://github.com/CultrCamp/PDA/issues/305) | 전송·API 테스트, 실제 서버 E2E |

- 상위 명세 이슈: [#298](https://github.com/CultrCamp/PDA/issues/298)
- 구현 이슈: [#300](https://github.com/CultrCamp/PDA/issues/300), [#301](https://github.com/CultrCamp/PDA/issues/301), [#302](https://github.com/CultrCamp/PDA/issues/302), [#303](https://github.com/CultrCamp/PDA/issues/303), [#304](https://github.com/CultrCamp/PDA/issues/304), [#305](https://github.com/CultrCamp/PDA/issues/305)
- 의존 순서: #300 → #301 → #302 → #304 → #305. #303은 기존 메일 API만 사용하므로 독립적으로 진행할 수 있고 #304의 선행 이슈다.
