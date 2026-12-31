# 이슈 #60 데이터소스별 독립 MCP 어댑터를 구현한다 — 인계

[이슈 #60](https://github.com/CultrCamp/PDA/issues/60)에는 부모 이슈가 없다. [로드맵](../ROADMAP.md) 4·5단계 중 데이터소스 연동을 다룬다.

- 결정 근거는 [ADR-006](../adrs/ADR-006.md), [ADR-015](../adrs/ADR-015.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md), [ADR-021](../adrs/ADR-021.md), [ADR-025](../adrs/ADR-025.md)다.
- 관련 요구사항은 [FR-01](../srs/FR-01.md), [FR-02](../srs/FR-02.md), [FR-07](../srs/FR-07.md), [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [FR-22](../srs/FR-22.md), [NFR-04·05·13](../srs/NFR.md)이다. 도구 실행에는 [보안 명세](../SECURITY.md)와 [에이전트 명세](../specs/AGENT_SPEC.md)를 적용했다.

## 구현과 검증 범위

17종의 MCP 어댑터를 구현했다. `packages/mcp/src/pda_mcp/sources/`의 `pda-source`는 한 번에 프로필 하나를 읽는다. 각 프로필은 리소스 하나에 속한 도구와 결과 위젯 템플릿을 제공한다. `tests/test_source_servers.py`에서 17종 각각의 정상 응답, 오류, 시간 초과, 권한 거부, 위젯 렌더링을 독립 모의 응답으로 확인했다.

| 소스 | 지원 동작과 제한 | 추가 검증 |
| --- | --- | --- |
| `http`, `tls`, `dns`, `tcp`, `icmp`, `mqtt` | HTTP(S) GET, 인증서 만료, DNS A 레코드, 포트 연결, ping, 지정 토픽 구독만 허용한다. | `test_source_monitoring.py`, `test_source_network.py` |
| `prometheus`, `alertmanager`, `container`, `ssh` | 지정 쿼리, 알림 수, 읽기 전용 HTTPS 프록시의 컨테이너 집계, 고정 SSH 명령으로 가동 시간을 조회한다. Docker 소켓은 열지 않는다. | `test_source_monitoring.py`, `test_source_stdio.py` |
| `schedule`, `document`, `home` | CalDAV 일정·VTODO·리마인더, WebDAV 문서, 지정 조명·스위치를 다룬다. 이 세 종류만 `writable`을 켜면 쓰기 도구를 제공한다. | `test_source_productivity.py`, `test_source_worker.py` |
| `mail`, `search`, `weather` | IMAPS 검색과 읽기, 웹 검색, 현재 날씨를 제공한다. 메일은 계정 권한을 다시 확인하고 EXAMINE과 BODY.PEEK로 읽음 상태를 보존한다. | `test_source_mail_policy.py`, `test_source_productivity.py` |
| `knowledge` | 지정한 컬렉션의 소유자 공유 자료만 검색한다. 캐릭터별 자료와 다른 영역의 검색 결과를 거부한다. | `test_source_api.py`, `test_source_productivity.py` |

`apps/api/src/pda_api/source_tools.py`와 `apps/worker/src/pda_worker/sources.py`는 같은 도구 정책을 쓴다. 실행 직전에 활성 상태와 권한, 대상, 인수, 만료를 다시 확인한다. 실행 결과는 기존 영수증에 남긴다. 외부 작업의 성공 여부가 불분명하면 `unknown`으로 기록하고 같은 회차를 재실행하지 않는다.

## 등록과 호출

1. `uv sync --locked` 후 `uv run --locked python -c "import shutil; print(shutil.which('pda-source'))"`로 실행 파일의 절대 경로를 확인한다. 서버의 `PDA_MCP_COMMAND_ALLOWLIST`에 이 경로를 넣는다.
2. 가상 환경의 `etc/pda-sources/office/source.json`에 아래와 같이 설정한다. 예시 주소와 IP는 실제 허용 대상으로 바꾼다. 프로필 이름에는 영문, 숫자, 밑줄, 하이픈을 최대 64자까지 쓴다.

```json
{
  "source": "http",
  "resource": "site",
  "enabled": true,
  "writable": false,
  "target": {
    "endpoint": "https://site.example.test/health",
    "address": "192.0.2.44",
    "timeout": 5,
    "options": {}
  }
}
```

3. 인증이 필요하면 같은 디렉터리의 별도 `token` 파일에 값만 둔다. SSH는 프로필 안의 `identity_file`과 `known_hosts` 경로를 `options`에 넣는다. 비밀을 명령행이나 저장소에 넣지 않는다. HTTP는 설정한 IP에만 연결하고 원래 호스트 이름으로 TLS를 검증한다. 리디렉션을 거부하며 응답은 256 KiB, 소스 제한 시간은 최대 8초다.
4. 인증한 세션으로 `POST /api/v1/integrations`에 `{"kind":"mcp_stdio","label":"office","command":"<실행 파일 절대 경로>","args":["office"]}`를 보낸다. 위젯 지원은 등록·업데이트 시 서버가 자동 판단한다. 변경 요청에는 Origin과 CSRF 토큰이 필요하다.
5. `POST /api/v1/tools/calls`에 `Idempotency-Key` 헤더(UUID)와 `{"tool_id":"<연동 UUID>.http.read","arguments":{"resource_id":"site","fields":{}}}`를 보낸다. 반환된 호출 ID로 `POST /api/v1/tools/calls/{call_id}/execution`을 호출한다. 같은 도구 ID와 정규화한 인수를 쓴다.

로컬 지식 검색은 `source`를 `knowledge`로 설정하고 `target`에 `{"endpoint":"knowledge://shared","options":{"collection":"knowledge"}}`를 넣는다. IP와 토큰은 받지 않는다. 서버가 소유자의 공유 범위에서 검색한 결과만 전용 STDIO로 전달한다. `knowledge.search`의 `fields`에는 `query`를 넣는다.

### 예약 실행

서버는 시작할 때 `PDA_MCP_SCHEDULES_REF`가 가리키는 JSON 배열을 읽고 워커를 실행한다. 아래 UUID 자리에는 실제 값을 넣는다. `start`는 시간대를 포함해야 하며 `interval_seconds`를 생략하면 한 번만 실행한다. 반복 예약은 누락된 과거 회차를 건너뛴다. 예약 ID와 회차별 UTC 시각으로 중복 실행을 막는다.

```json
[{
  "id": "<예약 UUID>",
  "owner_id": "<소유자 UUID>",
  "integration_id": "<연동 UUID>",
  "profile": "office",
  "name": "http.read",
  "resource": "site",
  "fields": {},
  "start": "2026-12-25T00:00:00Z",
  "interval_seconds": 60
}]
```

## 최신 develop과 통합

`56c4aca`에서 #59의 위젯 등록 경로와 예약 워커가 같은 연동 저장소를 사용하도록 충돌을 해결했다. 프로젝트 위젯 엔진은 반복 횟수를 제한하려고 사전을 감싸기 때문에 Jinja의 `items` 필터로 결과를 읽을 수 없었다. `255417c`에서 키를 직접 순회하도록 고쳤다. `uv run --locked pytest -q tests/test_source_servers.py -x --tb=short`로 17종 템플릿과 등록된 지식 위젯을 실제 엔진에서 확인했다. 중첩된 검색 결과 표시와 HTML 이스케이프를 포함해 20개가 통과했다.

## 검증 결과

- `uv run --locked pytest -q -k "source_ or mcp_" --tb=short`에서 175개가 통과했다. 외부 서비스는 모의 응답을 사용했다. 인증 API에서 로컬 지식 검색까지는 실제 STDIO 자식 프로세스를 띄웠고 검색 엔진 응답은 대역으로 확인했다.
- 통합 전 `uv run --locked pytest -q --tb=short`에서 835개가 모두 통과했다. 통합 후 기본 설정과 `--failed-first`에서는 각각 887개가 통과하고 `tests/test_chat_worker.py::test_worker_preserves_lease_while_waiting_for_first_token_and_between_chunks`만 실패했다. 30ms 임대의 갱신 기한을 넘겼다. 이 PR은 채팅 워커와 해당 테스트를 변경하지 않았다.
- Windows에서 `asyncio.sleep(0.005)`를 100번 측정한 중앙값은 15.6ms였다. 테스트 프로세스에서 타이머 해상도를 1ms로 지정하면 중앙값은 5.7ms였다. 이 조건에서 위 테스트를 단독으로 실행해 통과했다. 표준 입력으로 실행한 첫 시도에서 Windows 자식 프로세스가 `<stdin>`을 파일로 열지 못했다. `python -c`로 바꾼 뒤 `tests/test_llm_gateway_processes.py`와 `tests/test_chat_worker.py`의 28개가 통과했다. 전체 테스트는 아래 명령으로 실행했다. 888개가 모두 통과했다(226.93초). 이 설정은 테스트 프로세스 종료 전에 해제하며 제품에는 적용하지 않았다.

```powershell
$testRun = @'
import ctypes, pytest
winmm = ctypes.WinDLL('winmm')
if winmm.timeBeginPeriod(1):
    raise RuntimeError('timer period unavailable')
try:
    raise SystemExit(pytest.main(['-q', '--tb=short']))
finally:
    winmm.timeEndPeriod(1)
'@
uv run --locked python -c $testRun
```

- `uv run --locked ruff check apps/api apps/worker packages tests deploy`와 `uv run --locked ty check apps/api apps/worker packages tests deploy`가 통과했다.
- `uv run --locked ruff format --check (git diff --name-only origin/develop HEAD -- '*.py')`로 변경한 32개 파일을 확인했다. `uv run --locked ruff format --check apps/api apps/worker packages tests deploy`는 변경 범위 밖의 기존 43개 파일에서 실패했다.
- `npm.cmd --prefix apps/web run lint`, `npm.cmd --prefix apps/web test`(75개), `npm.cmd --prefix apps/web run build`가 통과했다. 빌드에서 500 kB 초과 청크와 chat.ts의 정적·동적 가져오기 혼용 경고가 나왔다.
- `npm.cmd --prefix packages/live2d-adapter run lint`, `npm.cmd --prefix packages/live2d-adapter run typecheck`, `npm.cmd --prefix packages/live2d-adapter test`(14개)가 통과했다.
- `git diff --cached --check`와 아래 명령으로 공백과 상대 링크를 검사했다. 상대 링크 16개가 모두 파일을 가리키며 문서 내부 앵커는 없다.

```powershell
@'
from pathlib import Path
import re
p = Path("docs/handoffs/issue-60-handoff.md")
links = re.findall(r"\]\((\.\./[^)]+)\)", p.read_text(encoding="utf-8"))
assert len(links) == 16 and all((p.parent / link).is_file() for link in links)
'@ | uv run --locked python -
```

## 한계와 후속 검증

프로세스마다 환경 변수와 프로필 파일 경로를 제한하고 애플리케이션에서 연결할 IP를 고정했다. 별도 OS 계정이나 네트워크 네임스페이스는 생성하지 않는다. 배포 환경에서 프로필별 파일 접근 권한과 방화벽을 설정해야 한다. 연동별 동시 실행 제한은 MCP 관리자 인스턴스 안에서 적용한다.

실서비스 자격 증명과 외부 호출 허가가 없어 실제 제공자와의 호환성, 원격 SSH, 장비 ping은 확인하지 않았다. 별도 PostgreSQL 다중 워커 경쟁과 ARM64 배포도 미검증이다. 화면 변경이 없어 브라우저 E2E는 실행하지 않았다. 기본 연동 묶음은 #113~115에서 다룬다.

## 마이그레이션과 롤백

DB 마이그레이션과 새 외부 의존성은 없다. 워커가 기존 워크스페이스의 `pda-mcp`, `pda-security`를 사용하도록 잠금 파일을 갱신했다. 자동 롤백은 없다. 되돌릴 때는 해당 연동을 비활성화하고 예약 파일 참조와 실행 허용 목록에서 추가한 설정을 제거한다. 서버를 중지하고 이전 코드와 잠금 파일로 복구한 후 `uv sync --locked`를 실행한다. 기존 영수증은 보존한다. 외부에서 이미 수행한 작업은 코드 복구로 취소되지 않는다.

## Standards

독립 리뷰에서 규칙 위반 5건과 구조 개선 의견 2건이 나왔다. `725b5c2`에서 다음과 같이 수정했다.

1. 메일 계정의 읽기 권한을 취소해도 이전 프로필로 접근할 수 있었다. `mail_policy.py`에서 현재 계정과 접근 권한을 다시 확인한다.
2. 실행 대기 중 프로필의 대상이 달라질 수 있었다. `sources.py`와 `sources/server.py`에서 설정 버전을 대조한다.
3. 전송 객체마다 동시 실행 한도가 달랐고 도구 만료 설정을 누락했다. `manager.py`에서 한도를 공유하고 서버의 만료 설정을 전달한다.
4. 실행 전 거부한 일부 요청이 감사 기록에서 빠졌다. 정책 검사에서 거부 사실을 남긴다.
5. 응답 객체의 필드와 자료형을 확인하지 않았다. `sources/results.py`에서 도구별로 검증한다.

구조 개선 의견에 따라 실행 설정은 `SourceRuntime`에 모으고 프로필 이름은 `ProfileName`으로 통일했다. 관리자, 저장소, 호출자 조회 함수는 여전히 각각 전달한다.

## Spec

독립 리뷰에서 요구사항 누락 5건이 나왔다. `725b5c2`에서 아래 항목을 수정하고 회귀 테스트를 추가했다.

1. 사용자 도구 API에서 새 도구를 찾지 못했다. 인증된 소유자의 연동과 프로필에서 도구를 찾도록 연결했다.
2. 로컬 지식 저장소의 검색 권한을 적용하는 경로가 없었다. 공유 범위로 제한한 검색 후 결과의 범위를 재검증한다.
3. 메일 계정의 활성 상태와 권한 변경이 반영되지 않았다. 직접 호출과 예약 실행에 같은 계정 검사를 적용한다.
4. 동일 연동을 동시에 호출하면 제한을 우회할 수 있었다. 같은 관리자 안에서 연동별로 동시 호출을 제한한다.
5. 잘못된 필드까지 실행 결과가 불명확한 것으로 처리했다. 실행 전에 인수를 검사해 거부한다.

리뷰 요약은 Standards 7건 중 메일 권한 취소 미반영, Spec 5건 중 사용자 도구 API 연결 누락이 각각 가장 큰 문제였다.
