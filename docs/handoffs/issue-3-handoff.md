# #3 최초 소유자 등록과 Passkey 세션

Phase 1 · FR-12/26/27 · ADR-002/006/010 · NFR-05/08.
리뷰 기준 커밋: `4a772281670d87ecad13f38313205ad188a3c71d`.

## 구현

- 운영자 CLI가 난수 Setup Token을 새 파일에만 기록한다. URL/인수/표준 출력에는 토큰을 넣지 않는다. 10분 TTL, hash 저장, 등록 완료 시 폐기한다. 만료된 미완료 토큰은 CLI로 교체할 수 있다.
- `fido2==2.3.0`으로 canonical RP hostname, 정확한 origin, cross-origin iframe 거부, UP 필수와 등록·재인증 UV 필수(로그인 UV는 ADR-006에 따라 미요구), challenge TTL·일회성을 적용한다. 장치의 비밀키는 서버로 전달하지 않는다.
- 세션은 난수 opaque ID와 CSRF token의 hash만 저장한다. `__Host-` 쿠키, Secure/HttpOnly(session)/SameSite=strict, idle/absolute 만료, 회전·개별/전체 철회를 적용한다. 회전은 absolute 만료와 최근 재인증 시각을 연장하지 않는다.
- 복구 코드는 salt+hash, TTL, 일회성·전역 rate limit을 적용한다. 복구 시 기존 세션을 폐기하고 짧은 등록 전용 세션을 발행한다. 새 Passkey 등록 전에는 대화에 접근할 수 없다.
- 기기 추가·철회, 복구 코드 발행, 세션 철회는 최근 Passkey 재인증을 요구한다. 기기 철회는 해당 기기의 세션도 철회한다. 마지막 Passkey 삭제는 거부한다.
- SSE/WS는 주기적으로 인증을 재검증하고 철회·만료·저장소 장애 시 연결을 닫는다. 수동 재접속이 새 세션 검사를 통과해야 한다.
- 기본 enforce, 잘못된 설정은 시작 실패, 저장소 장애는 503/연결 종료다. 명시적 disabled는 영구 경고 UI/로그와 접근 감사·rate limit을 유지한다. 후속 요청으로 서버 도구 정책·실행 wrapper도 연결했다. 당시의 운영 확인 단계는 현재 ADR-017에서 폐기했으며 코드 이행은 별도다. API와 검증 범위는 [정책 연동 기록](../etc/issue-3-policy.md)에 정리했다.

## 저장 및 마이그레이션

`0003_auth.sql`은 기존 owner singleton과 별도로 `auth_state`, `auth_audit`를 추가한다. 논리 계정·기기·세션·challenge·복구 레코드는 단일 사용자 인증 aggregate 내부의 typed/schema-versioned JSONB로 저장한다. 매 읽기에서 Pydantic으로 검증하고 PostgreSQL 행 잠금으로 모든 API 워커의 변경을 직렬화한다. 최초 owner INSERT와 토큰 소비는 같은 트랜잭션이다. 감사는 별도 INSERT만 수행하며 인증 비밀을 포함하지 않는다. 운영 DB role에는 감사 UPDATE/DELETE/TRUNCATE를 부여하지 않아야 한다(PUBLIC revoke만으로 테이블 소유자 권한까지 제한되지는 않는다).

기존 마이그레이션 실행기를 사용한다. 리뷰 수정 `0004_auth_audit_context.sql`은 감사의 actor/session/target/status/error 메타데이터를 추가한다. 과거 레코드에는 근거 없는 주체 정보를 채우지 않는다. 후속 `0005_tool_policy.sql`은 당시의 도구 호출 상태와 감사를 추가한다. `open_chat` 스키마 검사는 `[1,2,3,4,5]`다. 기존 이슈 #2의 합성 owner는 개발 fixture이며, 기존 owner를 새 계정으로 자동 인수하지 않는다. 실제 기존 owner와 일치하지 않으면 DB singleton 제약으로 fail closed한다.

자동 down migration은 없다. 문제 시 ingress를 닫고 서버를 중지한 후 백업을 복원하거나 순방향 수정한다. 이전 바이너리는 최신 v5 스키마를 거부한다. 인증·도구 호출 테이블을 삭제해 setup이나 이미 소비된 실행 상태를 다시 여는 rollback은 제공하지 않는다.

