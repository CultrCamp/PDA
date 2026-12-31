# 신뢰 기기 스트림 연결과 요청 세션·기기 식별 로깅 스펙

- **출처**: 2026-12-31 사용자 지시 — 웹 앱의 실시간 연결이 "다시 연결 중"에 머무는 문제 보고 후: "일단 모든 스트림 요청은 등록된 Trusted device에서 받은 요청으로 간주한다." 및 "이 문제 분석이 끝난 후 수정할때, 프론트엔드로부터 받는 모든 요청에 세션ID 및 기기의 ID 로깅을 추가하는 목표를 추가한다."
- **관련**: [FR-12](../srs/FR-12-26-27.md), [FR-23](../srs/FR-23.md), [NFR-10](../srs/NFR.md), [ADR-035](../adrs/ADR-035.md), [ADR-037](../adrs/ADR-037.md), [ADR-046](../adrs/ADR-046.md), [ADR-048](../adrs/ADR-048.md), [US-28](../user_story/US-28.md)
- **상태**: 구현 완료(커밋 `bcfd4f2`, PR #566). 서버 단위·통합 테스트 검증 완료, 실제 서버·브라우저 검증 미완료. 이 문서는 설계 문서이며 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

웹 앱에서 실시간 연결(SSE `/api/v1/events/stream`, 이벤트 WS `/api/v1/events/ws`, 음성 WS `/api/v1/voice/ws`)이 연결되지 않는다. 상단에 "실시간 연결이 끊겨 최신 상태가 아닐 수 있습니다" 배너가 남고 하단 상태가 "다시 연결 중"으로 고정되며, HTTP API 요청은 정상 200을 반환한다.

원인은 #480의 장기 연결 인증이다. 서버는 Level 1 Device-bound 세션의 WS·SSE·음성 연결에 단일 사용 `connection-ticket`을 요구하지만, 웹 클라이언트(`apps/web/src/realtime.ts`, `VoiceControls.tsx`)는 티켓을 발급하거나 연결 URL에 전달하지 않는다. 서버 로그는 SSE 401 `permission_denied`와 WS 403 `connection rejected (403 Forbidden)`(`stream.session.failed reason=unavailable`)를 반복한다. 클라이언트는 WS 실패 시 SSE로 폴백하고 401을 계속 재시도한다.

또한 인증된 프론트엔드 HTTP 요청의 운영 로그(`api.http.request`)에 세션 ID와 기기 ID가 없어, 요청을 세션·기기 단위로 추적할 수 없다.

## Solution

서버는 쿠키로 인증된 등록 Trusted device 세션의 스트림 연결을 연결 티켓 없이 "등록된 신뢰 기기에서 받은 요청"으로 간주해 허용한다. 연결 티켓을 제시하는 클라이언트는 기존 단일 사용·purpose·origin 검증을 그대로 받는다. 세션이 없거나 복구·폐기된 세션, 폐기·신뢰 만료된 기기는 계속 거부한다. 주기 재증명(`auth.reproof`)은 연결 티켓으로 시작한 연결에만 요구하고, DB 재검증과 폐기 즉시 통지는 모든 스트림에 유지한다.

인증된 프론트엔드 HTTP 요청의 `api.http.request` 이벤트에 내부 세션 행 UUID(`auth_session_id`)와 등록 기기 행 UUID(`device_id`)를 추가한다. 세션 토큰·CSRF 토큰·쿠키·Device Proof는 계속 기록하지 않는다.

## User Stories

사용자 스토리는 [US-28 — 신뢰 기기 스트림 연결과 요청 세션·기기 식별 로깅](../user_story/US-28.md)에 있으며, 같은 목록을 아래에 둔다.

1. 소유자로서 등록된 신뢰 기기에서 앱을 열면 실시간 연결이 "다시 연결 중"에 머물지 않고 바로 연결되길 원한다. 그래서 새 메시지와 상태 변화를 놓치지 않는다.
2. 소유자로서 쿠키로 인증된 신뢰 기기의 스트림 요청이 연결 티켓 발급 없이 허용되길 원한다. 그래서 브라우저 클라이언트가 별도 티켓 흐름 없이 실시간 연결을 유지한다.
3. 소유자로서 SSE 스트림이 200으로 열리고 keepalive를 받길 원한다. 그래서 이벤트 스트림이 동작한다.
4. 소유자로서 이벤트 WebSocket이 403 없이 연결되고 keepalive를 받길 원한다. 그래서 실시간 이벤트가 전달된다.
5. 소유자로서 음성 WebSocket이 티켓 없이 연결되고 `voice.start`에 `voice.ready`로 응답하길 원한다. 그래서 음성 입력을 쓸 수 있다.
6. 소유자로서 연결 티켓을 제시하는 클라이언트는 기존처럼 단일 사용·purpose·origin 검증을 받길 원한다. 그래서 티켓 재사용과 오용이 계속 차단된다.
7. 소유자로서 세션이 없거나 폐기된 요청은 스트림 연결이 거부되길 원한다. 그래서 로그아웃·폐기 후 연결이 유지되지 않는다.
8. 소유자로서 복구 세션은 스트림 연결이 거부되길 원한다. 그래서 복구 중 일반 스트림 접근이 차단된다.
9. 소유자로서 폐기되거나 신뢰가 만료된 기기의 쿠키 스트림 연결은 거부되길 원한다. 그래서 분실 기기가 신뢰 기기로 간주되지 않는다.
10. 소유자로서 연결 중 세션·기기가 폐기되면 기존 스트림도 최대 허용 전파 시간 안에 종료되길 원한다. 그래서 폐기가 즉시 반영된다.
11. 소유자로서 연결 티켓으로 시작한 연결은 기존처럼 주기 재증명을 유지하길 원한다. 그래서 티켓 연결의 보안 계약이 보존된다.
12. 소유자로서 신뢰 기기 쿠키로 시작한 스트림 연결은 클라이언트가 지원하지 않는 주기 재증명 때문에 끊기지 않길 원한다. 그래서 연결이 안정적으로 유지된다.
13. 소유자로서 연결 중 서버가 세션·기기 상태를 주기적으로 재검증하길 원한다. 그래서 폐기·만료가 다중 인스턴스에서도 전파된다.
14. 운영자로서 인증된 프론트엔드 HTTP 요청 로그에 세션 ID가 남길 원한다. 그래서 요청을 세션 단위로 추적할 수 있다.
15. 운영자로서 신뢰 기기(Device-bound) 요청 로그에 기기 ID가 남길 원한다. 그래서 요청을 기기 단위로 추적할 수 있다.
16. 운영자로서 인증 전 요청과 Level 0 세션 요청에는 `device_id`가 남지 않길 원한다. 그래서 없는 기기 ID를 만들어 내지 않는다.
17. 운영자로서 Device Proof가 없어 거부된 요청에도 세션 ID·기기 ID가 남길 원한다. 그래서 거부된 요청도 어느 세션·기기에서 왔는지 확인할 수 있다.
18. 운영자로서 로그에 세션 토큰·CSRF 토큰·쿠키·Device Proof 원문이 남지 않길 원한다. 그래서 기록되는 식별자는 내부 행 UUID로 제한된다.
19. 운영자로서 일반 `session_id` 필드는 계속 마스킹되길 원한다. 그래서 다른 로그가 실수로 `session_id`에 비밀을 담아도 노출되지 않는다.
20. 운영자로서 인증된 요청 로그가 기존 `method`·`route`·`status_code`·trace 필드를 그대로 유지하길 원한다. 그래서 기존 로그 소비와 집계가 깨지지 않는다.

## Implementation Decisions

### 인증 서비스와 스트림 연결

- `AuthService.authorize_connection`은 연결 티켓이 있으면 기존처럼 단일 사용 티켓을 소비하고 purpose·origin·세션·기기·키를 검증한다. 티켓이 없으면 쿠키 세션을 해석해 등록된 신뢰 기기 요청으로 허용한다. `enforce` 모드와 `disabled` 모드 모두 같은 원칙을 따른다.
- `ConnectionBinding`에 `via_ticket`을 추가한다. 티켓 소비 경로는 `via_ticket=True`, 쿠키 신뢰 기기 경로는 `False`다.
- 티켓 없는 경로에서 Level 1 세션은 device 레코드 존재·비폐기·신뢰 활성 상태를 확인한다. 세션이 없거나 복구 세션·폐기 세션, 폐기·만료 기기는 거부한다. Level 0 세션은 기존처럼 기기 없이 허용한다.
- 스트림 핸들러는 `via_ticket`이 참인 연결에만 주기 `auth.reproof` 챌린지를 보낸다. 모든 스트림은 기존처럼 `connection_valid` DB 재검증과 폐기 즉시 통지(`register_connection`)를 유지한다.
- 연결 티켓 발급 API(`POST /api/v1/auth/connection-ticket`)와 티켓 저장 형식은 바뀌지 않는다. 새 API 엔드포인트나 DB 스키마 변경은 없다.

### 요청 로그 식별자

- 세션 해석이 성공하면(토큰 유효성 확인 후, Device Proof 강제 전) 요청 상태에 `auth_session_id`와 `auth_device_id`를 기록한다. Device Proof 누락 등으로 거부되는 요청에도 기록이 남는다.
- `api.http.request` 이벤트는 요청 상태의 두 값이 UUID로 유효할 때만 `auth_session_id`·`device_id` 필드를 추가한다. 값이 없으면 필드를 생략한다. 기존 `method`·`route`·`status_code`·`error_class`와 trace 필드는 바뀌지 않는다.
- `pda_logging` 키 필터에 `SAFE_IDENTIFIER_FIELD_KEYS`(`auth_session_id`, `auth_device_id`)를 추가해 정확히 이 두 키만 예외 허용한다. 일반 `session_id` 키는 계속 금지하며 값 기반 마스킹도 유지한다. 토큰·쿠키·Device Proof는 어느 경로에서도 기록하지 않는다.
- 로그 메트릭 라벨에는 세션·기기 ID를 추가하지 않는다. 라벨은 기존 bounded enum(method·route·outcome)을 유지한다.

## Testing Decisions

- 기존 이음새를 확장하고 새 이음새를 만들지 않는다. 테스트는 외부에서 관찰 가능한 동작(HTTP 상태, WebSocket 수락·거부, 로그 이벤트 필드)만 확인한다.
- **Seam 1 — 인증 HTTP/WS 경계** (`tests/test_auth_connection_tickets.py`, `tests/test_auth_end_to_end_transition.py`): Level 1 세션의 SSE·이벤트 WS·음성 WS가 티켓 없이 200·수락·`voice.ready`로 연결되고, 티켓 제시 시 단일 사용·purpose·만료 검증이 유지되며, 폐기 세션·폐기 기기의 쿠키 스트림은 401로 거부되는지 확인한다. 기존 티켓 기반 폐기 전파·주기 재증명 테스트는 그대로 통과해야 한다.
- **Seam 2 — HTTP 요청 로깅 미들웨어** (`tests/test_logging_api_middleware.py`): 요청 상태의 세션·기기 UUID가 `api.http.request`의 `auth_session_id`·`device_id`로 기록되고, 값이 없으면 생략되는지 확인한다. 실제 인증 앱에서 Level 0 요청은 `auth_session_id`만, Device Proof로 거부된 Level 1 요청은 `auth_session_id`와 `device_id`를 함께 남기는지 확인한다.
- **Seam 3 — 로그 마스킹** (`tests/test_logging_redaction.py`): `auth_session_id`·`auth_device_id`는 통과하고 `session_id`는 계속 제거되는지 확인한다.
- 실제 서버(`python -m pda_api.server`) + 로그인 브라우저에서 "다시 연결 중" 해소와 음성 WS를 확인하는 검증은 아직 하지 않았다. 완료로 표시하지 않는다.

## Out of Scope

- 웹 클라이언트의 connection-ticket 발급·전달과 `auth.reproof` 응답 구현, 그리고 그에 따른 엄격 정책 복원.
- UI 문구·배너·상태 표시 변경.
- 다른 인증 정책(HTTP API Device Proof, Step-up, 복구, 회전) 변경.
- DB 스키마·마이그레이션.
- 스크린샷 대화 영역의 `Current time` 텍스트 버블 조사.
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 이 변경은 [ADR-037](../adrs/ADR-037.md)과 [FR-12.48](../srs/FR-12-26-27.md)의 장기 연결 계약을 스트림 요청에 한해 부분 대체하는 [ADR-048](../adrs/ADR-048.md)에 따른다. HTTP API의 Level 1 Device Proof 요구, 연결 티켓 발급·단일 사용 검증, 폐기 전파 5초 상한, 연결 티켓 연결의 주기 재증명은 유지한다.
- 검증 기록: `uv run --locked ruff check apps/api apps/worker packages tests deploy` 통과. 변경 파일 관련 `ty check` 진단 없음. `tests/test_auth_connection_tickets.py` 12 passed, `tests/test_auth_end_to_end_transition.py`·`tests/test_logging_api_middleware.py` 23 passed, logging 계열 437 passed(1 skipped), auth 저장소·마이그레이션 59 passed, `test_auth*`·`test_realtime*`·`test_voice_api`·`test_text_tts` 포함 424 passed. 전체 스위트 분할 실행에서 변경 파일과 무관한 기존 baseline 실패만 확인했다(`test_mcp_transports.py::test_stdio_transport_stops_child_on_unexpected_read_error`, `test_server_bind.py` 4건, `test_raw_sql_guard.py::test_application_code_has_no_raw_sql`).
- 부하 상태에서 `test_periodic_reproof_succeeds_and_closes_on_invalid_or_missing_proof`가 1회 실패했고 단독·파일 재실행에서 통과했다. `proof_iat_window_seconds=1`의 시간 민감 테스트로 이번 변경과 무관하다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 2026-12-31 사용자 지시 "일단 모든 스트림 요청은 등록된 Trusted device에서 받은 요청으로 간주한다." | 쿠키 인증된 신뢰 기기 세션의 SSE·이벤트 WS·음성 WS 연결을 티켓 없이 허용 | 이 스펙, ADR-048, FR-12.48 | 신규 추가(사용자 지시) | `test_auth_connection_tickets.py`, `test_auth_end_to_end_transition.py` |
| 2026-12-31 사용자 지시 "프론트엔드로부터 받는 모든 요청에 세션ID 및 기기의 ID 로깅을 추가" | 인증된 HTTP 요청 로그에 세션·기기 row UUID 기록 | 이 스펙, ADR-048, FR-23, NFR-10 | 신규 추가(사용자 지시) | `test_logging_api_middleware.py`, `test_logging_redaction.py` |
| FR-12.48 "WebSocket·SSE·음성 연결은 HTTP 증명으로 발급한 짧은 수명·단일 사용 연결 티켓으로 시작한다" | 티켓 단일 사용·TTL·바인딩·원문 미기록, 연결 중 주기 재증명 | FR-12.48, ADR-037, ADR-048 | 부분 변경: 티켓은 제시 시 검증, 재증명은 티켓 연결에만 요구. 변경 승인 근거는 2026-12-31 사용자 지시 | `test_auth_connection_tickets.py` 티켓·재증명 테스트 |
| FR-12.48 "티켓은 Session·Device·origin·용도에 바인딩하고 TTL 후 만료하며 원문을 로그에 남기지 않는다" | 티켓 바인딩·만료·원문 미기록 | FR-12.48, ADR-048 | 유지 | `test_auth_connection_tickets.py` |
| FR-12.69 "기존 WebSocket·SSE·음성 연결의 경우 폐기 커밋 후 5초 이내" | 폐기 전파·DB 재검증·진행 중 스트림 중단 | FR-12.69, ADR-048 | 유지 | `test_auth_connection_tickets.py` 폐기 전파 테스트 |
| FR-12.40 "Device-bound 세션의 인증된 API 요청은 Device Proof를 제시" | HTTP API의 Device Proof 요구 | FR-12.40, ADR-037, ADR-048 | 유지(스트림은 요청에 헤더를 실을 수 없어 trusted-device 요청으로 간주) | `test_auth_device_binding.py`, `test_auth_end_to_end_transition.py` |
| ADR-037 "장기 연결은 짧은 수명·단일 사용 연결 티켓과 주기 재증명을 사용한다" | 장기 연결 인증 | ADR-037, ADR-048 | 부분 대체: 신뢰 기기 쿠키 스트림은 티켓·재증명 면제(임시), 티켓 연결은 유지 | ADR-048, 이 스펙 |
| FR-23·NFR-10 "운영 로그에 토큰·비밀·원문 미기록" | 토큰·쿠키·Device Proof 미기록, 키 필터 | FR-23, NFR-10, ADR-046, ADR-048 | 유지·내부 row UUID 식별자 필드만 예외 허용 | `test_logging_redaction.py`, `test_logging_api_middleware.py` |
