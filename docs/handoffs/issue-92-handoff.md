# 이슈 #92 메일 계정·화이트리스트·용도 정책 저장과 관리 — 인계

[메일 계정·화이트리스트·용도 정책 저장과 관리](https://github.com/CultrCamp/PDA/issues/92) 작업 인계 기록입니다. 부모 #61, ADR-021, `docs/specs/mail-mcp-spec.md`, FR-11/16/18, DATA_MODEL §2.5에 대응합니다.

**상태: 구현·검증 완료.**

## 구현 범위

- `migrations/0019_mail_accounts.sql`: `mail_account`(mode 3종, enabled, access_read/write, SMTP/IMAP host·port·tls, 자격 증명 cipher+key_version, 모드별 host CHECK, owner별 label unique), `mail_recipient_allowlist`(owner_id, normalized address PK).
- `packages/mail` (`pda_mail`):
  - `model.py`: `MailAccount`, `MailAccountSettings`(공유 필드), `MailAccountView`, `MailAccountCreate/Update`(`smtp`/`imap` 엔드포인트 그룹: `MailEndpointCreate`/`MailEndpointUpdate`), `MailAccess`, `MailRepository` Protocol, `normalize_recipient`(소문자·주소만, display name/목록/와일드카드 거부), `MailMissing/MailConflict/MailUnavailable`.
  - `policy.py`: `RecipientWhitelist`(정규화 집합, 비어 있으면 `mail_allowlist_empty` fail closed), `MailAccessPolicy`(sidechannel은 SEND만, MCP는 계정 R/W·mode·enabled·allowlist 판정), `MailOperation`, `MailUsage`, `MailPolicyDenied`.
  - `service.py`: `MailAccountService` CRUD·allowlist·`policy_for()`.
- `packages/persistence/src/pda_persistence/mail.py`: `PostgresMailStore` (`ChatCipher`로 `{username,password}` JSON을 owner/account/field 바인딩으로 암호화, 공개 view엔 credential 미노출).
- `packages/persistence/src/pda_persistence/mail_memory.py`: 테스트/미설정 앱용 `InMemoryMailStore`.
- `packages/security/src/pda_security/tools.py`: ADR-021 반영 — `Effect.EMAIL_DELETE`/`EMAIL_MOVE` 추가 후 `IMMUTABLE_DENY`, `EMAIL_WRITE`는 `ALLOW`. `MailSendPolicy` Protocol + `Policy.evaluate_async`. 메일 정책 오류 코드·메시지 추가.
- `packages/security/src/pda_security/service.py`: `resolve_async`, `check_async`, `authorize_mail_send` 추가, `prepare/execute` async 경로.
- `apps/api/src/pda_api/mail.py`: `/api/v1/mail/accounts` GET/POST, `/{id}` GET/PATCH/DELETE; `/api/v1/mail/allowlist` GET/POST, DELETE(`?address=`). 인증·origin 검증.
- `apps/api/src/pda_api/mail_policy.py`: `MailPolicyBridge` (`MailSendPolicy` 구현: account R/W + 화이트리스트 검증).
- `apps/api/src/pda_api/server.py`: `PostgresMailStore` 주입, `MailPolicyBridge` 연결.
- `apps/api/src/pda_api/main.py`: `install_mail(app, owner)`.
- 마이그레이션 번호 참조(`resources.py`, 각 postgres 테스트, `test_migrations.py`) 20으로 갱신.

## 테스트

- `tests/test_mail_policy.py`: 정규화, 모드 host 검증, 계정 저장·비노출, label unique·owner 격리, allowlist fail closed, sidechannel/MCP 정책.
- `tests/test_mail_api.py`: 인증/CSRF, CRUD, R/W 저장, 자격 증명 비노출, allowlist 정규화·형식 거부.
- `tests/test_mail_postgres.py`: at-rest 암호화, owner 격리, label unique, allowlist unique.
- `tests/test_tool_policy.py`: ADR-021 immutable deny 목록 갱신(`EMAIL_DELETE`/`EMAIL_MOVE`), `EMAIL_WRITE` bridge 거부, 계정 write·allowlist 강제.

검증: `uv run --locked pytest -q` → 598 passed; `ruff check`·`ty check` 통과.

## 미구현/한계

- 실제 SMTP/IMAP 송수신은 #93 범위. 이 티켓은 저장·정책 계층만 다룹니다.
- maildev는 SMTP 전용(IMAP 미지원)이라 실제 송신 테스트(#93)에서 사용할 수 있습니다.
- 사이드채널 알림 송신 경로(#96)는 `MailAccessPolicy(usage=sidechannel)`를 사용하도록 후속 티켓에서 연결합니다.
- 롤백: 0019는 추가형(새 테이블)이며 자동 down 없음. 확장 스키마·데이터 보존 후 호환 빌드 복귀.
