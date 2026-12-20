# #3 도구 정책과 일회용 승인 연동

사용자의 “남은 도구 DENY·일회용 승인 정책 연동도 구현해서 #3 마무리해” 요청에 따른 후속 구현이다. Phase 1 인증의 공통 불변식을 연결하며, FR-01/12/16/26/27, ADR-002/006/010, SECURITY §2.1/3/7, DATA_MODEL §2.5를 따른다. 이번 변경 기준은 `029c9a6`이다. Phase 5의 전체 connector·도구 UI·agent loop 완료를 주장하지 않는다.

## 서버 실행 경계

- `packages/security`의 `Policy`는 서버 변경·메일 변경(발송/삭제/이동/read-state 변경 포함)·결제/구매·임의 셸·Docker 소켓을 상위 DENY로 처리한다. 승인이나 disabled 모드로 해제할 수 없다.
- 서버가 검토한 `ToolDefinition`만 `ToolRegistry`에 등록한다. 도구 ID·effect·argument schema·role/resource allowlist·revision·transport가 서버 권한의 근거다. 프론트/LLM/외부 결과가 전송한 effect/role/allow 플래그는 권한이 되지 않는다. 미등록·미검토·범위 누락·미지원 작업은 거부한다.
- 메일 조회는 MCP transport와 read-state 불변이 검토된 adapter만 허용한다. 이 필드는 외부 도구의 자기 선언이 아니라 서버 검토 manifest이며, 실제 서비스 adapter는 별도 공식 문서/contract 검증 후 등록해야 한다. 스마트홈 쓰기는 기기별 정책 구현 전 기본 거부한다.
- SRS의 ALLOW/EXPLICIT/CONFIRM을 적용한다. disabled의 호출자는 인증된 소유자로 기록하지 않는다. 따라서 EXPLICIT에 필요한 인증된 직접 사용자 요청 근거가 없으면 CONFIRM으로 처리한다. 일반 CONFIRM도 그대로 유지되며 외부 ingress 보호는 별도 필요하다.

`install_auth`는 tool API와 기본 거부 registry를 함께 설치한다. 운영 `configured_app`는 PostgreSQL `PostgresToolStore`를 연결한다. 실제 adapter를 자동 등록하거나 미지원 connector에 성공을 반환하지 않는다. 서버 composition에서 `install_tools(..., registry=ToolRegistry([...]))`로 검토된 adapter를 주입하며, 실제 effect dispatch는 `ToolService.execute` 한 곳을 지난다. Main/전문 역할의 LLM 도구 loop 및 실제 connector 등록은 이후 단계다.

## API와 승인 결합

| API | 동작 |
| --- | --- |
| `POST /api/v1/tools/calls` | `Idempotency-Key` UUID와 tool_id/arguments로 제안. canonical arguments와 결정·상태를 반환한다. |
| `POST /api/v1/tools/calls/{id}/approval` | 같은 tool_id/arguments를 다시 제출해 명시적으로 확인. 일회용 서명 token을 반환한다. |
| `POST /api/v1/tools/calls/{id}/execution` | 동일 인수와 필요한 approval_token을 제출. 실행 직전 현재 인증·정책·registry·scope·만료를 재검증한다. |
| `GET /api/v1/tools/calls/{id}` | 같은 owner 범위의 영속 상태/receipt metadata 조회. 외부 효과를 재실행하지 않는다. |

모든 경로는 기존 HTTPS/Origin/CSRF(enforce mutation)/rate limit/감사를 적용한다. role/source/session/owner는 백엔드 인증 결과에서 만들며 입력 JSON으로 받지 않는다. disabled에서는 `authenticated=false`, session/감사 actor는 null이다. 승인 버튼이나 API 호출이 실제 소유자의 증명이라고 간주하지 않는다.

