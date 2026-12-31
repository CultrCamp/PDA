# 이슈 #93 비동기 메일 송수신 라이브러리 (SMTP/IMAP, 계정 모드 3종) — 인계

[이슈 #93](https://github.com/CultrCamp/PDA/issues/93) 작업 인계 기록입니다. 부모 #61, [ADR-021](../adrs/ADR-021.md), [메일 MCP 명세](../specs/mail-mcp-spec.md), [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md)에 대응합니다.

**상태: 구현·검증 완료.**

## 구현 범위

- `packages/mail/src/pda_mail/errors.py`: 자격 증명·주소·원문을 포함하지 않는 `MailClientError` 코드(계정 모드, 비활성, 자격 증명 누락, IMAP/SMTP 연결·인증·명령·전송·timeout, 메시지 오류).
- `packages/mail/src/pda_mail/redaction.py`: 주소·비밀값을 고정 자리표시자로 바꾸는 `redact_address`, `redact_text`.
- `packages/mail/src/pda_mail/messages.py`:
  - `MailSearchQuery`(folder, query, since, before, limit 1~100), `MailDraft`(To/Cc/Bcc, 제목 CR/LF 주입 거부), `MailMessageSummary`, `MailMessage`, `MailAttachment`, `MailSendResult`, `RawMailMessage`.
  - RFC 822 파싱: 헤더·발신자·수신자·날짜·본문을 데이터로만 반환하고, HTML은 텍스트로 변환하며 첨부는 메타데이터만 노출.
  - `build_email_message`: `From`/`To`/`Cc`/`Bcc`/`Subject`/`Date`/`Message-ID` 생성.
- `packages/mail/src/pda_mail/transport.py`:
  - `MailReader`/`MailSender` 프로토콜과 `ImapEndpoint`/`SmtpEndpoint`.
  - `AioimaplibMailReader`: aioimaplib 기반 비동기 수신. 모든 fetch는 `BODY.PEEK[]`를 사용하고, `mark_read=True` 또는 명시적 `mark_read()`에서만 `UID STORE <uid> +FLAGS (\Seen)`를 수행. 연결·로그인·선택·검색·fetch·store·logout에 timeout 적용. 오류는 안전 코드로 변환하고 로그에는 코드만 기록.
  - `AiosmtplibMailSender`: aiosmtplib 기반 비동기 발송. TLS는 포트 465 implicit TLS, 그 외 587 STARTTLS, `tls=False`는 평문으로 매핑. `tls_context`를 직접 전달해 내부 `asyncio.to_thread` 경로를 피하고, 오류는 안전 코드로 변환.
- `packages/mail/src/pda_mail/client.py`: 라이브러리 진입점 `MailService`.
  - 계정 모드 3종(SMTP+IMAP/SMTP만/IMAP만)에 맞지 않는 `send`/`search`/`fetch`/`mark_read` 호출을 `mail_account_mode_not_supported`로 거부.
  - 비활성 계정(`mail_account_disabled`), 자격 증명 누락(`mail_credentials_missing`) 거부.
  - `send`는 To/Cc/Bcc 전체를 정규화된 저장 화이트리스트로 검증하고 거부 시 전송을 호출하지 않음. 화이트리스트가 비면 fail closed(`mail_allowlist_empty`).
  - 용도별 정책(`MailAccessPolicy`)과 계정 R/W는 라이브러리에서 판정하지 않으며 호출 전 정책 계층이 강제합니다.
  - 예기치 않은 전송/수신 예외는 원문을 숨기고 안전 코드로 변환하며 로그에 주소·자격 증명을 남기지 않음.
- `packages/mail/src/pda_mail/__init__.py`: 새 공개 모델·전송·서비스·redaction 심볼 export.
- `packages/mail/pyproject.toml`, `uv.lock`: `aioimaplib>=2.0.3,<3`, `aiosmtplib>=5.1.5,<6` 추가. 두 패키지 모두 `py3-none-any` 순수 Python으로 ARM64 호환. 라이선스는 aioimaplib GPL-3.0-only(AGPL-3.0 프로젝트와 호환), aiosmtplib MIT.

## 테스트

- `tests/test_mail_library.py`: `MailReader`/`MailSender` 프로토콜 fake 기반. 비동기 진입점 확인, 계정 모드 3종 매트릭스, 비활성·자격 증명 누락, To/Cc/Bcc 화이트리스트 거부·빈 화이트리스트 fail closed, 전송 성공 메시지 헤더, HTML→텍스트·첨부 메타데이터, 신뢰하지 않는 본문/헤더, 오류·로그 redaction, 쿼리/드래프트 검증, `to_thread`·블로킹 라이브러리 미사용 검사.
- `tests/test_mail_transports.py`: 로컬 TCP 가짜 IMAP 서버 대역과 가짜 SMTP 서버 대역. `UID SEARCH`·`UID FETCH ... BODY.PEEK[]`·`UID STORE ... +FLAGS (\Seen)` 명령 검증(기본 비변경, `mark_read=True`만 변경), UID 중복 제거·limit, IMAP 인증/선택/timeout 오류의 안전 코드·비노출, SMTP To/Cc/Bcc RCPT 전송·Bcc 헤더 제거, 부분 수신자 거부 실패 처리, 인증 실패·연결 실패·timeout 안전 코드, TLS 옵션·timeout 매핑.
- 실행 결과:
  - `uv run --locked pytest -q tests/test_mail_library.py tests/test_mail_transports.py tests/test_mail_policy.py tests/test_mail_api.py tests/test_source_mail_policy.py --tb=short` → 59 passed.
  - `uv run --locked pytest -q --tb=short` → 1041 passed. (이 워크트리에 없던 PGlite 테스트 의존성을 `npm.cmd ci --prefix tests`로 설치한 뒤 실행. 저장소 추적 파일 변경 없음.)
  - `uv run --locked ruff check apps/api apps/worker packages tests deploy` → All checks passed.
  - `uv run --locked ty check apps/api apps/worker packages tests deploy` → All checks passed.

## 미구현·한계

- 실제 SMTP/IMAP 서버 통합 테스트는 자격 증명이 없어 실행하지 않았습니다. 가짜 IMAP/SMTP 서버 대역으로 프로토콜 명령과 오류 경로를 검증했습니다.
- 계정 모델(#92)에 계정별 timeout 필드가 없어 `AioimaplibMailReader`/`AiosmtplibMailSender` 기본 timeout(10초) 또는 생성자 인자를 사용합니다. 계정별 timeout 저장이 필요하면 후속 이슈에서 모델·마이그레이션과 함께 추가합니다.
- 검색은 limit 범위 안의 UID마다 `BODY.PEEK[]`로 전체 메시지를 가져와 요약을 만듭니다. 큰 메일에서 전송량을 줄이는 부분 fetch 최적화는 후속 작업입니다.
- MCP 도구·전송(#94, #95)과 사이드채널 알림 경로(#96)는 이 티켓 범위 밖이며, 이 라이브러리와 `MailAccessPolicy`를 사용하도록 후속 이슈에서 연결합니다.
- 계정별 R/W·용도 정책 검증은 기존 `MailAccessPolicy` 계층에서 수행합니다. `MailService`는 모드·활성·자격 증명·화이트리스트만 강제합니다.

## migration·rollback

DB 마이그레이션은 없습니다. 의존성 추가만 있습니다. 자동 롤백은 없으며, 되돌릴 때는 이 변경을 되돌려 `uv.lock`을 복원하고 `uv sync --locked`를 실행합니다. 저장된 메일 계정·정책 데이터에는 영향이 없습니다.
