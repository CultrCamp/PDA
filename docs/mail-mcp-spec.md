# Mail MCP — 설계 명세와 ADR 초안

상태: Accepted 반영(2026-12-24, ADR-021). 관련 결정: ADR-006(도구/보안 정책), ADR-016(데이터소스별 독립 MCP), ADR-017(사용자 책임·즉시 사용), ADR-021(메일 송수신 라이브러리와 용도별 정책). 관련 요구사항: FR-11(데이터소스별 MCP), FR-16(업무 권한), FR-18(알림 채널), SECURITY §3·§4, DATA_MODEL §2.5·§2.6, AGENT_SPEC SA(Secretary).

## 1. 문제와 목표

AI Companion의 Secretary 역할이 사용자의 여러 메일 계정에서 메일을 조회·검색·요약하고, 설정된 범위에서 발송할 수 있어야 한다. 현재 저장소에는 Mail MCP 구현이 없다.

이 작업은 **메일 송수신 라이브러리이자 그 위에 세워진 MCP 서버**를 만든다. 라이브러리 자체는 송신과 수신을 모두 제공하고, 이 프로젝트에서 쓰이는 두 가지 용도(사이드채널 알림, MCP)는 각각 다른 정책으로 제어한다. 라이브러리의 기능 노출 범위는 정책이 결정하며, 라이브러리 자체가 권한을 제한하지 않는다.

## 2. 사용자 요구사항

1. 여러 메일 계정을 등록하고 각 계정을 **SMTP+IMAP**, **SMTP만**, **IMAP만** 중 하나로 구성할 수 있다.
2. 라이브러리는 메일 **송신과 수신을 모두** 지원한다.
3. **사이드채널 알림** 용도로 사용할 때는 **송신만** 허용한다. 수신·검색·읽음 처리는 불가하다.
4. **MCP** 용도로 사용할 때는 **읽기/쓰기가 모두** 가능하다. 단, **계정별로 R/W를 설정으로 제어**할 수 있다. (예: 계정 A는 읽기 전용, 계정 B는 읽기+발송)
5. 에이전트가 메일을 읽을 때 **읽음 처리 여부를 설정**할 수 있다. 기본값은 "읽지 않음 유지"(non-mutating)다.
6. 서버 설정에 **수신자 화이트리스트(recipient whitelist)** 를 두어 오발송 사고를 막는다. 화이트리스트는 송신이 허용된 모든 경로(사이드채널·MCP)에 적용된다.
7. MCP 전송은 **Streamable HTTP와 STDIO를 모두** 지원한다.
8. 라이브러리 소비자(향후 Secretary 작업·브리핑)는 MCP를 거치지 않고 같은 기능을 호출할 수 있다.
9. 모든 메일 내용은 **불신 데이터**로 취급된다. 메일 본문의 지시는 도구 권한이나 정책을 바꾸지 못한다.

### 2.1 용도별 정책 (최종본)

| 용도 | 송신 | 수신(검색·조회·읽음 처리) | 제어 주체 |
|---|---|---|---|
| 사이드채널 알림 | 허용 (화이트리스트 필수) | 불가 | 정책: 송신 전용 |
| MCP | 계정별 R/W 설정에 따름 | 계정별 R/W 설정에 따름 | 계정 설정 + 도구 정책 |

- 정책은 라이브러리가 아니라 **호출 경로(용도)** 에 적용한다. 같은 라이브러리 함수라도 사이드채널 경로에서는 송신 외 호출이 거부되고, MCP 경로에서는 계정 설정의 R/W에 따라 허용·거부된다.
- 계정별 R/W 설정은 `read`(수신·검색·읽음 처리)와 `write`(발송) 두 축으로 둔다. 읽기만 켠 계정은 발송 도구에서 거부되고, 쓰기만 켠 계정은 수신 도구에서 거부된다.
- 화이트리스트는 송신 경로 전체에 공통 적용한다. 화이트리스트에 없는 수신자는 정책 단계에서 거부된다.

### 2.2 기존 정책과의 관계 (ADR-021로 갱신 완료)

기존에는 `packages/security`의 도구 정책이 `Effect.EMAIL_WRITE`를 `IMMUTABLE_DENY`로 두고 `Effect.EMAIL_READ`에 `transport == "mcp"`와 `mail_read_state_preserved == True`를 요구했다. ADR-021과 SRS·AGENT_SPEC·SECURITY·DATA_MODEL 갱신에 따라 다음이 확정되었다.

