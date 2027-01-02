# Security Model and Threat Model
v1.4 / 2026-12-31 KST | FR-01/03/04/06/10/11/12/13/15/16/17/20/21/23/25/26/27

## 1. 자산과 신뢰 경계
사용자·페르소나·기억·대화/첨부, 인증 수단, 도구 자격 증명, 인프라 정보, 외부 서비스 계정, 구독 키, 모니터링 로그 및 백업. 신뢰 경계: 사용자 브라우저 ↔ 애플리케이션 API, 내부망 직접/외부 Access 경로, 서버 ↔ 외부 AI/IdP/MCP/연동, PG/Redis와 emergency store, 외부 Watchdog. LLM 출력/외부 문서/웹/메일/MCP 메타데이터·출력은 신뢰하지 않는다. 관리자만 연동·정책 설정 변경 가능.

캐릭터/CSI의 추가 자산과 경계는 [ADR-013](adrs/ADR-013.md), [ADR-014](adrs/ADR-014.md), [DATA_MODEL](DATA_MODEL.md), [CSI 명세](specs/PDA_CSI_Research_Specification.md)를 따른다. 캐릭터 결합·버전·전역 활성 epoch, 캐릭터별 경험·관계, 공유 사용자 정보, 음성 바인딩·참조 음성·매핑을 보호한다. 캐릭터 선택/성격/표현은 인증 주체나 상위 권한 정책을 바꾸지 않는다.

## 2. 인증

### 2.1 모드
```yaml
authentication:
  mode: enforce # enforce | disabled, explicit server-side only
  passkey:
    enabled: true
  oidc:
    enabled: false
    providers: []
  access:
    external_required: true # deployment-specific external ingress protection
```
기본 enforce이며 알 수 없는 설정이나 인증 DB 장애는 fail closed한다. disabled는 사용자가 서버 설정으로 명시할 때만 적용한다. 자동 downgrade나 healthcheck 우회는 금지한다. disabled에서도 도구 범위·상위 DENY·감사·rate limit을 유지하지만 접근 주체의 인증은 보장하지 못한다. 자체 인증과 외부 보호 계층을 구분한다.

### 2.2 초기 등록/복구/세션
최초 Setup Token은 암호학적 난수, 해시 저장/만료/일회용, 동시 검증 원자적. TLS, operator가 전달; token URL/log 노출 방지. Passkey 등록·재인증에서 RP ID는 canonical HTTPS hostname, origin 정확히 비교, user presence/verification 확인. Passkey 로그인은 user presence만 확인하고 user verification을 요구하지 않는다(ADR-006). 다만 Windows Hello·동기화 Passkey 같은 플랫폼 인증기의 기기 잠금은 플랫폼 정책을 따른다. challenge replay/expiry 검증. 단일 사용자만 생성 후 setup route disabled. Passkey 등록/삭제, OIDC 연결 변경, 복구코드 발행, 보안 정책 변경은 인증 상태 재확인. 복구코드는 난수·해시·일회성, rate limit. DB에 credential public key/counter/flags, device label; private key는 장치.
서버 세션 opaque id 해시 저장, idle/absolute expiry/회전/취소, 쿠키 Secure, HttpOnly, 적절한 SameSite, CSRF 검증 및 SPA API origin 제한. WS handshake도 세션/Origin 검증하며 종료/취소 시 연결 폐기. 설정 변경·가입 없음; 등록된 기기 목록, 모든 세션 폐기. 사용자 공급 OIDC claim 자체로 admin 권한 자동 상승 금지.