## 실행

1. 대상 환경에서 기존 migration 명령으로 v5까지 올린다.
2. `deploy/auth.example.json`을 저장소 밖 설정 파일로 복사하고 HTTPS canonical origin과 PostgreSQL secret 파일 참조를 지정한다. 운영자의 보호된 디렉터리/ACL을 사용한다. Windows의 `0600` 모드는 POSIX ACL 보장을 대체하지 않는다.
3. `uv run --locked python -m pda_api.auth_process --config <config.json>`로 초기화한다. Setup Token은 표준 출력(STDOUT)에 `setup_token=<token>`으로 출력되며 파일로 저장하지 않는다. 이미 초기화된 경우 오류로 종료하고 토큰을 출력하지 않는다.
4. `PDA_AUTH_CONFIG=<config.json>`을 서버 환경에 지정하고 Uvicorn을 HTTPS로 시작한다. 직접 TLS 또는 신뢰된 전용 proxy만 허용한다. 전달 헤더를 임의 클라이언트에서 신뢰하지 않도록 `--no-proxy-headers` 또는 검증된 proxy allowlist를 사용한다. 설정 누락은 인증을 해제하지 않는다.
5. `/setup`에서 등록 후 `/settings/security`에서 복구 코드를 발행·별도 보관한다. 로그인은 `/login`, 복구는 `/recover`다.

`configured_app`의 프로세스 설정은 이 이슈의 인증 저장소 연결만 제공한다. 기존 대화 저장소/worker는 별도 composition이 필요하다. `create_app`에 인증을 설치한 경우 같은 소유자 UUID로 chat repository를 연결해야 한다. 새 owner의 persona/대화 초기화나 통합 설치 마법사는 이 이슈에서 구현하지 않았다.

## 검증

모든 자격 증명·대화·인증 장치는 합성이며 외부 제공자를 호출하지 않는다.

```powershell
$env:UV_CACHE_DIR = Join-Path (Get-Location) '.uv-cache'
uv run --locked ruff check apps/api apps/worker packages tests deploy
uv run --locked ruff format --check apps/api apps/worker packages tests deploy
uv run --locked ty check apps/api apps/worker packages tests deploy
uv run --locked pytest -v
```

네이티브 통합 테스트는 `PDA_TEST_POSTGRES`, 기존 대화 회귀는 추가로 `PDA_TEST_REDIS`를 격리된 테스트 서비스에만 지정한다. 테스트는 고유 `pda_test_*` DB만 생성·삭제한다.

```powershell
cd apps/web
npm run lint
npm run build
npm run test:e2e:auth
```

브라우저 테스트는 loopback HTTPS 합성 서버와 Chromium 가상 인증기로 등록→로그인→새 장치 복구→철회를 검증한다. `PDA_PLAYWRIGHT_CHANNEL=msedge`로 기존 Edge도 사용할 수 있다. `tests/auth_preview.py`는 테스트 코드이며 설치 앱/이미지의 인증 fallback이 아니다. 로컬 검증 시 `uv run --locked python tests/auth_preview.py`로 시작할 수 있고, 테스트 전용 token은 해당 파일의 `TOKEN`이다. 서버 종료 시 모든 합성 인증 정보가 사라진다. 자체 서명된 인증서는 하루만 유효하며 운영용이 아니다.

### 로컬 검증 서버 연결 수정

최초 검증 서버에는 `/models` 정적 경로와 대화 저장소/Mock 워커가 빠져 있어, 모델 JSON 요청에 HTML을 반환하고 인증 후 대화 API는 503을 반환했다. `/models` 경로를 연결하고 기존 `PreviewChat`·`SmokeProvider`·단일 Gateway를 재사용한다. Passkey 소유자와 PreviewChat 소유자는 같은 UUID를 사용하며 서버 수명 동안 Mock 워커를 시작/종료한다. 이 서버에서는 아바타와 Mock 채팅을 함께 검증할 수 있다. 운영용 `configured_app`의 별도 composition 한계는 그대로다.

