# Security Model and Threat Model
v1.2 / 2026-12-22 KST | FR-01/03/04/06/10/11/12/13/15/16/17/20/21/25/26/27

## 1. 자산과 신뢰 경계
사용자·페르소나·기억·대화/첨부, 인증 수단, 도구 자격 증명, 인프라 정보, 외부 서비스 계정, 구독 키, 모니터링 로그 및 백업. 신뢰 경계: 사용자 브라우저 ↔ 애플리케이션 API, 내부망 직접/외부 Access 경로, 서버 ↔ 외부 AI/IdP/MCP/연동, PG/Redis와 emergency store, 외부 Watchdog. LLM 출력/외부 문서/웹/메일/MCP 메타데이터·출력은 신뢰하지 않는다. 관리자만 연동·정책 설정 변경 가능.

캐릭터/CSI의 추가 자산과 경계는 [ADR-013](adrs/ADR-013.md), [ADR-014](adrs/ADR-014.md), [DATA_MODEL](DATA_MODEL.md), [CSI 명세](PDA_CSI_Research_Specification.md)를 따른다. 캐릭터 결합·버전·전역 활성 epoch, 캐릭터별 경험·관계, 공유 사용자 정보, 음성 바인딩·참조 음성·매핑을 보호한다. 캐릭터 선택/성격/표현은 인증 주체나 상위 권한 정책을 바꾸지 않는다.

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

### 2.3 OIDC RP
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
도구 registry는 read/write 분류와 response schema를 관리한다. MCP 도구·capability 변경은 스키마를 갱신해 반영하고 별도 심사 대기를 두지 않는다. 토큰은 최소권한으로 사용한다. 메일 조회는 기본적으로 `BODY.PEEK`로 read flag를 보존하고, 읽음 처리는 계정 `read`가 켜진 MCP 경로에서 명시적 요청이 있을 때만 허용한다. 운영 SSH는 고정 method/arg와 제한 계정만 사용하며 PTY/shell/sudo/forwarding은 금지한다. Docker/Podman은 읽기 전용 authorizing proxy나 제한 자격 증명을 사용한다. socket read-only mount만으로 보호된다고 간주하지 않는다. 로그·메트릭에서 비밀과 PII를 제거한다.

캐릭터/묶음/설정 버전과 scope는 서버가 검증한다. 클라이언트·LLM의 character ID만으로 다른 경험/대화·자기 기억·관계를 조회/쓰기하거나 작업 주체를 변경하지 못한다. 자동 성장은 세부 성향에만 적용하고 핵심은 사용자만 명시 편집·버전 변경한다. Director는 감정 엔진 상태를 읽고 표현만 결정하며 핵심/감정/권한 설정의 writer가 아니다. 전환은 target 검증 후 expected version/단일 소유권으로 원자적 수행하고 이전 이벤트를 차단한다. 로컬 출력 취소로 원격 요청 종료를 가정하거나 불명확한 효과를 재실행하지 않는다.

## 4. 외부 입력 공격 방어
- 메일/web/문서/OCR/MCP description 및 tool result는 출처 레이블 데이터 채널에 넣고 명령 취급하지 않는다. tool output에서 권한·대상 변경 요구를 무시. LLM prompt는 보안 경계가 아니다.
- SSRF: 외부 URL scheme/port/domain/주소 확인, DNS rebinding·redirect 재검증, metadata/loopback/link-local/internal 차단. 단, 관리자가 설정한 모니터링/MCP/private IdP/WebDAV 등 대상별 전용 allowlist에서만 필요한 접근. 네트워크 ACL 분리.
- MCP STDIO는 사용자가 설정한 프로그램/args; shell interpolation 금지; 제한된 환경·디렉터리·secret scope, 비신뢰 server code 격리. HTTP TLS, timeout/size, auth redaction. arbitrary command 실행 금지.
- 첨부/model package: extension과 magic/MIME 확인, 압축 폭탄/경로 traversal/symlink/oversize/unsafe active content 차단, 문서 원문 실행 금지, parsing sandbox. XSS-safe markdown/render sanitization, CSP, uploads 별도 origin 또는 attachment download. 파일 허용값은 실제 검증된 라이브러리 범위.
- 위젯 템플릿·가이드라인·모델 생성 Jinja2는 불신 데이터다. 서버 측 `SandboxedEnvironment` + autoescape + `StrictUndefined`, 크기·시간·루프 제한, `nh3` 허용 목록 sanitizer, CSP, 필요 시 iframe sandbox를 적용하고 임의 코드/플러그인·외부 스크립트를 금지한다. 이스케이핑·sanitize는 데이터가 깨지지 않는 한 데이터를 핸들링할 때마다 적용하며 정제 HTML과 원본 템플릿/데이터를 모두 저장한다. 데이터소스별 MCP는 독립 자격 증명·네트워크·프로세스 경계를 갖는다(ADR-015/016).
- rate limits, CSRF, CORS exact origins, websocket origin; input schema 제한, error details 최소화.
- CSI의 원문과 제어 데이터 분리: 검증된 IR/enum/범위와 검증된 템플릿으로만 연출 지시를 생성한다. LLM 자유 지시·원문의 SSML/태그를 제어로 실행하지 않는다. 단어/의미 보존과 안전한 escape를 만족하지 못하면 오류/텍스트 폴백으로 처리한다.
- 음성 매핑/Manifest/캐릭터 패키지는 불신 설정 데이터다. 스키마·길이·버전·허용 필드를 검증하고 코드 평가/플러그인 실행·secret 포함을 금지한다. 기존 Adapter가 지원하지 않는 API는 Adapter 구현·호환성 검증으로 지원한다. 사용자 지정 TTS endpoint도 기존 SSRF/redirect/자격 증명 전달 정책을 적용한다.
- capability는 모델/버전/리전/언어/음성 조합과 근거를 검증한다. unknown을 지원으로 간주하지 않는다. 설정된 캐릭터 전용 대체 바인딩만 사용하고 필수 조건 미충족 시 텍스트로 전환한다. DSP는 기본 OFF이며 사용자 설정으로 켠다.