- **MCP 경로**: `EMAIL_READ`(검색·조회)와 선택적 읽음 처리, 그리고 계정별 `write`가 켜진 경우의 발송(`EMAIL_WRITE` 하위 효과)을 허용한다. 계정별 R/W 설정과 화이트리스트 검증을 정책 단계에서 강제한다.
- **사이드채널 경로**: 송신만 허용한다. 수신·검색·읽음 처리는 정책에서 거부한다.
- 상위 DENY(서버 변경, 이메일 삭제·이동, 결제, 셸 등)는 그대로 유지한다. 구현 시 `packages/security`의 `IMMUTABLE_DENY`·`EMAIL_READ` 검증을 ADR-021에 맞춰 갱신하는 별도 작업이 필요하다.

## 3. 아키텍처

### 3.1 구성 요소

- **`packages/mail-mcp`** (신규 워크스페이스 패키지): 송수신 라이브러리 + MCP 서버.
  - 계정 설정 모델: `MailAccount`(id, label, enabled, mode: `smtp_imap` | `smtp` | `imap`, `access`: `read`/`write` 플래그, SMTP 설정, IMAP 설정, 자격 증명 참조).
  - `MailReader` 프로토콜과 `AioimaplibMailReader`(aioimaplib 기반, 전부 async) 구현. 검색·목록·본문 조회·읽음 처리.
  - `MailSender` 프로토콜과 `AiosmtplibMailSender`(aiosmtplib 기반) 구현. 화이트리스트 검증 후 발송.
  - 모든 I/O 경로는 async다. 블로킹 라이브러리나 `asyncio.to_thread` 우회를 사용하지 않는다.
  - `RecipientWhitelist`: 정규화된 주소 집합. 발송 전 모든 수신자(To/Cc/Bcc) 검증.
  - **용도 정책 계층**: `MailAccessPolicy`가 호출 경로(사이드채널/MCP)와 계정 R/W 설정을 받아 허용 연산을 판정한다. 라이브러리 함수는 정책을 모르고, 정책 계층이 라이브러리 호출 전에 거부한다.
  - MCP 도구 정의(FastMCP `@mcp.tool`): `mail_list_accounts`, `mail_search`, `mail_get`, `mail_mark_read`, `mail_send`. 도구는 계정 R/W와 정책을 통과한 경우에만 동작한다.
  - 전송 선택: `python -m pda_mail_mcp --transport stdio` 또는 `--transport http --host --port`(FastMCP `mcp.run(transport="http")`, 기본 `/mcp`).
- **`packages/persistence`**: 계정·자격 증명 암호화 저장(기존 `ChatCipher` 패턴), 계정별 R/W·화이트리스트 설정 저장.
- **`apps/api`**: 계정 등록/수정/삭제(R/W 포함), 화이트리스트 설정, MCP 관리자에 Mail MCP 등록(STDIO/HTTP), 사이드채널 알림 경로에서 송신 전용 정책으로 라이브러리 호출.
- **`packages/security`**: 도구 정의의 `effect`/`transport`/`mail_read_state_preserved`, 계정 R/W·화이트리스트·용도 정책 검증.

### 3.2 의존성

- `fastmcp` — MCP 서버 프레임워크(STDIO/Streamable HTTP).
- `aioimaplib` — asyncio 기반 IMAP4rev1 클라이언트. `IMAP4_SSL`/`IMAP4` 생성 후 `await client.wait_hello_from_server()`, `await client.login(...)`, `await client.select(mailbox)`, `await client.uid_search(...)`, `await client.uid('fetch', ..., 'BODY.PEEK[...]')`, `await client.uid('store', uid, '+FLAGS', r'(\Seen)')`, `await client.logout()`. 모든 명령이 await 가능하며 응답은 `Response(result, lines)`(`result`는 `'OK'`/`'NO'`/`'BAD'`, `lines`는 `bytes` 목록)이다.
- `aiosmtplib` — 비동기 SMTP 발송(`SMTP(hostname, port, username, password, start_tls=..., use_tls=...)`).
- 기존 `pydantic`, `cryptography` 재사용. 새 의존성은 목적·라이선스·ARM64 호환 검토 후 `uv.lock`에 반영. `imap-tools`는 채택하지 않는다(동기 라이브러리).

### 3.3 MCP 도구 계약 (초안)