`tests/test_auth_preview.py`의 두 회귀 테스트가 수정 전 각각 MIME 오류와 503을 재현했고 수정 후 통과했다. 관련 Python 테스트 17개, 확장한 인증 브라우저 E2E 2개(로그인 후 아바타 ready·SSE 연결·실제 Mock 답변 포함), 타입/린트 검사를 통과했다. 실제 LLM API는 호출하지 않았다. 서버 재시작 시 검증용 등록/대화가 초기화된다.

## 미검증 및 다음 단계

최종 로컬 결과:

| 검증 | 결과 |
| --- | --- |
| Python 전체 suite (격리 PostgreSQL/Redis, v3→v5·v4→v5 포함) | 109 passed |
| Ruff lint / format, ty | 통과 |
| 웹 lint / typecheck / build | 통과 (기존 500 kB 번들 경고 유지) |
| Live2D adapter lint / typecheck / unit | 13 passed |
| 아바타 Chromium/Edge E2E | 2 passed |
| HTTPS 가상 Passkey E2E + 모바일 disabled 경고 | 2 passed |

네이티브 DB는 이 작업에서 만든 loopback WSLC 컨테이너만 사용했고 검증 후 정리한다. 전체 Compose 웹 대화 E2E는 이번 작업에서 다시 실행하지 않았으며, 기존 대화의 네이티브 API/worker 통합 테스트는 전체 Python suite에 포함했다. GitHub Actions AMD64/ARM64 실행 결과는 로컬 결과와 별개로 pending이다.

신규 의존성은 `fido2==2.3.0` 하나이며 lockfile로 고정했다. 설치된 배포판의 COPYING(BSD-2-Clause core; 일부 client 파일은 Apache/MPL)와 `py3-none-any` wheel을 확인했다. 서버 경로는 기존 cryptography를 사용하며 OS/USB 프로그램을 설치하지 않는다. ARM64 실기 실행은 별도 pending이다. 검증 API는 [Yubico 공식 문서](https://developers.yubico.com/python-fido2/API_Documentation/autoapi/fido2/server/index.html), 라이선스는 [공식 소스](https://github.com/Yubico/python-fido2/blob/2.3.0/COPYING)를 확인했다.

- 사용자가 통합 검증 서버를 확인하고 “확인했다. 커밋하고 코드 리뷰 진행해.”라고 승인했다. UI 검증은 승인되었으며 커밋 후 code-review를 진행한다. 실제 Windows Hello/모바일 장치별 검증 범위는 별도 확인되지 않아 pending으로 유지한다.
- 커밋 `3b541a8` 이후 Standards/Spec 병렬 리뷰와 수정·재검토를 완료했다. 세션 철회 범위, 복구 한도, 감사 메타데이터, 잘못된 요청의 감사 누락을 수정했으며 [상세 리뷰 기록](../etc/issue-3-review.md)에 근거와 검증을 남겼다.
- 후속 `a932acd`의 정책 연동도 Standards/Spec 병렬 리뷰를 마쳤다. 인증 대기/claim 커밋 중 만료·정책 변경의 시간차 문제를 수정하고 두 리뷰어가 재검증했다. [정책 연동 기록](../etc/issue-3-policy.md)에 최신 구현과 검증 결과를 남겼다.
- ARM64 실행, 실제 TLS/proxy/Cloudflare Access, OIDC, 비상 인증 스냅샷, 운영 DB role/디스크 암호화는 검증하지 않았다. 해당 단계의 exit 기준 충족을 주장하지 않는다.
- 당시 도구 정책 wrapper는 enforce·disabled 모두 API 및 PostgreSQL 동시성 테스트를 통과했다. 실제 MCP/인프라/메일/문서 connector는 등록하지 않았으며 실제 외부 서비스의 효과·read-state 불변 검증은 각 adapter 구현 단계에서 수행한다.
- PostgreSQL 인증 aggregate는 단일 소유자를 위한 직렬 저장이다. 다중 사용자 확장이나 고가용성 설계를 주장하지 않는다.
- 인증 예외에서는 사용자 데이터 없이 상태 코드와 감사 이벤트만 기록한다. 감사 보존·외부 수집/무결성 운영은 배포 단계의 과제다.