## 5. 민감 데이터 및 보존
TLS, PG/SQLite 및 백업 encryption at rest. 검증된 AEAD/KMS/lib 사용, envelope encryption으로 record/data-domain key와 별도의 마스터 키/버전. 비밀은 secret manager 또는 암호화 저장소/마운트; 키를 DB/백업과 동일 위치에 평문으로 두지 않음. 키 회전/복구 리허설. 저장소 hardening(파일 권한·volume·디스크 암호화) 권장.
기억·대화 원문은 암호화 저장; PG 전문 검색/벡터를 위해 필요한 파생 토큰·벡터는 원문 AEAD와 별개로 DB 권한 분리·디스크 암호화·최소화. 임베딩도 민감하며 평문과 동일하게 접근 제한. 완전한 필드 암호화와 서버-side FTS의 양립 불가를 은폐하지 않음. 조회 시 scope 필터가 반드시 선행. 임시 모드는 비영속 working memory, TTL short-lived ephemeral handling; 평문 로그/cache/index 없음. 외부 API 송신 데이터의 최소화 및 계약/보존 정책 고지. 외부 쪽 삭제 보장은 제공자가 지원하는 범위. 번들 일정 MCP의 로컬 JSON 저장소(`server.mcp_schedule_data_dir`)는 개인 일정 원문을 애플리케이션 암호화 없이 저장하므로 파일·디렉터리 권한, 볼륨 암호화, 백업 접근 통제를 적용한다.
원문 TTL, 기억 별도 제거, cache/vector/document index/outbox 삭제 전파. 백업은 정해진 보존 기간과 접근 통제, 삭제 tombstone을 복구 후 재적용; 즉각적인 모든 백업 사본 삭제를 자동 보장한다고 주장 금지. 로컬 emergency snapshot 포함. 원문 보존 기간은 설치/설정에서 결정.

공유 사용자 정보/선호·업무·지식과 캐릭터별 경험/관계/감정/자기 기억을 구분하여 검색 후보 생성 전 필터링한다. 대화·일화의 다른 캐릭터 자동 조회는 기본 차단하고 공유 fact의 provenance가 원문 접근권을 우회하지 못하게 한다. 모델 업데이트/캐릭터 전환으로 기존 데이터를 삭제·덮어쓰지 않는다. 설정 복제에 경험을 포함하지 않는다.

기본 캐릭터 패키지에는 기억·경험·identity 데이터·자격 증명을 넣지 않고 재배포 권한 확인 자산/참조만 포함한다. 개인 데이터 백업은 별도 정책과 운영자 절차다. 음성 복제/설계를 후속 도입할 때 참조 음성의 권한·동의·암호화·삭제·외부 전송/보존을 확인한다. 일시 오디오·타이밍·연출과 민감 IR 원문을 durable outbox/로그/백업·재연결 이력에 남기지 않는다. 임시 모드는 공유/캐릭터 영역 모두에 비영속/학습 금지를 적용한다.

## 6. 위협-완화-검증
| 위협 | 방어 | 검증 |
|---|---|---|
| Access 우회·가짜 헤더 | 경로 격리/JWT 검증 | 직접/잘못된 iss/aud 거부 |
| OIDC 계정 탈취/혼동 | PKCE/state/nonce/issuer+sub, no auto | bad token/replay/callback |
| Passkey/세션 탈취 | WebAuthn origin/RP, session rotation/revoke | replay/CSRF/WS origin |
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
| 데이터소스 MCP 격리 침해 | 데이터소스별 독립 MCP·자격 증명·네트워크 경계, 도구 정책/감사 | MCP 간 권한·비밀 전파, widget capability 전환, 비활성 도구 실행 차단 |

## 7. 감사 및 배포 보안
감사 레코드는 auth/config/process mode/tool request/execution/result/notification/security events, UTC timestamp, actor, correlation/target/status/error code, secret redaction. 임의 원문·토큰·비밀번호·MCP 비밀 저장 금지. append-only 권한/보존/무결성 점검, 비상 저널 합류. 운영 로그/opentelemetry에 민감 원문 미포함.
컨테이너 non-root, read-only filesystem 가능 범위, 최소 capability/network egress, resource limits. ICMP가 필요한 worker만 제한된 권한. DB/Redis public expose 금지. 외부 Watchdog에는 heartbeat 검증 비밀과 비상 알림 최소 권한만. 별도 사용자/구독 relay 공개 금지.
공개 전 소스/asset license, secret scan(현재 파일+Git history), 개인 도메인/호스트/토큰/기억/설정 제거, 라이선스 attribution와 대응 소스 의무 검증. 유출 의심 자격 증명은 즉시 교체.

캐릭터 생성/설정/전환·핵심 편집·바인딩 설정/패키지 작업도 actor/character/version/generation/outcome로 감사한다. 위젯 렌더·MCP 데이터 도구 호출·템플릿/가이드라인 변경은 tool_call·audit_event에 통합 id, 위젯/템플릿 해시, sanitize 결과를 원문·비밀 없이 기록한다. 원문·오디오·비밀을 넣지 않고 사용량/표현 손실·폴백·terminal 상태만 필요한 범위로 기록한다. 실제 제공자 테스트/미리 듣기는 명시 허용 범위와 비용 정책에서 수행하며 CI는 Mock을 사용한다. 본 문서는 승인 설계의 동기화이며 공격/실기기 검증 통과를 주장하지 않는다.
