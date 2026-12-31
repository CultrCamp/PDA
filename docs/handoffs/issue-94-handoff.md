# 이슈 #94 메일 MCP 읽기 도구와 STDIO·Streamable HTTP 전송 — 인계

[이슈 #94](https://github.com/CultrCamp/PDA/issues/94) 작업 인계 기록입니다. 부모 #61, [ADR-021](../adrs/ADR-021.md), [메일 MCP 명세](../specs/mail-mcp-spec.md), [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [SECURITY §4](../SECURITY.md)에 대응합니다.

**상태: 구현·검증 완료.**

## 구현 범위

- `packages/mail-mcp/` (`pda_mail_mcp`) 신규 워크스페이스 패키지, `pyproject.toml`·루트 `pyproject.toml`·`uv.lock` 갱신:
  - `fastmcp>=4.2.11,<5` 추가(Apache-2.0, `py3-none-any`, Python 3.15 지원, ARM64 호환). `pda-mail`·`pda-persistence` 워크스페이스 의존.
  - 루트 의존성·`[tool.uv.sources]`·워크스페이스 멤버·pytest pythonpath·ruff·ty 경로에 `packages/mail-mcp` 등록.
- `packages/mail-mcp/src/pda_mail_mcp/server.py`:
  - FastMCP 서버 `pda-mail`(`mask_error_details=True`)와 도구 `mail_list_accounts`, `mail_search`, `mail_get` 등록.
  - `MailMCPDependencies`(owner, 계정 서비스, 메일 서비스, 결과 크기 상한)와 FastMCP lifespan 기반 의존성 주입.
  - `mail_list_accounts`: id·label·mode·enabled·access(read/write)만 반환. 자격 증명·엔드포인트 비노출.
  - `mail_search`·`mail_get`: `MailAccountService.policy_for(..., MailUsage.MCP)`와 `MailAccessPolicy.check(SEARCH/FETCH)`로 계정별 `read`·활성·모드(IMAP 지원)를 실행 시점에 재검증. `MailPolicyDenied`·`MailClientError`·`MailMissing`·`MailUnavailable`을 안전한 `ToolError` 코드로 변환.
  - `mark_read` 기본값 `False`(읽음 상태 보존). `True`일 때만 라이브러리 `mark_read=True`로 전달되어 `+FLAGS (\Seen)`가 수행됨.
  - 도구 설명·서버 instructions에 메일 내용을 불신 데이터로 취급하도록 명시.
- `packages/mail-mcp/src/pda_mail_mcp/models.py`:
  - 출력 Pydantic 스키마. `MailAccountSummary`(자격 증명 없음), `MailSearchResult`·`MailGetResult`(`untrusted_data: true` 포함).
- `packages/mail-mcp/src/pda_mail_mcp/limits.py`:
  - 도구 결과 JSON(UTF-8) 크기 상한(기본 32 KiB) 적용.
  - `mail_get`: 본문을 바이트 한도에 맞춰 절단하고 `truncated=true`. 헤더·첨부·주소·folder도 필요 시 단계적으로 축소.
  - `mail_search`: 한도에 맞는 접두 메시지만 유지하고 `truncated=true`, `omitted` 개수 보고. 한 건도 안 맞으면 첫 메시지 필드를 축소.
- `packages/mail-mcp/src/pda_mail_mcp/__main__.py`:
  - `python -m pda_mail_mcp --transport stdio|http --host --port --config` CLI.
  - install YAML(`PDA_CONFIG_FILE`/`--config`)에서 PostgreSQL·ChatCipher(`chat_keys_ref`)를 읽어 `PostgresMailStore`·`MailAccountService`·`MailService` 구성, 단일 owner 조회 후 FastMCP lifespan으로 기동·정리.
  - STDIO는 `show_banner=False`로 표준출력 오염 방지. 설정·기동 오류는 자격 증명·원문 없이 안전 코드만 출력.
  - 콘솔 스크립트 `pda-mail-mcp` 추가.
- `tests/test_mail_mcp.py`: FastMCP in-memory `Client` 기반 도구 테스트.
- `tests/test_mail_mcp_transport.py`: 실제 프로세스 기동(STDIO·Streamable HTTP) + PGlite/install YAML/암호화 키 기반 통합 테스트, 워크스페이스 등록 검증.

## 테스트

- 실행 결과:
  - `uv run --locked pytest -q tests/test_mail_mcp.py tests/test_mail_mcp_transport.py --tb=short` → 18 passed.
  - `uv run --locked pytest -q tests/test_mail_mcp.py --tb=short` → 15 passed.
  - `uv run --locked pytest -v --tb=short` → 1247 passed (376.06s).
  - `uv run --locked ruff check apps/api apps/worker packages tests deploy` → All checks passed.
  - `uv run --locked ruff format --check apps/api apps/worker packages tests deploy` → 305 files already formatted.
  - `uv run --locked ty check apps/api apps/worker packages tests deploy` → All checks passed.
  - `npm.cmd ci --prefix tests` → PGlite 테스트 의존성 설치(저장소 추적 파일 변경 없음).
- 검증 범위:
  - 계정 목록 필드·자격 증명 비노출, 도구 입출력 스키마.
  - `read` 꺼짐·비활성·IMAP 미지원(`smtp` 모드) 계정 거부, 정상 계정 검색·조회.
  - `mark_read` 기본 `False` 보존 및 `True` 전달.
  - 결과 크기 상한(ASCII/멀티바이트 본문 절단, 검색 결과 생략·`omitted`), `untrusted_data`.
  - 안전한 오류 코드(원문·주소·자격 증명 비노출), 잘못된 인수 거부.
  - STDIO·Streamable HTTP 실제 기동과 `tools/list` 스키마·`mail_list_accounts` 응답.

## 미구현·한계

- 실제 SMTP/IMAP 서버 통합 테스트는 자격 증명이 없어 실행하지 않았습니다. `MailReader` fake와 로컬 프로토콜 대역으로 검증했습니다.
- `mail_send`, `mail_mark_read`, 계정별 R/W·화이트리스트·보안 정책(`packages/security`) 강제와 MCP 관리자 등록은 #95 범위입니다.
- 사이드채널 알림 송신 경로는 #96 범위입니다.
- 감사 로그의 correlation/request ID 연동은 MCP 관리자/도구 정책 등록 시점(#95)에서 연결합니다.
- 계정별 IMAP timeout 필드가 없어 #93과 동일하게 기본 timeout(10초)을 사용합니다.

## migration·rollback

- DB 마이그레이션은 없습니다. 워크스페이스 패키지·의존성 추가만 있습니다.
- 자동 롤백은 없으며, 되돌릴 때는 변경을 되돌려 `uv.lock`을 복원하고 `uv sync --locked`를 실행합니다. 저장된 메일 계정·정책 데이터에는 영향이 없습니다.
