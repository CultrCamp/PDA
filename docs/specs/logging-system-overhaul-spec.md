# PDA 로깅 시스템 전면 개선 스펙

- **출처**: 2026-12-31 사용자 지시(`@to-spec`) — PDA 전 구성 요소의 로깅을 하나의 구조화된 아키텍처로 통합하고, `server.logging.*` 설정·부팅 시 기본값 보완·양방향 감사 연계를 도입한다.
- **관련**: [FR-23](../srs/FR-23.md), [NFR-10](../srs/NFR.md), [ADR-046](../adrs/ADR-046.md), [US-26](../user_story/US-26.md), [SECURITY](../SECURITY.md), [DEPLOYMENT](../DEPLOYMENT.md), [logging-audit-work-order](../etc/logging-audit-work-order.md)
- **통합 이슈**: [#492 PDA 로깅 시스템 전면 개선 (통합 이슈)](https://github.com/CultrCamp/PDA/issues/492) — 하위 이슈 `LOG-01`~`LOG-44` (마일스톤 `v1.0.0`)
- **상태**: 승인됨 (미구현·미검증)

## Problem Statement

PDA의 현재 로깅은 `apps/api/src/pda_api/server.py`의 `logging.basicConfig`와 선택적 회전 파일 핸들러에 집중되어 있다. 다른 API 모듈, 대화 워커, LLM Gateway, 도구 루프, Provider, 음성, 기억, 감정, 성격, 알림 경로는 각자 임의의 `logger.info("...")` 문자열을 남긴다. 공통 이벤트 스키마, schema version, JSON 출력 옵션, 요청 컨텍스트 전파(`ContextVars`)가 없어 하나의 요청이 API에서 워커·Gateway·도구·기억·음성·알림을 통과한 과정을 재구성하기 어렵다.

기존 로그는 두 방향으로 잘못된다. 한편에서는 실제 파일 경로·외부 예외 문자열·traceback이 그대로 노출되고, 다른 한편에서는 `render_failed` 같은 추상 코드와 `result_sha256` 같은 해시 뒤에 실패 원인이 가려진다. 위젯 렌더 단계, JSONC 응답 파서의 `parts_error`, LLM 슬롯 상태 전이, 도구 결과 불명 원인, 스트리밍 세션 종료 이유, STT/TTS 첫 오디오 지연, 기억·감정·성격의 무변경 시도, TTL·임시 정리 결과, 알림 억제 사유처럼 진단에 필요한 경로는 조용히 지나간다. 운영 로그와 기존 append-only 감사 테이블(`auth_audit`, `provider_audit`, `tool_audit`, `notification_audit`)을 연결하는 통합 계층도 없다.

또한 `server.chat_logging`, `server.log_file`, `server.log_max_bytes`, `server.log_backup_count`가 최상위 서버 키로 흩어져 있고, 콘텐츠 원문을 다루는 토글이 `chat_logging` 하나뿐이라 사용자 요청·응답·도구 입출력·원본 JSONC·스트림 프레임·네트워크 메타데이터를 서로 독립적으로 켜고 끌 수 없다. 설정 파일은 `extra="forbid"`이므로 새 키를 추가하려면 기존 설치 YAML을 부팅 시 안전하게 변환하는 절차가 필요하다.

## Solution

표준 라이브러리만 사용하는 새 워크스페이스 패키지 `pda-logging`을 도입하고, 모든 PDA 구성 요소가 하나의 이벤트 봉투(`EventEnvelope`)와 컨텍스트 전파(`ContextVars`·`TraceCarrier`)를 사용하도록 통일한다. 기본 콘솔 출력은 사람이 읽기 쉬운 1줄 형식이고, `server.logging.format: json`으로 JSON Lines 출력을 선택할 수 있다. 모든 지속 시간은 단조 시계로 측정하고, 타임스탬프는 단일 UTC 시각으로 남긴다.

설정은 `server.logging.*` 아래로 모으고 기존 최상위 키를 자동 마이그레이션한다. `pda_persistence.install_config`에 신규 도입할 부팅 로더 함수 `load_install_config_for_boot`가 현재 `apps/api/src/pda_api/server.py`의 `load_boot_install_config` 부팅 경로를 대체·확장해 부팅 시 누락된 기본값을 보완하되, advisory lock과 원자적 `0600` 교체를 사용하고 쓰기가 불가능하면 읽기 전용으로 안전하게 저하한다. 콘텐츠 원문은 기본값 `false`인 독립 토글과 격리된 `0600` 콘텐츠 sink로만 기록하며, 운영 로그·콘솔·JSON 출력·감사·메트릭에는 원문을 복제하지 않는다.

운영 로그와 감사는 명시적 `AuditCoordinator`(운영→감사)와 `LoggingAuditBridge`(감사→운영)로 양방향 연결하되, `bridge_depth=1`과 3겹 루프 방지로 순환 기록을 막는다. 통합 조회는 새 감사 테이블이 아니라 읽기 모델 `LoggingAuditView`로 제공한다. 채팅 수명주기·terminal summary, `reply_format` JSONC 파서 진단, LLM/Gateway 단조 지표와 슬롯 이력, 도구 10개 outcome 상태, 스트리밍 세션 요약, 위젯 단계별 실패, STT/TTS, 기억·감정·성격 delta, 인증·설정·캐릭터·TTL·임시·알림 경로를 계측한다. 응답 포맷과 시스템 프롬프트는 바꾸지 않는다.

## User Stories

사용자 스토리는 [US-26 — PDA 로깅 시스템 전면 개선](../user_story/US-26.md)에 있다. 공통 형식·레벨·컨텍스트 전파, 채팅·JSONC·LLM·도구·스트리밍·위젯·음성·기억·감정·성격·인증·설정·캐릭터·TTL·임시·알림, 오류 처리와 노이즈 제거, `server.logging.*` 설정과 부팅 보완, 양방향 감사 연계, 전후 비교 검증을 포함한 39개 스토리(`US-26.1`~`US-26.39`)로 정리한다.

## Implementation Decisions

### §1 패키지 경계와 stdlib 전용 원칙

- 로깅 코어는 새 워크스페이스 패키지 `pda-logging`(Python import 이름 `pda_logging`)에 둔다. `pda_persistence`, `pda_security`, `pda_agent_runtime`, `pda_api`, `pda_worker` 등 어떤 패키지에도 로깅 구현을 분산하지 않는다.
- `pda-logging`은 표준 라이브러리만 사용한다. `structlog`, `loguru`, `python-json-logger`, `ruamel.yaml` 같은 제3자 의존성을 추가하지 않는다. JSON 직렬화는 `json`, YAML은 기존 `PyYAML`, 비동기 쓰기는 `asyncio`·`queue`·`threading`을 사용한다.
- `pda-logging`은 `pda_persistence`·`pda_security`·`pda_agent_runtime`을 import하지 않는다. 순환 import를 만들지 않기 위해 로깅 코어는 설정 값·이벤트 봉투·컨텍스트·sink·포매터 계약만 소유하고, 도메인별 이벤트 이름과 필드 스키마는 각 소비 모듈이 정의한다.
- `pda-logging`이 소유하는 공개 계약: `EventEnvelope`, `LogLevel`, `ConsoleLayout`, `SafeFormatter`, `SafeSink`, `ContentSink`, `TraceCarrier`, 컨텍스트 전파 함수, `emit`·`emit_once`, `configure_logging`, `shutdown_logging`, `AuditCoordinator`, `LoggingAuditBridge`, `LoggingAuditView`. 구현 상세 모듈 구조는 구현 이슈에서 정한다.
- 기존 `server.py`의 `_configure_logging`, `_SecureRotatingFileHandler`, websocket keepalive 필터는 이 패키지의 구성 경로로 흡수한다. 다른 모듈은 `pda_logging.get_logger(component)` 또는 동등한 팩토리를 사용한다.

### §2 `EventEnvelope` 스키마와 필드 순서

모든 구조화 이벤트는 다음 고정 순서의 봉투를 사용한다. 필드 순서는 콘솔·JSON·테스트 계약이며 임의로 바꾸지 않는다.

```text
EventEnvelope (fixed field order)
1. schema_version   # 정수, 현재 1
2. timestamp        # 단일 timezone-aware UTC ISO 8601 시각
3. level            # trace | debug | info | warning | error
4. component        # api | worker | gateway | tool | provider | speech | memory | emotion | personality | notification | audit | config ...
5. trace            # TraceCarrier 객체 또는 null
6. event            # 점으로 구분한 안정적인 이벤트 이름 (예: chat.turn.finished)
7. message          # 사람용 짧은 요약. 원문·외부 자유 문자열 금지
8. outcome          # ok | denied | failed | cancelled | unknown | skipped | ...
9. reason           # 안전한 오류/억제 코드 (예: tool_outcome_unknown)
10. duration_ms     # 단조 시계 기반 정수 밀리초 또는 null
11. fields          # 이벤트별 허용 필드만 담는 매핑
```

- `schema_version`은 봉투 구조가 바뀔 때만 올린다. 이벤트 이름과 `fields` 스키마는 각 소비 모듈이 소유하되, 기존 이벤트를 호환 불가능하게 바꾸면 새 이름을 쓴다.
- `timestamp`는 하나만 둔다. 로컬 시간대 변환은 표시 계층에서만 하고 봉투에는 UTC 시각을 기록한다. 지속 시간은 `time.monotonic()` 기반 `duration_ms`로만 계산하며 벽시계 차이로 계산하지 않는다.
- `trace`는 `TraceCarrier`의 직렬화 결과다. 누락된 ID는 `null`로 두거나 필드를 생략하며, 임의 값·다른 실행의 ID·`"-"` 같은 자리표시자로 꾸미지 않는다.
- `message`와 `reason`에는 외부 예외 원문, 절대 파일 경로, URL, 쿼리, 헤더, 비밀, 사용자 입력을 넣지 않는다. 원인은 `reason`의 안정적인 코드와 `fields`의 허용된 구조 값으로 표현한다.
- `fields`는 이벤트별 허용 목록을 통과한 값만 담는다. 임의 `extra={...}`를 그대로 통과시키지 않고, 허용되지 않은 키는 제거하거나 `redacted_field_count` 같은 안전한 집계로 대체한다.

### §3 Console 1줄 / JSON 출력과 단일 루트 핸들러

- 기본 포매터는 콘솔 1줄 형식이다. 예: `2026-12-31T00:00:00.000Z INFO chat chat.turn.finished outcome=ok duration_ms=142 trace=abc123 turn=def456`. ID는 짧게 축약하고(`ConsoleLayout`), `reason`·핵심 필드만 덧붙여 사람이 한눈에 읽을 수 있게 한다.
- `format: json`은 한 이벤트를 한 줄의 JSON 객체로 직렬화한다. ID는 축약하지 않고 전체 값을 기록하며, `timestamp`·`trace`·`fields`를 포함한 봉투 전체를 그대로 담는다.
- 루트 로거에 단일 핸들러 체인을 구성한다. 애플리케이션 로거가 중복으로 propagate해 같은 이벤트가 두 번 출력되지 않도록 `pda-logging` 구성 경로가 루트 핸들러를 소유하고, 개별 로거에 별도 스트림 핸들러를 추가하지 않는다.
- Uvicorn 로거(`uvicorn`, `uvicorn.error`, `uvicorn.access`)는 루트 체인으로 격리한다. `propagate`를 끄거나 전용 어댑터를 통해 같은 봉투·포매터를 사용하고, uvicorn 기본 포매터와 중복 출력하지 않는다. 접근 로그는 라우트 템플릿과 상태·시간만 남기고 원시 URL·쿼리·쿠키·헤더를 남기지 않는다.
- `server.logging.file`이 설정되면 콘솔과 파일에 같은 이벤트를 쓴다. 파일 핸들러는 기존처럼 POSIX에서 `0600`, 새로 만든 부모 디렉터리 `0700`, 회전 파일 `0600`을 유지하고 Windows에서는 상속된 NTFS ACL을 따른다. 콘텐츠 sink는 별도 파일이며 운영 로그 파일과 합치지 않는다.

### §4 레벨, 실패 격리, 비동기 쓰기, `emit_once`

- 레벨은 `trace`, `debug`, `info`, `warning`, `error` 다섯 개다. `trace`는 기존 `_TRACE_LOG_LEVEL`에 대응하는 가장 낮은 단계다. `server.logging.level`이 기본 레벨을 정하고, `server.debug: true`는 명시적 `level`이 없을 때만 `debug`로 해석한다. 기존 설정을 백필·마이그레이션할 때 `server.debug: true`이고 `server.logging.level`이 없으면 기본값을 기록하기 전에 `server.logging.level: debug`를 도출해 기록하므로 `server.debug: true`가 `info`로 조용히 강등되지 않는다.
- 노이즈 억제: `aiosqlite`는 `warning` 이상만 통과시키고, WebSocket keepalive·ping/pong 프레임 로그는 `trace`로 강등한다. 반복 상태 폴링·readiness 성공·정상 no-op 갱신은 `info`가 아니라 `trace`/`debug` 또는 이벤트 억제 대상으로 둔다.
- `SafeFormatter`와 `SafeSink`가 로깅 자체의 실패를 격리한다. 포매터가 이벤트를 직렬화하지 못하거나 sink가 쓰기에 실패해도 예외를 요청 처리 경로로 전파하지 않는다. 대신 루프를 만들지 않는 최소한의 대체 문자열(이벤트 이름·컴포넌트·안전한 reason 코드)을 한 번만 남기고 실패 건수를 집계한다.
- 파일·콘텐츠 sink 쓰기는 크기가 제한된 비동기 writer 큐를 사용한다. 큐가 가득 차면 요청 경로를 막지 않고 드롭 건수를 집계하며, 종료 시 `shutdown_logging`이 제한 시간 안에 flush를 시도한다. 드롭·실패가 원격 LLM 종료 확인, 슬롯 해제, 감사 커밋의 성공을 뜻하지 않는다.
- `emit_once`는 하나의 턴·job·도구 호출·스트림 세션의 terminal 이벤트를 정확히 한 번만 남기게 한다. dedup 키는 이벤트 이름과 trace/job/turn/tool_call ID 조합으로 만들며, 같은 실행의 중복 완료·재진입·취소 경합에서 terminal 요약이 두 번 기록되지 않는다. 감사 복구의 중복 방지 키와는 별개다.

### §5 `ContextVars`·`TraceCarrier`·병렬 분기 전파

- 요청·작업 실행 컨텍스트는 `contextvars.ContextVar`로 전파한다. asyncio 태스크, 스레드 풀, `asyncio.to_thread`, 백그라운드 작업 생성 시 컨텍스트를 명시적으로 복사한다. 암묵적 전역 변수나 스레드 로컬을 사용하지 않는다.
- `TraceCarrier` 필드: `trace_id`, `turn_id`, `job_id`, `request_id`, `span_id`, `parent_span_id`, `tool_call_id`, `external_request_id`, `attempt`, `retry_index`, `parallel_branch_id`. 각 필드는 해당 실행에 실제로 존재할 때만 채우고, 존재하지 않으면 `null` 또는 생략한다.
- `trace_id`는 하나의 사용자 요청·스케줄 실행·외부 이벤트가 시작될 때 새로 발급한다. API→워커→Gateway→도구→Provider→음성→기억·알림으로 이어지는 하위 실행은 상위 `trace_id`와 `parent_span_id`를 이어받고 새 `span_id`를 만든다.
- `attempt`는 같은 턴의 모델 시도 번호, `retry_index`는 같은 종류의 재시도 번호다. 재시도는 새 `span_id`를 쓰고 이전 시도와 같은 `turn_id`를 유지한다. `tool_call_id`는 도구 호출 단위, `external_request_id`는 외부 Provider·MCP 요청 단위다.
- 병렬 분기는 `spawn_branch`로 격리한다. 각 분기는 `parallel_branch_id`와 독립 `span_id`를 받고 부모 `trace_id`를 공유한다. 한 분기의 취소·실패·컨텍스트 변경이 다른 분기의 컨텍스트를 오염시키지 않는다. 병렬 실행이 아닌 경로에는 `parallel_branch_id`를 만들지 않는다.
- 누락된 ID를 다른 ID로 복사하거나 임의 UUID로 채우지 않는다. 예를 들어 아직 job이 생성되지 않은 API 요청에 `job_id`를 꾸며 넣지 않는다.
- 컨텍스트는 로깅 뿐 아니라 감사 이벤트와 `LoggingAuditView` 연결에 같은 ID를 사용한다. 다만 임시 대화에는 장기 추적 식별자를 남기지 않는다(§16).

### §6 `server.logging.*` 설정과 레거시 마이그레이션

승인된 `server.logging.*` YAML 형태는 다음과 같다.

```yaml
server:
  logging:
    level: info                    # trace | debug | info | warning | error
    component_levels: {}           # 예: {uvicorn: warning, pda_worker: debug}
    third_party_levels: {}         # 예: {aiosqlite: warning}
    format: console                # console | json
    timestamp_format: iso8601      # UTC ISO 8601
    timezone: null                 # 콘솔 표시용 IANA 시간대, null이면 server.timezone
    file: null                     # 예: ./deploy/logs/server.log
    max_bytes: 10485760            # 1024..1073741824
    backup_count: 5                # 0..100
    retention_days: null           # 콘텐츠 sink 보존 기간(일), null이면 기간 제한 없음
    max_field_length: 2048         # 필드 값 최대 길이
    max_line_bytes: 16384          # 이벤트 한 줄 최대 바이트
    sampling: off                  # off 또는 0.0..1.0, 감사·terminal은 제외
    chat_logging: false            # FR-23 사용자 선택 LLM 대화 원문 기록
    log_user_messages: false       # 콘텐츠 sink 전용
    log_assistant_responses: false # 콘텐츠 sink 전용
    log_tool_io: false             # 콘텐츠 sink 전용
    tool_io_scope: off             # off | args | result | both
    log_raw_model_jsonc: false     # 콘텐츠 sink 전용
    log_stream_frames: false       # 콘텐츠 sink 전용
    log_network_metadata: false    # 콘텐츠 sink 전용
    content_file: null             # 격리된 0600 콘텐츠 sink 경로
```

- 기존 최상위 키를 다음과 같이 옮긴다: `server.chat_logging` → `server.logging.chat_logging`, `server.log_file` → `server.logging.file`, `server.log_max_bytes` → `server.logging.max_bytes`, `server.log_backup_count` → `server.logging.backup_count`. 새 키와 레거시 키가 동시에 있으면 새 키를 우선하고 레거시 키를 제거한다. `server.debug`는 유지하되 `server.logging.level`이 명시되면 그 값을 우선한다. 다만 `server.debug: true`이고 `server.logging.level`이 없는 기존 설정을 백필·마이그레이션할 때는 기본값을 기록하기 전에 `server.logging.level: debug`를 도출해 기록하므로 `server.debug: true`가 `info`로 조용히 강등되지 않는다.
- `component_levels`와 `third_party_levels`는 허용된 컴포넌트·로거 이름에만 적용하는 레벨 재정의다. 임의 로거 이름을 무제한 허용하지 않고 알려진 목록·패턴으로 검증한다. `timestamp_format`은 봉투의 UTC ISO 8601 직렬화 형식을 정하고, `timezone`은 콘솔 1줄 표시에만 적용한다. 봉투의 `timestamp`는 항상 UTC다.
- `retention_days`는 콘텐츠 sink에만 적용하는 보존 기간이다. 콘텐츠 sink는 운영 로그와 동일하게 `max_bytes`·`backup_count`로 크기 기반 회전하며, 회전 파일은 `retention_days`에 따라 보존 기간이 지난 파일을 삭제한다. 운영 로그 보존은 `retention_days`가 아니라 `max_bytes`·`backup_count` 회전이 정한다. `max_field_length`와 `max_line_bytes`는 마스킹 뒤 값을 자르는 상한이며, 한 줄이 상한을 넘으면 원문을 자르지 않고 안전한 요약·잘림 표시로 대체한다. `sampling`은 감사·terminal·오류 이벤트를 제외한 운영 로그에만 적용하고, 감사 레코드는 샘플링하지 않는다.
- 모든 콘텐츠 토글은 서로 독립적이며 기본값은 `false`(또는 `off`)다. 하나를 켜도 다른 토글이 켜지지 않는다. `chat_logging: true`는 [ADR-003 추가 승인](../adrs/ADR-003.md)과 FR-23에 따라 사용자의 요청 전문과 필터되지 않은 LLM 응답 전문을 콘텐츠 sink에 저장하며, `log_user_messages`·`log_assistant_responses` 같은 세부 토글의 설정과 무관하게 그 계약을 유지한다. 세부 토글은 다른 경로의 추가 콘텐츠 필드를 콘텐츠 sink에만 기록한다.
- `tool_io_scope`는 `log_tool_io: true`일 때 도구 인수(`args`), 결과(`result`) 또는 둘 다(`both`)를 콘텐츠 sink에 기록할지 정한다. `log_tool_io: false`이면 `tool_io_scope` 값과 무관하게 기록하지 않는다.
- `content_file`이 `null`이고 콘텐츠 토글이 하나라도 켜져 있으면 `server.logging.file`이 설정된 경우 `<file>.content`, 아니면 `./deploy/logs/content.log`를 콘텐츠 sink로 사용한다. 콘텐츠 sink는 운영 로그 파일·콘솔·JSON 출력과 분리되고 POSIX에서 `0600`, 새 부모 디렉터리 `0700`을 적용한다. 콘텐츠 sink의 크기 기반 회전은 `server.logging.max_bytes`와 `server.logging.backup_count`를 재사용하고, 회전 파일 보존은 `server.logging.retention_days`를 함께 적용한다. 경로를 열 수 없으면 콘텐츠 기록을 끄고 안전한 `logging_content_sink_unavailable` 이벤트를 남기며 서버는 계속 기동한다.
- `server.logging.file`이 `null`이면 운영 로그는 콘솔에만 출력한다. 기존 `server.log_file`이 빈 문자열이면 `null`로 해석한다.
- `format`·`level`·경로·범위 검증은 설치 YAML 검증 단계에서 수행하고 잘못된 값은 기존 `invalid_config` 흐름으로 거부한다. 새 키는 `ServerEnvConfig`와 동등한 `extra="forbid"` 검증 모델에 추가한다.

### §7 부팅 시 기본값 보완(신규 `load_install_config_for_boot`)

- 서버·워커 기동은 `pda_persistence.install_config`에 신규 도입할 `load_install_config_for_boot` 경로를 사용한다. 이 함수는 현재 `apps/api/src/pda_api/server.py`의 `load_boot_install_config`와 `pda_persistence.install_config.load_install_config` 부팅 경로를 대체·확장한다. 이 경로는 설치 YAML을 읽어 `server.logging` 섹션이 없거나 레거시 최상위 키가 남아 있으면 §6 규칙으로 정규화한 뒤 YAML에 기본값을 명시적으로 기록한다. `server.debug: true`이고 `server.logging.level`이 없으면 기본값을 기록하기 전에 `server.logging.level: debug`를 도출해 기록한다.
- 보완은 부팅 시에만 수행한다. 요청 처리·설정 조회·API 호출은 YAML을 암묵적으로 다시 쓰지 않는다. 사용자가 설정을 저장하는 명시적 경로만 정규화된 형태를 쓴다.
- 동시 기동(API·워커·재시작) 경합을 막기 위해 설치 YAML 옆의 잠금 파일에 OS advisory lock을 잡고, 잠금 안에서 YAML을 다시 읽어 최신 내용을 기준으로 정규화한다. 쓰기는 기존 `write_install_config`처럼 같은 디렉터리의 임시 파일에 flush·fsync 후 원자적으로 교체하고 `0600` 권한을 적용한다.
- 잠금 획득 실패·읽기 전용 파일 시스템·권한 부족으로 보완 쓰기가 불가능하면 기동을 실패시키지 않고 정규화된 설정을 메모리에서만 사용한다. 이때 안전한 `logging_config_backfill_skipped` 이벤트(사유 코드와 파일 이름만)를 남긴다. YAML이 손상됐거나 검증에 실패한 경우는 기존 기동 오류 처리(`invalid_config` 등)를 유지한다.
- 보완 후에도 알 수 없는 `server.logging` 키나 잘못된 타입은 거부한다. 레거시 키와 새 키가 충돌하면 새 키를 보존하고 레거시 키를 제거한다.
- YAML 주석 보존: 표준 라이브러리 YAML(`PyYAML`)은 주석과 일부 서식을 보존하지 못한다. 보완·마이그레이션 쓰기는 주석을 잃을 수 있으며, 이는 제3자 YAML 의존성을 추가하지 않는 결정의 대가다. 운영자는 주석이 중요한 설명을 별도 문서에 두거나 재저장을 수용한다.

### §8 개인정보 보호·마스킹·콘텐츠 토글·격리 sink

- 기본값은 프라이버시 우선이다. 운영 로그·콘솔·JSON·감사·메트릭에는 사용자 원문, 모델 원문, 도구 입출력, 스트림 프레임, 오디오·이미지 바이너리·Base64, 시스템 프롬프트, 전체 대화 이력, 인증 헤더·토큰·비밀값, 절대 파일 경로, 원시 URL·쿼리·쿠키, 외부 자유 오류 문자열을 기록하지 않는다.
- `SafeFormatter` 전에 적용하는 마스킹·허용 목록 계층이 이벤트 필드를 검사한다. 경로는 파일 이름 또는 안정적인 상대 식별자로 줄이고, 예외는 예외 클래스 이름과 안전한 `reason` 코드로 바꾸며, `result_sha256` 같은 결과 해시는 로그에서 제거한다. 해시는 감사·중복 방지가 필요한 저장 계층에만 남기고 운영 로그로 확산하지 않는다.
- 콘텐츠 등급 이벤트는 `content=true` 표시와 함께 콘텐츠 sink에만 기록한다. 운영 로그·콘솔·JSON·감사에는 같은 내용을 복제하지 않는다. 콘텐츠 sink 경로·권한·회전·보존은 운영 로그와 분리하고 `server.logging.content_file`로 경로를 정하며, 크기 기반 회전에는 `server.logging.max_bytes`·`server.logging.backup_count`를 재사용하고 회전 파일 보존에는 `server.logging.retention_days`를 함께 적용한다. 회전 파일을 포함한 콘텐츠 sink 파일은 POSIX에서 `0600`을 유지한다.
- 콘텐츠 토글별 허용 범위: `chat_logging`은 사용자 요청 전문과 필터되지 않은 LLM 응답 전문(FR-23), `log_user_messages`·`log_assistant_responses`는 해당 메시지 텍스트, `log_tool_io`+`tool_io_scope`는 도구 인수·결과, `log_raw_model_jsonc`은 원본 JSONC 응답, `log_stream_frames`는 스트림 프레임 요약이 아닌 원문, `log_network_metadata`는 허용된 네트워크 메타데이터다. 어느 토글도 시스템 프롬프트·대화 이력 전체·인증 정보·전송 헤더를 포함하지 않는다.
- 임시 대화는 모든 콘텐츠 토글이 켜져 있어도 원문·대화 ID·첨부 ID·감정·관계 변경을 영속 로그에 남기지 않는다. 스트리밍 실패 시 실제 수신분과 실패 상태를 구분하고 수신하지 않은 전문을 꾸미지 않는다.
- 콘텐츠 sink 쓰기 실패는 운영 로그에 원문을 대신 남기지 않는다. 안전한 실패 코드와 드롭 건수만 기록한다.

### §9 채팅 수명주기와 terminal summary

- 채팅 턴 이벤트: `chat.turn.queued`, `chat.turn.started`, `chat.attempt.started`, `chat.delta`, `chat.voice`, `chat.part`, `chat.turn.completed`, `chat.turn.failed`, `chat.turn.cancelled`. 각 이벤트는 `trace`의 `turn_id`, `request_id`, `attempt`, `retry_index`를 사용하고 `duration_ms`는 단조 시계로 계산한다.
- `chat.delta`·`chat.voice`는 원문 텍스트를 담지 않고 delta 개수·길이 집계·첫 delta까지의 지연만 기록한다. 원문은 `chat_logging` 또는 해당 콘텐츠 토글이 켜진 경우에만 콘텐츠 sink로 간다.
- terminal summary는 `chat.turn.completed`·`chat.turn.failed`·`chat.turn.cancelled` 중 하나로 `emit_once`를 통해 정확히 한 번 남긴다. 필드: `wall_ms`(턴 시작부터 terminal까지 실제 경과), `child_sum_ms`(턴이 실행한 자식 구간 지속 시간의 합), `parallel_overlap_ms`(자식 합이 실제 경과보다 큰 중첩 시간, 음수는 0으로 보정), `attempts`, `tool_calls`, `deltas`, `voice_deltas`, `parts`, `reason`, `outcome`. `wall_ms`와 `child_sum_ms`·`parallel_overlap_ms`를 구분해 병렬·대기·중첩 시간을 오해하지 않게 한다.
- 턴 실패 시 실패 단계(예: `llm`, `tool`, `reply_parse`, `widget`, `persist`), 안전한 오류 코드, 취소 여부를 남기고 외부 예외 원문은 남기지 않는다. 툴 루프 한도·취소 확인 실패는 별도 reason 코드로 구분한다.
- 큐 대기(`queued`→`started`), 첫 토큰(TTFT), 첫 delta, 마지막 delta, 저장 완료를 각각 단조 시각 차이로 남겨 어느 구간이 느린지 좁힐 수 있게 한다.

### §10 JSONC 응답 파서 진단

- `reply_format`의 JSONC 응답 파서는 응답 포맷·프롬프트·검증 규칙을 바꾸지 않고 파싱 결과 진단만 남긴다. 진단 이벤트는 `reply.parse.finished`(또는 동등한 안정적 이름)이며 다음 실제 파서 필드를 반영한다: `version`, `chat`, `voice`, `parts`, `widget`(레거시 키 존재 여부), `parts_error`, `mode`(`detect`/`json`/`plain`), 복구 경로.
- 원문 내용은 기본적으로 기록하지 않는다. `version`은 파싱 성공 시 실제 값, 실패 시 `-1`; `chat`·`voice`는 존재 여부·길이·서로 복제됐는지 여부만; `parts`는 개수·타입 분포·검증 성공/실패만; `parts_error`는 불리언으로 남긴다. 레거시 `widget` 키가 있으면 존재 여부와 무시 여부를 남긴다.
- 복구 경로 enum 예: `json_ok`, `plain_text_fallback`, `parts_error_text_fallback`, `parts_text_derived`, `chat_voice_mirrored`, `empty_reply_fallback`. 실제 구현의 분기 이름과 맞추되 원문은 담지 않는다.
- `log_raw_model_jsonc: true`이면 원본 JSONC 응답을 콘텐츠 sink에만 남긴다. `chat_logging: true`의 필터되지 않은 응답 전문과 중복 저장하지 않도록 같은 원문의 중복 기록을 피하거나 동일 콘텐츠 sink에 한 번만 기록한다.
- 파싱 실패·복구는 사용자 화면·응답 계약·시스템 프롬프트를 바꾸지 않는다. 기존 `parts_error`·`-1` 버전·텍스트 폴백 동작을 그대로 유지한다.

### §11 LLM 단조 계측과 Gateway 슬롯 이력

- LLM 요청 이벤트: `llm.request.started`, `llm.request.first_token`, `llm.request.finished`, `llm.request.failed`, `llm.request.cancelled`. 지연·TTFT·총 시간은 `time.monotonic()` 기반 `duration_ms`로 기록하고 벽시계 시각과 섞지 않는다. 토큰 사용량은 기존 사용량 장부와 같은 단위로 기록하되 원문·프롬프트·응답은 남기지 않는다.
- `fields`: `provider_key`(내부 참조), `model`(검증된 허용 값), `attempt`, `retry_index`, `ttft_ms`, `duration_ms`, `input_tokens`, `output_tokens`, `reasoning_tokens`, `request_kind`(`preflight`/`chat`/`specialist`/`other`), `fallback_used`, `reason`. 사용자 정의 자유 문자열을 그대로 기록하지 않는다.
- Gateway 슬롯 이력: `gateway.slot.acquire`, `gateway.slot.wait`, `gateway.slot.mark_unknown`, `gateway.slot.cancel_requested`, `gateway.slot.cancel_confirmed`, `gateway.slot.release`, `gateway.slot.operator_release`. 각 이벤트는 `request_id`, `owner_epoch`, `reason`, `duration_ms`를 포함하고 슬롯 상태 전이를 `trace_id`·`job_id`와 연결한다.
- 현재 슬롯 상태 저장과 이벤트 이력은 역할이 다르며 둘 다 유지한다. 로그·감사는 상태 전이 이력이고, 슬롯 저장소는 현재 소유권의 권위다. 불명(`unknown`) 전환·취소 요청·취소 확정·종료 확인·해제를 구분해 로컬 취소와 원격 종료 확인을 혼동하지 않는다.
- 로그 sink 실패·감사 실패가 슬롯 해제·원격 종료 확정으로 해석되지 않는다. 이벤트 기록 실패는 안전한 `logging_sink_failed` 집계로만 관측한다.

### §12 도구 10개 outcome 상태와 구조화 요약

도구 실행의 정규 `ToolOutcome` 상태는 다음 10개다.

```text
ToolOutcome
1.  proposed    # 모델이 도구 호출을 제안; 정책 검사 전
2.  denied      # 정책·scope·상위 DENY·인수 검증으로 거부; 실행 전
3.  expired     # claim·승인·TTL 만료로 실행 전 종료
4.  claimed     # 실행 직전 검사 통과 후 소유권 확보; 아직 디스패치 전
5.  cancelled   # 디스패치 전 취소; 부작용 없음
6.  skipped     # 루프 한도·중복 억제 등으로 실행하지 않음
7.  succeeded   # 실행 후 정상 결과 반환
8.  failed      # 실행 후 확정 오류 결과(isError·검증 실패 등)
9.  timeout     # 디스패치 후 제한 시간 초과; 부작용 가능, 자동 재시도 금지
10. unknown     # 디스패치 후 결과 불명(전송 오류·프로세스 종료·모호한 응답); 자동 재시도 금지
```

- 각 전이는 `tool.call.proposed`, `tool.call.denied`, `tool.call.claimed`, `tool.call.finished` 등 안정적 이벤트와 `tool_call_id`, `tool_id`, `request_id`, `trace_id`, `attempt`로 연결한다. `unknown`은 원인 enum(`transport_error`, `process_exit`, `ambiguous_response`, `slot_unknown` 등)으로 구분한다.
- 구조화 요약 이벤트 `tool.call.summary`는 terminal 시점에 `emit_once`로 한 번 남긴다. 필드: `tool_id`, `effect_class`(`read`/`write` 등), `outcome`, `reason`, `duration_ms`, `policy_version`, `attempt`, `retry_index`, `has_structured_content`, `is_error`. 입력·결과 원문과 외부 예외 문자열은 넣지 않는다.
- 기존 `result_sha256` 같은 해시는 감사·중복 방지 저장에만 필요한 범위로 유지하고 운영 로그·메트릭으로 확산하지 않는다. 감사가 필요로 하는 필드만 `AuditCoordinator`를 통해 기존 감사 테이블에 남긴다.
- `proposed`·`claimed`·`succeeded`·`unknown`·`denied` 같은 기존 감사 이벤트와 새 10개 상태를 모순 없이 매핑한다. 감사 테이블의 기존 값·제약을 깨지 않고, 세부 상태는 운영 로그·구조화 요약에서 구분한다.
- timeout·unknown·취소·모호한 결과 뒤 도구를 자동 재시도하지 않는다. `skipped`·`expired`·`cancelled`는 부작용이 없음을 전제로만 사용한다.

### §13 스트리밍 세션 요약

- 스트리밍 세션은 `stream.session.started`, `stream.session.finished`, `stream.session.failed`, `stream.session.cancelled`로 시작·종료를 기록하고 terminal은 `emit_once`로 한 번만 남긴다.
- 요약 필드: `frames`, `text_deltas`, `voice_deltas`, `part_events`, `bytes`, `ttft_ms`, `wall_ms`, `last_chunk_delay_ms`, `late_chunks_dropped`, `barge_in`, `generation`, `reason`. 프레임·청크 원문은 기록하지 않는다.
- 클라이언트 재생 피드백은 서버 수신값과 구분하고, 지연 도착·이전 generation 프레임 폐기 건수를 집계한다. 부분 재생·부분 수신을 성공으로 기록하지 않는다.
- `log_stream_frames: true`이면 프레임 원문을 콘텐츠 sink에만 기록하고 운영 로그·요약에는 길이·개수만 남긴다.

### §14 위젯 단계별 실패 컨텍스트

- 위젯 렌더는 단계별로 진단한다: `lookup`(위젯·연동 조회), `mode_check`, `data`(데이터 준비·검증), `validate`(스키마·크기·깊이), `render`(템플릿 실행), `sanitize`(정제), `persist`(저장). 각 단계는 `widget.render.failed` 이벤트에 `stage`, `widget_id`(또는 생성 위젯 여부), `mode`, `reason`, `duration_ms`를 남긴다.
- 기존처럼 모든 렌더 실패를 `render_failed` 하나로 뭉개지 않는다. 안전한 세부 reason 코드(예: `widget_not_found`, `widget_mode_mismatch`, `widget_data_missing`, `widget_data_too_large`, `widget_template_required`, `widget_source_invalid`, `sanitize_failed`)를 유지·세분화하고 실패 단계를 함께 남긴다.
- 템플릿 원문·데이터 원문·정제 전 HTML·사용자 데이터는 로그에 넣지 않는다. 템플릿 해시·위젯 버전·모드·단계·오류 코드만 남긴다.
- 렌더 실패 시 기존 텍스트 폴백·위젯 생략 동작은 바꾸지 않는다. 실패 원인 진단만 추가한다.

### §15 STT/TTS 계측

- STT: `stt.request.started`, `stt.request.finished`, `stt.request.failed`에 `duration_ms`, `audio_duration_ms`, `rtf`(실시간 대비 처리 시간 비율), `chunk_count`, `bytes`, `reason`을 기록한다. 전사 원문·오디오 바이너리·Base64는 기록하지 않는다.
- TTS: `tts.request.started`, `tts.request.first_audio`, `tts.request.finished`, `tts.request.failed`에 `ttfa_ms`(합성 요청부터 첫 재생 가능 오디오까지), `duration_ms`, `audio_duration_ms`, `rtf`, `chunk_count`, `bytes`, `reason`을 기록한다.
- 음성 턴 terminal 요약은 사용자 요청부터 첫 실제 재생, 합성 요청부터 첫 재생 가능 오디오, 재생 대기, 중단부터 실제 정지 시간을 분리한다. 클라이언트 재생 피드백은 서버 수신값과 구분·검증하고 프레임·청크는 집계한다.
- 오디오·이미지 바이너리와 Base64, 전체 Speech IR, 민감 텍스트는 로그·메트릭·감사에 넣지 않는다. 표현 손실·폴백·terminal 상태만 필요한 범위로 남긴다.
- 실패·중단·텍스트 폴백·부분 재생을 구분해 일부 재생을 성공으로 기록하지 않는다.

### §16 기억·감정·성격·인증·설정·캐릭터·TTL·임시·알림 계측

- **기억·지식**: 검색은 scope 검증 결과, 후보/최종 건수, 지연, 인덱스 버전만 기록한다. 검색어·결과 원문·벡터·임베딩·성격/감정 제안 원문은 제외한다. 색인 전환·재색인·상태 갱신은 단계·건수·결과·이유를 남긴다.
- **감정·성격**: 상태 변경은 delta 전용이다. 이전 값·새 값·변경 필드 수·트리거 종류·버전·commit 경계만 남기고, 변화가 없는 no-op 시도는 `info`에서 억제하고 `trace`/`debug` 또는 집계로만 다룬다. 대화 원문·기억 원문은 넣지 않는다.
- **인증·설정·캐릭터 감사**: `AuditCoordinator`를 통해 기존 append-only 감사 테이블에 actor/scope, action, object reference, outcome, trace, policy/configuration version, event ID를 남긴다. 설정 변경은 필드 이름·이전/새 버전·결과만 기록하고 비밀 변경 값은 제외한다. 캐릭터 전환·핵심 편집·바인딩·패키지 작업은 이전/새 버전과 generation, 결과를 남긴다. 필드 이름만 기록하고 비밀 값은 기록하지 않는다.
- **TTL·임시 정리**: 처리 건수, 단계, 실패/완료, 지연, 삭제 범위를 기록한다. 외부 Provider 삭제나 즉시 모든 백업 삭제를 보장하는 이벤트를 만들지 않는다. 임시 모드는 진입·종료·정리를 내용·대화 ID·첨부 ID·감정/관계 변경과 연결하지 않고 최소 사유·건수만 집계하며 장기 추적 식별자를 부여하지 않는다. 임시 대화 원문은 로그 ON에서도 영속화하지 않는다.
- **알림**: dedup·방해 금지·채널 선택·전달 결과·읽음/ACK·구독 비활성화를 `trace_id`·`job_id`로 연결한다. 주소·endpoint·payload·summary는 로그에 넣지 않고, 전달 이력 재시도와 신규 발송을 구분한다.
- **기존 지표·장부**: 기본 worker/heartbeat/Redis/job 지표와 LLM 사용량 장부를 재사용한다. 새 지표는 제한된 enum 라벨만 사용하고 사용자/캐릭터/request ID·URL·해시·자유 오류를 라벨로 사용하지 않는다.

### §17 양방향 `logging_audit`·오류 처리·노이즈 제거

- **연계 계층 구성**: `logging_audit` 연계는 `AuditCoordinator`(운영→감사), `LoggingAuditBridge`(감사→운영), `LoggingAuditView`(통합 읽기) 세 구성 요소로 이뤄진다. 어느 것도 로거 호출만으로 감사 행을 만들거나 새 통합 감사 테이블을 쓰지 않는다.
- **운영→감사(`AuditCoordinator`)**: 도메인 상태 변경과 감사 기록을 명시적 coordinator로 묶는다. 같은 저장소 변경과 감사는 가능한 한 동일 트랜잭션으로 커밋한다. SQLite 슬롯과 PostgreSQL 감사처럼 원자 커밋할 수 없는 경계는 비민감 durable receipt와 재처리 중복 방지 키로 연결하고, 감사 복구가 외부 효과·슬롯 해제를 재실행하지 않게 한다. 로거 호출 자체가 감사 행을 쓰게 하지 않는다. 감사 저장 실패는 안전한 `audit.write_failed` 이벤트와 집계로 관측하고, 이미 거부된 요청은 거부를 유지하며 기록 실패로 정책을 완화하거나 재실행하지 않는다.
- **감사→운영(`LoggingAuditBridge`)**: 커밋된 감사 레코드를 운영 이벤트(`audit.<domain>.<action>`)로 연결한다. 이벤트는 `bridge_depth=1`과 `source=logging_audit_bridge` 표시를 가진다. 3겹 루프 방지: (1) `bridge_depth >= 1`이거나 브리지 출처 표시가 있는 이벤트는 브리지가 다시 변환하지 않는다. (2) 브리지 방출과 sink 기록 구간에서 `ContextVar` 깊이 카운터를 증가시키고 깊이가 0보다 크면 로깅·감사 훅이 재진입하지 않는다. (3) 감사 쓰기 경로는 `audit_bridge` 표시가 있거나 브리지 이벤트 dedup 키와 일치하는 운영 이벤트를 감사 행으로 변환하지 않는다. 브리지 출력은 원본 감사 레코드 ID를 dedup 키로 사용해 한 번만 방출한다.
- **통합 읽기(`LoggingAuditView`)**: 새 통합 감사 테이블을 만들지 않는다. `LoggingAuditView`는 설정된 운영 로그(JSON Lines 파일 또는 파일이 없을 때 제한된 메모리 링 버퍼)와 기존 감사 테이블을 `trace_id`·`job_id`·`request_id`·`tool_call_id`로 조회 시점에 연결하는 읽기 전용 모델이다. 파일 로그가 없으면 감사만 표시하고 `operational_log_unavailable`을 명시한다. 뷰는 쓰기·재처리·정책 변경 권한이 없다.
- **오류 처리**: 최상위 경계(요청 핸들러, 워커 job, Gateway 호출, 도구 wrapper, 스트림 종료)에서만 스택 트레이스를 한 번 기록한다. 하위 계층은 예외를 전파하며 같은 예외를 반복해 `exc_info`로 다시 기록하지 않는다. 운영 로그에는 예외 클래스와 안전한 코드·단계만 남기고, 디버그가 아닌 이상 스택 트레이스는 `error` 이벤트 한 곳에만 붙인다. 절대 경로·외부 예외 메시지·비밀은 스택 트레이스에서도 마스킹한다.
- **노이즈 제거**: Uvicorn 접근 로그의 원시 URL·쿼리 제거, WebSocket keepalive/ping-pong `trace` 강등, `aiosqlite` 억제, 정상 readiness·반복 폴링·no-op 상태 갱신의 `info` 억제, 중복 시작·종료 로그 제거, 단일 루트 핸들러로 인한 중복 출력 제거를 적용한다.
- **호환·마이그레이션**: YAML 변경은 additive·자동 보완이며 DB 스키마 마이그레이션은 기본적으로 필요 없다. cross-store receipt나 슬롯 이력 테이블을 새로 저장하기로 하면 additive 마이그레이션과 rollback을 별도 구현 이슈에 기록한다. 기존 감사 테이블의 일괄 삭제·원문 backfill은 하지 않는다.

## Testing Decisions

- **좋은 테스트**: 외부에서 관찰 가능한 동작을 확인한다. 내부 함수 이름·사설 helper·로그 호출 횟수를 복제하지 않는다. "콘솔 기본이 1줄이고 JSON 옵션이 전체 ID를 담는가", "요청 하나의 API→워커→Gateway→도구→감사 이벤트가 같은 `trace_id`로 재구성되는가", "운영 로그에 원문·경로·예외·해시가 새지 않는가", "콘텐츠 토글을 하나만 켰을 때 해당 범주만 콘텐츠 sink에 가는가", "기존 YAML이 부팅 시 정규화되고 레거시 키가 제거되는가", "감사 브리지가 순환하지 않고 한 번만 방출되는가", "terminal 요약이 경합·중복에서도 한 번만 기록되는가"를 본다.
- **Seam 1 — `pda-logging` 코어 (신규/기존 로깅 테스트 확장)**: `EventEnvelope` 고정 필드 순서, UTC timestamp와 단조 `duration_ms`, Console 1줄 축약과 JSON 전체 ID, 레벨 필터와 `trace` 강등, 단일 루트 핸들러·uvicorn 중복 방지, `SafeFormatter`/`SafeSink` 실패 격리, 유계 비동기 큐 드롭 집계와 shutdown flush, `emit_once` 중복 억제, `ContextVar` 전파와 `spawn_branch` 병렬 격리, 누락 ID 미생성을 확인한다.
- **Seam 2 — 설정·마이그레이션·부팅 보완 (기존 설치 설정 테스트 확장)**: `server.chat_logging`/`server.log_file`/`server.log_max_bytes`/`server.log_backup_count` → `server.logging.*` 마이그레이션, 새 키 우선·레거시 제거, 모든 콘텐츠 토글 기본 비활성, `content_file` 기본 해석과 `0600` 권한, 신규 `load_install_config_for_boot`의 advisory lock·원자적 교체·쓰기 불가 시 읽기 전용 저하, 잘못된 타입·미지원 키 거부, `server.debug`와 `level` 우선순위(기존 설정의 `server.debug: true` → `server.logging.level: debug` 도출 포함)를 확인한다. `pglite`/`fakeredis`와 격리 임시 디렉터리를 사용하고 실제 머신 경로를 사용하지 않는다.
- **Seam 3 — 프라이버시·마스킹·콘텐츠 sink**: 운영 로그·콘솔·JSON·감사·메트릭에 합성 원문·비밀·절대 경로·URL·쿼리·헤더·오디오 Base64·시스템 프롬프트가 포함되지 않는지 확인한다. 각 콘텐츠 토글의 독립성, `chat_logging` ON에서 사용자 요청 전문과 필터되지 않은 응답 전문이 콘텐츠 sink에만 보존되는지, `log_tool_io`와 `tool_io_scope`, `log_raw_model_jsonc`, `log_stream_frames`, `log_network_metadata`, 임시 대화 비영속, 콘텐츠 sink 실패 시 원문 미대체를 확인한다.
- **Seam 4 — 채팅·JSONC·LLM·도구·스트림·위젯 (기존 경계 테스트 확장)**: `tests/test_reply_format.py`에서 `version`/`chat`/`voice`/`parts`/레거시 `widget`/`parts_error`/복구 경로 진단과 원문 미기록을 확인한다. `tests/test_chat_worker.py`·`tests/test_chat_tool_loop.py`·`tests/test_chat_tool_boundaries.py`에서 채팅 수명주기, terminal summary의 `wall_ms`/`child_sum_ms`/`parallel_overlap_ms`, `emit_once`, 취소·실패 단계, 도구 10개 outcome 상태와 구조화 요약, 자동 재시도 금지를 확인한다. Gateway·LLM 경계 테스트에서 monotonic TTFT·지연과 슬롯 이력(획득·대기·unknown·취소 요청/확정·해제·운영자 해제)을 확인한다. 스트리밍·위젯·음성 테스트에서 세션 요약, 단계별 위젯 실패, RTF/TTFA와 바이너리 미기록을 확인한다.
- **Seam 5 — 기억·감정·성격·인증·설정·캐릭터·TTL·임시·알림 (기존 도메인 테스트 확장)**: delta 전용·no-op `info` 억제·검색 원문 제외, 인증·설정·캐릭터 감사의 필드·버전·generation·비밀 제외, TTL·임시 정리의 건수·단계·내용 비영속, 알림의 dedup·방해 금지·채널·전달·ACK·구독 비활성화와 주소·payload 제외를 확인한다.
- **Seam 6 — 양방향 `logging_audit` (신규 브리지 테스트)**: `AuditCoordinator`의 동일 트랜잭션 커밋, cross-store durable receipt 재처리 중복 방지와 외부 효과·슬롯 해제 비재실행, 감사 실패 시 원래 거부 유지, `LoggingAuditBridge`의 `bridge_depth=1`과 3겹 루프 방지(브리지 이벤트가 다시 감사 행·브리지 이벤트를 만들지 않음), `LoggingAuditView`가 새 테이블 없이 기존 감사 테이블과 운영 로그를 ID로 연결하고 파일 로그 부재 시 저하를 표시하는지 확인한다. 실제 PostgreSQL 트랜잭션·런타임 append-only 권한은 기존 격리 테스트 경계를 확장한다.
- **Seam 7 — 전후 비교 하네스와 E2E 추적**: 같은 합성 시나리오(정상 대화, 도구 거부, timeout/unknown, JSONC `parts_error`, 위젯 실패, 스트리밍 취소, 임시 대화)를 개선 전·후 로깅으로 실행해 재구성 가능성·노이즈·민감 정보 비노출을 비교한다. 정확한 로그 문장 스냅샷을 고정하지 않고 관찰 가능한 필드와 연결성을 검증한다. API→워커→Gateway→도구→감사→알림 흐름을 합성 요청 하나로 실행해 `trace_id`로 재구성되는지 확인한다. 테스트는 `pglite`/`fakeredis`와 랜덤 포트를 사용하고 실제 AI·외부 Provider 호출을 하지 않는다. UI 변경이 없으므로 브라우저 E2E는 요구하지 않는다.
- **실행 환경**: 테스트 더블은 유닛·계약 테스트 내부에서만 사용한다. 실제 Provider·외부 MCP·운영 인프라·실제 비용 테스트는 사용자 허용 범위에서만 수행한다. ARM64·실기기·실제 음성 청취 검증은 별도 pending으로 남긴다.

## Out of Scope

- JSONC 응답 포맷, `parts`/`widget` 계약, 시스템 프롬프트, 응답 검증·복구 동작 변경.
- 외부 APM, Grafana, 범용 OpenTelemetry collector/exporter·SaaS 대시보드 구축. 비용 정책 전체·가격 동기화는 기존 #41 범위다.
- 제3자 로깅·YAML 의존성(`structlog`, `loguru`, `python-json-logger`, `ruamel.yaml` 등) 추가.
- 실제 AI Provider·외부 MCP·메일·알림 발송·운영 인프라 대상 테스트(사용자 허용 범위에서만 별도 수행).
- 신규 로그 검색 UI·로그 조회 화면, 감사 레코드 일괄 삭제·원문 backfill.
- `pda_persistence`·`pda_security`로의 로깅 코어 통합, 전역 일괄 로그 문장 개명.
- 기존 감사 테이블 스키마·제약 변경. cross-store receipt·슬롯 이력 테이블이 새로 필요하면 별도 구현 이슈에서 additive migration과 rollback을 기록한다.
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- **작업지시서 통합**: 이 스펙은 [로깅·감사 보완 작업지시서](../etc/logging-audit-work-order.md)의 아홉 작업(#269~#277)과 [US-13](../user_story/US-13.md)의 스토리 1~28을 흡수·통합한다. #269(사용자 선택 LLM 원문 로그와 일반 로그 보호), #270(API 실행 연결), #271(Gateway 이력), #272(도구 결과 진단), #273(설정/인증 감사 정합성), #274(TTL/임시 삭제), #275(음성 계측), #276(검색/상태 갱신 진단), #277(알림 추적)의 승인 요구사항은 유지하며, 이 스펙의 §1~§17이 그 구현 계약을 구체화한다. 기존 작업지시서의 원문·담당·검증 상태는 그대로 보존한다.
- **대상 마일스톤**: `v1.0.0`. 기존 작업지시서의 #269~#277은 v1.1.0으로 게시되어 있으나, 이 스펙은 통합 로깅 아키텍처를 v1.0.0 기준으로 정의하고 작업지시서의 요구사항을 누락 없이 포함한다. 이슈 생성·마일스톤 변경은 `to-spec` 규칙에 따라 수행하지 않는다.
- **롤백**: 코드와 문서를 되돌려 롤백할 수 있다. 다만 새 바이너리가 설치 YAML을 `server.logging.*` 형태로 마이그레이션한 뒤 구 바이너리로 되돌리면, 구 `ServerEnvConfig`의 `extra="forbid"`가 `server.logging` 키를 거부해 기동이 실패한다. 롤백 전에 마이그레이션 이전 YAML을 복원하거나 레거시 키 형태로 되돌려야 한다. 보완 쓰기는 원자적이지만 별도 백업 파일을 자동 생성하지 않으므로 운영자가 마이그레이션 전 YAML을 보관한다.
- **YAML 주석 보존 tradeoff**: 표준 라이브러리 `PyYAML`은 주석을 보존하지 못한다. `ruamel.yaml`을 추가하지 않는 대신 부팅 보완·마이그레이션·설정 저장 시 주석이 사라질 수 있다. 이는 의존성 최소화와 ARM64 호환성 검토 부담을 줄이는 결정이며, 주석이 중요한 운영 메모는 별도 문서에 둔다.
- **문서 범위**: 이번 작업은 설계 문서와 목록 갱신만 수행한다. 런타임 코드·테스트·마이그레이션·배포는 변경하지 않았으며 구현과 검증은 별도 작업에서 수행한다. `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.
- **승인 결정 질문(Q1~Q4)**: Q1 로깅 코어 위치·의존성은 별도 stdlib 전용 `pda-logging` 패키지로 결정했다. Q2 기존 설치 YAML 처리는 부팅 시 자동 마이그레이션과 기본값 보완으로 결정했다. Q3 감사 연계는 명시적 `AuditCoordinator`+`LoggingAuditBridge`+`LoggingAuditView`로 결정했다. Q4 콘텐츠 원문 보호는 기본 `false` 독립 토글과 격리된 `0600` 콘텐츠 sink로 결정했다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| §1 패키지 경계 (Q1) | 표준 라이브러리만 사용하는 별도 로깅 패키지, 순환 import 금지 | 이 스펙 §1, ADR-046 | 신규 추가(2026-12-31 사용자 지시) | Seam 1, 의존성·import 검사 |
| §2 `EventEnvelope` | 고정 필드 순서, schema version, UTC 시각, 단조 `duration_ms`, 허용 필드 | 이 스펙 §2, ADR-046 | 신규 추가 | Seam 1 |
| §3 Console/JSON 출력 | 1줄 콘솔 기본, JSON 옵션, 단일 루트 핸들러, Uvicorn 격리 | 이 스펙 §3 | 신규 추가 | Seam 1 |
| §4 레벨·격리·비동기·`emit_once` | trace~error, SafeSink/SafeFormatter, 유계 큐, terminal 정확히 1회 | 이 스펙 §4 | 신규 추가 | Seam 1, Seam 4 |
| §5 컨텍스트 전파 | `ContextVars`·`TraceCarrier`, 누락 ID 미생성, `spawn_branch` 병렬 격리 | 이 스펙 §5 | 신규 추가 | Seam 1, Seam 7 |
| §6 `server.logging.*` 설정 (Q2) | 레거시 4개 키 마이그레이션, 독립 콘텐츠 토글 기본 비활성, 검증 | 이 스펙 §6, ADR-046 | 신규 추가 | Seam 2 |
| §7 부팅 기본값 보완 (Q2) | 부팅 전용, advisory lock, 원자적 `0600` 교체, 쓰기 불가 시 읽기 전용 저하 | 이 스펙 §7, ADR-046 | 신규 추가 | Seam 2 |
| §8 프라이버시·콘텐츠 sink (Q4) | 기본 비활성 독립 토글, 격리 `0600` sink, 경로·예외·해시 마스킹 | 이 스펙 §8, ADR-046, [SECURITY](../SECURITY.md) | 신규 추가, 기존 FR-23·ADR-003 추가 승인 유지 | Seam 3 |
| §9 채팅 수명주기·terminal summary | 턴 이벤트, `wall_ms`/`child_sum_ms`/`parallel_overlap_ms`, `emit_once` | 이 스펙 §9 | 신규 추가 | Seam 4 |
| §10 JSONC 파서 진단 | `version`/`chat`/`voice`/`parts`/레거시 `widget`/`parts_error`/복구 진단, 파서·프롬프트 불변 | 이 스펙 §10, [reply-format-spec](reply-format-spec.md) 유지 | 신규 추가, 응답 포맷 변경 없음 | Seam 4, `tests/test_reply_format.py` |
| §11 LLM·Gateway 지표 | monotonic TTFT·지연, 슬롯 이력, 취소·종료 확인 구분 | 이 스펙 §11 | 신규 추가 | Seam 4 |
| §12 도구 10개 outcome·요약 | `proposed`~`unknown` 10개 상태, 구조화 요약, 자동 재시도 금지, 해시 미확산 | 이 스펙 §12, ADR-046 | 신규 추가 | Seam 4 |
| §13 스트리밍 세션 요약 | 세션 시작·종료·실패·취소, 프레임·delta 집계, 지연 청크 폐기 | 이 스펙 §13 | 신규 추가 | Seam 4 |
| §14 위젯 단계별 실패 | lookup~persist 단계와 안전한 reason, 원문·해시 제외 | 이 스펙 §14 | 신규 추가 | Seam 4 |
| §15 STT/TTS | RTF·TTFA, 재생 지연 분리, 오디오·Base64 미기록 | 이 스펙 §15 | 신규 추가 | Seam 4 |
| §16 기억·감정·성격·인증·설정·캐릭터·TTL·임시·알림 | delta 전용·no-op 억제, 감사 필드·버전, TTL 건수, 알림 추적 | 이 스펙 §16 | 신규 추가, 작업지시서 요구 유지 | Seam 5 |
| §17 `logging_audit`·오류·노이즈 (Q3) | `AuditCoordinator`+`LoggingAuditBridge`+`LoggingAuditView`, 3겹 루프 방지, 단일 스택 트레이스 | 이 스펙 §17, ADR-046 | 신규 추가 | Seam 6, Seam 7 |
| Q1 패키지·의존성 결정 | `pda-logging` 별도 패키지, 표준 라이브러리 전용 | 이 스펙 §1, ADR-046 대안 표 | 승인된 결정 | Seam 1 |
| Q2 설정·보완 결정 | 레거시 마이그레이션 + 부팅 시 기본값 보완 | 이 스펙 §6~§7, ADR-046 대안 표 | 승인된 결정 | Seam 2 |
| Q3 감사 연계 결정 | 로거 직접 감사 쓰기·새 통합 테이블 대신 명시적 브리지·읽기 모델 | 이 스펙 §17, ADR-046 대안 표 | 승인된 결정 | Seam 6 |
| Q4 콘텐츠 보호 결정 | 기본 `false` 독립 토글 + 격리 `0600` 콘텐츠 sink | 이 스펙 §8, ADR-046 대안 표 | 승인된 결정 | Seam 3 |
| [FR-23](../srs/FR-23.md) LLM 사용량/TTFT/오류, STT/TTS, 도구/큐/기억/모니터링/알림 계측 | 기존 계측 요구와 민감 원문 비기록, 사용자 선택 LLM 대화 로그 기본 OFF·ON 시 전문 보존 | FR-23 유지, 이 스펙 §8·§9·§11·§15·§16, ADR-003 추가 승인 | 유지·구체화 | Seam 3, Seam 4, Seam 5 |
| [NFR-10](../srs/NFR.md) 관측성/로그 비밀 미노출/감사 추적 | 운영 로그·감사·메트릭의 비밀·원문 제외와 추적 가능성 | NFR-10 유지, 이 스펙 §2·§8·§17 | 유지·구체화 | Seam 3, Seam 6 |
| [#269](https://github.com/CultrCamp/PDA/issues/269) 사용자 선택 LLM 원문 로그와 일반 로그 보호 | `chat_logging` ON 시 요청·미필터 응답 전문 보존, 그 외 로그 보호 | 이 스펙 §8, §6, §7 | 유지(작업지시서 통합) | Seam 3 |
| [#270](https://github.com/CultrCamp/PDA/issues/270) API 실행 연결 | `trace_id`로 API→워커→Gateway→도구 연결, 처리 시간·결과 | 이 스펙 §5, §9, §17 | 유지(작업지시서 통합) | Seam 1, Seam 7 |
| [#271](https://github.com/CultrCamp/PDA/issues/271) Gateway 이력 | 슬롯 획득·불명·취소·종료 확인·해제 이력 | 이 스펙 §11 | 유지(작업지시서 통합) | Seam 4 |
| [#272](https://github.com/CultrCamp/PDA/issues/272) 도구 결과 진단 | 10개 outcome 상태·unknown 원인·권한 재검증·구조화 요약 | 이 스펙 §12 | 유지(작업지시서 통합) | Seam 4 |
| [#273](https://github.com/CultrCamp/PDA/issues/273) 설정/인증 감사 정합성 | 동일 트랜잭션 감사, 감사 실패 관측, 원래 거부 유지 | 이 스펙 §16, §17 | 유지(작업지시서 통합) | Seam 5, Seam 6 |
| [#274](https://github.com/CultrCamp/PDA/issues/274) TTL/임시 삭제 | TTL 처리 건수·단계·결과, 임시 비영속 | 이 스펙 §16 | 유지(작업지시서 통합) | Seam 5 |
| [#275](https://github.com/CultrCamp/PDA/issues/275) 음성 계측 | RTF·TTFA·재생 지연 분리, 실패·중단·폴백 구분 | 이 스펙 §15 | 유지(작업지시서 통합) | Seam 4 |
| [#276](https://github.com/CultrCamp/PDA/issues/276) 검색/상태 갱신 진단 | scope 검증·건수·지연·인덱스 버전, 원문 제외 | 이 스펙 §16 | 유지(작업지시서 통합) | Seam 5 |
| [#277](https://github.com/CultrCamp/PDA/issues/277) 알림 추적 | dedup·방해 금지·채널·전달·ACK·구독 비활성화 | 이 스펙 §16 | 유지(작업지시서 통합) | Seam 5 |
| [US-13](../user_story/US-13.md) 스토리 1~28 | 기존 승인 스토리 원문·번호·검증 담당 보존 | US-13 유지, 이 스펙이 구현 계약 구체화 | 유지 | US-13 검증 담당 표 |