승인은 call ID, owner/session/auth mode/role/source, tool ID와 정의 fingerprint, resource, canonical arguments hash, policy version, idempotency key, correlation/request/job ID, call TTL, approval ID/TTL에 결합한다. Python 표준 `hmac.digest`/SHA-256와 `compare_digest`를 사용한다. 서명 key는 별도 32-byte 난수 secret 파일 참조이고 프론트/DB/log/git에 저장하지 않는다. key 누락·변경·잘못된 서명에서는 CONFIRM 실행을 거부한다. 새 암호 알고리즘을 구현하지 않는다. 표준 API는 [Python 3.15 hmac 공식 문서](https://docs.python.org/3/library/hmac.html), 매 요청의 기본 거부/권한 재확인은 [OWASP Authorization 가이드](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)를 확인했다.

원문 인수는 저장하지 않고 hash만 보존한다. 제안 응답의 `normalized_arguments`를 검토하고 승인/실행 때 같은 값을 다시 제출한다. token도 저장하지 않으며 감사에는 식별자·해시·고정 사유 코드만 남긴다. tool result는 최초 실행 응답으로만 반환하고 영속 상태에는 결과 본문을 저장하지 않는다. 이후 조회는 상태·trace metadata만 반환한다.

## 원자성과 결과 불확실성

`0005_tool_policy.sql`은 owner FK와 owner/idempotency unique 제약이 있는 `tool_call`, 별도 append-only 사용 `tool_audit`를 추가한다. 호출 상태와 승인 소비 시각은 같은 행 잠금 트랜잭션에서 실행 소유권 `running`과 함께 커밋한다. 그 뒤 adapter를 한 번만 dispatch한다. 같은 승인을 병렬로 제출해도 두 번째 실행은 거부된다.

인증 재검증을 기다린 뒤 현재 정책·정의·scope·binding·TTL·서명을 검사하고 claim한다. 커밋 뒤에도 principal을 다시 확인하고 모든 동기 검사를 반복한 직후 dispatch한다. 그 사이 권한·기한이 바뀌면 `blocked`로 보존하고 adapter를 호출하지 않는다. consumed approval/claim은 유지하므로 재실행도 금지한다.

예외·timeout·취소 후 원격 효과 성공 여부가 불명확하면 `unknown`으로 기록한다. 프로세스가 claim 후 죽거나 완료 기록을 저장할 수 없으면 `running`으로 남을 수 있다. `running`·`unknown`·`blocked` 모두 자동 재실행을 금지한다. 조회/수동 reconciliation은 후속 운영 단계이며 여기서 성공 또는 exactly-once 외부 효과를 보장한다고 주장하지 않는다. 기본 timeout 10초는 adapter await 경계이며, 실제 adapter 자체도 연결/응답 제한과 취소 의미를 검증해야 한다.

## 설정·마이그레이션·rollback

`deploy/auth.example.json`의 `tool_approval_key_ref`는 기본 null(확인 승인은 fail closed), `tool_call_ttl=300`, `tool_timeout_seconds=10`이다. 운영자가 보호된 디렉터리에 별도 32-byte 난수 파일을 준비해 secret mount 경로를 지정한다. 공개 API로 key/registry/policy를 바꾸는 경로는 없다. key 회전은 기존 미소비 승인을 무효화한다. raw secret 값은 설정 본문이나 git에 넣지 않는다.

기존 migration runner로 v5까지 올린다. v4→v5 upgrade와 기존 v1→v5 대화 회귀를 격리 DB에서 검증한다. 자동 down migration은 없으며 이전 바이너리는 v5를 거부한다. rollback은 ingress/worker를 중지한 뒤 승인된 백업 복원 또는 순방향 수정으로 수행한다. consumed approval/claim을 지워 재실행을 허용하지 않는다. 감사 UPDATE/DELETE/TRUNCATE 금지는 실제 배포 DB role 권한에서도 적용해야 한다.

## 검증 증거

- `uv run --locked pytest tests/test_tool_policy.py -q`: 34 passed. enforce/disabled 상위 DENY, 인수/서명/다른 call 변조, expiry, session/policy/registry/key 변경, scope/input 자기 선언, rate limit, DB 장애, 일회성·idempotency, timeout/불명확 결과를 검증한다.
- `PDA_TEST_POSTGRES=<격리 DSN> uv run --locked pytest tests/test_tool_policy_postgres.py -q`: 2 passed. enforce/disabled 각각 두 API 인스턴스·서로 다른 DB pool에서 같은 승인 소비가 1회만 성공한다. v4→v5, 재시작 이후 완료/unknown 보존과 중복 dispatch 차단을 검증한다.
- `tests/test_tool_policy_races.py`: **5 passed**. 인증 재검증 대기 중 만료/정의 변경, claim 커밋 중 만료/정의/key 변경을 재현해 dispatch 0회 및 terminal blocked를 검증한다.
- `PDA_TEST_POSTGRES`, `PDA_TEST_REDIS`를 이번 작업의 loopback WSLC 서비스에만 지정한 전체 suite: **109 passed**. Ruff lint/format, ty 통과.
- 기존 9443 수동 검수 서버를 유지한 채 9445에서 인증·아바타·Mock 채팅 E2E: **2 passed**. UI 코드 변경은 없다.
- 신규 외부 의존성·유료 서비스·OS 설치는 없다. workspace `pda-security`는 기존 Pydantic과 Python 표준 라이브러리만 사용한다. 실제 외부 AI/MCP/메일/운영 서버는 호출하지 않았다.

실제 provider/장치/ARM64/Cloudflare 검수와 운영 role hardening은 기존 인계의 pending 범위를 유지한다. #3의 마지막 인수 기준은 backend policy/승인 연동에 대한 위 Mock+실제 PostgreSQL 증거로 검수한다.

## Standards

커밋 `a932acd` 이후 별도 리뷰어가 SECURITY §3·SRS FR-16 기준으로 **P1 1건**을 보고했다. 최초 `service.py:262–269`가 인증 재검증 await 전에 TTL/정의/서명을 확인해, 대기 중 만료되거나 정책이 바뀌어도 오래된 handler를 호출할 수 있었다. 테스트에서 TTL 1초의 시각을 100→102로 진행시키자 만료 후 실행되는 것을 재현했다. 위의 검사 순서 변경과 claim 직후 재검증/blocked 상태로 수정했다.

## Spec

다른 리뷰어도 SECURITY §3의 “거부 및 만료 후 실행 금지”와 FR-16에 대해 같은 시간차 문제를 **P2 1건**으로 독립 재현했다. 별도 요구사항 누락이나 범위 초과는 보고되지 않았다. backend registry·PostgreSQL 연결·일회성 소비·불명확 결과 재실행 금지의 구현을 확인했다.

## 재검토 결과

API 회귀 테스트의 인증 대기 중 만료/정의 변경 2개는 수정 전 성공 응답과 adapter 호출로 실패했고, 수정 후 거부와 호출 0회로 통과했다. DB adapter 경계에서 claim 커밋 뒤 만료/정의/key 변경 3개도 거부 및 `blocked` 보존을 검증했다. 두 리뷰어가 수정 내용을 다시 검토하고 정책/시간차 테스트 **39 passed**를 각각 확인했다. 최종 전체 네이티브 suite **109 passed**, E2E **2 passed**이며 실제 외부 서비스는 사용하지 않았다.

Standards 1건(최고 P1), Spec 1건(최고 P2): 같은 원인의 지적을 모두 수정·재검증했으며 미해결 리뷰 지적은 0건이다. UI 변경 없이 #3 수용 기준 5개를 충족했다. 기존 actual-device/ARM64/ingress pending은 각 별도 단계의 검수 항목으로 유지한다.