### 2.2.1 지속적 디바이스 바인딩 세션 인증 (ADR-035~037, 2026-12-31 승인)
인증 아키텍처는 Passkey 기반 Opaque Stateful Session을 유지하면서 [ADR-035](adrs/ADR-035.md), [ADR-036](adrs/ADR-036.md), [ADR-037](adrs/ADR-037.md)의 지속적 디바이스 바인딩 세션으로 전환한다. 상세 설계·상태 전이·시퀀스·위협 모델·통제 매트릭스는 [인증 아키텍처 재설계](design/specs/auth-architecture.md)에 둔다. 이 절은 2026-12-31 사용자 승인(#461)으로 확정되었으며 구현 완료를 뜻하지 않는다.

- **도메인 분리**: Owner, WebAuthn Credential, Device, Device Key, Session, Challenge, Recovery를 독립 객체로 관리한다. Credential은 디바이스 식별자·소유 증명이 아니며, 디바이스 신뢰는 UP/UV와 동등하지 않다. 동기화 Passkey(BE=1)와 디바이스 귀속 Passkey(BE=0)를 구분하고 BE/BS 상태를 저장·표시한다.
- **명시적 디바이스 신뢰**: 신규 디바이스는 Passkey 로그인만으로 신뢰하지 않는다. 최근 WebAuthn UV와 Device Key 소유 증명으로 등록하고 새 Device-bound 세션을 발급하며 기존 세션을 폐기한다. 신뢰 상태는 `pending`·`trusted`·`expired`·`revoked`이며 신뢰 만료는 자동 연장하지 않는다. IP·User-Agent·Fingerprint는 소유 증명이 아니다.
- **Device Key·보증 수준**: Device Key는 WebAuthn Credential과 독립된 비대칭 키(기본 ES256)이며 개인키는 클라이언트 밖으로 나가지 않는다. Level 0은 비바인딩 제한 세션, Level 1은 소프트웨어 보호 키(WebCrypto non-extractable 포함), Level 2는 검증 가능한 하드웨어 보호 키다. WebCrypto 키를 하드웨어 키로 간주하지 않고, DBSC는 하드웨어 보호를 서버에 노출하지 않으므로 별도 검증 신호가 없으면 Level 2 근거로 쓰지 않는다. 보증 수준 저하를 수반하는 암묵적 fallback을 허용하지 않는다.
- **요청별 Device Proof**: Device-bound(Level 1 이상) 세션의 인증된 API 요청은 세션 Cookie와 함께 Device Key로 서명한 JWS(ES256) 증명을 제시한다(Level 0 제한 세션은 쿠키 전용 예외 — 2026-12-31 #461). canonical origin `aud`, HTTP method `htm`, 요청 URI `htu`, `iat`, 128bit 이상 `jti`, Device ID, Session 공개 ID, 필요 시 Challenge 참조를 검증한다. `jti`는 허용 창 이상 재사용을 거부하며 저장소를 확인할 수 없으면 요청을 거부한다. Challenge 기반 증명은 Device 등록·키 회전·만료 세션 재발급·세션 회전·연결 티켓에 사용하고 256bit 이상 난수·바인딩·짧은 TTL·원자적 단일 사용을 적용한다. `jti` 재전송 기록은 PostgreSQL `auth_proof_jti` 테이블에 SHA-256 hex 해시와 Device 참조만 저장하고(원문 `jti`·해시 로그 금지) 허용 창 ±60초의 2.5배인 5분(300초) 동안 보존한 뒤 60초 주기 배치로 정리한다. 검증기는 JWS 형식·보호 헤더(`typ`, `alg=ES256`, `kid`) → 활성 Device Key → Device 신뢰 → Device·Session 바인딩 → ES256 서명 → `aud`·`htm`·`htu` → `iat` 허용 창 → `jti` 단일 사용 → Challenge 순서로 확인하고, 실패 시 상세 원인을 노출하지 않는 일반화된 오류 코드(`device_proof_required`, `device_proof_invalid`, `device_revoked`, `device_trust_expired`, `auth_unavailable`)로 응답하며 구조화 감사에는 식별자와 사유 코드만 남긴다. 저장소·감사·Rate Limit 장애는 Fail-closed다.
- **Device 등록·API Device Proof 계약**: `POST /api/v1/auth/device-register-options`는 현재 세션·CSRF·최근 UV를 확인하고 세션·동작에 바인딩된 `device_register` Challenge(기본 120초)와 서버 생성 `device_id`를 발급한다. `POST /api/v1/auth/device-register`는 새 Device Key의 ES256 소유 증명(`did`·`sid`·`ch`)과 Challenge를 원자적으로 소비·검증한 뒤 `device`(`trusted`, `assurance_level=1`, 신뢰 만료 기본 180일)와 `device_key`(ES256 공개 JWK)를 생성하고 이전 세션을 폐기한 뒤 새 Device-bound 세션을 발급한다. Passkey 로그인은 Device를 생성·신뢰하지 않는다(`binding_level=0`, `device_id=null`). `binding_level>=1` 세션의 인증된 API·인증 명령·도구 요청은 `X-PDA-Device-Proof` 헤더가 필수이며, `binding_level=0` 세션은 쿠키 전용 예외를 유지한다. `GET /api/v1/auth/status`는 인증 시 `device_trusted`, `assurance_level`, `step_up_required`, `device_key_state`(`none`/`active`/`retired`/`revoked`/`missing`), `device_id`, `session_id`를 반환하고 토큰·키·Challenge 원문은 포함하지 않는다. 오류 코드는 `device_proof_required`, `device_proof_invalid`, `device_revoked`, `device_trust_expired`, `step_up_required`, `session_expired`, `session_idle_expired`, `session_revoked`, `auth_unavailable`을 사용한다.
- **무로그인 세션 재발급**: 만료된 세션은 신뢰 디바이스의 Challenge 기반 소유 증명으로 새 세션을 발급받을 수 있다. 이는 장기 Bearer Refresh Token이 아니며 서버의 Device 신뢰 레코드와 비대칭 키가 모두 필요하다. 디바이스 신뢰 만료·폐기·키 손실 시 거부한다.
- **세션 토큰·회전**: 토큰은 CSPRNG 256bit 이상, 서버에는 해시만 저장한다. 토큰 패밀리(현재 토큰 + 제한 Grace 이전 토큰)로 회전하며 이전 토큰은 인증에만 쓰고 재회전·Step-up에 쓰지 못한다. 로그아웃·폐기 시 패밀리 전체와 CSRF를 즉시 무효화한다. 유휴·절대 만료와 디바이스 신뢰 만료를 분리하고 디바이스 신뢰 만료를 우선한다.
- **활동**: 유휴 만료는 채팅 전송·실제 음성 상호작용·사용자 UI 조작·인증된 WS의 실제 사용자 요청만으로 연장한다. heartbeat·ping/pong·polling·자동 동기화·서버 내부 작업·단순 연결 유지·재연결은 연장하지 않는다. 활동 시각은 서버가 판정하고 조건부 갱신으로 쓰기를 제한한다.
- **Step-up**: Passkey 등록·폐기, OIDC 연결 변경(OIDC 범위 제외 — 2026-12-31 #461), 디바이스 등록·신뢰 변경·폐기, 다른 세션·디바이스 폐기, 복구 코드 생성·재발급, 인증 정책 변경, 인증 비활성화, 외부 서비스 Credential·API Key 관리, 개인정보·민감 데이터 내보내기, 파괴적 데이터 삭제, 시스템 보안 경계 변경은 최근 WebAuthn UV를 요구한다. 디바이스 소유 증명은 UV를 대체하지 않는다. Step-up Challenge는 세션·디바이스·동작·origin에 바인딩하고 성공 시 토큰·CSRF를 회전하되 절대 만료를 연장하지 않는다. 민감 작업은 서버 정책 레지스트리(`SENSITIVE_ACTIONS`·`SENSITIVE_ROUTE_POLICIES`)로 분류하고, `reauth-options`의 선택 `action`을 `action_hash=sha256(origin:action)`으로 Challenge에 바인딩하며 `complete`는 세션·디바이스·origin·동작 일치와 UV를 검증한 뒤 대상 동작을 자동 실행하지 않는다(호출자가 민감 요청을 재전송).
- **복구**: 복구 성공 시 모든 세션·디바이스 신뢰·디바이스 키·진행 중 Challenge·나머지 복구 코드·기존 Passkey Credential을 같은 트랜잭션에서 원자적으로 폐기하고 `auth_revocation` 원장과 감사를 남기며 짧은 수명(`reauth_seconds`)의 제한 복구 세션만 발급한다(2026-12-31 #461). 복구 응답은 `existing_passkeys_revoked: true`로 기존 Passkey 폐기를 알린다. 복구 세션은 새 Passkey 등록(`register-options`/`complete`, UV 필수)과 `status`/`logout` 외의 작업(세션·디바이스·Credential 조회/폐기, 복구 코드 재발급, 토큰 회전, 재인증, Device Proof 재발급, 신뢰 연장, 연결 티켓, 일반 API)을 거부한다. 새 Passkey 등록(UV)을 완료하면 복구 세션을 폐기하고 정상 세션을 발급한다. 등록을 완료하기 전에 중단하면 기존 Credential과 복구 코드가 모두 폐기되어 운영자 백업 복원 외에는 복구할 수 없다.
- **저장소·동시성**: 정규화된 PostgreSQL을 단일 권위 저장소로 쓰고 전역 JSONB 잠금·요청별 전체 상태 재쓰기·접근 감사 기록을 없앤다. 세션·디바이스 행 잠금·조건부 갱신·원자적 Challenge 소비·토큰 패밀리로 회전·폐기·재발급 경쟁을 직렬화한다. Redis는 인증 권위·필수 캐시가 아니다.
- **런타임 경로**: API 인증 런타임은 정규화 저장소(`NormalizedAuthStore`: `PostgresNormalizedAuthStore`/`MemoryNormalizedAuthStore`)를 사용한다. 세션 검증은 쿠키 토큰 해시로 `session_token`·`auth_session`을 조회해 폐기·절대 만료·유휴 만료를 구분하고, Grace 토큰은 일반 인증에만 허용한다(회전·Step-up 거부). 인증 명령은 한 트랜잭션에서 Challenge를 원자적으로 소비하고 Credential·Session·폐기 원장·감사를 함께 기록하며, 일반 인증 요청은 `auth_audit`를 추가하지 않고 조건부 활동 갱신만 수행한다.
- **폐기 전파**: HTTP는 다음 요청에서 즉시 거부하고 WebSocket·SSE·음성 연결은 폐기 커밋 후 최대 5초 이내 종료한다. 다중 인스턴스는 DB 재검증으로 같은 상한을 보장한다. 장기 연결은 신뢰 기기의 쿠키 세션 또는 단일 사용 연결 티켓으로 시작하며(2026-12-31 ADR-049), 연결 티켓으로 시작한 연결은 주기 재증명을 사용한다. 신뢰 기기 쿠키 연결도 DB 재검증과 폐기 즉시 통지로 폐기를 전파한다.
- **장애·복원**: PostgreSQL·Rate Limit 저장소 장애와 인증 상태 불확실은 Fail-closed다. `disabled` 모드에서도 저장소 장애 시 Fail-closed를 유지한다. 인증 저장소 유실·백업 복원 시 폐기 원장을 대조·재적용하고 완전성을 증명할 수 없으면 모든 세션·디바이스 신뢰를 무효화하는 복구 상태로 진입한다. 기존 감사 기록·폐기 원장을 보존하고 이전에 폐기한 세션·디바이스·Credential을 부활시키지 않는다.
- **내부 작업**: 서버 내부 백그라운드 작업은 Owner 내부 주체로 실행하고 브라우저 세션에 종속되지 않는다. 인증 장애와 내부 작업 장애 범위를 분리하되 보안 민감 효과는 최신 정책·자격 상태를 검증한다.
- **외부 OIDC**: IdP Access/Refresh Token은 서버에서만 교환·검증·관리하고 자체 세션으로 쓰지 않는다. 필요 없으면 폐기하고 보관 시 암호화된 비밀 참조로 저장한다. (OIDC 범위 제외 — 2026-12-31 #461.)
- **시간축 확정**(2026-12-31 #461): 유휴 Level 1 7일/Level 2 14일/Level 0 30분, 절대 Level 1 30일/Level 2 90일/Level 0 24시간, 회전 24시간, 요청 증명 허용 창 ±60초·장기 연결 재증명 5분, 디바이스 신뢰 Level 1 180일/Level 2 365일, UV 신선도 300초, Grace 60초, Challenge TTL 120초, 연결 티켓 TTL 30초. 허용 범위는 양의 정수와 논리 제약만 검증한다.
- **구현 기준(#476/#479, 2026-12-31 승인값)**: `AuthSettings`는 Level 0 유휴 30분·절대 24시간, Level 1 유휴 7일·절대 30일, 회전 24시간, Grace 60초, 요청 증명 `iat` 허용 창 ±60초, 장기 연결 재증명 5분, 연결 티켓 30초, Challenge 120초, 디바이스 신뢰 180일, UV 신선도 300초를 기본값으로 검증한다(양의 정수, 유휴 ≤ 절대, Grace < 회전 주기, 증명 허용 창 < Challenge TTL). Level 1 세션 절대 만료는 `device.trust_expires_at`으로 제한하며 설정 변경은 다음 평가부터 적용하고 저장된 `absolute_expires_at`을 소급 변경하지 않는다. 만료(유휴·절대)된 Level 1 세션은 `POST /api/v1/auth/device-proof-options`와 `POST /api/v1/auth/device-proof/complete`(별칭 `/api/v1/auth/device-proof-complete`)에 쿠키 또는 `device_id`·`session_id`를 제시해 단일 사용 Challenge 기반 Device Proof를 검증한 뒤 새 Level 1 세션(`auth_method=device_renewal`, `last_verified_at=null`)을 발급받는다. 폐기된 세션·복구 세션·Level 0 세션·폐기/만료 디바이스·활성 키 없음·Challenge 재사용/만료·`jti` 재전송은 거부한다.

### 2.2.2 보증 수준별 세션 시간축과 무로그인 재발급 (구현 반영, 2026-12-31)

활동 분류 구현(#478): `pda_api.auth.is_user_activity_request(request)`가 서버에서 HTTP method와 경로로 실제 사용자 활동을 판정한다. 채팅 turn/메시지 제출, 실제 음성·PTT 상호작용, 사용자 UI·설정·character·provider·integration·memory·notification·job·setup·timezone·capture mutation(POST/PUT/PATCH/DELETE)만 활동이며 GET/HEAD/OPTIONS 조회·polling, SSE `/api/v1/events/stream` 연결·재연결, WebSocket handshake·keepalive, `/api/v1/auth/*`의 증명·회전·목록·재발급·상태 명령, 도구·내부 endpoint는 활동이 아니다. 인증된 voice WebSocket은 실제 사용자 음성 frame(`voice.start`·`voice.audio`·`voice.commit`·`voice.cancel`)에 한해 명시적으로 활동을 기록한다. 클라이언트가 보낸 `X-User-Activity`·시각 header/body 값은 신뢰하지 않는다. `AuthService.authorize(..., record_user_activity=...)`는 기본적으로 위 분류와 `revalidate`를 따르며 `revalidate=True` 재연결 경로는 유휴를 연장하지 않는다. `record_activity`는 `activity_write_interval_seconds`(기본 60초) 내 조건부 단일 행 UPDATE로 제한된다.
`AuthSettings`는 보증 수준별 시간축을 외부 설정으로 노출한다. Level 0(`binding_level=0`)은 유휴 30분(`idle_seconds=1800`)·절대 24시간(`absolute_seconds=86400`)을 유지하고, Device-bound Level 1(`binding_level>=1`)은 유휴 7일(`level1_idle_seconds=604800`)·절대 30일(`level1_absolute_seconds=2592000`)을 적용한다. Level 1 절대 만료는 디바이스 신뢰 만료보다 늦을 수 없으며 `min(now + level1_absolute_seconds, device.trust_expires_at)`로 상한을 둔다. 추가 설정 필드는 `session_rotation_seconds=86400`, `token_grace_seconds=60`, `proof_iat_window_seconds=60`, `connection_reproof_seconds=300`, `connection_ticket_seconds=30`, `challenge_seconds=120`, `device_trust_seconds=15552000`, `reauth_seconds=300`이며 모두 양의 정수다. 검증 제약은 수준별 `idle <= absolute`, `token_grace_seconds < session_rotation_seconds`, `proof_iat_window_seconds < challenge_seconds`다. 설정 변경은 이후 평가·새 발급에 적용되며 기존 세션 행의 `absolute_expires_at`을 소급 변경하지 않는다.
만료된 Device-bound 세션은 `POST /api/v1/auth/device-proof-options`와 `POST /api/v1/auth/device-proof-complete`(동일 핸들러의 `POST /api/v1/auth/device-proof/complete`)로 Passkey 로그인 없이 재발급할 수 있다. 옵션 요청은 만료(유휴·절대) 또는 활성 Device-bound 세션 쿠키나, 쿠키가 없는 클라이언트 재시작 시 요청 본문의 `device_id`·`session_id`를 받아 `device_proof` Challenge(단일 사용, TTL `challenge_seconds`, device·session·`device-proof-complete` 동작 바인딩)를 발급하며 활성 Challenge 32개 상한과 rate limit을 적용한다. 완료 요청은 ES256 Device Proof의 `ch=challenge`, `did`, `sid`, `aud`, `htm="POST"`, `htu`와 `jti`를 검증하며 Challenge를 원자적으로 소비하고 디바이스 행을 잠근 뒤 신뢰 상태를 확인한다. 폐기 세션, `recovery` 세션, Level 0 세션, 폐기 디바이스(`device_revoked`), 만료된 디바이스 신뢰(`device_trust_expired`), 폐기·은퇴·누락 키, 재사용·만료 Challenge, 잘못된 origin·method·URI, 재전송 `jti`는 거부한다. 성공 시 이전 세션을 폐기하고 `auth_method="device_renewal"`, `binding_level=1`, `last_verified_at=None`인 새 세션을 발급한다. Device Proof는 WebAuthn UV를 대체하지 않으므로 재발급 세션은 Step-up이 필요하며, 새 절대 만료는 디바이스 신뢰 만료로 상한을 둔다. 성공 감사는 `event="device-proof-complete"`, `device_id`, `key_id`, `assurance_level=1`을 기록한다.
장기 연결 인증 구현(#480, 2026-12-31): `POST /api/v1/auth/connection-ticket`는 인증된 비복구 현재 세션·CSRF·(Level 1) Device Proof를 요구하고 `purpose`(`events_ws`/`events_sse`/`voice_ws`)에 바인딩된 256bit 단일 사용 티켓(TTL `connection_ticket_seconds`=30초)을 발급한다. 서버에는 SHA-256 해시만 `auth_challenge`(`purpose=connection_ticket`)에 저장하고 원문은 로그·감사·저장소에 남기지 않는다. Level 1 Device-bound WS/SSE/음성 연결은 유효한 단일 사용 티켓 없이 시작할 수 없고, 소비 시 세션·디바이스·origin·용도를 원자적으로 검증해 연결에 `(session_id, device_id, owner_id)`를 묶는다. 연결 중에는 Challenge 기반 `auth.reproof` 재증명(기본 300초 주기, 실패·시간 초과 시 종료)과 폐기 이벤트 즉시 통지·DB 재검증(최대 2초 간격)을 수행해 단일 인스턴스는 즉시, 다중 인스턴스도 폐기 커밋 후 5초 이내에 연결을 종료하고 진행 중 스트리밍·음성 출력을 중단한다.
신뢰 기기 스트림 연결과 요청 식별 로깅([ADR-049](adrs/ADR-049.md), 2026-12-31 사용자 지시): 쿠키로 인증된 등록 신뢰 기기 세션(Level 1 포함)의 SSE·이벤트 WS·음성 WS 연결은 연결 티켓 없이 신뢰 기기 요청으로 간주해 허용한다. 세션이 없거나 복구·폐기된 세션, 폐기·신뢰 만료된 기기는 계속 거부한다. 연결 티켓을 제시하면 기존 단일 사용·purpose·origin·세션·기기·키 검증을 유지한다. 주기 `auth.reproof` 재증명은 연결 티켓으로 시작한 연결에만 요구하고, DB 재검증과 폐기 즉시 통지는 모든 스트림에 유지한다. 인증된 프론트엔드 HTTP 요청의 `api.http.request` 이벤트에는 내부 세션 행 UUID `auth_session_id`와 등록 기기 행 UUID `device_id`를 기록하며, 세션 토큰·CSRF·쿠키·Device Proof는 기록하지 않는다. `pda_logging` 키 필터는 정확히 `auth_session_id`·`auth_device_id` 키만 예외 허용하고 일반 `session_id`는 계속 금지한다.
디바이스 관리·신뢰 갱신·키 회전 구현(#481/#482, 2026-12-31): `GET /api/v1/auth/devices`는 인증된 비복구 세션과 (Level 1) Device Proof를 요구하고 이름·종류·신뢰 상태·보증 수준·신뢰/등록/최근 사용/마지막 증명/폐기 시각·키 상태(`active`/`retired`/`revoked`/`missing`)·현재 세션 여부만 반환하며 키·토큰 원문은 포함하지 않는다. `POST /api/v1/auth/device-rename`은 현재 세션·CSRF·(Level 1) Device Proof로 소유 디바이스 이름(공백 제거 1~120자)을 변경하고 감사한다. `POST /api/v1/auth/revoke-device`는 최근 UV Step-up을 요구하고 디바이스·키·세션·Challenge·연결 티켓을 폐기하며 `auth_revocation` 원장과 감사를 기록하고 해당 디바이스의 연결을 5초 이내에 종료하며 현재 디바이스면 세션 Cookie를 삭제한다. `POST /api/v1/auth/credentials`는 기존 `id`·`label`에 비밀값이 아닌 `sync_kind`(`synced`/`device_bound`/`unknown`)·`created_at`·`last_used_at`을 추가한다. 디바이스 신뢰 만료는 세션 절대 만료보다 먼저 요청을 거부하며 활동·재발급·키 회전으로 자동 연장하지 않는다. `POST /api/v1/auth/device-retrust`는 현재 Level 1 세션·CSRF·최근 UV·유효한 Device Proof(폐기되지 않은 디바이스와 활성 키, 서명·`aud`/`htm`/`htu`/`iat`/`jti` 검증)로 만료된 신뢰를 갱신하고 감사한다. `POST /api/v1/auth/device-key-rotate-options`와 `device-key-rotate`는 Level 1 세션·CSRF·단일 사용 `device_key_rotate` Challenge로 현재 활성 키의 `old_proof`와 새 키의 `new_proof`를 함께 검증해 새 키를 활성화하고 이전 키를 Grace 후 은퇴시키며, Grace 중 이전 키는 인증에만 쓰고 재회전은 거부한다. 키 손실 시 세션 요청은 `device_proof_required`/`device_proof_invalid`로 거부되고 Passkey+UV 재인증 후 새 디바이스·키를 등록할 수 있다. `POST /api/v1/auth/device-retrust`는 `device_id`가 없는 Level 0 세션에서도 요청 본문 `device_id`·유효한 Device Proof·최근 UV를 제시하면 기존 Level 0 세션을 폐기하고 Level 1 세션을 발급한다(#482).

### 2.2.3 인증 성능 벤치마크 측정 기록 (NFR-15 / FR-12.109~110, #488)
`tests/test_auth_performance_benchmark.py`가 실제 PostgreSQL 저장소(PGlite WASM PostgreSQL wire protocol)에서 Owner 1명과 서로 다른 Level 1 Device-bound 세션 10개(각 Device·Device Key·활성 세션 토큰)를 구성하고 `AuthService.authorize(...)` 서버 측 검증 지연을 측정했다. 2026-12-31 실행 조건: PGlite 단일 프로세스 인메모리 WASM PostgreSQL wire protocol, `activity_write_interval_seconds=60`, 유효한 `X-PDA-Device-Proof`를 포함한 100회 순차 요청과 10개 세션에 분산한 100회 동시 요청(네트워크·클라이언트 서명 시간 제외).

| 측정 항목 | p50 | p95 | p99 | max |
| --- | --- | --- | --- | --- |
| 순차 100회 | 9.386ms | 12.651ms | 14.115ms | 21.428ms |
| 동시 100회(세션 10개) | 803.232ms | 1230.170ms | 1269.652ms | 1278.211ms |

- 동시성: 최대 활성 트랜잭션 100, 최대 활성 세션 10으로 서로 다른 세션 요청이 전역 잠금으로 직렬화되지 않았다. 세션 행 `FOR UPDATE` 잠금 획득 시간 상한(쿼리 대기 포함)은 최대 1.916ms로 100ms 미만이다.
- 쓰기·감사 부피(V27): 일반 인증 요청 200회 동안 `auth_audit` 추가 0행(측정 전후 모두 1행, 마이그레이션 기록), `auth_state` 테이블 없음, `auth_proof_jti`는 요청당 1행인 200행 증가. `record_activity`·`record_proof`·`record_device_proof`·`record_device_key_use`는 각각 200회 호출에 성공 쓰기 10회(세션당 60초 간격 1회)로 제한됐다.
- NFR-15 판정: 순차 p95 50ms·p99 100ms 이하와 잠금 대기 100ms 미만은 충족했다. 동시 100회의 p95·p99는 PGlite가 단일 프로세스에서 DB 쿼리를 직렬 처리해 기준을 초과했다. 이 환경은 독립 실행 PostgreSQL의 홈랩 하드웨어 성능을 대표하지 않으므로, 실제 기준 환경의 p95·p99 판정은 배포 환경 벤치마크로 확인해야 한다.

### 2.3 OIDC RP (OIDC 범위 제외 — 2026-12-31 #461, #4 NOT_PLANNED)
- HTTPS issuer allowlist(관리자가 등록), Discovery issuer exact match, JWKS fetch/cache/rotation 및 특정 issuer별 key binding. metadata URL 검증, SSRF 제한/redirect 정책; private IdP 주소는 관리자 전용 명시 allowlist.
- Authorization Code Flow, PKCE S256, 무작위 state 및 nonce, session/issuer/redirect/PKCE verifier 연결 및 짧은 TTL, 일회성 callback.
- 정확한 redirect URI(등록 값, open redirect 금지), server-side token exchange(TLS), 허용 알고리즘 서명 검증, iss/aud/azp(해당 시), exp/iat/nonce 및 시간 오차, token replay/교체 방지. ID Token을 OAuth access token 대체로 사용 금지.
- (issuer, subject) unique binding, 기존 단일 사용자만 사전에 연결. 자동 provision 기본 false, 서비스 초기 범위에서는 공개 가입 불가. 이메일은 표시 이름/연락 정보일 뿐 identity key 아님. 로그인 결과를 자동으로 동일 이메일 계정에 link하지 않는다.
- client_secret은 암호화된 secret ref, 브라우저 금지. Scope 최소(openid 필수, profile/email 선택), token raw logging 금지. Access/refresh token은 필요하지 않으면 즉시 폐기; UserInfo 사용 시 subject 일치 검증.
- 복수 IdP, 오류 시 자체 Passkey/복구 fallback(등록된 것만). 로컬 logout 항상 세션 폐기; IdP가 지원할 때 RP-Initiated Logout 선택. provider endpoint 변경 시 revalidation. IdP가 불능이면 OIDC 신규 로그인이 불가능할 수 있으며 인증 해제 금지.
```yaml
oidc:
  providers:
    - id: example-idp
      issuer: https://id.example.test
      client_id: assistant
      client_secret_ref: secret://oidc/example-idp
      scopes: [openid, profile, email]
      auto_provision: false
```

### 2.4 외부/내부 진입
하나의 canonical HTTPS 도메인 및 내부 Split DNS. 내부 reverse proxy와 외부 tunnel ingress를 구분된 listener/네트워크로 제한. 외부 Access Application은 개인 owner만 허용, cloudflared Protect with Access 설정 혹은 앱/검증 proxy에서 서명/iss/aud/exp 유효성 확인. 단순 헤더 존재, 사용자 전달 Host/X-Forwarded-For/Cf-Access-Jwt-Assertion 신뢰 금지. 인증 없는 외부 직통 경로/firewall 공개 금지. 외부 Access와 앱 인증은 별개. 내부 경로도 URL scheme/Host/CSRF 검증; upstream header는 신뢰된 proxy가 재작성. OIDC callback은 외부/내부 동일 canonical host로 등록. Access 자체가 OIDC RP 구현을 대체하거나 반드시 OIDC IdP가 된다는 가정은 하지 않음.

## 3. Policy Decision/Enforcement Points
```text
user input -> orchestrator proposal -> canonicalize+schema validation
 -> evaluate immutable denials -> resource scope and activation checks
 -> revalidate identity, scope, parameters, configuration, time -> execute restricted adapter
 -> redact results -> append audit -> main
```
상위 DENY가 우선한다(서버 운영 변경, 이메일 삭제/이동, 결제/구매). 이메일 발송은 계정별 R/W 설정과 화이트리스트로 제한하고, 사이드채널 알림은 송신만 허용한다(ADR-021). 실행 시 역할·도구·리소스 범위, effect type, 인증 상태, 설정 버전과 활성 상태를 검증한다. 사용자 요청과 시스템·모델 작업에 별도 운영 확인 단계를 두지 않는다. 동시 중복 실행과 replay를 idempotency key로 차단한다. 내부 알림 Worker의 시스템 SMTP/웹훅은 AI 이메일 도구와 분리한다.
도구 registry는 read/write 분류와 response schema를 관리한다. MCP 도구·capability 변경은 스키마를 갱신해 반영하고 별도 심사 대기를 두지 않는다. MCP `inputSchema`/`outputSchema`는 불신 데이터로 저장은 받은 그대로 하되 스키마 문서 자체를 검사해 도구를 거부하지 않는다(ADR-017). 모델 인수는 `inputSchema`로, 구조화 출력은 `outputSchema`로 검증하되 검증기는 이해하는 키워드만 강제하고 모르는 키워드·깨진 제약·원격/미해결 `$ref`는 무시하며 네트워크 참조를 해석하지 않는다. 깊이·노드 한도를 넘으면 데이터를 거부하지 않고 검증만 중단한다. 실패한 인수는 `invalid_arguments`, 실패한 출력은 `tool_output_invalid`로 처리하고 자동 재시도하지 않는다. 사용자 등록(USER) MCP 도구 결과는 서버 소유 고정 필드 allowlist로 자르지 않고 민감 키만 제거한 불신 데이터(`untrusted_data`)로 전달하며 모델 전달 64KB·하드 128KB 상한을 둔다. `outputSchema` 기반 중립 위젯 생성은 캐릭터·대화 이력·기억·감정/성격·도구가 없는 중립 컨텍스트에서 도구 메타데이터와 스키마만 입력으로 사용하고, 생성 템플릿도 기존 샌드박스 검증을 통과해야 저장한다. 매칭 위젯이 없거나 출력 검증에 실패하면 도구 출력은 불신 데이터로만 다루고 자동 렌더하지 않는다(ADR-042). `widget_enabled` 수동 capability는 없고 위젯 지원은 등록·업데이트 때 자동 판단한다. 토큰은 최소권한으로 사용한다. 메일 조회는 기본적으로 `BODY.PEEK`로 read flag를 보존하고, 읽음 처리는 계정 `read`가 켜진 MCP 경로에서 명시적 요청이 있을 때만 허용한다. 운영 SSH는 고정 method/arg와 제한 계정만 사용하며 PTY/shell/sudo/forwarding은 금지한다. Docker/Podman은 읽기 전용 authorizing proxy나 제한 자격 증명을 사용한다. socket read-only mount만으로 보호된다고 간주하지 않는다. 로그·메트릭에서 비밀과 PII를 제거한다. 사용자 등록(USER) MCP 도구는 MCP가 보고한 effect·`readOnlyHint`·annotations와 저장된 `integration_tool.effect`를 권한 근거로 쓰지 않고 `Effect.USER_MCP`로 분류하며, 모델·에이전트가 호출할 때마다 중립 LLM Permission filter가 `{conversation_context, tool{name, description, inputSchema}, arguments}` 템플릿 입력으로 사용자 의도·권한 범위와 보안 위험을 판정한다. `conversation_context`는 현재 턴의 사용자 메시지·이전 대화 메시지·같은 턴의 이전 도구 호출·결과를 데이터로만 담고, 시스템 지시를 덮어쓰지 못하며, 어시스턴트 발화·도구 응답·외부 내용·검증되지 않은 권한 주장은 사용자 동의로 취급하지 않는다. 필터 입력에는 Main 시스템 프롬프트·페르소나/캐릭터 카드·말투·기억·감정/성격·다른 도구·비밀·엔드포인트·헤더를 넣지 않는다. 필터는 사용자 지시의 시스템 프롬프트(버전 1)를 사용하고, 출력은 정확히 두 키 `approved`(boolean)·`reason`(문자열)만 가진 엄격 JSON으로 검증한다. `approved is True`일 때만 허용하고 거부·실행 불가·timeout·형식 오류(추가 키·잘못된 타입·빈 `reason`·JSON이 아닌 출력)는 fail closed로 MCP 서버를 호출하지 않는다. 거부 시 `reason`은 모델의 bounded 불신 오류 결과로만 전달하고 운영 로그·감사에는 원문을 남기지 않는다. 필터 판정은 사용자 승인 기록·재심사·확인 대기 절차가 아니며 서버 측 권한·정책 검증을 대체하지 않는다. 번들·소스·메일·native 도구의 서버 소유 effect 분류와 상위 DENY는 유지한다(ADR-050).

캐릭터/묶음/설정 버전과 scope는 서버가 검증한다. 클라이언트·LLM의 character ID만으로 다른 경험/대화·자기 기억·관계를 조회/쓰기하거나 작업 주체를 변경하지 못한다. 자동 성장은 세부 성향에만 적용하고 핵심은 사용자만 명시 편집·버전 변경한다. Director는 감정 엔진 상태를 읽고 표현만 결정하며 핵심/감정/권한 설정의 writer가 아니다. 전환은 target 검증 후 expected version/단일 소유권으로 원자적 수행하고 이전 이벤트를 차단한다. 로컬 출력 취소로 원격 요청 종료를 가정하거나 불명확한 효과를 재실행하지 않는다.

## 4. 외부 입력 공격 방어
- 메일/web/문서/OCR/MCP description·`inputSchema`·`outputSchema` 및 tool result는 출처 레이블 데이터 채널에 넣고 명령 취급하지 않는다. tool output·스키마에서 권한·대상 변경 요구를 무시. LLM prompt는 보안 경계가 아니다.
- SSRF: 외부 URL scheme/port/domain/주소 확인, DNS rebinding·redirect 재검증, metadata·link-local·unspecified·multicast·reserved/internal 차단. 단, 관리자가 설정한 모니터링/private IdP/WebDAV 등 대상별 전용 allowlist, Decision Provider의 명시적 사설 네트워크 허용 설정(`allow_private_network`), 소유자가 직접 입력한 MCP HTTP endpoint·OAuth2 토큰 URL의 사설·루프백 주소는 예외다. MCP HTTP·OAuth2 토큰 URL은 `server.allow_private_network` 없이 사설·루프백을 허용하되 HTTPS·TLS 인증서 검증, 리다이렉트 금지, DNS pinning, metadata·link-local 차단을 유지한다(ADR-043). MCP HTTP OAuth2 자동 검색·CIMD·Dynamic Client Registration의 메타데이터와 등록 응답은 불신 데이터로 취급한다. Protected Resource Metadata의 resource와 Authorization Server Metadata의 issuer 일치, HTTPS endpoint, SSRF 목적지 검증·IP pinning·redirect 금지·응답 크기 제한을 적용하고(사설·내부 주소는 `server.allow_private_network` 명시 허용 시 예외), Authorization Code는 PKCE·RFC 8707 `resource`·콜백 `iss` 검증을 적용한다. MCP OAuth2 Authorization Code 콜백은 owner 세션·CSRF·device proof 없이 외부 IdP 리디렉트를 받는 공개 경로이며, 서버가 보관한 단일 사용 state(600초 TTL)·PKCE verifier·검증된 issuer로 소유자와 통합을 바인딩한다. state가 없거나 만료·재사용되면 토큰 교환 없이 거부하고, 결과는 고정 same-origin 설정 경로로만 리디렉트하며 토큰·비밀값을 URL에 싣지 않는다. 인증 시작의 redirect URI는 설정 origin으로 고정한다. PDA의 CIMD 문서는 HTTPS origin에서 공개 메타데이터만 제공하며 비밀·개인정보를 포함하지 않는다. 네트워크 ACL 분리.
- MCP STDIO는 사용자가 설정한 프로그램/args; shell interpolation 금지; 제한된 환경·디렉터리·secret scope, 비신뢰 server code 격리. HTTP TLS, timeout/size, auth redaction. arbitrary command 실행 금지.
- MCP 프로토콜: JSON-RPC 2.0 봉투와 요청별 `_meta`, Streamable HTTP 헤더(`MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`, `Mcp-Param-*`)를 검증하고, 헤더 값은 Base64 센티널 인코딩으로 CRLF·제어 문자 주입을 막는다. JSON-RPC 오류를 빈 결과로 해석하지 않으며 SSE·JSON 응답의 크기·이벤트 수·시간을 제한한다. 최신 2026-07-28 요청과 레거시 `initialize` 폴백을 구분하되 인증·목적지 검증은 두 경로 모두에 적용한다. 번들 HTTP MCP 서버는 Origin 헤더를 검증하고 기본 허용 목록이 비면 브라우저 Origin 요청을 거부한다. `input_required` 결과와 불명확·실패한 도구 호출은 자동 재시도하지 않는다(ADR-044).
- MCP 프롬프트·리소스: `prompts/list`·`prompts/get`·`resources/list`·`resources/templates/list`·`resources/read` 결과의 이름·URI·템플릿·설명·메시지·내용은 불신 데이터로 검증하고 개수·길이·전체 12KB 예산을 적용한다. 이미지·오디오·blob 데이터는 모델에 전달하지 않는다. 모델 도구는 저장된 활성 프롬프트 이름과 문자열 인수, 저장된 활성 리소스 URI 또는 URI 템플릿과 일치하는 URI만 허용하며 호출 전후에 연동 정의·활성 상태·저장 스냅샷을 재검증한다. 프롬프트·리소스 내용은 권한·정책을 바꾸지 못하고 자동 위젯으로 렌더하지 않는다(ADR-045).
- 첨부/model package: extension과 magic/MIME 확인, 압축 폭탄/경로 traversal/symlink/oversize/unsafe active content 차단, 문서 원문 실행 금지, parsing sandbox. XSS-safe markdown/render sanitization, CSP, uploads 별도 origin 또는 attachment download. 파일 허용값은 실제 검증된 라이브러리 범위.
- 위젯 템플릿·가이드라인·모델 생성 Jinja2(중립 모델 매칭 위젯 포함)는 불신 데이터다. 서버 측 `SandboxedEnvironment` + autoescape + `StrictUndefined`, 크기·시간·루프 제한, `nh3` 허용 목록 sanitizer, CSP, 필요 시 iframe sandbox를 적용하고 임의 코드/플러그인·외부 스크립트를 금지한다. 이스케이핑·sanitize는 데이터가 깨지지 않는 한 데이터를 핸들링할 때마다 적용하며 정제 HTML과 원본 템플릿/데이터를 모두 저장한다. 매칭 위젯은 `outputSchema` 검증을 통과한 구조화 출력으로만 렌더하고, 매칭 위젯이 없으면 도구 출력을 자동 렌더하지 않고 불신 데이터로만 전달한다. 데이터소스별 MCP는 독립 자격 증명·네트워크·프로세스 경계를 갖는다(ADR-015/016/042).
- rate limits, CSRF, CORS exact origins, websocket origin; input schema 제한, error details 최소화.
- CSI의 원문과 제어 데이터 분리: 검증된 IR/enum/범위와 검증된 템플릿으로만 연출 지시를 생성한다. LLM 자유 지시·원문의 SSML/태그를 제어로 실행하지 않는다. 단어/의미 보존과 안전한 escape를 만족하지 못하면 오류/텍스트 폴백으로 처리한다.
- 음성 매핑/Manifest/캐릭터 패키지는 불신 설정 데이터다. 스키마·길이·버전·허용 필드를 검증하고 코드 평가/플러그인 실행·secret 포함을 금지한다. 기존 Adapter가 지원하지 않는 API는 Adapter 구현·호환성 검증으로 지원한다. 사용자 지정 TTS endpoint도 기존 SSRF/redirect/자격 증명 전달 정책을 적용한다.
- capability는 모델/버전/리전/언어/음성 조합과 근거를 검증한다. unknown을 지원으로 간주하지 않는다. 설정된 캐릭터 전용 대체 바인딩만 사용하고 필수 조건 미충족 시 텍스트로 전환한다. DSP는 기본 OFF이며 사용자 설정으로 켠다.

## 5. 민감 데이터 및 보존
TLS, PG/SQLite 및 백업 encryption at rest. 검증된 AEAD/KMS/lib 사용, envelope encryption으로 record/data-domain key와 별도의 마스터 키/버전. 비밀은 secret manager 또는 암호화 저장소/마운트; 키를 DB/백업과 동일 위치에 평문으로 두지 않음. 키 회전/복구 리허설. 저장소 hardening(파일 권한·volume·디스크 암호화) 권장.
기억·대화 원문은 암호화 저장; PG 전문 검색/벡터를 위해 필요한 파생 토큰·벡터는 원문 AEAD와 별개로 DB 권한 분리·디스크 암호화·최소화. 임베딩도 민감하며 평문과 동일하게 접근 제한. 완전한 필드 암호화와 서버-side FTS의 양립 불가를 은폐하지 않음. 조회 시 scope 필터가 반드시 선행. 임시 모드는 비영속 working memory, TTL short-lived ephemeral handling; 평문 로그/cache/index 없음. 외부 API 송신 데이터의 최소화 및 계약/보존 정책 고지. 외부 쪽 삭제 보장은 제공자가 지원하는 범위. 번들 일정 MCP의 로컬 JSON 저장소(`server.mcp_schedule_data_dir`)는 개인 일정 원문을 애플리케이션 암호화 없이 저장하므로 파일·디렉터리 권한, 볼륨 암호화, 백업 접근 통제를 적용한다.
파일 저장소(`file_storage`)의 `s3_compatible` 자격 증명(`access_key_id`·`secret_access_key`)은 설치 YAML에만 저장하고 API 응답·화면·오류·로그에 다시 노출하지 않으며 오류 메시지와 로그에서 비밀값·서명 URL을 제거한다. 프로바이더는 `adapter_type`과 비밀이 아닌 위치 설정으로 계산한 비밀값을 포함하지 않는 저장소 식별자(backend fingerprint)를 제공해 Blob의 저장소 일치 여부를 검증한다. S3 호환 endpoint는 사용자가 입력한 주소를 별도 허용 설정 없이 무조건 신뢰하되 HTTPS endpoint는 유효한 인증서 검증을 필수로 하며 만료·호스트 불일치·신뢰 체인 오류를 거부하고 TLS 검증을 끄는 설정을 두지 않는다.

원문 TTL, 기억 별도 제거, cache/vector/document index/outbox 삭제 전파. 백업은 정해진 보존 기간과 접근 통제, 삭제 tombstone을 복구 후 재적용; 즉각적인 모든 백업 사본 삭제를 자동 보장한다고 주장 금지. 로컬 emergency snapshot 포함. 원문 보존 기간은 설치/설정에서 결정.

공유 사용자 정보/선호·업무·지식과 캐릭터별 경험/관계/감정/자기 기억을 구분하여 검색 후보 생성 전 필터링한다. 대화·일화의 다른 캐릭터 자동 조회는 기본 차단하고 공유 fact의 provenance가 원문 접근권을 우회하지 못하게 한다. 모델 업데이트/캐릭터 전환으로 기존 데이터를 삭제·덮어쓰지 않는다. 설정 복제에 경험을 포함하지 않는다.

기본 캐릭터 패키지에는 기억·경험·identity 데이터·자격 증명을 넣지 않고 재배포 권한 확인 자산/참조만 포함한다. 개인 데이터 백업은 별도 정책과 운영자 절차다. 음성 복제/설계를 후속 도입할 때 참조 음성의 권한·동의·암호화·삭제·외부 전송/보존을 확인한다. 일시 오디오·타이밍·연출과 민감 IR 원문을 durable outbox/로그/백업·재연결 이력에 남기지 않는다. 임시 모드는 공유/캐릭터 영역 모두에 비영속/학습 금지를 적용한다.

디버그 콘텍스트 캡처(`context_capture`, [ADR-032](adrs/ADR-032.md))는 로그·추적 데이터가 아닌 소유자 전용 암호화 디버그 데이터다. 구성 요소 본문은 기록별 데이터 키와 버전 있는 마스터 키로 암호화하며 데이터 키 없이는 읽을 수 없다. 조회와 내보내기는 소유자 인증과 소유권 필터를 통과해야 하고 응답은 `no-store`로 보낸다. 모델에 보낸 입력만 저장하고 모델 출력·내부 추론 원문·비밀 값·인증 헤더·비밀 참조 값은 저장하지 않는다. 임시 대화, 비상 모드와 스트림 참조가 없는 요청은 캡처하지 않는다. 보존 기간이 지나거나 대화·메시지·기억이 삭제되면 같은 삭제 범위에서 캡처를 지우고 삭제 표시를 남긴다.

## 6. 위협-완화-검증
| 위협 | 방어 | 검증 |
|---|---|---|
| Access 우회·가짜 헤더 | 경로 격리/JWT 검증 | 직접/잘못된 iss/aud 거부 |
| OIDC 계정 탈취/혼동 | PKCE/state/nonce/issuer+sub, no auto | bad token/replay/callback |
| Passkey/세션 탈취 | WebAuthn origin/RP, session rotation/revoke | replay/CSRF/WS origin |
| 세션 Cookie 탈취·재전송 | 요청별 Device Proof, `jti` 재전송 기록, HttpOnly·Secure·SameSite, 회전·폐기·Step-up | 쿠키만으로 API·WS·음성 거부, `jti` 재사용·만료 `iat` 거부 |
| 세션 고정·CSRF·XSS | 서버 생성 토큰, 인증·Step-up 시 토큰 교체, Origin·Host·CSRF·SameSite, CSP·sanitize, 토큰 localStorage 금지 | 고정 ID 거부, 교차 출처·CSRF 누락 거부, XSS 주입·키 추출 불가 |
| Device Key 탈취·보증 수준 오인 | 비추출 키, Level 2 하드웨어 근거 요구, 신뢰 만료·폐기·회전, WebCrypto≠하드웨어 | 보증 수준별 정책·키 회전·폐기 후 거부 |
| 디바이스 분실·키 손실·저장소 초기화 | 명시적 Device 폐기, 신뢰 만료, 키 재등록 UV, 미등록 클라이언트 처리 | 폐기 후 세션·재발급·연결 차단, 기존 Passkey 보존 |
| 동기화 Passkey 오용 | Credential과 Device 신뢰 분리, BE/BS 표시, 신규 Device 명시적 등록·UV, Device 검토·감사 | 로그인만으로 신뢰되지 않음, 등록 시 UV 확인 |
| 클라이언트 런타임·악성 확장 | 서버 정책·Step-up UV·짧은 세션·회전·폐기·감사, 최소 권한 안내 | Step-up 없는 민감 작업 거부, 잔존 위험 문서화 |
| 인증 저장소 유출 | 토큰·Challenge·복구 코드 해시만 저장, 개인키 부재, 암호화·최소 권한 | DB 덤프로 인증 불가·원문 비밀 부재 |
| 회전·재발급·폐기 경쟁 | 행 잠금·조건부 갱신·토큰 패밀리·폐기 우선·단일 사용 Challenge | 동시 회전·재발급·폐기·다중 인스턴스 하나만 성공 |
| 폐기 우회·백업 복원 부활 | DB 권위, 캐시 허용 없음, 연결 5초 재검증, 폐기 원장·restore guard | 폐기 후 HTTP 즉시·연결 5초 거부, 이전 백업 복원 부활 방지 |
| 복구 코드 탈취 | 192bit 이상 난수, salted hash, 일회성·TTL·Rate Limit, 복구 시 전체 폐기·제한 세션·새 Credential UV | 재사용·만료·시도 제한·복구 후 전체 폐기 |
| 감사 기록 변조 | append-only 권한, 상태 변경과 동일 트랜잭션, 비밀 제외, 무결성 점검·백업 | UPDATE·DELETE 권한 거부·감사 연속성 |
| 저장소 장애를 이용한 우회 | Fail-closed, `disabled`도 저장소 필요, Redis 비권위, 시각 권위 | PG·Rate Limit 장애 시 503·거부, Redis 장애 영향 없음 |
| 도구 실행 오용 | 상위 deny, scope, activation and idempotency | mail-write/server-restart/arg tamper |
| prompt injection | 불신 result, policy backend | malicious document asks exfiltration |
| SSRF/credential leak | allowlist/redirect, redaction | metadata/rebinding/mixed origins |
| DB/backup 유출 | AEAD/volume, least privilege | restore, secret scanning, access tests |
| 임시 대화 잔류 | nonpersistent flow/TTL | storage/index/log artifact 검증 |
| 비상 분기 권한 우회 | fail-closed, stale auth 제한, owner epoch | revocation/split-brain/DB loss |
| 사용량/DoS | concurrency/rate/size/budget | concurrent load & retry |
| Push 유출 | generic payload, authenticated deeplink | payload/redirect safety |
| 공급망/업로드 | lockfile, SBOM, license, content validation | CI scanner/archive path tests |
| 캐릭터 간 경험 유출 | 서버 owner/character/scope 검증, 후보 생성 전 필터와 provenance ACL | ID/인수 변조, cross-character FTS/vector·대화·출처 조회 차단 |
| 전환/설정 race 및 출력 혼입 | 사전 검증·원자적 활성화·발화 버전/generation 고정 | 두 기기 동시 전환·늦은 chunk/표정·실패 시 기존 유지 |
| TTS 태그/매핑 주입 | 원문/제어 분리, 검증된 선언형 템플릿·Adapter | 악성 SSML/태그, 임의 코드·endpoint·secret 삽입 거부 |
| 음성/패키지 유출·오인 | 설정된 바인딩·권한 자산, 기억/비밀 제외, 명시적 손실 | 미설정 대체·필수 조건 폴백·export/duplicate 검사 |
| 위젯 XSS·템플릿 주입 | Jinja2 샌드박스·autoescape·StrictUndefined, nh3 sanitize, CSP, 크기/시간 제한 | 악성 템플릿·가이드라인·모델 생성 Jinja2, 이중 인코딩/이스케이프, 다른 기기 렌더 |
| 데이터소스 MCP 격리 침해 | 데이터소스별 독립 MCP·자격 증명·네트워크 경계, 도구 정책/감사 | MCP 간 권한·비밀 전파, `widgets/list`·`outputSchema` 자동 위젯 판단 오용, 비활성 도구 실행 차단 |
| MCP 스키마·출력 악용 | 스키마 문서는 저장만 하고 인스턴스 검증에만 사용(이해 키워드만 강제, 모르는 키워드·원격 `$ref` 무시·미해석), 인수·출력 검증, USER_MCP 결과는 민감 키 제거·untrusted_data, 매칭 위젯 없으면 불신 데이터 | 잘못된 인수 무호출, `outputSchema` 불일치 무재시도·위젯 미생성, 네트워크 `$ref` 미해석 |
| MCP 프로토콜 오류·요청 위조 | JSON-RPC 2.0 봉투·`_meta`·헤더 일치 검증, Base64 헤더 인코딩, SSE·응답 크기·시간 제한, 레거시 폴백에도 인증·SSRF 동일 적용 | 헤더·버전 불일치 거부, JSON-RPC 오류의 빈 결과 대체 방지, Origin 검증, `input_required`·불명확 결과 비재시도 |
| MCP 프롬프트·리소스 남용 | 불신 데이터 검증·크기/개수 상한, 저장된 프롬프트 인수·리소스 URI/템플릿 범위 검증, 호출 전후 스냅샷 재검증, 읽기 전용 정책·감사 | 미등록 URI·잘못된 인수 거부, 이미지·오디오·blob 생략, 내용이 권한·정책 변경 불가, 자동 위젯 렌더 없음 |
| 디버그 콘텍스트 캡처 유출 | 소유자 인증·소유권 필터, 기록별 데이터 키 AEAD, `no-store`, 임시 대화·스트림 참조 없는 요청 미캡처, 비밀·내부 추론 제외, 삭제 전파 | 미인증·타 소유자 거부, 데이터 키 없이 복호화 불가, 비밀·추론 원문 부재, 대화·기억 삭제 시 캡처 삭제 |

## 7. 감사 및 배포 보안
감사 레코드는 auth/config/process mode/tool request/execution/result/notification/security events, UTC timestamp, actor, correlation/target/status/error code, secret redaction. 임의 원문·토큰·비밀번호·MCP 비밀 저장 금지. append-only 권한/보존/무결성 점검, 비상 저널 합류. 운영 로그/opentelemetry에 민감 원문 미포함.
사용자 직접 지시의 예외로 LLM 대화 로그는 기본 OFF이며, 사용자가 켜면 `사용자의 요청 전문`과 `필터되지 않은 LLM 응답 전문`을 저장한다. 이는 표시·음성 필터·파싱·요약·축약·마스킹 전의 전문이며 일반 운영 로그·감사·트레이스에 복제하지 않는다. 별도 시스템 자격 증명·전송 헤더는 제외하고 시스템 프롬프트·이력 전체로 기록 범위를 확대하지 않는다. 임시 대화 원문은 로그 ON에서도 영속화하지 않는다. 원문 로그는 민감 사용자 데이터로 취급해 접근·보존·회전·삭제 정책을 적용한다. 이 예외는 그 밖의 로그·원문·비밀에 대한 기록 권한을 확대하지 않는다. 결정 근거: [ADR-003 추가 승인](adrs/ADR-003.md#adr-003-추가-승인-사용자-선택-llm-대화-원문-기록-fr-102326).
인증 감사는 성공·실패 로그인, Credential·Device·Device Key·Session·신뢰·Device Proof·Step-up·복구·정책 변경·마이그레이션·복원·폐기 이벤트를 디바이스·보증 수준과 함께 기록한다. 성공 상태 변경과 감사는 같은 트랜잭션에 커밋하고 일반 인증 접근마다 감사 행을 추가하지 않는다. 폐기는 append-only 폐기 원장에도 남겨 백업 복원 후 부활을 막는다. 감사·원장·토큰·키·복구 코드 원문은 로그에 남기지 않는다.
컨테이너 non-root, read-only filesystem 가능 범위, 최소 capability/network egress, resource limits. ICMP가 필요한 worker만 제한된 권한. DB/Redis public expose 금지. 외부 Watchdog에는 heartbeat 검증 비밀과 비상 알림 최소 권한만. 별도 사용자/구독 relay 공개 금지.
공개 전 소스/asset license, secret scan(현재 파일+Git history), 개인 도메인/호스트/토큰/기억/설정 제거, 라이선스 attribution와 대응 소스 의무 검증. 유출 의심 자격 증명은 즉시 교체.

캐릭터 생성/설정/전환·핵심 편집·바인딩 설정/패키지 작업도 actor/character/version/generation/outcome로 감사한다. 위젯 렌더·MCP 데이터 도구 호출·템플릿/가이드라인 변경은 tool_call·audit_event에 통합 id, 위젯/템플릿 해시, sanitize 결과를 원문·비밀 없이 기록한다. MCP 스키마 저장·출력 검증 실패·중립 위젯 생성 시도/결과도 스키마·템플릿 해시와 오류 코드만 기록하고 도구 설명·스키마·출력 원문과 비밀은 남기지 않는다. 원문·오디오·비밀을 넣지 않고 사용량/표현 손실·폴백·terminal 상태만 필요한 범위로 기록한다. 실제 제공자 테스트/미리 듣기는 명시 허용 범위와 비용 정책에서 수행하며 CI는 Mock을 사용한다. 본 문서는 승인 설계의 동기화이며 공격/실기기 검증 통과를 주장하지 않는다.

운영 로그와 감사 연결([ADR-046](adrs/ADR-046.md), [로깅 시스템 전면 개선 스펙](specs/logging-system-overhaul-spec.md), [검증 기록](adrs/ADR-046.md#검증-기록))은 `logging_audit`와의 양방향 브리지를 적용한다. append-only 감사 내구성, 상태 변경과 감사의 같은 트랜잭션 또는 비민감 durable receipt(`AuditReceipt`·`dedup_key`), 재처리 시 외부 효과·슬롯 해제 비재실행, 감사 실패 시 `audit.write_failed` 관측과 원래 거부 유지를 보장한다. `LoggingAuditBridge`는 커밋된 감사 레코드를 `bridge_depth=1`·`source=logging_audit_bridge`·`audit_bridge=true` 운영 이벤트(`audit.<domain>.<action>`)로 원본 감사 레코드 ID당 한 번만 방출하고 3겹 루프 방지(브리지 출처 표시, `ContextVar` 깊이 카운터, 감사 쓰기 경로의 브리지 이벤트 무시)를 적용한다. `LoggingAuditView`는 새 통합 감사 테이블 없이 기존 감사 테이블과 JSONL 운영 로그(또는 제한된 링 버퍼)를 `trace_id`·`job_id`·`request_id`·`tool_call_id`로 연결하는 읽기 전용 모델이며, 파일 로그가 없으면 `operational_log_unavailable=True`·`operational_log_source="unavailable"`로 감사만 표시한다. 원문·비밀은 감사 경계를 넘어 기록하지 않는다.

**운영 로그 마스킹·비밀 비기록 계약:** 모든 구조화 이벤트는 `schema_version=1`과 고정 필드 순서(`schema_version`, `timestamp`, `level`, `component`, `trace`, `event`, `message`, `outcome`, `reason`, `duration_ms`, `fields`)를 사용한다. `timestamp`는 UTC ISO 8601, `duration_ms`는 `time.monotonic()` 기반이다. 운영 로그·콘솔·JSON·감사·메트릭에는 사용자 원문, 모델 원문, 도구 입출력, 스트림 프레임, 오디오·이미지 바이너리·Base64, 시스템 프롬프트, 전체 대화 이력, 인증 헤더·토큰·비밀, 절대 파일 경로, 원시 URL·쿼리·쿠키, 외부 예외 원문, `result_sha256` 같은 결과 해시를 기록하지 않는다. 다만 인증된 프론트엔드 HTTP 요청의 `api.http.request` 이벤트에는 내부 세션·디바이스 행 UUID를 `auth_session_id`·`device_id` 필드로 기록할 수 있으며([ADR-049](adrs/ADR-049.md)), `pda_logging` 키 필터의 `SAFE_IDENTIFIER_FIELD_KEYS`는 정확히 `auth_session_id`·`auth_device_id` 두 키만 예외 허용하고 일반 `session_id`는 계속 제거한다. 허용 목록과 마스킹 계층이 필드를 먼저 거르고 경로·예외·비밀·해시를 안전한 식별자·reason 코드로 바꾸며, `max_field_length`(기본 `2048`)·`max_line_bytes`(기본 `16384`) 상한과 `SafeFormatter`/`SafeSink` 실패 격리를 적용한다. 최상위 경계에서만 스택 트레이스를 한 번 기록하고 마스킹하며, 하위 계층은 같은 예외를 반복 기록하지 않는다.

**콘텐츠 토글과 격리 sink:** `server.logging.*`의 독립 콘텐츠 토글(`chat_logging`, `log_user_messages`, `log_assistant_responses`, `log_tool_io`, `tool_io_scope`, `log_raw_model_jsonc`, `log_stream_frames`, `log_network_metadata`)은 모두 기본 `false`/`off`이며 하나를 켜도 다른 토글이 켜지지 않는다. `chat_logging: true`는 FR-23과 [ADR-003 추가 승인](adrs/ADR-003.md)에 따라 사용자 요청 전문과 필터되지 않은 LLM 응답 전문을 세부 토글 설정과 무관하게 보존한다. 어느 토글도 시스템 프롬프트·대화 이력 전체·인증 정보·전송 헤더를 포함하지 않으며 임시 대화는 모든 토글이 켜져 있어도 영속 로그에 남기지 않는다. 콘텐츠 등급 기록은 운영·감사 파이프라인과 물리적으로 분리된 JSONL content sink에만 `content=true`로 기록한다. 경로는 `server.logging.content_file`이 우선하고, 미설정 시 `<server.logging.file>.content`, 운영 파일도 없으면 `./deploy/logs/content.log`이다. POSIX에서 active/rotated 파일은 `0600`, 새 부모 디렉터리는 `0700`, Windows에서는 상속된 NTFS ACL을 따른다. 크기 회전은 `server.logging.max_bytes`·`server.logging.backup_count`를 재사용하고 `server.logging.retention_days`로 회전 백업만 삭제하며 운영 로그 파일은 삭제하지 않는다. 쓰기는 유계 비동기 큐를 사용하고, sink 실패 시 원문을 운영 로그로 대체하지 않고 `logging.content_sink_failed`·`logging_content_sink_unavailable` 안전 이벤트와 드롭 집계만 남긴다.

**설정 검증·부팅 보완:** `server.logging.*`는 `extra="forbid"`로 검증하고 `level`·`format`·경로·범위·허용된 컴포넌트/서드파티 로거 이름만 허용한다. 부팅 시 레거시 `server.chat_logging`·`server.log_file`·`server.log_max_bytes`·`server.log_backup_count`를 `server.logging.*`로 마이그레이션하고 누락 기본값을 보완하며, 잠금·원자적 `0600` 교체·쓰기 불가 시 읽기 전용 저하(`logging_config_backfill_skipped`)를 사용한다. 환경변수는 설정 파일 위치를 지정하는 `PDA_CONFIG_FILE`만 사용한다. 실제 구현 검증 명령·결과와 미검증 항목은 [ADR-046 검증 기록](adrs/ADR-046.md#검증-기록)을 따른다.

**구현 격차(2026-12-31):** 콘텐츠 정책·격리 sink·격리 라우팅은 모듈과 단위 테스트로 구현되었으나, 운영 부팅 경로(`pda_api.server`·`DynamicAgentWorker`)는 `server.logging.chat_logging` 불리언만 전달하고 `open_content_file_sink`, 나머지 콘텐츠 토글, `content_file`, `retention_days`를 정책에 주입하지 않는다. 따라서 운영 부팅에서 `chat_logging: true`의 콘텐츠 sink 저장은 미배선·미검증이며, 기본 OFF 경로와 정책·sink 단위 테스트만 검증되었다. 이 격차는 위 보안 계약을 완화하지 않는다.