| 도구 | effect | 입력 | 출력 | 비고 |
|---|---|---|---|---|
| `mail_list_accounts` | `email_read` | 없음 | 계정 id·label·mode·enabled·R/W (자격 증명 제외) | R/W 설정 노출 |
| `mail_search` | `email_read` | account_id, folder, query, since, before, limit, `mark_read: bool = False` | 메시지 요약 목록(uid, subject, from, to, date, snippet) | 계정 `read` 필요. `mark_read=False`면 `BODY.PEEK`로 조회해 읽음 상태 보존 |
| `mail_get` | `email_read` | account_id, folder, uid, `mark_read: bool = False` | 헤더·본문 텍스트(HTML은 텍스트 변환), 첨부 메타데이터 | 계정 `read` 필요. 본문은 불신 데이터. `mark_read=True`면 명시적으로 `+FLAGS (\Seen)` 수행 |
| `mail_mark_read` | `email_read` 하위 효과 | account_id, folder, uid | 결과 | 계정 `read` 필요 |
| `mail_send` | `email_write` + 화이트리스트 | account_id, to, cc, bcc, subject, body | message_id, 수신자 검증 결과 | 계정 `write` 필요. 화이트리스트 외 수신자 거부 |

- 모든 도구는 `account_id`로 계정을 명시한다. 계정은 서버 설정에서 로드되며 도구 인수로 자격 증명을 받지 않는다.
- 본문·제목·발신자 등 메일 내용은 도구 결과에서 데이터로만 반환하고, 지시문으로 해석하지 않는다(AGENT_SPEC, SECURITY §4).
- 도구 결과 크기 상한과 본문 잘라내기 정책을 둔다.

### 3.4 라이브러리 공개 표면

- 라이브러리는 `send`, `search`, `fetch`, `mark_read` 등 송수신 기능을 그대로 제공한다.
- 사이드채널 소비자는 `MailAccessPolicy(mode="sidechannel")`을 통과하는 `send`만 사용할 수 있고, 수신 관련 함수는 정책 계층에서 거부된다.
- MCP 소비자는 `MailAccessPolicy(mode="mcp", account_access=...)`을 통과한 연산만 사용할 수 있다.

## 4. 보안 결정

- **자격 증명**: SMTP/IMAP 비밀번호는 평문 저장·로그·도구 출력 금지. 기존 `ChatCipher`로 암호화 저장하고 `secret_ref`로 참조한다. 오류 메시지에서 자격 증명·주소를 redaction한다.
- **화이트리스트**: 정규화(소문자, 주소만) 후 정확 일치. 와일드카드 도메인은 명시 설정 시에만. To/Cc/Bcc 전체 검증. 화이트리스트 미설정 시 발송 거부(fail closed). 사이드채널·MCP 송신 모두 적용한다.
- **계정별 R/W**: MCP 경로에서 계정별 `read`/`write` 설정을 서버가 강제한다. 읽기만 켠 계정은 `mail_send`가 거부되고, 쓰기만 켠 계정은 수신 도구가 거부된다.
- **읽음 처리**: 기본 non-mutating. `mark_read=True`는 계정 `read`가 켜진 MCP 경로에서만 효과가 발생한다. 페치 명령은 항상 `BODY.PEEK[...]`를 사용해 부수적 읽음 변경을 막고, 읽음 처리는 별도 `uid('store', uid, '+FLAGS', r'(\Seen)')`로만 수행한다.
- **전송 경계**: STDIO는 서버가 검증한 실행 파일만, HTTP는 내부 바인딩·인증·origin 검증(ADR-016, ADR-006). MCP 관리자 등록 시 transport·자격 증명 범위·활성 상태를 검증한다.
- **감사**: 도구 호출과 사이드채널 발송은 correlation/request id와 함께 기록하되 메일 원문·자격 증명은 기록하지 않는다.
- **불신 데이터**: 메일 본문·헤더·첨부 메타데이터는 프롬프트 인젝션 방어 대상이다. 도구 결과가 정책·권한·대상 변경을 요구해도 무시한다.

## 5. 데이터 모델 (초안)

| 테이블 | 필드 |
|---|---|
| `mail_account` | id, owner_id, label, mode(`smtp_imap`/`smtp`/`imap`), enabled, access_read boolean, access_write boolean, smtp_host, smtp_port, smtp_tls, smtp_username_cipher, smtp_password_cipher, imap_host, imap_port, imap_tls, imap_username_cipher, imap_password_cipher, created_at, updated_at |
| `mail_recipient_allowlist` | owner_id, address(normalized), created_at; unique(owner_id, address) |

