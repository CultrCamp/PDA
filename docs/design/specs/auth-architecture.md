# 인증 아키텍처 재설계 — 지속적 디바이스 바인딩 서버 상태 기반 세션

- **버전**: 1.1 (2026-12-31 확정)
- **기준일**: 2026-12-31 (KST)
- **상태**: 사용자 승인(2026-12-31, #461). 구현·마이그레이션·검증 완료를 뜻하지 않는다.
- **관련 요구사항**: [FR-12/26/27](../../srs/FR-12-26-27.md) FR-12.1~131, [NFR-15](../../srs/NFR.md)
- **관련 결정**: [ADR-035](../../adrs/ADR-035.md), [ADR-036](../../adrs/ADR-036.md), [ADR-037](../../adrs/ADR-037.md)
- **사용자 스토리**: [US-10](../../user_story/US-10.md)

## 1. 문제 정의 (Problem Statement)

현재 구현은 Passkey 기반 Opaque Stateful Session으로 단일 소유자를 인증하지만, 상시 운용하는 개인 AI 컴패니언을 여러 기기에서 사용하는 목적과 맞지 않는다.

- 등록된 기기에서도 유휴 30분·절대 24시간이 지나면 Passkey로 다시 로그인해야 한다. 단순히 시간을 늘리면 탈취된 Bearer Cookie의 유효 기간만 길어진다.
- 모든 인증 상태가 단일 JSONB 행에 있어 모든 인증 요청이 전역 행 잠금과 전체 상태 재쓰기를 수행한다. 인증된 일반 요청마다 활동 시각 갱신과 `session_access` 감사 행이 추가되고, WebSocket·SSE 재검증도 같은 경로를 반복한다.
- Passkey Credential과 물리적 디바이스가 구분되지 않는다. 디바이스 신뢰·디바이스 키·보증 수준·기기별 폐기가 없고, 화면은 Passkey 목록을 기기처럼 표시한다.
- 세션 Cookie가 순수 Bearer이므로 탈취되면 만료·폐기 전까지 어느 기기에서든 사용할 수 있다.
- heartbeat·polling·단순 조회도 세션 활동을 연장할 수 있고, 실제 사용자 활동과 비활동을 구분하지 않는다.
- 세션 회전은 수동이며 이전 토큰 Grace·토큰 패밀리·회전 경쟁·폐기 전파 상한이 없다.
- 폐기한 세션을 저장소에서 제거하므로 이전 백업 복원 시 폐기 상태가 부활할 수 있다.
- 복구가 세션만 폐기하고 디바이스 신뢰·디바이스 키·나머지 복구 코드에 미치는 영향을 정의하지 않는다.

사용자는 신뢰한 디바이스에서 반복 로그인 없이 서비스를 계속 쓰길 원하면서도, 세션 탈취·디바이스 분실·민감 작업 오용에는 서버가 강하게 방어하길 원한다.

## 2. 해결 (Solution)

Passkey 기반 Opaque Stateful Session을 유지하고 다음 구조로 전환한다.

- **도메인 분리**: Owner, WebAuthn Credential, Device, Device Key, Session, Challenge, Recovery를 독립 객체로 관리한다.
- **명시적 디바이스 등록**: 신규 디바이스는 Passkey 로그인만으로 신뢰하지 않는다. 최근 WebAuthn UV와 새 디바이스 키 소유 증명으로 명시적으로 등록한다.
- **요청별 디바이스 소유 증명**: 인증된 API 요청은 비대칭 디바이스 키로 서명한 Proof-of-Possession을 함께 제시한다. 장기 연결은 짧은 단일 사용 연결 티켓과 주기 재증명을 사용한다. 2026-12-31 [ADR-048](../../adrs/ADR-048.md)로 등록된 신뢰 기기의 쿠키 인증 스트림 연결은 연결 티켓 없이 신뢰 기기 요청으로 간주하며, 주기 재증명은 연결 티켓으로 시작한 연결에만 요구한다.
- **Bearer Refresh Token 없는 지속 로그인**: 세션이 만료되어도 신뢰 디바이스의 유효한 소유 증명이 있으면 서버 Challenge 응답으로 새 세션을 발급한다. 장기 Bearer Token은 존재하지 않는다.
- **독립 시간축**: 세션 유휴·절대 만료, 토큰 회전, 디바이스 증명 신선도, 디바이스 신뢰 수명, 민감 작업 UV 신선도를 분리한다.
- **실제 사용자 활동만 유휴 연장**: 채팅 전송·실제 음성 상호작용·사용자 UI 조작·인증된 WS의 실제 사용자 요청만 활동으로 인정한다.
- **독립 Step-up**: 민감 작업은 신뢰 디바이스·장기 세션이라도 최근 WebAuthn UV를 요구한다. 디바이스 소유 증명은 UV를 대체하지 않는다.
- **정규화 PostgreSQL**: 세션·디바이스·키·Challenge를 개별 행으로 저장하고 세션 단위 잠금·조건부 갱신·인덱스 조회를 사용한다. 요청별 전체 상태 재쓰기와 접근 감사 기록을 없앤다.
- **폐기 일관성**: 토큰 패밀리·회전 Grace·행 잠금·원자적 Challenge 소비·폐기 원장으로 경쟁 조건과 백업 복원 부활을 막는다.
- **Fail-closed**: 저장소·정책·인증 상태를 확인할 수 없으면 거부한다. 암묵적 보안 수준 저하를 허용하지 않는다.

## 3. 사용자 스토리

전체 목록은 [US-10](../../user_story/US-10.md)에 둔다.

## 4. 핵심 원칙과 추적

| 원칙 | 내용 | 요구사항 |
| --- | --- | --- |
| P1 | 단일 소유자 시스템 | FR-12.1, FR-12.129 |
| P2 | WebAuthn/Passkey 기본 (선택 OIDC RP는 #4 NOT_PLANNED로 범위 제외 — 2026-12-31 #461) | FR-12.2, FR-12.129~131 |
| P3 | 자체 인증에 JWT Access/Refresh Token 미도입 | FR-12.3 |
| P4 | 서버 측 Opaque Stateful Session 유지 | FR-12.4, FR-12.56~57 |
| P5 | Credential·Device·Session 생명주기 독립 | FR-12.5, FR-12.13~21 |
| P6 | 서버가 인증·인가의 최종 권위 | FR-12.4, FR-12.42, FR-12.57 |
| P7 | 신뢰 디바이스의 무반복 수동 로그인 | FR-12.6, FR-12.56~74 |
| P8 | 장기 로그인 유지와 민감 작업 Step-up 분리 | FR-12.7, FR-12.75~81 |
| P9 | 내부 백그라운드 작업이 브라우저 세션에 비종속 | FR-12.8, FR-12.74 |
| P10 | 디바이스 신뢰 ≠ UP/UV | FR-12.5, FR-12.30, FR-12.75 |
| P11 | 외부 OIDC 토큰을 자체 세션과 분리 (OIDC 범위 제외 — 2026-12-31 #461) | FR-12.2, FR-12.11, FR-12.119, FR-12.130 |
| P12 | 암묵적 보안 fallback 금지 | FR-12.9, FR-12.38, FR-12.53 |

## 5. 도메인 모델

```mermaid
erDiagram
  OWNER ||--o{ CREDENTIAL : registers
  OWNER ||--o{ AUTH_IDENTITY : links
  OWNER ||--o{ DEVICE : registers
  DEVICE ||--o{ DEVICE_KEY : owns
  OWNER ||--o{ SESSION : has
  DEVICE |o--o{ SESSION : binds
  CREDENTIAL |o--o{ SESSION : initially_authenticates
  SESSION ||--o{ SESSION_TOKEN : rotates
  SESSION ||--o{ CHALLENGE : binds
  DEVICE ||--o{ CHALLENGE : binds
  OWNER ||--o{ RECOVERY_CODE : holds
  OWNER ||--o{ AUTH_AUDIT : records
  OWNER ||--o{ AUTH_REVOCATION : tombstones
```

### 5.1 Owner

- 단일 소유자 정체성. Credential·Device·Session이 모두 폐기되어도 유지된다.
- 서버 내부 작업의 실행 주체(Owner 내부 주체)로, 브라우저 세션 Cookie에 의존하지 않는다.
- 소유자 변경·복제·다중 소유자 기능은 제공하지 않는다.

### 5.2 Credential

- WebAuthn 공개키·Credential ID·서명 counter·flags(UP·UV·BE·BS)·전송 방식·사용자 레이블·등록/최근 사용/폐기 시각·폐기 사유.
- **동기화 Passkey**(BE=1)와 **디바이스 귀속 Passkey**(BE=0)를 구분한다. BS는 현재 백업 상태이며 변할 수 있다. 알 수 없으면 추정하지 않는다.
- Credential은 사용자 인증 수단이며 디바이스 식별자·소유 증명이 아니다. 동기화 Passkey는 여러 기기에서 쓰일 수 있다.
- 등록·복구 재등록·민감 작업 재인증은 UV를 요구한다. 로그인은 [ADR-006](../../adrs/ADR-006.md) 추가 승인에 따라 UP-only를 유지한다.
- 마지막 활성 Credential은 복구 없이 폐기할 수 없다. 중복 Credential ID는 오류로 처리한다.
- 폐기 시 해당 Credential로 인증된 세션과 그 Credential에 묶인 Challenge를 폐기한다. Device 신뢰·Device Key는 별도 폐기 전까지 유지하고 UI에서 검토를 안내한다.

### 5.3 Device

- 소유자가 명시적으로 등록한 클라이언트 인스턴스. 브라우저 프로필, PWA 설치 인스턴스, 전용 클라이언트 단위의 논리 식별자다.
- 필드: 식별자, Owner 참조, 사용자 지정 이름, 클라이언트 종류, 등록 시각, 최근 사용 시각, 마지막 증명 시각, 신뢰 상태, 신뢰 확립·만료 시각, 보증 수준, 지원 기능, 폐기 시각·사유, 버전.
- 신뢰 상태: `pending` → `trusted` → `expired` → `trusted`(재신뢰) 또는 `revoked`. `pending`은 재발급 권한이 없고 `revoked`는 종단이다. `expired`는 재발급을 막고 UV 재신뢰를 요구한다.
- 신뢰 만료는 세션 절대 만료보다 먼저 세션을 무효화한다. 신뢰 갱신은 자동이 아니며 최근 UV와 유효한 Device Proof를 요구한다.
- IP·User-Agent·Fingerprint는 표시·운영 참고용으로만 쓸 수 있고 소유 증명·신뢰 근거로 쓰지 않는다.

### 5.4 Device Key

- WebAuthn Credential과 독립적인 비대칭 키. 기본 알고리즘은 ECDSA P-256(ES256)이다.
- 서버는 공개키·알고리즘·보호 수준·상태·생성/최근 사용/만료 시각·회전 관계·폐기 정보를 저장한다.
- 개인키는 클라이언트에서 생성하고 비추출로 보관하며 서버·로그로 보내지 않는다.
- 보호 수준: 소프트웨어 비추출(WebCrypto non-extractable), 브라우저 관리(DBSC 등), 하드웨어 보호(TPM·Secure Enclave·OS Keystore와 검증 가능한 Attestation). 클라이언트 선언만으로 상위 보증을 부여하지 않는다.
- 키 회전은 기존 키 서명과 새 키 소유 증명을 함께 검증한다. 이전 키는 짧은 Grace 후 폐기한다.

### 5.5 Session

- 서버 발급 Opaque Session. 토큰 해시, CSRF 해시, Owner·Device·최초 Credential 참조, 인증 방식, 보증 수준, 발급·마지막 사용자 활동·마지막 Device Proof·마지막 사용자 검증 시각, 유휴·절대 만료, 회전·폐기 상태, 복구 플래그.
- 세션 토큰 원문은 저장소·감사·로그·응답 본문에 저장하지 않는다. 토큰 패밀리는 현재 토큰과 이전 Grace 토큰으로 구성된다.
- 세션 공개 식별자는 UI·증명 바인딩에 쓸 수 있으나 비밀값이 아니다.
- 보증 수준: Level 0(비바인딩), Level 1(소프트웨어 보호 Device-bound), Level 2(하드웨어 보호 Device-bound).

### 5.6 Challenge

- 용도: setup, login, register-credential, reauth/step-up, device-register, device-proof/renew, device-key-rotate, recovery, connection-ticket.
- 필드: 식별자/해시, 용도, 상태(WebAuthn ceremony state), 바인딩(세션·디바이스·동작·origin), 생성·만료·소비 시각.
- 256bit 이상 난수, 짧은 TTL(120초), 단일 사용. 소비 검사와 소비는 조건부 UPDATE 또는 행 잠금으로 원자적으로 처리하며 상태 변경과 같은 트랜잭션에 둔다.
- 용도가 다른 Challenge, 다른 세션·디바이스·origin에 발급한 Challenge, 만료·소비된 Challenge는 거부한다.

### 5.7 Recovery

- 복구 코드: CSPRNG 192bit 이상, salt 포함 일방향 해시, 일회성, 만료, 시도 제한. 원문은 생성 시 한 번만 표시한다.
- 복구 세션: 짧은 절대 수명, 재발급·신뢰 연장 불가, 새 Credential 등록(UV)과 새 Device 등록 외 작업 불가.
- 복구 성공 시 모든 세션·디바이스 신뢰·디바이스 키·진행 중 Challenge·나머지 복구 코드와 기존 Credential을 같은 트랜잭션에서 원자적으로 폐기한다(2026-12-31 #461).

## 6. 인증·세션 상태 전이와 시퀀스

### 6.1 상태 전이 모델

```mermaid
stateDiagram-v2
  [*] --> pending: device registration started
  pending --> trusted: UV + device key proof
  pending --> revoked: cancel/expire/revoke
  trusted --> expired: trust_expires_at passed
  expired --> trusted: UV + device proof renewal
  trusted --> revoked: owner revoke / lost device
  expired --> revoked: owner revoke
  revoked --> [*]
```

```mermaid
stateDiagram-v2
  [*] --> active: auth success / device renewal
  active --> active: token rotation (old token grace)
  active --> expired: idle or absolute or device trust expiry
  active --> revoked: logout / revoke-session / revoke-all / device revoke / credential revoke
  active --> recovery: recovery code used
  recovery --> revoked: recovery credential registered
  recovery --> expired: recovery TTL passed
  expired --> [*]
  revoked --> [*]
```

```mermaid
stateDiagram-v2
  [*] --> active: setup / register / recovery register
  active --> active: assertion updates counter/flags
  active --> revoked: owner revoke / recovery review revoke
  revoked --> [*]
```

```mermaid
stateDiagram-v2
  [*] --> issued: challenge created
  issued --> consumed: atomic consume with valid response
  issued --> expired: TTL passed
  consumed --> [*]
  expired --> [*]
```

```mermaid
stateDiagram-v2
  [*] --> active: recovery code generated
  active --> used: recovery succeeds
  active --> revoked: recovery success invalidates remaining codes
  active --> expired: TTL passed
  used --> [*]
  revoked --> [*]
  expired --> [*]
```

### 6.2 시나리오별 시퀀스

각 시퀀스는 HTTP·WebAuthn·Device Proof·저장소 트랜잭션 경계를 나타낸다. Challenge·토큰·키 원문은 로그에 남기지 않는다.

#### 1. 최초 소유자 등록

- 관련 요구사항: FR-12.1, FR-12.13, FR-12.121, FR-12.129~131.
- 전이: Owner 없음 → Setup Token 발급 → 소유자 등록 대기.

```mermaid
sequenceDiagram
  participant Op as Operator
  participant API as Server
  participant DB as PostgreSQL
  Op->>API: start without owner
  API->>DB: read setup state (owner_id null)
  API-->>Op: STDOUT one-time setup_token (not stored raw)
  Op->>API: POST /auth/setup-options {token}
  API->>DB: atomic check setup hash/expiry, store challenge hash
  API-->>Op: WebAuthn registration options + ceremony cookie
```

#### 2. 최초 Passkey 등록

- 관련 요구사항: FR-12.1, FR-12.22~24, FR-12.56~58, FR-12.129.
- 전이: Setup Challenge issued → consumed; Owner 생성, Credential active, Level 0 세션 발급.

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/setup-options (token)
  API-->>B: options + ceremony cookie
  B->>A: navigator.credentials.create (UV required)
  A-->>B: attestation
  B->>API: POST /auth/complete {credential}
  API->>DB: atomic consume challenge; create owner + credential + session
  DB-->>API: commit
  API-->>B: Set-Cookie session, csrf; Level 0 session
```

#### 3. 신규 디바이스 로그인

- 관련 요구사항: FR-12.22, FR-12.30, FR-12.49, FR-12.56~58.
- 전이: 미등록 클라이언트 → Level 0 제한 세션(Device 없음). 신뢰 등록은 별도 시나리오.

```mermaid
sequenceDiagram
  participant B as New Browser
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/login-options
  API->>DB: create login challenge (purpose login, TTL)
  API-->>B: options (userVerification discouraged per ADR-006)
  B->>A: navigator.credentials.get (UP)
  A-->>B: assertion
  B->>API: POST /auth/complete {credential}
  API->>DB: atomic consume challenge; verify counter/flags; create Level 0 session
  API-->>B: Set-Cookie session, csrf; device_trusted=false
```

#### 4. 신규 디바이스 신뢰 등록

- 관련 요구사항: FR-12.30~33, FR-12.43, FR-12.59, FR-12.75~77.
- 전이: Level 0 세션 → UV Step-up → pending Device + Device Key → trusted, 새 Device-bound 세션.

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as Authenticator
  participant K as Device Key
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/reauth-options (step-up for device register)
  API-->>B: WebAuthn options (UV required)
  B->>A: get assertion (UV)
  B->>API: POST /auth/complete
  API->>DB: verify UV; update verified_at; rotate session token/csrf
  B->>API: POST /auth/device-register-options
  API->>DB: create device-register challenge (session+UV binding)
  API-->>B: challenge + device_id
  B->>K: generate non-extractable ES256 key pair
  B->>K: sign challenge
  K-->>B: signature + public JWK
  B->>API: POST /auth/device-register {name, jwk, proof}
  API->>DB: atomic consume challenge; verify proof; create Device(pending→trusted) + DeviceKey; revoke old session; issue new device-bound session
  DB-->>API: commit
  API-->>B: Set-Cookie new session; assurance level
```

#### 5. 기존 등록 디바이스의 서비스 재접속

- 관련 요구사항: FR-12.40~42, FR-12.61~64, FR-12.73.
- 전이: Session active 유지. 요청 증명 성공 시 마지막 증명 시각 갱신(제한).

```mermaid
sequenceDiagram
  participant B as Registered Browser
  participant K as Device Key
  participant API as Server
  participant DB as PostgreSQL
  B->>API: GET /api/v1/... + session cookie
  B->>K: sign request proof (aud, htm, htu, iat, jti, did, sid)
  K-->>B: JWS
  B->>API: request + X-PDA-Device-Proof
  API->>DB: lookup token hash → session/device/key; verify proof; insert jti replay
  API->>DB: if user activity, conditional update last_activity_at (throttled)
  API-->>B: response (no login)
```

#### 6. 브라우저 및 PWA 재시작

- 관련 요구사항: FR-12.6, FR-12.62~65, FR-12.112~114.
- 전이: Session active 유지 또는 만료 시 Device Proof 재발급. 키 없음은 시나리오 21.

```mermaid
sequenceDiagram
  participant B as Restarted Browser/PWA
  participant K as Device Key (IndexedDB)
  participant API as Server
  participant DB as PostgreSQL
  B->>B: reopen; cookies + key persist
  B->>API: request with session cookie + device proof
  API->>DB: validate session/device/key/proof
  alt session active
    API-->>B: continue without login
  else session expired, device trusted
    B->>API: POST /auth/device-proof-options {device_id, purpose: renew}
    API->>DB: issue challenge bound to device/origin
    API-->>B: challenge
    B->>K: sign challenge
    B->>API: POST /auth/device-proof/complete {proof}
    API->>DB: consume challenge; verify device trust/key; issue new session
    API-->>B: Set-Cookie new session
  end
```

#### 7. 네트워크 단절 및 재연결

- 관련 요구사항: FR-12.61~65, FR-12.69, FR-12.97, FR-12.105~108.
- 전이: Session active 유지. 재연결 자체는 유휴 연장·오프라인 인증 없음.

```mermaid
sequenceDiagram
  participant B as Browser/PWA
  participant API as Server
  participant DB as PostgreSQL
  B--xAPI: offline (no requests)
  Note over B,API: no client-side session extension
  B->>API: reconnect request + fresh device proof
  API->>DB: revalidate session/device/key/proof/expiry
  alt valid
    API-->>B: continue (activity only if user action)
  else expired/revoked
    API-->>B: 401; renewal or login path
  end
```

#### 8. 서버 재시작

- 관련 요구사항: FR-12.71, FR-12.98, FR-12.104~108.
- 전이: 영속 상태 유지. Challenge는 TTL·소비 상태 유지, 메모리 상태 없음.

```mermaid
sequenceDiagram
  participant API as Server instance
  participant DB as PostgreSQL
  participant B as Browser
  API->>API: crash / restart
  API->>DB: open engine; verify schema/auth meta
  DB-->>API: durable sessions/devices/keys/challenges
  B->>API: reconnect with cookie + device proof
  API->>DB: validate durable state
  API-->>B: continue or renewal/login
```

#### 9. 세션 토큰 회전

- 관련 요구사항: FR-12.56~60, FR-12.66, FR-12.105~108.
- 전이: active → active(토큰 패밀리: 이전 토큰 Grace, 새 토큰 현재). 폐기 상태 부활 없음.

```mermaid
sequenceDiagram
  participant B as Browser
  participant K as Device Key
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/rotate + proof (or periodic rotation trigger)
  API->>DB: lock session row; verify proof, not revoked
  API->>DB: create new token row + new csrf; retire old token with grace_until
  DB-->>API: commit
  API-->>B: Set-Cookie new session/csrf
  Note over B,DB: in-flight requests with old token accepted within grace only; cannot re-rotate
```

#### 10. 디바이스 소유 증명 기반 세션 갱신

- 관련 요구사항: FR-12.6, FR-12.43, FR-12.49, FR-12.62, FR-12.65.
- 전이: Session expired → Device trusted + challenge proof → 새 active Session. Device 만료·폐기·키 손실은 거부.

```mermaid
sequenceDiagram
  participant B as Trusted Browser
  participant K as Device Key
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/device-proof-options {device_id, purpose: renew}
  API->>DB: rate limit; verify device exists/trusted/key active; store challenge hash
  API-->>B: challenge, expires
  B->>K: sign challenge (aud, htm, htu, iat, jti, did, ch)
  B->>API: POST /auth/device-proof/complete {proof}
  API->>DB: lock device row; atomic consume challenge; verify proof/trust/revocation
  API->>DB: create new session (no UV); bind device; audit session_renewed
  API-->>B: Set-Cookie new session; not a refresh token
```

#### 11. 유휴 세션 만료

- 관련 요구사항: FR-12.61, FR-12.63~65, FR-12.72.
- 전이: active → expired(idle). heartbeat/polling은 연장하지 않음. 신뢰 디바이스는 시나리오 10으로 재개.

```mermaid
sequenceDiagram
  participant B as Browser
  participant API as Server
  participant DB as PostgreSQL
  B->>API: heartbeat/poll/keepalive only
  API->>DB: classify non-activity; last_activity_at unchanged
  API-->>B: normal response
  Note over DB: now - last_activity_at >= idle_timeout
  B->>API: next request
  API->>DB: session idle expired
  API-->>B: 401 session_idle_expired
  B->>API: device proof renewal (if trusted)
```

#### 12. 절대 세션 만료

- 관련 요구사항: FR-12.61~62, FR-12.65, FR-12.72.
- 전이: active → expired(absolute). 새 세션은 새 절대 시계로 발급. 디바이스 신뢰 만료가 더 빠르면 그 시점에 무효.

```mermaid
sequenceDiagram
  participant B as Browser
  participant API as Server
  participant DB as PostgreSQL
  B->>API: request at/after absolute_expires_at
  API->>DB: session expired; reject
  API-->>B: 401 session_expired
  alt device trusted and trust not expired
    B->>API: challenge-bound device proof
    API->>DB: verify; create new session with new absolute clock
    API-->>B: Set-Cookie new session
  else trust expired/revoked/key lost
    API-->>B: require passkey UV login + device re-registration
  end
```

#### 13. 민감 작업 Step-up Authentication

- 관련 요구사항: FR-12.66, FR-12.75~81.
- 전이: Session active(UV stale) → Step-up Challenge → active(UV fresh, token rotated). 절대 만료 연장 없음.

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: sensitive request (e.g. revoke device)
  API->>DB: check UV freshness/device proof/CSRF
  API-->>B: 401/403 step_up_required (action-bound)
  B->>API: POST /auth/reauth-options {action}
  API->>DB: create step-up challenge bound to session/device/action/origin
  API-->>B: WebAuthn options (UV required)
  B->>A: get assertion (UV)
  B->>API: POST /auth/complete
  API->>DB: atomic consume; verify UV; update verified_at; rotate token/csrf; audit
  API-->>B: Set-Cookie rotated token
  B->>API: retry sensitive request with new token/csrf
  API->>DB: verify UV freshness; perform action + audit in same transaction
  API-->>B: result
```

#### 14. 현재 세션 로그아웃

- 관련 요구사항: FR-12.68~69, FR-12.73.
- 전이: 현재 Session revoked(모든 토큰·CSRF). 다른 세션·디바이스는 유지.

```mermaid
sequenceDiagram
  participant B as Browser
  participant API as Server
  participant DB as PostgreSQL
  participant C as Open Connections
  B->>API: POST /auth/logout + CSRF + proof
  API->>DB: lock session; revoke session + all token family; audit
  API->>C: close WS/SSE/voice within max 5s
  API-->>B: delete session/csrf cookies
```

#### 15. 특정 세션 폐기

- 관련 요구사항: FR-12.68~69, FR-12.75~77.
- 전이: 대상 Session revoked; 연결 종료. 요청 세션은 유지(토큰 회전).

```mermaid
sequenceDiagram
  participant B as Owner Browser
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/revoke-session {id} after UV step-up
  API->>DB: verify UV freshness; lock target session; revoke all its tokens; audit
  API->>API: close target connections within 5s
  API-->>B: ok
```

#### 16. 특정 디바이스 폐기

- 관련 요구사항: FR-12.34~35, FR-12.68~70, FR-12.75~77.
- 전이: Device revoked(종단), Device Key·모든 세션·Challenge·티켓 폐기, 연결 종료.

```mermaid
sequenceDiagram
  participant B as Owner Browser
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/revoke-device {device_id} after UV step-up
  API->>DB: lock device; set revoked; revoke keys, sessions, challenges, tickets; append revocation ledger; audit
  API->>API: close device connections within 5s
  API-->>B: ok
```

#### 17. 특정 Credential 폐기

- 관련 요구사항: FR-12.24~25, FR-12.75~77.
- 전이: Credential revoked. 해당 Credential 인증 세션·Challenge 폐기. Device 신뢰는 유지하고 검토 안내.

```mermaid
sequenceDiagram
  participant B as Owner Browser
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/revoke-credential {id} after UV step-up
  API->>DB: verify not last active credential; lock credential; revoke; revoke sessions/challenges by credential; audit
  API-->>B: ok (device review prompt)
```

#### 18. 전체 인증 상태 폐기

- 관련 요구사항: FR-12.68~70, FR-12.75~77, FR-12.82~83.
- 전이: 모든 Session revoked, 모든 Device revoked, 모든 Device Key·Challenge·연결 티켓·복구 코드 폐기. Credential은 유지해 Passkey 재로그인 경로를 보존한다.

```mermaid
sequenceDiagram
  participant B as Owner Browser
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/revoke-all after UV step-up
  API->>DB: revoke all sessions, devices, keys, challenges, tickets, recovery codes; append ledger; audit
  API->>API: close all connections within 5s
  API-->>B: delete cookies; passkey login required; re-register devices
```

#### 19. 디바이스 분실 및 탈취

- 관련 요구사항: FR-12.34~35, FR-12.69, FR-12.75~77.
- 전이: 분실 Device revoked. 대체 디바이스가 없으면 기존 Passkey로 새 Device 등록 후 폐기.

```mermaid
sequenceDiagram
  participant B as Other Trusted Device / New Device
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: login (if new device) + UV step-up
  alt has other trusted device
    B->>API: revoke-device(lost)
  else no other device
    B->>API: register new device (UV + key proof)
    B->>API: revoke-device(lost)
  end
  API->>DB: revoke lost device + keys + sessions + tickets; audit
  API->>API: close lost device connections within 5s
```

#### 20. 디바이스 키 손실

- 관련 요구사항: FR-12.36, FR-12.38, FR-12.45, FR-12.55.
- 전이: 기존 키로 증명 불가 → 세션 무효. UV 후 키 재등록(기존 키 폐기) 또는 새 Device 등록.

```mermaid
sequenceDiagram
  participant B as Browser (key lost)
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: request without valid key / proof fails
  API->>DB: reject; audit proof failure
  API-->>B: 401 device_proof_required / device_key_missing
  B->>API: login or existing session step-up (UV)
  B->>API: POST /auth/device-key/rotate-options
  API-->>B: challenge bound to device/session
  B->>B: generate new non-extractable key
  B->>API: register new key + UV proof
  API->>DB: verify UV + new key proof; revoke old key; update device; audit
  API-->>B: Set-Cookie rotated session
```

#### 21. 브라우저 저장소 초기화

- 관련 요구사항: FR-12.36~37, FR-12.49, FR-12.55, FR-12.113.
- 전이: Cookie·Device Key·Device ID 소실 → 미등록 클라이언트. 기존 Device 레코드는 유지, 신규 Device 등록.

```mermaid
sequenceDiagram
  participant B as Cleared Browser
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: no cookie / no device key
  API-->>B: 401 (unauthenticated)
  B->>API: passkey login (UP)
  API->>DB: verify assertion; create Level 0 session
  API-->>B: session (device_trusted=false)
  B->>API: step-up UV + device register (new device_id/key)
  API->>DB: create new trusted device; old device remains until owner revokes
  API-->>B: device-bound session
```

#### 22. 복구 코드 기반 계정 복구

- 관련 요구사항: FR-12.82~89, FR-12.75~77.
- 전이: 복구 코드 used; 모든 Session·Device·Device Key·Challenge·나머지 코드 revoked; 제한 Recovery Session 발급 → 새 Credential 등록 → 정상 세션.

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as Authenticator
  participant API as Server
  participant DB as PostgreSQL
  B->>API: POST /auth/recover {code}
  API->>DB: rate limit; atomic verify salted hash/unexpired/unused; mark used
  API->>DB: revoke all sessions, devices, keys, challenges, remaining recovery codes; audit
  API-->>B: limited recovery session (short TTL, no renewal)
  B->>API: POST /auth/register-options (recovery session)
  API-->>B: WebAuthn registration options (UV required)
  B->>A: create credential (UV)
  B->>API: POST /auth/complete {credential}
  API->>DB: create credential; revoke recovery session; issue normal session; audit
  API-->>B: Set-Cookie normal session; device registration pending
```

## 7. 지속적 로그인과 상시 운용 정책

### 7.1 시간축

| 시간축 | 의미 | 확정값 | 근거와 트레이드오프 |
| --- | --- | --- | --- |
| Session Idle Timeout | 마지막 실제 사용자 활동 이후 만료 | Level 1 7일, Level 2 14일, Level 0 30분 | 상시 컴패니언은 며칠간 대화가 없을 수 있다. 만료 후에도 신뢰 디바이스는 소유 증명으로 무로그인 재개하므로 짧은 유휴 만료의 사용성 비용이 작다. 실제 활동만 연장한다. |
| Session Absolute Lifetime | 개별 세션의 최대 수명 | Level 1 30일, Level 2 90일, Level 0 24시간 | 회전해도 개별 세션의 절대 수명은 늘리지 않는다. 새 세션은 소유 증명으로 발급한다. 비바인딩 Bearer는 짧게 제한한다. |
| Session Rotation Interval | 세션 토큰 교체 주기 | 24시간 | 탈취 Cookie의 유효 창을 제한한다. 이전 토큰 Grace는 60초이며 재회전·Step-up에 쓰지 않는다. |
| Device Proof Freshness | 디바이스 소유 증명의 유효 기간 | 요청 증명 `iat` 허용 창 ±60초, 장기 연결 재증명 5분 | 요청마다 새 증명을 검증한다. 연결 티켓으로 시작한 연결은 주기 재증명하고, 신뢰 기기 쿠키 스트림은 DB 재검증으로 폐기를 전파한다(ADR-048). Challenge TTL 120초, 단일 사용. 연결 티켓 TTL 30초. |
| Device Trust Lifetime | 등록 디바이스 신뢰의 유효 기간 | Level 1 180일, Level 2 365일 | 자동 연장하지 않는다. 만료 시 해당 디바이스에서 WebAuthn UV로 재신뢰한다. 세션 절대 만료보다 우선한다. |
| User Verification Freshness | 민감 작업을 허용하는 UV 신선도 | 300초 | 기존 `reauth_seconds` 300초를 유지한다. Step-up은 세션 절대 만료를 연장하지 않는다. |

2026-12-31 사용자 승인(#461)으로 확정한 값이다. 코드 밖 설정값으로 두고 변경 시 새 평가부터 적용한다. 허용 범위는 양의 정수와 논리 제약(유휴 ≤ 절대, Grace < 회전 주기, 증명 허용 창 < Challenge TTL 등)만 검증한다.

### 7.2 사용자 활동 분류

| 분류 | 예 | 유휴 연장 | 처리 |
| --- | --- | --- | --- |
| 사용자 활동 | 채팅 메시지 전송, 실제 음성 입력·PTT 상호작용, 사용자가 직접 수행한 설정·UI 변경, 인증된 WebSocket의 실제 사용자 요청 | 예 | 서버가 엔드포인트·메시지 타입으로 판정, 세션 `last_activity_at`을 조건부 갱신(세션·주기당 1회 제한) |
| 비활동 | WebSocket heartbeat·ping/pong, SSE keepalive, 자동 polling, 백그라운드 동기화, 재연결, 서버 내부 작업, 단순 연결 유지, 증명·회전·목록 조회 | 아니오 | `last_activity_at` 변경 없음 |
| 민감 작업 | Step-up 후 수행하는 보안·데이터 작업 | 사용자 활동으로 기록 | UV 신선도 갱신, 토큰 회전, 감사 |

- 활동 판정은 서버가 수행한다. 클라이언트가 보낸 시각·플래그를 신뢰하지 않는다.
- 활동 갱신은 조건부 UPDATE로 처리해 같은 세션의 요청이 잠금 경합을 만들지 않게 한다.
- 유휴 만료는 세션만 만료시키고 디바이스 신뢰는 유지한다. 신뢰 디바이스는 소유 증명으로 세션을 재개한다.

### 7.3 정책 요약

| 수준 | 세션 절대 | 유휴 | 회전 | 증명 신선도 | 디바이스 신뢰 | 무로그인 재발급 | 민감 작업 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Level 0 | 24시간 | 30분 | 해당 없음(로그인 세션) | 요청 증명 없음 | 불가 | 불가 | UV Step-up |
| Level 1 | 30일 | 7일 | 24시간 | 요청 ±60초, 연결 5분 | 180일 | 가능(소유 증명) | UV Step-up |
| Level 2 | 90일 | 14일 | 24시간 | 요청 ±60초, 연결 5분 | 365일 | 가능(소유 증명) | UV Step-up |

- Level 0 제한 세션을 허용한다(2026-12-31 #461). 추가 민감 기능 차단은 두지 않는다.
- Level 2는 검증 가능한 하드웨어 보호 근거가 있을 때만 부여한다. WebCrypto non-extractable 키와 하드웨어 비검증 DBSC는 Level 1이다. Level 2는 이번 범위에서 구현하지 않는다(Level 1이 구현 상한, 2026-12-31 #461).
- 보증 수준이 낮아지는 변경은 자동으로 허용하지 않는다. 사용자에게 상태를 표시하고 정책에 따라 재등록·재인증을 요구한다.

## 8. 디바이스 소유 증명과 보증 수준

### 8.1 기술 비교

| 기술 | 표준화 상태(2026-12 기준) | 장점 | 제약 | PDA 적용 |
| --- | --- | --- | --- | --- |
| DBSC | W3C WebAppSec First Public Working Draft(2025-08-21), Editor's Draft(2026-12-14). 확정 표준 아님. Chrome·Edge Windows/macOS 일부 버전 제공 | 브라우저가 키 생성·짧은 Cookie 갱신·하드웨어 키(가능 시)를 자동 처리. 기존 Cookie 인증과 호환 | 브라우저 지원 제한, Safari·PWA 미지원 가능. 서버가 하드웨어 보호를 검증할 수 없음. 보안 키 없으면 Bearer fallback. 명세 변경 가능 | 기본 경로가 아닌 점진적 보강 어댑터로 검토. 서버가 만료·Step-up·폐기를 계속 강제 |
| WebCrypto PoP | Web Cryptography API Recommendation(2017-01-26), Level 2 Draft Standard(2026-12-21) | 브라우저·PWA 폭넓은 지원. 비추출 키로 개인키 반출 차단. 요청별·Challenge별 서명 구현 가능 | Non-extractable 키는 하드웨어 키보다 약함. OS·브라우저 런타임 장악 시 서명 기능 악용 가능. 재전송·키 회전 프로토콜 직접 구현 필요 | **기본 채택**. Level 1 |
| WebAuthn 재인증 | WebAuthn Level 3 Recommendation(2026-08-25) | 표준 사용자 검증, phishing-resistant, 기존 구현·라이브러리 | 사용자 존재·검증 상호작용이 필요해 조용한 세션 유지에 부적합. 동기화 Passkey는 기기 귀속 증명이 아님 | 민감 작업 Step-up, 디바이스 신뢰 등록·갱신에 사용 |
| 네이티브 하드웨어 키 저장소 | 플랫폼 API(TPM·Secure Enclave·OS Keystore). 전용 클라이언트 구현 필요 | 하드웨어 보호·Attestation 가능 | 현재 웹/PWA 범위에 없음. 플랫폼별 구현·검증 필요 | 전용 클라이언트 도입 시 Level 2 경로. 현재 범위 밖 |
| RFC 9449 DPoP | Proposed Standard(2023-09) | 요청별 Proof-of-Possession 서명 대상·nonce·재전송 설계 참고 | OAuth 2.0 토큰 체계용. 자체 인증에 OAuth 도입 금지 원칙과 구분 필요 | 프로토콜 설계 참고만, OAuth 토큰 도입 안 함 |
| RFC 9700 OAuth 보안 BCP | Best Current Practice(2025-01) | Refresh Token 회전·sender-constrained token의 위험 분석 참고 | OAuth 적용 대상 | 자체 세션에 Refresh Token 미도입 근거로 참고 |

표준이 요구하는 사항과 PDA 자체 결정을 혼동하지 않는다. NIST SP 800-63B-4(2025-07)는 세션 비밀의 지속성을 기본적으로 권장하지 않지만, Proof-of-Possession 기반 디바이스 바인딩 세션 비밀은 지속 가능하며 RPs는 세션 수명 제한을 계속 강제해야 한다고 설명한다. OWASP Session Management Cheat Sheet는 64bit 이상 엔트로피, `__Host-`, Secure·HttpOnly·SameSite, 회전·유휴·절대 만료·로그아웃 시 모든 토큰 폐기를 권장한다. PDA는 이 최소 기준을 넘어 256bit 토큰·요청별 PoP·서버 상태 권위를 유지한다.

### 8.2 요청 증명(PDA Device Proof)

- **형식**: JWS Compact Serialization. 보호 헤더 `{"typ":"pda-device-proof+jwt","alg":"ES256","kid":"<device_key_id>"}`. 페이로드는 아래 필드를 포함한다.

```json
{
  "aud": "https://assistant.example.test",
  "htm": "POST",
  "htu": "https://assistant.example.test/api/v1/example?x=1",
  "iat": 1793000000,
  "jti": "base64url-128bit-random",
  "did": "device-uuid",
  "sid": "session-public-id",
  "ch": "optional-challenge-id"
}
```

- `aud`는 canonical HTTPS origin과 정확히 일치한다. `htu`는 scheme·host 소문자, 기본 포트 제거, path와 query를 포함한 canonical URI이며 fragment는 제외한다. `htm`은 실제 HTTP method와 일치한다.
- `iat`는 서버 시각 기준 허용 창(±60초) 안이어야 한다. `jti`는 128bit 이상 난수이며 5분 동안 재사용을 거부한다.
- `did`는 세션의 Device와 일치하고 `sid`는 세션 공개 ID와 일치한다. `ch`는 Challenge 기반 작업에서만 요구하며 해당 Challenge의 용도·바인딩과 일치해야 한다.
- **적용 범위**: 요청 증명은 Device-bound(Level 1 이상) 세션의 모든 인증된 API 요청에 요구한다(2026-12-31 #461). Level 0 제한 세션은 쿠키 전용으로 예외다.
- 검증 순서: 헤더 1개·형식 → 알고리즘 허용 목록 → 활성 Device Key 조회 → Device 신뢰 상태 → 세션·토큰 유효성 → 세션·Device 일치 → 서명 → `aud`·`htm`·`htu` → `iat` → `jti` 미사용 → `ch`(해당 시) → 정책·Step-up 검사.
- **재전송 방지**: `jti` 해시를 PostgreSQL 재전송 기록 테이블에 유일 삽입으로 기록하고 5분 보존(±60초 허용 창의 2.5배) 후 1분 주기 배치로 정리한다. Redis는 도입하지 않는다. 유일 제약 위반은 재전송으로 거부한다. 저장소를 확인할 수 없으면 거부한다. 재전송 기록 원문은 로그에 남기지 않는다.
- **Challenge 기반 작업**: Device 등록, 키 회전, 만료 세션 재발급, 세션 회전, 연결 티켓 발급은 서버 Challenge에 서명한다. Challenge는 256bit 이상 난수, 용도·Device·Session·동작·origin 바인딩, TTL 120초, 단일 사용이며 소비와 상태 변경을 같은 트랜잭션에서 처리한다.
- **키 회전**: 새 키 등록 요청에 기존 키의 Challenge 서명과 새 키의 Challenge 소유 증명을 함께 포함한다. 서버는 새 키를 활성화하고 이전 키를 짧은 Grace 후 폐기한다. Grace 중 이전 키 서명 요청은 허용하되 재회전은 새 키로만 수행한다.
- **동시 요청**: 각 요청의 `jti`는 독립이며 재전송 기록 삽입은 세션 행 잠금과 무관하다. 세션 회전·재발급·폐기·Device 폐기는 대상 행 잠금 또는 조건부 갱신으로 직렬화한다. 같은 Challenge의 동시 소비는 하나만 성공한다.
- **실패 처리**: 서명·origin·바인딩·만료·재전송 실패는 상세 원인을 노출하지 않는 일반 인증 오류로 응답한다. Device·키 단위 Rate Limit과 보안 감사를 적용한다. 폐기·만료된 Device·키·세션은 즉시 거부한다.
- **장기 연결**: WebSocket·SSE·음성은 HTTP 증명으로 발급한 연결 티켓(256bit, TTL 30초, 단일 사용, Session·Device·origin·용도 바인딩)으로 시작한다. 서버는 연결을 Session·Device에 묶고 5분 주기로 Challenge 기반 재증명을 수행한다. 연결 티켓 원문은 로그·메트릭에 남기지 않는다. 브라우저 WebSocket이 사용자 정의 헤더를 못 보내는 제약 때문에 쿼리·서브프로토콜 등 전달 방식을 구현 시 정하며, 로그에서 값을 제거한다. 2026-12-31 [ADR-048](../../adrs/ADR-048.md): 쿠키로 인증된 등록 신뢰 기기 세션의 스트림 연결은 연결 티켓 없이 신뢰 기기 요청으로 허용하고, 세션이 없거나 복구·폐기된 세션과 폐기·신뢰 만료 기기는 거부한다. 주기 재증명은 연결 티켓으로 시작한 연결에만 요구하고, DB 재검증과 폐기 즉시 통지는 모든 스트림에 유지한다.

### 8.3 보증 수준별 허용 정책

- **Level 0(비바인딩)**: WebCrypto·IndexedDB를 지원하지 않거나 저장소가 초기화된 환경, 신규 디바이스 신뢰 등록 전 세션. 신뢰 디바이스 등록·무로그인 재발급 불가. 짧은 만료(절대 24시간, 유휴 30분)와 Passkey 재로그인. 민감 작업 UV Step-up. 제한 세션을 허용한다(2026-12-31 #461). 추가 민감 기능 차단은 두지 않는다.
- **Level 1(소프트웨어 보호 Device-bound)**: WebCrypto 비추출 키. 신뢰 디바이스 등록·소유 증명 기반 무로그인 재발급·장기 세션 허용. 확정: 절대 30일·유휴 7일·회전 24시간·요청 증명 ±60초·장기 연결 재증명 5분·디바이스 신뢰 180일. 민감 작업 UV Step-up.
- **Level 2(하드웨어 보호 Device-bound)**: 검증 가능한 하드웨어 보호 근거가 있는 키. 확정: 절대 90일·유휴 14일·회전 24시간·요청 증명 ±60초·장기 연결 재증명 5분·디바이스 신뢰 365일. 민감 작업 UV Step-up은 그대로 요구한다. 이번 범위에서 구현하지 않는다(Level 1이 구현 상한, 2026-12-31 #461).
- **금지**: WebCrypto non-extractable 키를 하드웨어 키로 간주하지 않는다. DBSC는 하드웨어 보증을 서버에 노출하지 않으므로 별도 검증 신호가 없으면 Level 2로 분류하지 않는다. WebAuthn Credential의 하드웨어 보안 키 여부를 Device Key 보증으로 전용하지 않는다.
- **Fallback**: 상위 수준 흐름이 하위 수준으로 자동 강등되지 않는다. 미지원·키 손실·저장소 초기화는 사용자에게 상태를 표시하고 재등록·재인증을 요구한다. DBSC 미지원 환경은 기본 WebCrypto PoP 경로를 사용하며, DBSC가 있어도 서버 만료·Step-up·폐기를 유지한다.

### 8.4 DBSC·네이티브 키 채택

- DBSC는 표준화·브라우저 지원 성숙 후 어댑터로 검토한다. DBSC 등록·갱신 헤더와 엔드포인트를 수용할 수 있으나, 기본 인증 경로는 WebCrypto PoP다. DBSC의 짧은 Cookie도 서버 세션 수명·회전·폐기·Step-up 검사를 대체하지 않는다.
- 네이티브 클라이언트의 TPM·Secure Enclave·OS Keystore는 Level 2 경로로 정의한다. 도입 시 플랫폼 Attestation 검증·키 증명 요건을 별도 ADR로 정한다. 현재 웹/PWA 범위에는 구현하지 않는다.
- 표준 라이브러리·알고리즘만 사용한다. 독자 암호 알고리즘을 설계하지 않는다.

### 8.5 참고 자료 (확인일 2026-12-26)

- W3C Web Authentication Level 3, Recommendation 2026-08-25: https://www.w3.org/TR/webauthn-3/ ; Level 2, Recommendation 2021-04-08: https://www.w3.org/TR/webauthn-2/
- FIDO Alliance, Synced Passkey Deployment: Emerging Practices for Consumer Use Cases (2024): https://fidoalliance.org/wp-content/uploads/2024/05/Synced-Passkey-Deployment_-_Emerging-Practices-for-Consumer-Use-Cases_2024-Final.pdf
- OWASP Session Management Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
- OWASP Authentication Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html
- OWASP Passkey Security Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Passkey_Security_Cheat_Sheet.html
- NIST SP 800-63B-4, Digital Identity Guidelines: Authentication and Authenticator Management (final 2025-07): https://pages.nist.gov/800-63-4/sp800-63b.html ; https://csrc.nist.gov/pubs/sp/800/63/b/4/final
- RFC 9700, Best Current Practice for OAuth 2.0 Security (BCP 240, 2025-01): https://www.rfc-editor.org/rfc/rfc9700
- RFC 9449, OAuth 2.0 Demonstrating Proof of Possession (DPoP) (Proposed Standard, 2023-09): https://www.rfc-editor.org/rfc/rfc9449
- W3C Device Bound Session Credentials, First Public Working Draft 2025-08-21: https://www.w3.org/TR/dbsc/ ; Editor's Draft 2026-12-14: https://w3c.github.io/webappsec-dbsc/ ; Chrome 문서(2025-04-15): https://developer.chrome.com/docs/web-platform/device-bound-session-credentials
- W3C Web Cryptography API, Recommendation 2017-01-26: https://www.w3.org/TR/WebCryptoAPI/ ; Level 2 Draft Standard 2026-12-21: https://www.w3.org/TR/webcrypto-2/
- NIST SP 800-63B-4 세션 절: https://pages.nist.gov/800-63-4/sp800-63b/session/

## 9. 민감 작업과 Step-up Authentication

### 9.1 민감 작업 분류

| 분류 | 예 | 기존 요구사항 | 요구사항 |
| --- | --- | --- | --- |
| Credential | Passkey 등록·폐기 (OIDC 연결 변경은 OIDC 범위 제외 — 2026-12-31 #461) | Passkey 등록/삭제, OIDC 연결 변경 | FR-12.24~25, FR-12.75 |
| Device | Device 등록·신뢰 갱신·상태 변경·폐기 | 신규 | FR-12.30~39, FR-12.75 |
| Session | 다른 세션·디바이스 폐기, 전체 세션 폐기 | 세션/등록 기기 폐기 | FR-12.68~69, FR-12.75 |
| Recovery | 복구 코드 생성·재발급 | 복구코드 발행 | FR-12.75, FR-12.87 |
| 정책 | 인증 정책 변경, 인증 비활성화·활성화 | 보안 정책 변경 | FR-12.75, FR-12.78 |
| 외부 비밀 | Provider API Key, MCP Secret·OAuth, 메일 비밀번호, OIDC client secret | 저장 자격 증명 관리 | FR-12.75, FR-12.120 |
| 데이터 내보내기 | 디버그 콘텍스트 내보내기, 기억·설정·개인정보 내보내기 | 민감 데이터 암호화·운영 로그 제한 | FR-12.75 |
| 파괴적 삭제 | 기억·대화 전체 삭제, 캐릭터 경험 삭제, 백업 복원·초기화 | 데이터 삭제·보존 정책 | FR-12.75 |
| 보안 경계 | Origin·네트워크 allowlist, MCP 명령/작업 디렉터리 allowlist, Cloudflare Access 경계 변경 | 외부/내부 경계·SSRF 제한 | FR-12.75 |

- Step-up은 최근 WebAuthn UV를 요구한다. 디바이스 소유 증명·장기 세션·신뢰 디바이스는 UV를 대체하지 않는다.
- Step-up Challenge는 세션·디바이스·대상 동작·origin에 바인딩하고 단일 사용·짧은 TTL을 적용한다. UV 누락·실패·만료·재전송은 거부한다.
- 서버는 민감 작업마다 UV 신선도를 검사한다. 기준을 넘으면 `step_up_required`로 거부하고, 완료 후 세션 토큰·CSRF를 회전한 뒤 대상 동작을 재요청받아 수행한다.
- Step-up은 세션 절대 만료를 연장하지 않는다. UV 검증 시각을 갱신하고 사용자 활동으로 기록한다.
- 인증 비활성화(`disabled`)는 명시적 서버 설정으로만 허용한다. 경고를 표시하고, 비활성 상태에서도 도구 정책·상위 DENY·감사·범위 검증을 유지하며 저장소 장애 시 Fail-closed를 유지한다.
- Step-up은 AI 도구 퍼미션 필터(`ALLOW`/`CONFIRM`/상위 `DENY`)·idempotency·리소스 범위 검증을 대체하거나 우회하지 않는다.

## 10. 저장소와 동시성 모델

### 10.1 현재 구조의 문제

- 단일 `auth_state` JSONB 행을 모든 인증 트랜잭션이 `SELECT ... FOR UPDATE`로 잠근다. 서로 다른 세션·디바이스·탭·WebSocket·SSE·음성 연결이 한 행에서 직렬화된다.
- 인증된 일반 요청마다 `session.seen` 갱신, JSONB 전체 갱신, `session_access` 감사 행 추가가 발생한다. WebSocket·SSE 재검증 루프도 같은 트랜잭션 경로를 반복한다.
- 세션·디바이스별 인덱스·부분 잠금·조건부 갱신이 불가능하다. 폐기 세션을 정리하면 폐기 흔적이 사라져 백업 복원 시 부활할 수 있다.
- 요청 경로의 쓰기가 요청량에 비례해 PostgreSQL MVCC·WAL 부하와 감사 테이블 증가를 만든다.

### 10.2 대안 비교

| 기준 | A 정규화 PostgreSQL | B PostgreSQL + Redis | C Redis 중심 세션 |
| --- | --- | --- | --- |
| 보안성 | 단일 권위, 즉시 폐기 조회 | 캐시 불일치·폐기 지연 통제 필요 | 스냅샷 복원 시 폐기 부활 |
| 일관성 | ACID, 상태·감사 원자성 | 이중 쓰기·무효화 경쟁 | 세션·영속 신뢰 분리 |
| 성능 | 인덱스 조회, 행 단위 갱신 | 읽기 빠름, 쓰기 경로 복잡 | 읽기·TTL 유리 |
| 동시성 | 행 잠금·CAS, 세션 간 비직렬화 | 무효화 경쟁 추가 | 세션별 원자 연산 유리 |
| 장애 복구 | Fail-closed, 원장으로 부활 방지 | Redis 장애 fallback 필요 | Redis 유실·복원 위험 |
| 영속성·감사 | 영속·백업 검증, 감사 원자성 | 캐시·감사 불일치 | 감사 원자성 어려움 |
| 운영·자원 | 기존 PG·Alembic, ARM64 적합 | Redis 추가 부담 | Redis 추가 부담 |
| 결정 | **채택** | 현 단계 기각 | 기각 |

**결정: 대안 A 정규화 PostgreSQL.** Redis는 기존 wakeup·선택적 캐시로만 남기고 인증 권위·필수 캐시로 쓰지 않는다. 상세 근거는 [ADR-036](../../adrs/ADR-036.md)에 둔다.

### 10.3 논리 데이터 모델

| 테이블 | 주요 필드·제약 |
| --- | --- |
| `owner` | id, singleton, display_name, created_at, updated_at |
| `passkey_credential` | id, owner_id, credential_id unique, public_key, aaguid, transports, sign_count, flags, backup_eligible, backup_state, label, created_at, last_used_at, revoked_at, revoked_reason |
| `device` | id, owner_id, name, client_type, assurance_level, trust_state, trust_established_at, trust_expires_at, created_at, last_seen_at, last_proof_at, capabilities, revoked_at, revoked_reason, version |
| `device_key` | id, device_id, key_id unique, public_key_jwk, algorithm, protection, created_at, last_used_at, expires_at, rotated_from_key_id, retired_at, revoked_at, revoked_reason |
| `auth_session` | id(공개), owner_id, device_id nullable, initial_credential_id nullable, auth_method, binding_level, issued_at, last_activity_at, last_proof_at, last_verified_at, absolute_expires_at, revoked_at, revoked_reason, recovery, version |
| `session_token` | id, session_id, token_hash unique, csrf_hash, issued_at, retired_at, grace_expires_at, revoked_at; 세션당 현재 토큰 1개 부분 유니크 |
| `auth_challenge` | id, purpose, challenge_hash unique, state, binding_type, binding_id, session_id nullable, device_id nullable, action_hash nullable, created_at, expires_at, consumed_at |
| `recovery_code` | id, owner_id, generation, salt, digest, created_at, expires_at, used_at, revoked_at |
| `setup_token` | token_hash, expires_at, consumed_at |
| `auth_attempt` | bucket_hash, occurred_at; 실패 시도 Rate Limit용 인덱스 |
| `auth_audit` | 기존 append-only + nullable device_id, credential_id, key_id, assurance_level, reason |
| `auth_revocation` | id bigserial, entity_type, entity_id, revoked_at, reason, actor, trace_id; append-only |
| `auth_meta` | singleton, schema_version, revocation_high_water, restore_guard_at |

- 토큰·Challenge·Setup Token·복구 코드는 해시만 저장한다. 개인키는 서버에 없다.
- 모든 시간은 UTC `timestamptz`로 저장하고 서버·DB 시각으로 판정한다.
- 기존 `auth_state`는 마이그레이션 트랜잭션에서 즉시 삭제한다(호환 기간 보존 없음, 2026-12-31 #461). 기존 `auth_audit` 행은 보존한다.
- OIDC 범위 제외(#4 NOT_PLANNED, 2026-12-31 #461)로 `auth_identity` 테이블은 두지 않는다.

### 10.4 동시성 모델

| 작업 | 잠금·원자성 | 경쟁 결과 |
| --- | --- | --- |
| 세션 검증·요청 증명 | 토큰 해시 인덱스 읽기, `jti` 유일 삽입 | 세션 행 잠금 없음. 재전송 `jti` 거부 |
| 사용자 활동 갱신 | 세션 행 조건부 UPDATE(주기 제한) | 쓰기 빈도 제한, 잠금 대기 최소 |
| Challenge 소비 | 조건부 UPDATE 또는 행 잠금, 상태 변경과 같은 트랜잭션 | 동시 소비 하나만 성공, 나머지 거부 |
| 세션 회전 | 세션 행 잠금 + 토큰 패밀리 | 하나만 성공, 이전 토큰 Grace |
| 만료 세션 재발급 | Device 행 잠금, 신뢰·폐기 재확인 | 폐기·신뢰 만료와 경쟁 시 폐기 우선 |
| 디바이스 폐기 | Device 행 잠금 + 관련 세션·키·Challenge·티켓 폐기 | 동시 재발급이 폐기 상태를 넘지 못함 |
| Credential 폐기 | Credential 행 잠금 + 해당 세션·Challenge 폐기 | 재인증·등록 경쟁 시 폐기 우선 |
| 감사 기록 | 성공 상태 변경과 같은 트랜잭션 | 상태만 커밋되고 감사 누락되지 않음 |
| 연결 티켓 | 단일 사용 조건부 소비 | 동시 연결 하나만 성공 |

- 다중 인스턴스에서 모든 잠금·단일 사용 상태는 PostgreSQL이 공유한다. 인스턴스 메모리를 권위로 쓰지 않는다.
- 장기 연결은 연결 시 Session·Device를 묶고, 주기적 재검증과 (연결 티켓 연결의 경우) 재증명으로 폐기를 전파한다.

### 10.5 요청 경로와 쓰기 증폭

- 요청 경로는 토큰 해시 조회 → 세션·Device·키 검증 → `jti` 재전송 기록 삽입 → 필요 시 제한된 활동 갱신 순으로 처리한다.
- 일반 접근마다 전체 상태 JSONB 재쓰기·접근 감사 행 추가를 하지 않는다.
- 만료 세션·토큰·Challenge·재전송 기록 정리는 배치로 수행하고 폐기 원장·감사는 보존한다.
- 기준 홈랩 환경에서 인증 검증 추가 지연 p95 50ms·p99 100ms 이하, 100ms 이상 잠금 대기 없음을 목표로 측정한다(NFR-15).

## 11. 세션 회전과 폐기 일관성

### 11.1 경쟁 조건과 대응

| 상황 | 위험 | 대응 |
| --- | --- | --- |
| 여러 탭의 동시 요청 | 회전 직후 이전 토큰 요청이 401 | 토큰 패밀리 + 짧은 Grace(60초), 이전 토큰은 인증만 허용 |
| 회전 중 기존 토큰 사용 | Grace 중 재회전·권한 상승 | 이전 토큰으로 회전·Step-up 불가, 새 토큰만 회전 |
| 복수 동시 갱신 요청 | 새 세션·토큰 중복 발급 | Device 행 잠금·조건부 갱신, 하나만 성공 |
| WebSocket 유지 중 회전 | 기존 연결의 세션 참조 불일치 | 연결은 Session 공개 ID 기준, 토큰 교체와 무관하게 유지하되 주기 재검증 |
| 음성 스트리밍 중 회전 | 인증 변경이 스트림에 반영 안 됨 | 스트림 루프에서 세션·폐기 재검증, 폐기 시 5초 이내 중단 |
| 세션 폐기와 회전 동시 | 폐기된 세션 부활 | 세션 행 잠금으로 직렬화, 폐기 상태 우선 |
| Device 폐기와 신규 세션 발급 동시 | 폐기 Device가 새 세션 획득 | Device 행 잠금, 발급 전 신뢰·폐기 재확인 |
| Credential 폐기와 재인증 동시 | 폐기 Credential로 세션 발급 | Credential 행 잠금, 폐기 시 해당 세션·Challenge 폐기 |
| 서버 다중 인스턴스 | 인스턴스 간 상태 불일치 | DB 단일 권위, 행 잠금·조건부 갱신, 연결 재검증 |
| 백업 복원 | 폐기 상태 부활 | 폐기 원장 대조·재적용, 불확실 시 전 세션·Device 무효화 |

### 11.2 회전 규칙

- 회전은 인증된 세션과 유효한 요청 증명(또는 Challenge 기반 증명)을 요구한다.
- 새 토큰·새 CSRF를 생성하고 이전 토큰 행에 `retired_at`·`grace_expires_at`을 기록한다. 이전 토큰은 Grace 동안 같은 세션·Device 인증에만 쓰고 재회전·Step-up에 쓰지 못한다.
- 로그아웃·세션 폐기·Device 폐기·Credential 폐기·전체 폐기는 Grace를 무시하고 패밀리 전체를 즉시 무효화한다.
- Grace 최대 시간은 코드 밖 설정값이며 60초다. 길게 허용할수록 탈취 토큰의 유효 창이 늘어난다.

### 11.3 폐기 전파

- HTTP 요청: 다음 요청에서 DB 검증으로 즉시 거부한다. 캐시된 허용을 두지 않는다.
- 기존 WebSocket·SSE·음성 연결: 폐기 커밋 후 최대 5초 이내 종료한다. 단일 인스턴스는 즉시 통지할 수 있고, 다중 인스턴스는 최대 2초 주기 DB 재검증으로 5초 상한을 보장한다.
- 폐기 후 새 연결·재발급을 거부하고, 진행 중 스트리밍·음성 출력을 중단한다.
- 인증 저장소를 확인할 수 없으면 연결 재검증 실패로 간주해 Fail-closed로 종료한다.

## 12. 장애 및 복구 정책

| 상황 | 인증 동작 | 내부 작업·복구 |
| --- | --- | --- |
| PostgreSQL 장애 | 모든 인증·세션 검증·민감 작업 503 Fail-closed. `disabled`도 예외 아님. 캐시·인메모리 허용 금지 | 브라우저 인증과 내부 작업 장애 범위 분리. 내부 작업은 Owner 내부 주체·기존 권한 유지, 민감 효과는 최신 정책·자격 검증 실패 시 거부. 비상 모드는 ADR-008 |
| Redis 장애 | 영향 없음(권위 아님) | wakeup·캐시 fallback |
| 네트워크 파티션 | 클라이언트 독자 인증 연장 금지. 재연결 시 세션·증명 재검증, 재연결로 유휴 연장 없음 | 오프라인 셸은 인증 대체 안 함 |
| 서버 비정상 종료 | 트랜잭션 원자성으로 부분 상태 없음. 재시작 후 영속 상태 복구. Challenge는 TTL·소비 상태 유지 | 연결 재수립, 진행 중 효과 idempotency |
| 인증 저장소 데이터 유실 | 세션 무효, Fail-closed 시작. 신뢰·키·Credential 유실 범위는 재등록·재인증 없이 신뢰하지 않음 | 백업 복원 또는 운영자 복구 절차 |
| 백업 복원 | 폐기 원장 대조·재적용. 완전성 미증명 시 모든 세션·Device 신뢰 무효화 복구 상태. Credential 유지, Owner는 UV Passkey 로그인·Device 재등록 | 복구 상태 표시·감사, 자동 우회 없음 |
| 서버 시간 변경·Clock Skew | UTC·NTP, 서버 시각 판정. 시계 역행은 만료·활동 연장 금지. 허용 창 초과 인스턴스 간 차이는 증명 거부 | 감사 |
| Device Key 손실 | 해당 세션 무효, 증명 실패. UV 후 키 재등록 또는 새 Device 등록, 기존 키 폐기 | 감사 |
| 브라우저 저장소 삭제 | 미등록 클라이언트로 처리. Passkey 로그인 + 명시적 Device 등록. 기존 Device는 유지 | 감사 |
| Rate Limit 저장소 장애 | 인증 명령·복구·Step-up Fail-closed | 감사 실패 로그(비밀 제외) |

- 백업 복원 보호: `auth_revocation` append-only 원장과 `auth_meta.revocation_high_water`를 백업 매니페스트와 대조한다. 복원된 원장 순번이 알려진 최신 값보다 낮거나 대조할 수 없으면 `restore_guard` 상태로 진입해 모든 세션·Device 신뢰를 무효화한다. Credential은 유지하되 Owner는 최근 UV Passkey 인증과 Device 재등록을 거쳐야 한다.
- 복구 상태에서도 인증을 우회하거나 새 Setup Token으로 소유자를 재생성하지 않는다. 운영자 복구·백업 절차와 감사로 제한한다.
- 기존 감사 기록과 폐기 원장은 복원·마이그레이션 후에도 보존한다.

## 13. 위협 모델

STRIDE 기준으로 정리한다. 특정 기술이 모든 공격을 방어한다고 가정하지 않으며 잔존 위험을 명시한다.

| ID | STRIDE | 위협 | 전제조건 | 영향 | 대응 통제 | 잔존 위험 | 검증 방법 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T1 | Spoofing | 세션 Cookie 탈취 | 악성코드·브라우저 프로필 접근·네트워크 탈취 | 세션 사칭 | 요청별 Device Proof, HttpOnly·Secure·SameSite, 회전, 폐기, Step-up, TLS | 탈취 시점에 같은 기기 런타임을 장악했거나 확장이 활성 세션을 조작하면 요청 증명 키 사용 가능 | 쿠키만으로 API·WS·음성 거부 테스트 |
| T2 | Spoofing | 세션 고정 | 공격자가 세션 ID를 심거나 재사용 | 세션 탈취 | 서버 생성 256bit 토큰, 클라이언트 세션 ID 불수용, 인증·Step-up·회전 시 토큰 교체 | 없음(설계상) | 고정 ID·재사용 토큰 거부 테스트 |
| T3 | Spoofing | 세션·증명 재전송 | 캡처한 요청·증명 재사용 | 사칭·중복 동작 | `iat` 허용 창, `jti` 단일 사용 재전송 기록, Challenge 단일 사용, TLS, 회전 | 허용 창 내 동일 GET 재전송 가능하나 TLS 탈취 전제 필요 | `jti` 재사용·만료 `iat`·재사용 Challenge 거부 |
| T4 | Tampering | CSRF | 사용자가 악성 사이트 방문 | 상태 변경 요청 위조 | Origin·Host·`Sec-Fetch-Site` 검증, 세션·토큰에 묶인 CSRF, SameSite=Strict, WebAuthn origin | XSS가 있으면 CSRF 토큰 읽기 가능하나 XSS는 별도 통제 | 교차 출처·CSRF 누락 거부 |
| T5 | Tampering | XSS | 앱 또는 위젯·마크다운 취약점 | 세션 내 동작·데이터 유출 | CSP·sanitize·HttpOnly Cookie·토큰 localStorage 금지·비추출 키·Step-up | XSS가 페이지 컨텍스트에서 실행되면 키로 요청 서명 가능. 민감 작업은 UV로 제한 | XSS 주입 테스트, 키 추출 불가·Step-up 확인 |
| T6 | Spoofing/Info | Device Key 탈취·오용 | Level 1 소프트웨어 키 복사, OS·브라우저 장악, Level 2 키 오용 | 디바이스 사칭·재발급 | 비추출 키, Level 2 하드웨어 보호, 신뢰 만료, 폐기, 요청 증명, Rate Limit, 감사 | Level 1 키는 OS·브라우저 수준 장악 시 서명 기능 악용 가능. Level 2도 기기 내 오용은 가능 | 키 추출 불가·보증 수준 정책·폐기 후 거부 테스트 |
| T7 | Elevation/Tampering | 클라이언트 런타임 장악 | 악성코드·디버거·브라우저 확장·자동화 | 활성 세션 조작 | 서버 측 정책·Step-up UV·짧은 세션·회전·폐기·감사 | 활성 세션 동안 로컬 공격자는 사용자 대신 동작할 수 있다. DBSC도 동일 한계를 명시 | Step-up 없는 민감 작업 거부·감사 확인 |
| T8 | Spoofing | 디바이스 분실 | 기기 물리 획득 | 서비스 접근 | Device 폐기, 신뢰 만료, Step-up, 연결 종료, 감사 | 폐기 전까지 기기 소지자가 접근 가능 | 분실 Device 폐기 후 세션·재발급 거부·연결 5초 종료 |
| T9 | Spoofing | 악성 브라우저 확장 | 확장 권한 부여 | 활성 세션 조작·데이터 열람 | 최소 권한 안내, CSP, HttpOnly, Step-up, 요청 증명 | 페이지 컨텍스트 접근 확장은 활성 세션을 사용할 수 있다. 확장 신뢰는 사용자 책임 | Step-up·민감 작업 통제 테스트, 잔존 위험 문서화 |
| T10 | Spoofing | 동기화 Passkey 오용 | Passkey 제공자 계정 탈취·동기화 기기 접근 | 로그인·신규 디바이스 등록 시도 | Credential과 Device 신뢰 분리, BE/BS 표시, 신규 디바이스 명시적 등록·UV, Device 목록·폐기·감사 | 탈취자가 UV까지 수행하면 새 디바이스를 등록할 수 있다. Device 검토·알림·복구로 완화 | 신규 디바이스 로그인만으로 신뢰되지 않음·등록 시 UV·감사 |
| T11 | Information | 인증 저장소 유출 | DB 덤프·백업 유출 | 자격 정보·메타데이터 노출 | 토큰·Challenge·복구 코드 해시 저장, 개인키 부재, 암호화·최소 권한, 감사 | Owner·디바이스·Credential 메타데이터 노출, 오프라인 추측은 엔트로피로 제한 | DB 덤프로 인증 불가·원문 비밀 부재 검사 |
| T12 | Elevation | 서버 측 권한 상승 | 앱·API 취약점 | Owner 권한 탈취 | 서버 측 정책·내부 주체 분리·입력 검증·Step-up·감사·테스트 | 구현 취약점은 코드 검토·침투 테스트로 완화 | 권한·인수 변조·내부 주체 분리 테스트 |
| T13 | Tampering | 세션 갱신·회전 경쟁 | 동시 탭·인스턴스·폐기 요청 | 중복 세션·폐기 부활 | 행 잠금·조건부 갱신·토큰 패밀리·폐기 우선·Grace 제한 | 없음(직렬화로 보장) | 동시 회전·재발급·폐기·다중 인스턴스 테스트 |
| T14 | Elevation | 인증 폐기 우회 | 캐시·오래된 연결·재발급 | 폐기 후 접근 | DB 권위, 캐시 허용 없음, 연결 5초 재검증, 연결 티켓 단일 사용, 폐기 원장 | 폐기 커밋 전 이미 진행 중인 요청은 완료될 수 있다(요청 수명 한계) | 폐기 후 HTTP 즉시·연결 5초 내 거부 |
| T15 | Spoofing | 복구 코드 탈취 | 복구 코드 유출 | 계정 복구 탈취 | 192bit 이상 난수, salted hash, 일회성·TTL·Rate Limit, 복구 시 전체 세션·Device·나머지 코드 폐기, 제한 복구 세션, 새 Credential UV | 복구 코드는 강력한 복구 자격 증명이다. 탈취 시 탈취자가 새 Credential을 등록할 수 있다 | 코드 재사용·만료·시도 제한·복구 후 전체 폐기·제한 세션 테스트 |
| T16 | Tampering | 감사 기록 변조 | 앱 권한 오용·DB 접근 | 추적성 상실 | append-only 권한, 상태 변경과 같은 트랜잭션, 비밀 제외, 무결성 점검·백업 | DB 관리자·소유자 권한 장악 시 변조 가능 | UPDATE·DELETE 권한 거부·감사 연속성 테스트 |
| T17 | Spoofing/DoS | 저장소 장애를 이용한 인증 우회 | PG 장애·Rate Limit 저장소 장애 | 인증 우회 또는 서비스 거부 | Fail-closed, `disabled`도 저장소 필요, 캐시·메모리 허용 없음, 비상 모드 규칙 | 가용성 저하(의도된 Fail-closed) | PG·Rate Limit 장애 시 503·거부 테스트 |
| T18 | Tampering | 백업 복원 부활 | 이전 백업 복원 | 폐기 세션·Device·Credential 재사용 | 폐기 원장·soft revoke·복원 대조·restore guard·전체 무효화 | 원장 완전성을 증명 못 하면 전 세션·Device 무효화(사용자 재인증 필요) | 이전 백업 복원 후 폐기 상태 부활 방지 테스트 |
| T19 | Spoofing | Challenge 재전송·교차 사용 | Challenge 탈취·용도 혼동 | 인증·등록 우회 | 용도·세션·Device·동작·origin 바인딩, TTL, 원자적 단일 사용 | 없음(설계상) | 다른 용도·세션·origin·만료·재사용 거부 |
| T20 | Information | 토큰·비밀 로그 누출 | 로그·오류·URL·메트릭 | 세션·키·코드 노출 | 원문 토큰 저장·로그 금지, Cookie 전달, 연결 티켓 로그 제거, 비밀 제거 | 운영 로그·프록시 설정 오류 시 노출 가능 | 로그·응답 스캔, URL 토큰 부재 검사 |
| T21 | DoS | 인증 시도 폭주 | 대량 로그인·복구·증명 실패 | 자원 고갈·계정 잠금 | Rate Limit(실패만 기록), Challenge 상한, Rate Limit 저장소 Fail-closed | 분산 공격으로 정상 로그인 지연 가능 | 부하·Rate Limit 테스트 |
| T22 | Spoofing | Clock Skew | 서버·인스턴스 시계 불일치·역행 | 증명 오수락·만료 연장 | UTC·NTP, 서버 시각 판정, 허용 창, 역행 시 연장 금지, 초과 시 거부 | NTP 장애 시 일시적 인증 거부 가능 | 시계 조작·다중 인스턴스 시차 테스트 |
| T23 | Spoofing | OIDC 토큰 혼동 | 잘못된 IdP·토큰·계정 연결 | 계정 탈취 | PKCE S256·state·nonce·issuer/aud/exp 검증, issuer+subject 매핑, 이메일 연결 금지, 서버 측 토큰 | IdP 자체 침해·동기화 Passkey 제공자 침해는 통제 범위 밖 | 합성 IdP 위조·재전송·미연결 거부 테스트 |

## 14. 보안 통제 매트릭스

| 통제 | 내용 | 대응 위협 | 요구사항 |
| --- | --- | --- | --- |
| C1 | CSPRNG 256bit 이상 Opaque Session 토큰, 서버 측 해시 저장 | T1, T2, T11 | FR-12.56~57 |
| C2 | `__Host-` Cookie Prefix, Secure, HttpOnly, SameSite=Strict, Path=/ | T1, T4, T5 | FR-12.57 |
| C3 | Origin·Host·`Sec-Fetch-Site` 검증, CSRF 토큰, WS/SSE/음성 Origin | T4, T19 | FR-12.58 |
| C4 | WebAuthn Challenge 단일 사용·origin·RP ID 검증, UP/UV 정책 | T2, T10, T19 | FR-12.22~23 |
| C5 | 요청별 Device Proof(ES256), `aud`·`htm`·`htu`·`iat`·`jti`·`did`·`sid` 검증 | T1, T3, T6, T13 | FR-12.40~42 |
| C6 | Challenge 기반 증명, 256bit 난수·바인딩·TTL·원자적 단일 사용 | T3, T13, T19 | FR-12.43, FR-12.46 |
| C7 | `jti` 재전송 기록, 저장소 장애 시 거부 | T3 | FR-12.44 |
| C8 | 디바이스 신뢰 명시적 등록·UV·신뢰 수명·재신뢰 | T8, T10 | FR-12.30~33 |
| C9 | Device Key 회전·폐기·보호 수준 구분 | T6, T8 | FR-12.33, FR-12.45 |
| C10 | 보증 수준별 정책, Level 2 하드웨어 근거 요구, 암묵적 fallback 금지 | T6, T7 | FR-12.49~55 |
| C11 | 세션 회전·토큰 패밀리·제한 Grace·폐기 우선 | T1, T13, T14 | FR-12.59~60, FR-12.70 |
| C12 | 실제 사용자 활동만 유휴 연장, 서버 판정·쓰기 제한 | T1, T14 | FR-12.63~65 |
| C13 | 세션·Device·Credential·전체 폐기와 5초 전파 상한 | T8, T14 | FR-12.68~70 |
| C14 | 민감 작업 UV Step-up, 동작 바인딩·신선도·토큰 회전 | T5, T7, T9 | FR-12.75~81 |
| C15 | 복구 코드 엔트로피·해시·일회성·TTL·Rate Limit·복구 시 전체 폐기 | T15 | FR-12.82~89 |
| C16 | 제한 복구 세션(새 Credential·Device 등록 외 불가) | T15 | FR-12.84~85 |
| C17 | Append-only 감사, 상태 변경과 동일 트랜잭션, 비밀 제외 | T16, T20 | FR-12.90~94 |
| C18 | Fail-closed, `disabled`도 저장소 필요, Redis 비권위 | T17 | FR-12.95~103 |
| C19 | 정규화 저장소·행 잠금·조건부 갱신·단일 사용 Challenge | T13, T14 | FR-12.104~111 |
| C20 | 폐기 원장·soft revoke·백업 복원 대조·restore guard | T18 | FR-12.70, FR-12.100~103 |
| C21 | 연결 티켓 단일 사용·TTL·로그 제거, 신뢰 기기 쿠키 스트림 허용(ADR-048), 장기 연결 재검증·재증명 | T1, T14, T20 | FR-12.48, FR-12.69 |
| C22 | OIDC RP PKCE·state·nonce·issuer/subject, 서버 측 토큰 (OIDC 범위 제외 — 2026-12-31 #461) | T23 | FR-12.128~131 |
| C23 | 비밀 write-only, 토큰·키 localStorage 금지, Service Worker 캐시 제한 | T5, T20 | FR-12.112~120 |
| C24 | 서버 시각 권위·NTP·허용 창·역행 보호 | T22 | FR-12.101 |
| C25 | 마이그레이션 검증·원자성·롤백·감사 연속성 | T18 | FR-12.121~128 |

## 15. API 계약 변경안

정확한 OpenAPI 스키마는 구현 단계에서 확정한다. 기존 `/api/v1/auth/{action}` 경로와 Cookie 이름을 호환 범위에서 유지하고 다음 계약을 추가·확장한다.

| 경로·동작 | 목적 | 인증·Step-up | 변경 요약 |
| --- | --- | --- | --- |
| `GET /api/v1/auth/status` | 인증·초기 설정·복구·디바이스 상태 | 공개(최소) | 기존 필드 유지, 인증 시 `device_trusted`·`assurance_level`·`step_up_required`·`device_key_state` 추가. 비밀값 없음 |
| `POST /api/v1/auth/setup-options`, `complete` | 최초 소유자·Credential 등록 | Setup Token | 기존 흐름 유지. 등록 후 Level 0 세션 |
| `POST /api/v1/auth/login-options`, `complete` | Passkey 로그인 | 없음 | UP-only 유지, Level 0 세션. 신뢰 디바이스 등록은 별도 |
| `POST /api/v1/auth/reauth-options`, `complete` | Step-up UV | 세션 + Device Proof + CSRF | Challenge를 대상 동작·세션·디바이스·origin에 바인딩, 성공 시 토큰·CSRF 회전 |
| `POST /api/v1/auth/device-register-options`, `device-register` | 신규 디바이스 신뢰 등록 | 세션 + 최근 UV + Device Key 소유 증명 | Challenge 발급·소비, Device(pending→trusted)+Key 생성, 새 Device-bound 세션 발급·기존 세션 폐기 |
| `POST /api/v1/auth/device-proof-options`, `device-proof/complete` | 만료 세션 재발급·세션 회전·키 회전 | Device ID/세션 + Device Proof | Challenge 단일 사용, 재발급은 Device 신뢰·키 활성 확인, 새 세션 발급 |
| `POST /api/v1/auth/device-key/rotate-options`, `device-key/rotate` | Device Key 회전 | 세션 + 기존 키 증명(+ 필요 시 UV) | 새 키 소유 증명, 이전 키 Grace 후 폐기 |
| `GET /api/v1/auth/devices`, `POST /api/v1/auth/device-rename` | 디바이스 목록·이름 변경 | 세션 + Device Proof | 이름·종류·신뢰·보증·최근 사용·키 상태. 토큰·키 원문 없음 |
| `POST /api/v1/auth/revoke-device` | 디바이스 폐기 | 세션 + 최근 UV Step-up | Device·키·세션·Challenge·티켓 폐기, 감사 |
| `GET /api/v1/auth/sessions` | 세션 목록 | 세션 + Device Proof | 기존 필드 + 디바이스·보증·활동·검증 시각 |
| `POST /api/v1/auth/revoke-session`, `revoke-all`, `logout` | 세션 폐기 | 세션(+ 민감 폐기는 UV) | 토큰 패밀리 전체 폐기, 연결 종료 |
| `GET /api/v1/auth/credentials` | Passkey 목록 | 세션 + Device Proof | 레이블·종류(BE/BS)·등록·최근 사용. 원본 Credential ID 비노출 |
| `POST /api/v1/auth/register-options`, `complete` | Passkey 추가 | 세션 + 최근 UV | 기존 흐름 유지, 감사 |
| `POST /api/v1/auth/revoke-credential` | Passkey 폐기 | 세션 + 최근 UV | 마지막 활성 Credential 보호, 해당 세션·Challenge 폐기 |
| `POST /api/v1/auth/recovery-codes` | 복구 코드 생성·재발급 | 세션 + 최근 UV | 코드는 응답에서 한 번만, 해시 저장 |
| `POST /api/v1/auth/recover` | 복구 코드 사용 | 복구 코드 + Rate Limit | 전체 세션·Device·키·Challenge·나머지 코드 폐기, 제한 복구 세션 |
| `POST /api/v1/auth/rotate` | 세션 토큰 회전 | 세션 + Device Proof | 새 토큰·CSRF, 이전 토큰 Grace, 절대 만료 유지 |
| `POST /api/v1/auth/connection-ticket` | WS·SSE·음성 연결 티켓 | 세션 + Device Proof | 256bit, TTL 30초, 단일 사용, Session·Device·origin·용도 바인딩. 2026-12-31 ADR-048로 신뢰 기기 쿠키 스트림은 티켓 없이 허용하고 티켓은 제시 시 검증한다 |

- 인증된 API 요청은 `X-PDA-Device-Proof` 헤더에 JWS를 포함한다(Device-bound 세션; Level 0 제한 세션은 쿠키 전용 예외 — 2026-12-31 #461). 요청 증명이 없거나 실패하면 401이며 상세 원인을 노출하지 않는다.
- 상태 코드·오류 코드는 `step_up_required`, `device_proof_required`, `device_revoked`, `device_trust_expired`, `session_expired`, `session_revoked`, `auth_unavailable` 등 클라이언트가 구분 가능한 안정된 코드를 사용한다.
- 응답·오류에 토큰·키·복구 코드 원문(복구 코드 생성 응답 제외)을 포함하지 않는다.

## 16. Cookie 및 클라이언트 저장소 정책

| 항목 | 저장 위치 | 속성·보호 | 규칙 |
| --- | --- | --- | --- |
| 세션 토큰 | `__Host-pda-session` Cookie | Secure, HttpOnly, SameSite=Strict, Path=/, Max-Age ≤ 남은 세션 수명 | JavaScript 접근 불가. URL·localStorage·Service Worker 캐시·로그 저장 금지 |
| CSRF 토큰 | `__Host-pda-csrf` Cookie | Secure, SameSite=Strict, Path=/, HttpOnly 아님 | 상태 변경 요청 헤더 `X-CSRF-Token`으로 전송. 세션 토큰 행과 짝지어 회전 |
| Ceremony 흐름 | `__Host-pda-ceremony` Cookie | Secure, HttpOnly, SameSite=Strict, 짧은 TTL | WebAuthn·Challenge 흐름 바인딩 |
| Device 개인키 | IndexedDB 또는 플랫폼 키 저장소 | 비추출 CryptoKey, origin 격리 | JavaScript·서버·로그 반출 금지. 하드웨어 보호는 별도 보증 수준 |
| Device ID·Key ID·공개키 | IndexedDB/localStorage 가능 | 비밀 아님 | 신뢰 근거로 단독 사용 불가. 서버의 Device·Key 레코드와 함께 검증 |
| UI 환경설정 | localStorage | 기존 기기별 설정 | 비밀·토큰·복구 코드 저장 금지 |
| Service Worker 캐시 | Cache Storage | 정적 자산만 | 인증·민감 API 응답 캐시 금지(`no-store`) |
| 연결 티켓 | 메모리 | 짧은 TTL·단일 사용 | 로그·메트릭·영속 저장 금지 |
| OIDC 토큰 | 서버 측 | 서버 교환·검증 후 폐기 또는 암호화 보관 | 브라우저·로그 노출 금지 (OIDC 범위 제외 — 2026-12-31 #461) |
| 복구 코드 | 사용자 오프라인 보관 | 서버에는 salted hash만 | 생성 응답에서 한 번 표시, 브라우저 저장 금지 |
| 외부 서비스 비밀 | 서버 비밀 저장소 | write-only·암호화·비밀 참조 | 화면·응답·로그 재표시 금지, 관리 시 Step-up |

- PWA·브라우저 재시작 시 Cookie와 IndexedDB 키가 유지된다. 사이트 데이터 삭제·시크릿 모드 종료·프로필 변경은 키를 제거하므로 미등록 클라이언트로 처리한다.
- 다중 탭은 같은 origin 저장소의 Cookie·CryptoKey를 공유한다. 회전 응답은 브라우저 Cookie 저장소를 갱신하고, 진행 중 요청은 Grace로 처리한다.
- Service Worker는 오프라인 셸만 제공하며 인증 상태를 캐시하지 않는다.

## 17. 마이그레이션 계획

### 17.1 데이터 매핑

| 기존 데이터(`auth_state` JSONB) | 신규 저장소 | 처리 |
| --- | --- | --- |
| `owner_id` | `owner.id` | 보존 |
| `pending_owner_id` | 신규 등록 전 임시 값 | 소유자 등록 전에만 사용, 등록 후 폐기 |
| `setup_hash`, `setup_expires` | `setup_token` | 해시·만료 보존, 소비 상태 반영 |
| `credentials` | `passkey_credential` | Credential ID·공개키 데이터·counter·flags·label·revoked 보존. BE/BS는 flags에서 확인 가능한 경우만 채우고 불명은 null |
| `sessions` | 없음 | 신뢰 디바이스로 승격하지 않고 전부 안전 폐기 |
| `challenges` | 없음 | TTL 짧음, 전부 폐기 |
| `recovery` | `recovery_code` | 유효(미사용·미만료) 항목만 salt·digest·만료 보존 |
| `attempts` | `auth_attempt` | 초기화(보안상 허용) |
| `auth_audit` 기존 행 | `auth_audit` | 보존, nullable 컬럼만 추가 |
| 신규 `device`, `device_key`, `session_token`, `auth_revocation`, `auth_meta` | 신규 | 빈 상태로 생성. 기존 세션·Credential을 Device로 추정하지 않음 |

### 17.2 절차

1. **사전 점검**: DB 백업, 현재 `auth_state` schema_version·행 무결성, 감사 행 수·최대 시각, 기존 Setup Token·복구 코드 유효성 확인. 인증 쓰기를 중지할 유지보수 창을 확보한다.
2. **전방향 Alembic 마이그레이션**: 정규화 테이블·인덱스·제약 생성, 기존 JSONB에서 Owner·Credential·유효 복구 코드·Setup Token 이관, 감사 nullable 컬럼 확장, 이관 검증 성공 후 같은 트랜잭션에서 `auth_state` 삭제. 전체 이관은 단일 트랜잭션으로 수행한다.
3. **무결성 검증**: Owner ID, Credential 수·ID·공개키 데이터·counter·flags·label·폐기 상태, 복구 코드 해시·만료, Setup Token 해시·만료, 감사 행 수·연속성을 대조한다. 원문 토큰·개인키가 이관·로그에 없는지 검사한다.
4. **세션 폐기 확인**: 이관된 세션 0건, Challenge 0건, 기존 Cookie 무효 확인. 클라이언트는 첫 요청에서 401을 받고 기존 Passkey로 로그인한다.
5. **서버 기동**: 새 인증 저장소로 기동. `auth_state`는 이관 트랜잭션에서 이미 삭제되었다. 첫 로그인 후 명시적 디바이스 등록을 안내한다.
6. **사후 검증·감사**: 마이그레이션 이벤트, 검증 결과, 폐기한 세션 수를 감사한다. 신규 세션·Device 등록·Step-up·복구 흐름을 실제 저장소로 검증한다.

### 17.3 실패·롤백

- 마이그레이션 트랜잭션 실패·검증 실패 시 전체 롤백하고 기존 스키마·`auth_state`를 보존한다. 서버는 Fail-closed로 기동을 중단하고 원인을 보고한다.
- 롤백은 마이그레이션 전 DB 백업 복원으로만 가능하다(2026-12-31 #461 결정: 인플레이스 다운그레이드 없음). 복원 후에는 모든 세션 폐기·재인증이 필요하며, 이중 권위·암묵적 다운그레이드를 허용하지 않는다.
- 기존 `auth_state`는 호환 기간 없이 마이그레이션 트랜잭션에서 삭제한다(2026-12-31 #461).
- 기존 Passkey 재등록은 요구하지 않는다. 기존 세션은 신뢰 디바이스로 승격하지 않는다.

## 18. 요구사항 추적성

### 18.1 사용자 요구사항 → 요구사항 ID → ADR → 상세 설계 → 검증

| 사용자 요구사항(2026-12-26 지시) | 요구사항 ID | ADR | 상세 설계 절 | 검증 시나리오 |
| --- | --- | --- | --- | --- |
| §3 핵심 원칙 1~12 | FR-12.1~12 | ADR-035, ADR-037 | 4, 8, 9 | V1~V30 |
| §4 도메인 모델(Owner·Credential·Device·Device Key·Session·Challenge·Recovery) | FR-12.13~21 | ADR-035, ADR-037 | 5 | V3~V5, V20~V22 |
| §5 생명주기 22개 시나리오 | FR-12.22~89, FR-12.95~103 | ADR-035 | 6, 7, 11, 12 | V1~V22 |
| §6 지속적 로그인·상시 운용·시간축·활동 | FR-12.6~8, FR-12.56~74 | ADR-035 | 7, 11 | V4~V12 |
| §7 디바이스 소유 증명·보증 수준·DBSC/WebCrypto/WebAuthn/네이티브 | FR-12.30~55 | ADR-037 | 8 | V3~V5, V13~V16, V26 |
| §8 민감 작업·Step-up | FR-12.75~81 | ADR-035 | 9 | V13, V14 |
| §9 저장소·동시성 대안 A/B/C·정규화 | FR-12.104~111 | ADR-036 | 10 | V17~V19, V27, V29 |
| §10 회전·폐기 일관성·Grace·전파 상한 | FR-12.59~60, FR-12.68~70, FR-12.105~108 | ADR-035, ADR-036 | 11 | V9~V12, V17~V19 |
| §11 장애·복구·백업 복원·시계 | FR-12.95~103 | ADR-035, ADR-036, ADR-008 | 12 | V21~V24, V28 |
| §12 위협 모델(STRIDE) | FR-12.9~10, FR-12.40~47, FR-12.90~94 | ADR-035, ADR-037 | 13, 14 | V13~V28 |
| §13 기존 보안 통제 유지 | FR-12.10, FR-12.56~58, FR-12.75~81, FR-12.90~94 | ADR-035 | 14, 16 | V9~V16, V27 |
| §14 마이그레이션 | FR-12.121~128 | ADR-035, ADR-036 | 17 | V29, V30 |
| §15~17 문서·추적성·금지 사항 | FR-12.3, FR-12.9, FR-12.129~131 | ADR-035, ADR-036, ADR-037 | 18, 20, 21, 22 | 문서 검증 |

### 18.2 기존 FR-12/26/27 요구사항 보존 대응

기존 문장은 삭제·축약하지 않고 파일 상단에 그대로 유지한다. 새 하위 요구사항은 세분화이며 대체가 아니다.

| 기존 위치 | 보존·세분화 요구사항 | 처리 |
| --- | --- | --- |
| 단일 사용자·내부/외부 경로·Cloudflare Access | FR-12.1, FR-12.2, FR-12.129~131 | 유지·세분화 |
| 자체 인증 enforce·명시적 disabled·상위 DENY·감사 유지 | FR-12.78, FR-12.95~103, FR-12.131 | 유지·세분화 |
| WebAuthn/Passkey·OIDC RP·PKCE·state/nonce·JWKS·계정 연결 | FR-12.2, FR-12.22~23, FR-12.28, FR-12.128~131 | 유지·세분화(OIDC 부분은 2026-12-31 #461로 범위 제외) |
| 복구 코드·세션/기기 조회·폐기·Cookie·CSRF·WS origin | FR-12.56~74, FR-12.82~89, FR-12.129~131 | 유지·확장 |
| Setup Token·마법사 비활성화·암호화·로그 제한·API Key 브라우저 금지 | FR-12.1, FR-12.75~81, FR-12.90~94, FR-12.120, FR-12.129~131 | 유지·세분화 |
| 인증 경계 검증(설정 토큰·세션 만료/회전/철회·재인증) | FR-12.22~25, FR-12.56~74, FR-12.75~81 | 유지·확장 |
| 인증 경계 검증(OIDC 검증·미연결 거부·IdP 장애) | FR-12.28, FR-12.89, FR-12.128~131 | 유지(OIDC 부분은 2026-12-31 #461로 범위 제외) |
| 인증 경계 검증(프록시·헤더·경로 분리) | FR-12.58, FR-12.129~131 | 유지 |

## 19. 구현 결정 (Implementation Decisions)

- **모듈 경계**: 인증 API 경계, 인증 서비스(세션·디바이스·Challenge·Step-up·복구 정책), Device Proof 검증기, 연결 티켓·장기 연결 관리, 활동 분류기, 감사·폐기 원장 기록기, 정규화 저장소 저장소 계층으로 분리한다.
- **인터페이스 계약**: 기존 인증 HTTP/WS 경계와 `AuthStore` 저장소 프로토콜을 확장한다. 새 저장소는 세션·토큰·디바이스·키·Challenge·복구·폐기 원장 연산을 개별 메서드로 제공하고 전체 상태 집계 객체를 노출하지 않는다.
- **저장소**: [ADR-036](../../adrs/ADR-036.md)의 정규화 PostgreSQL. SQLAlchemy 2.x asyncio·Alembic·raw SQL 금지([ADR-023](../../adrs/ADR-023.md)). Redis 비권위.
- **인증 수단**: WebAuthn/Passkey 기본(OIDC RP 요구사항은 #4 NOT_PLANNED로 범위 제외 — 2026-12-31 #461). 자체 JWT Access/Refresh Token 금지.
- **디바이스 증명**: [ADR-037](../../adrs/ADR-037.md)의 요청별 JWS ES256 증명, Challenge 기반 등록·재발급·회전·연결 티켓, `jti` 재전송 기록, 키 회전.
- **세션**: 토큰 패밀리(현재+Grace), 회전·절대·유휴·신뢰 만료 분리, 실제 사용자 활동만 유휴 연장, 활동 갱신 주기 제한.
- **Step-up**: 민감 작업 목록·UV 신선도·동작 바인딩 Challenge·토큰 회전. 디바이스 증명은 UV 대체 불가.
- **복구**: 복구 시 전체 세션·Device·키·Challenge·나머지 코드 폐기, 제한 복구 세션, 새 Credential UV.
- **실패·복원**: Fail-closed, 폐기 원장·restore guard, 연결 5초 전파, 시각 권위.
- **마이그레이션**: Owner·Credential·복구 코드·Setup Token 보존, 기존 세션 폐기, JSONB 단일 트랜잭션 이관·검증·롤백.
- **클라이언트**: 비추출 Device Key, 요청 증명 서명, 연결 티켓, 저장소 정책, PWA Service Worker 제한.
- **설정**: 시간축·Grace·TTL·Rate Limit은 코드 밖 설정값. 기본값·범위는 ADR에서 확정.

## 20. 테스트 및 검증 계획 (Testing Decisions)

### 20.1 좋은 테스트의 기준

- 외부 동작(HTTP·WebSocket·SSE·음성 연결·API 응답·Cookie·저장 결과)만 검증하고 내부 구현 세부·사설 함수 호출 순서에 결합하지 않는다.
- 시간 의존 로직은 제어 가능한 시계로 검증하되 실제 PostgreSQL 계약 테스트와 마이그레이션 테스트를 함께 둔다.
- 테스트 더블은 단위 테스트 내부에서만 쓰고, 브라우저·개발 서버 검증에는 실제 서버·실제 인증 경로를 쓴다. 테스트용 로그인·메모리 인증 서버로 브라우저 검증을 대체하지 않는다.
- 보안 실패는 거부 결과뿐 아니라 감사 기록·부작용 없음·다른 세션에 미치는 영향을 확인한다.

### 20.2 이음새

- **주 이음새(기존 선호)**: `install_auth(app, settings, store)`로 조립한 인증 HTTP/WS 경계와 `AuthStore` 저장소 프로토콜. 합성 브라우저 클라이언트(WebAuthn 인증기 + WebCrypto Device Key)가 HTTP·WebSocket·SSE·음성 경로를 호출하고 응답·Cookie·감사를 검증한다.
- **저장소 계약 이음새**: 같은 동작 테스트를 메모리 저장소와 실제 PostgreSQL 저장소에서 실행한다. 동시성·잠금·마이그레이션·복원 테스트는 실제 PostgreSQL에서만 수행한다.
- **최소 내부 이음새**: 시간 의존 테스트를 위한 주입 가능한 시계. 그 외 새 이음새를 늘리지 않는다.
- 이 이음새 구성(인증 경계 + 저장소 프로토콜 + 시계)은 2026-12-31 #461 결정으로 채택되었다.

### 20.3 대상 모듈과 기존 선례

- 인증 HTTP/WS API·Step-up·복구·디바이스 관리, Device Proof 검증기, Challenge·세션·디바이스·키 저장소, 장기 연결 인증, 활동 분류, 폐기 전파, 마이그레이션.
- 기존 선례: 합성 WebAuthn 인증기와 `TestClient`/ASGI 요청으로 Passkey 등록·로그인·재인증·회전·복구·동시 Setup을 검증하는 `test_auth`, 실제 PostgreSQL에서 원자성·재시작·마이그레이션을 검증하는 `test_auth_postgres`, Alembic 마이그레이션 검증, 실시간·음성 연결 테스트, 보안 정책·경계 테스트.

### 20.4 검증 시나리오

| ID | 검증 항목 | 대응 요구사항 |
| --- | --- | --- |
| V1 | 최초 Setup Token 등록·동시 등록 하나만 성공, 기존 Credential 보존 | FR-12.1, FR-12.22, FR-12.121 |
| V2 | Passkey 등록·로그인 UP-only·UV 요구 분리 | FR-12.22 |
| V3 | 신규 디바이스 로그인은 Level 0, 신뢰 등록은 UV+키 증명 필요 | FR-12.30~31, FR-12.49 |
| V4 | 신뢰 디바이스 재접속·브라우저/PWA 재시작 시 무로그인 | FR-12.6, FR-12.62~65 |
| V5 | 만료 세션 소유 증명 재발급, 신뢰 만료·폐기·키 손실 거부 | FR-12.62, FR-12.32, FR-12.36 |
| V6 | 요청 증명 서명·origin·method·URI·iat·jti·did·sid 검증 | FR-12.40~42, FR-12.44 |
| V7 | 쿠키만으로 API 사용 거부, 신뢰 기기 쿠키 스트림은 허용(2026-12-31 ADR-048) | FR-12.40, FR-12.48 |
| V8 | Challenge 용도·바인딩·TTL·동시 소비 하나만 성공 | FR-12.43, FR-12.46 |
| V9 | 회전·Grace·다중 탭·동시 회전 하나만 성공 | FR-12.59~60 |
| V10 | 로그아웃·세션 폐기·전체 폐기 후 토큰 패밀리 전체 무효 | FR-12.68~70 |
| V11 | Device·Credential 폐기 후 재발급·연결 차단 | FR-12.25, FR-12.34, FR-12.36 |
| V12 | 폐기 전파 HTTP 즉시·장기 연결 5초 이내·다중 인스턴스 | FR-12.69, NFR-15 |
| V13 | 민감 작업 UV Step-up, 디바이스 증명만으로 거부, 토큰 회전 | FR-12.75~81 |
| V14 | UV 신선도 만료·재전송·동작 불일치 거부 | FR-12.75~77 |
| V15 | 활동·비활동 분류, heartbeat/polling 유휴 미연장, 쓰기 제한 | FR-12.63~64, NFR-15 |
| V16 | 보증 수준 Level 0/1/2 정책, WebCrypto≠하드웨어, DBSC 미지원 fallback | FR-12.49~55 |
| V17 | 서로 다른 세션 동시 요청 비직렬화·전역 잠금 없음 | FR-12.104~111, NFR-15 |
| V18 | 요청별 전체 상태 재쓰기·접근 감사 없음, WAL 행 범위 | FR-12.106~110, NFR-15 |
| V19 | 다중 인스턴스 회전·재발급·폐기·Challenge·연결 티켓 일관성 | FR-12.117~118 |
| V20 | 복구 코드 일회성·만료·Rate Limit·복구 후 전체 폐기·제한 세션 | FR-12.82~89 |
| V21 | PostgreSQL 장애 Fail-closed, Redis 장애 영향 없음, disabled도 Fail-closed | FR-12.95~97 |
| V22 | 저장소 유실·백업 복원·restore guard·폐기 부활 방지 | FR-12.99~101 |
| V23 | 시계 역행·인스턴스 시차·증명 허용 창 | FR-12.101 |
| V24 | 서버 재시작 후 영속 상태·Challenge 원자성 | FR-12.102 |
| V25 | 감사 append-only·상태 변경 원자성·비밀 제거·기존 감사 연속성 | FR-12.90~94 |
| V26 | 디바이스 키 회전·이전 키 Grace·폐기, 키 손실·저장소 초기화 | FR-12.36~37, FR-12.45 |
| V27 | 성능 벤치마크(p95/p99·잠금 대기·동시 100 요청) | FR-12.111, NFR-15 |
| V28 | 위협 T1~T23 대응 회귀(쿠키 탈취·재전송·CSRF·XSS·확장·OIDC 등) | FR-12.1~131 |
| V29 | JSONB 마이그레이션 보존·검증·멱등·실패 롤백·기존 세션 폐기 | FR-12.121~128 |
| V30 | 기존 Passkey 재등록 없음·기존 세션 신뢰 승격 없음·API 호환 | FR-12.121~128 |

### 20.5 검증 한계

- 실제 브라우저 WebCrypto·IndexedDB·PWA·Service Worker 동작과 다중 브라우저 호환성은 구현 후 실제 서버·브라우저로 검증해야 한다.
- DBSC는 표준화 진행 중이며 브라우저 지원이 제한적이므로 이번 설계 단계에서 구현·검증하지 않는다. 지원 브라우저별 검증은 어댑터 도입 시 별도 계획으로 남긴다.
- ARM64 저사양 실기기 성능·PostgreSQL 부하 측정은 구현 후 수행한다.

## 21. 범위 밖 (Out of Scope)

- 애플리케이션 코드·DB DDL·API·UI·테스트 구현과 실제 마이그레이션 실행.
- Level 2(하드웨어 보호 키·Attestation)와 DBSC 프로토콜 구현·브라우저별 동작 검증(Level 1이 구현 상한, 2026-12-31 #461).
- 전용 네이티브 클라이언트 구현.
- OIDC RP 요구사항과 `auth_identity` 테이블(#4 NOT_PLANNED, 2026-12-31 #461).
- 관련 없는 기능의 설계 변경.

## 22. 확정 사항과 남은 검토 (Further Notes)

2026-12-31 사용자 승인(#461)으로 다음을 확정했다.

- **시간축**: §7.1 표의 확정값. 허용 범위는 양의 정수와 논리 제약만 검증한다.
- **Level 0 정책**: 제한 세션을 허용한다. 추가 민감 기능 차단은 두지 않는다.
- **요청 증명 범위**: Device-bound 세션의 모든 인증된 API 요청에 요구한다. Level 0 제한 세션은 쿠키 전용으로 예외다.
- **`jti` 재전송 기록**: PostgreSQL 테이블, 5분 보존, 1분 주기 배치 정리, 저장소 확인 불가 시 거부. Redis 미도입.
- **복구 정책**: 복구 성공과 같은 트랜잭션에서 기존 Credential을 모두 폐기한다. 복구 후에는 "기존 Passkey가 모두 폐기됨"을 안내한다.
- **민감 작업 분류**: §9.1 목록을 채택한다(OIDC 연결 변경 제외).
- **마이그레이션**: 기존 세션 전면 폐기, `auth_state` 즉시 삭제, 롤백은 마이그레이션 전 DB 백업 복원으로만.
- **테스트 이음새**: §20.2를 채택한다.
- **범위 제외**: OIDC RP 요구사항과 `auth_identity` 테이블(#4 NOT_PLANNED), Level 2·DBSC·네이티브 클라이언트 구현.
- **문서 상태**: ADR-035~037은 Accepted, SRS FR-12 절은 2026-12-31 승인으로 확정했다. 구현·검증 완료를 뜻하지 않는다.

남은 검토 사항: Level 2 하드웨어 보증 근거와 DBSC 채택 시점은 후속 검토로 남긴다.