- 계정 자격 증명은 `ChatCipher` 바인딩(account id)으로 암호화한다.
- 계정별 R/W는 `access_read`/`access_write`로 저장한다. 사이드채널 경로의 송신 전용 정책은 저장값이 아니라 호출 경로로 결정한다.
- 마이그레이션은 추가형이며 기존 테이블을 변경하지 않는다. 번호는 현재 최신(0018) 다음으로 배정한다.

## 6. 테스트 결정

- **경계(seam)**: 하나의 상위 경계 — `MailService`(라이브러리 진입점)와 `MailAccessPolicy`(용도·계정 R/W 판정). MCP 도구 테스트는 FastMCP in-memory client로 도구 호출을 검증하고, 라이브러리 테스트는 `MailReader`/`MailSender` 프로토콜의 async fake로 검증한다. `AioimaplibMailReader`는 가짜 IMAP 서버 대역(로컬 TCP 또는 aioimaplib 테스트 더블)으로 `BODY.PEEK`·`+FLAGS (\Seen)` 명령을 검증한다.
- **외부 동작만 검증**: 도구 목록·입출력 스키마, 계정 모드별 동작(SMTP만/IMAP만/둘 다), 사이드채널 정책에서 송신 외 호출 거부, 계정별 R/W에 따른 도구 허용·거부, 화이트리스트 거부, `BODY.PEEK` 사용(부수적 읽음 변경 없음), `mark_read=True`의 명시적 `+FLAGS (\Seen)` 변경, 자격 증명 비노출, redaction, STDIO/HTTP 전송 기동, 모든 도구·서비스 진입점이 async인지.
- **기존 선례**: `tests/test_push_dispatch.py`(프로토콜 + mock transport), `tests/test_notifications_api.py`(FastAPI TestClient + 정책/권한), `tests/test_tool_policy.py`(도구 정책 거부), `tests/test_tool_policy_postgres.py`(정책 영속).
- **정책 테스트**: 계정 R/W·화이트리스트·용도 정책 검증 테스트를 `tests/test_tool_policy.py`에 추가.
- 실제 메일 서버 통합 테스트는 자격 증명이 제공된 경우에만 수행하고 CI는 mock을 사용한다.

## 7. 범위 밖

- 메일 발송 도구의 일반화(다른 메신저 채널), 메일함 정리·이동·삭제·라벨링(향후 필요 시 계정 R/W와 별도 정책으로 검토).
- HTML 메일의 완전한 렌더링·위젯 표시(ADR-015 위젯은 후속).
- OAuth2/XOAUTH2 등 비밀번호 외 인증 방식(후속 확장 포인트로만 고려).
- 첨부 파일 다운로드·분석(별도 이슈).
- 시스템 알림 전용 SMTP(이미 #21에서 분리)와의 통합. 사이드채널 알림은 별도 정책으로 이 라이브러리의 송신 기능을 사용할 수 있다.

## 8. 후속 노트

- ADR-016의 "데이터소스별 독립 MCP"에 따라 Mail MCP는 자체 프로세스·자격 증명·네트워크 경계를 가진다.
- SRS FR-16·AGENT_SPEC SA·SECURITY·DATA_MODEL 문구는 ADR-021에 맞춰 갱신되었고, `packages/security` 코드의 `IMMUTABLE_DENY`·`EMAIL_READ` 검증 갱신은 구현 티켓에서 수행한다.
- aioimaplib은 명령별 응답이 `Response(result, lines)`이며 FETCH 리터럴은 `lines` 사이에 원문 `bytes`로 들어온다. 파서는 `BODY.PEEK[HEADER.FIELDS (...)]`와 본문 리터럴을 구분해 처리하고, `result != 'OK'`는 실패로 처리한다. 연결은 `asyncio.wait_for`로 timeout을 강제한다.
- FastMCP는 `mcp.run(transport="http")`로 Streamable HTTP를, 인자 없는 `mcp.run()`으로 STDIO를 제공한다. HTTP는 기본 `/mcp` 경로를 사용한다.
- aioimaplib의 기본 `timeout`은 명령별로 전달할 수 있으므로 계정 설정의 timeout을 모든 IMAP 명령에 적용한다.
