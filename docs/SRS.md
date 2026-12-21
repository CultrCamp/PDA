# AI Companion — Software Requirements Specification
문서 버전: 1.0 | 기준일: 2026-12-19 (KST) | 상태: 요구사항 확정
프로젝트명은 임시 명칭 AI Companion이다. 최종 서비스명·캐릭터명·외형은 별도 설정으로 관리한다.

## 1. 목적과 범위
LangCore Live2D Studio 기반의 개인 AI 동반자·개인 비서·홈랩 운영 보조 시스템. 사용자에게 하나의 일관된 인격을 제공하고, 음성 및 텍스트 대화와 능동적 행동, 장기 기억, 개인 업무, 인프라 상태 분석 및 알림을 지원한다. PC 웹 및 모바일 PWA가 주 클라이언트이고 별도 인스턴스의 백엔드는 상시 동작한다.

초기 제품은 **단일 사용자·단일 활성 캐릭터 실행**이다. #11에 따라 고정 ID의 캐릭터별 Live2D·성격·음성 1:1:1 묶음을 복수 저장하되 초기 활성 구성은 하나만 사용한다. 전환·설정 복제·패키지는 별도 작업이다. 향후 공개 저장소로 전환 가능하나 사용자의 인프라·기억·자격 증명 등을 공개하지 않는다.

### 규범어와 추적
- MUST: 필수 요구사항. SHOULD: 권장 기본값, 변경 시 ADR 기록. MAY: 선택 기능.
- 각 요구사항 ID는 Grilling 01~27과 동일한 번호이며, 뒤의 하위 번호로 분해한다.
- 이 문서의 요구사항 및 상위 금지 정책은 구현 문서의 예시보다 우선한다. 충돌은 임의로 해결하지 않고 질문 또는 ADR로 기록한다.
- 항목별 아직 미확정인 수치·제품명·개별 모델 ID는 설정값 또는 검증 과제로 둔다.

## 2. 사용자, 시스템 경계, 권한 (FR-01, FR-02, FR-16)
### FR-01 — 인프라 L2
1. 서버 상태 및 메트릭 조회, 로그 분석, 장애 원인 추론, 해결책·명령 예시 제시를 지원한다.
2. 실제 운영 서버 설정 변경, 명령에 의한 상태 변경, 파일 삭제·쓰기, 컨테이너 시작·중지·재시작을 금지한다. 사용자 요청이나 승인으로도 이 제한을 해제하지 않는다.
3. SSH는 고정된 읽기 전용 어댑터/명령 Allowlist에서만 실행한다. 자유 셸 및 임의 인수 조합 금지. 읽기 권한으로도 비밀이 노출되지 않게 수집 범위 제한.
4. 인프라 모니터링 설정을 관리 화면에서 사용자가 변경하는 것은 대상 서버 변경과 구별한다.

### FR-02 — 개인 비서
| 기능 | 지원 범위 |
|---|---|
| 대화 | 텍스트·음성, 성장형 인격, 장기 기억 |
| 일정 | 조회/등록/변경/삭제, CalDAV 또는 MCP |
| 할 일 | 조회/등록/수정/삭제, CalDAV VTODO 또는 MCP |
| 이메일 | MCP 조회·검색·요약만; 발송·삭제·이동·읽음 변경 금지 |
| 웹 검색 | 검색 MCP로 조사·출처 제공 |
| 개인 지식 | 문서 검색 및 RAG, 승인 정책 적용 |
| 브리핑 | 일정·날씨·메일 요약·서버 상태 |
| 리마인더 | 일회성 및 반복 일정, 알림 |
| 스마트홈 | 상태 조회, 장치별 승인된 제어 |
| 능동 대화 | 정책 및 상황에 따른 먼저 말하기 |

### FR-16 — 업무 권한
백엔드가 에이전트·도구·리소스별 권한을 검증한다. 기본 거부. 의미: ALLOW(자동), EXPLICIT(이번 사용자 요청에 명시된 범위만), CONFIRM(별도의 일회성 승인), DENY(불가). 실행 전 입력을 검증하고 승인 대상과 실제 실행이 일치할 때만 실행한다.
| 작업 | 기본 |
|---|---|
| 일정 조회 | ALLOW |
| 일정 등록/변경/삭제 | EXPLICIT(명시되지 않은 능동 작업은 CONFIRM) |
| 할 일 등록/수정 | ALLOW |
| 할 일 삭제 | CONFIRM |
| 리마인더 등록 | ALLOW |
| 이메일 조회·검색·요약 | ALLOW, MCP 전용 |
| 이메일 나머지 작업 | DENY, 변경 불가 |
| 문서 조회 | ALLOW |
| 문서 생성/수정/삭제 | CONFIRM |
| 스마트홈 상태 | ALLOW |
| 스마트홈 제어 | 장치별 명시 정책 없으면 DENY |
| 외부 결제/구매 | DENY |
| 외부 메시지 발송 | CONFIRM (이메일은 예외 없이 DENY) |
| 서버 변경 | DENY, 변경 불가 |
시스템 알림 전용 SMTP, 승인된 알림 전달은 AI 이메일 도구와 독립된 시스템 기능이다. PWA 승인과 Web Push 승인 화면 딥링크, 만료/재사용 차단, 감사 로그 지원.

## 3. 인격과 기억 (FR-03, FR-04, FR-10, FR-15, FR-21, FR-22)
### FR-03 — 성장형 인격
- 캐릭터의 배경스토리·초기 설정을 담는 `System prompt`를 성격 말투와 별도로 입력하고 Personality의 베이스로 저장한다. 초기 베이스는 해당 persona에 결합하고 대화 요청에 적용한다 (#56).
- 성격 말투와 System prompt는 사용자 튜닝을 위해 편집 가능해야 한다. 수정은 현재 캐릭터·대화·감정/성격 엔진을 주입하지 않은 중립 컨텍스트의 기존 등록 LLM으로 보정하여 감정/성격에 반영한다. 기존 Gateway·서버 검증·권한 정책을 유지한다. 사용자 명시 편집·저장과 다음 대화의 베이스 적용은 #56에서 제공한다. 중립 보정 및 감정/성격 엔진 연동은 현재 미구현이며 #10·#12에서 구현한다; #56에서 엔진을 선행 구현하지 않는다.
- 핵심 인격·가치관은 고정, 세부 말투/취향/습관/관계 표현은 실제 경험에서 점진적으로 발전. 변화 이력과 사용자 편집/복원 제공.
- 단기·일화·의미·절차·관계·자기 기억 모두 지원. 직접 진술과 추론 구분, 출처·신뢰도·시점 저장.
- 자동 변화가 핵심 인격, 상위 권한, 안전·보안 규칙을 변경할 수 없다.
### FR-04/15 — 감정 엔진
- 독립 상태와 LLM 감정 제안의 하이브리드. Valence [-1,1], Arousal/Dominance/Energy/Affection/Familiarity [0,1]. 서버 검증/클램프, 시간 감쇠, 최대 변화폭, 단기/장기 분리.
- 감정·관계 상태 영속화. 사용자 부재만으로 부정 감정 또는 압박을 유도하지 않음. 업무 상황에 정확성과 명료성 우선.
- 표정·시선·동작·유휴 모션·음성 스타일 매핑. 실제 감정·의식이 아니라 구현된 표현 모델.
### FR-10 — 메모리 정책
Core / Working / Recent / Long-term / Archive 계층. 원문은 설정한 기간 이후 자동 삭제, 추출된 기억은 별도 보존. TTL 만료·수동 삭제·파생 캐시 정리·백업 정책 반영.
- 기억 추출·중복 병합·충돌 이력·고정·수정·삭제·검색·참조 출처·중요도/신뢰도 관리.
- 임시 모드: 장기 기억 추출, 인격·관계 학습, 원문 영구 저장 금지. 기존 기억 조회는 토글 설정. 종료 또는 만료 시 임시 상태/첨부/파생 저장소 정리. 외부 Provider의 별도 보존은 계약상 범위와 한계를 표시.
- 보존 기간은 사용자가 지정해야 한다. 개발 기본값은 30일 제안(설정에서 변경 가능; 확정된 기간은 아님).
### FR-21 — 캐릭터
- LangCore 네이티브 모델 우선, Adapter를 통해 초기화/렌더/표정·동작·시선/립싱크를 제어. 모델·텍스처·매핑·음성 설정 독립 관리.
- 고정 character_id에 논리적 Live2D binding·성격 profile·음성 configuration을 각각 하나씩 결합하고 결합 버전을 저장한다. Provider source는 참조로 재사용하고 비밀 값을 복제하지 않는다. 다른 캐릭터 구성의 결합은 서버와 저장 경계에서 거부한다.
- 기억·감정·관계·대화는 해당 캐릭터에 연결된 persona_id에 종속한다. 파일명·경로·모델 업데이트는 character_id와 기존 경험을 보존한다. 기존 데이터는 명시적으로 매핑하며 불명확한 데이터를 자동 공유·복제·삭제하지 않는다.
- 저장된 캐릭터 수와 무관하게 활성 실행과 대화는 하나다. 초기 활성 구성은 재접속 후 조회하며 대화/렌더는 같은 ID·결합 버전을 사용한다. 전환·복제·패키지·감정 엔진은 별도 범위다.
### FR-22 — 지식 관리
Personal Memory / Personal Knowledge / Infrastructure Knowledge / External Knowledge / Self Knowledge. 영역별 권한과 Hybrid Search(전문+벡터), 증분 색인, 출처/시각/유효기간/신뢰도, 충돌 이력. 외부 정보는 선별 저장 및 만료 시 재검증. 인프라 인벤토리 및 의존성 그래프 별도 유지.

## 4. 대화·음성·인식 (FR-06, FR-17)
### FR-06
- 텍스트 스트리밍, 음성 Push-to-Talk·연속 대화·호출어 활성화. Barge-in 시 출력 정지 및 이전 세대 스트림 무효화.
- LLM/STT/TTS는 OpenAI 호환 소스를 기본으로 하며, 하나의 OpenAI 호환 소스에서 여러 AI 기능(LLM·STT·TTS·Embedding·Vision)을 함께 연결하거나 기능별 독립 소스로 분리할 수 있다. 미지원 capability는 표시 후 대체하거나 기능 축소.
- VAD, 호출어, 오디오 분석/립싱크는 가능한 클라이언트에서 처리. 문장 단위 TTS 스트리밍, 표정 이벤트 연동. 오인식·취소·연결 유실 처리.
- 브라우저 마이크 허가와 오디오 재생 정책 준수; 화면 잠금/백그라운드 상시 마이크를 보장하지 않는다.
### FR-17
이미지·PDF·텍스트·Office 파일 분석, 명시적으로 시작한 화면 공유/카메라, 로컬 얼굴 추적·존재 감지. 별도 Vision Provider, 기본 프레임 단위 분석; 영상 연속 전송·영구 저장 기본 OFF. 활성 표시, 종료/권한 취소, 용량/형식 제한. 추론에 불필요한 민감영역 전송 최소화.

## 5. 능동적 행동·모니터링·알림 (FR-05, FR-07, FR-18)
### FR-05
하이브리드(규칙 이벤트 + AI 판단). 아침/저녁 브리핑, 일정·장애 알림, 새 관심 정보, 일상 대화, 안부, 맞춤 제안. 방해 금지/중요 예외/횟수 제한/사용자 거부 및 중단. AI 요청이 없어도 정해진 규칙은 동작.
### FR-07
Prometheus/Alertmanager, 제한 SSH, Docker/Podman(읽기 전용 API), HTTP(S), TLS, DNS, MQTT(상태), ICMP/TCP. 대상별 임계치·스케줄. 기본 제안: 규칙 검사 30~60초, AI 종합 분석 15~30분; 조정 가능. 장애 발생 시 즉시 알림(LLM 독립), 중복 및 연쇄 장애 통합, 상태 전이, 복구 탐지·후속 보고. 근거와 시간 포함, 원인 추론과 확인된 사실 분리. 로그 수집 자격 증명 및 SSO 정보는 마스킹.
### FR-18
| 등급 | 전달 정책 |
|---|---|
| CRITICAL | 즉시 전달, 확인 요청, 미확인 재알림 |
| HIGH | 즉시 전달 |
| NORMAL | Push 및 Inbox |
| LOW | Inbox 중심 |
| SILENT | Inbox만 |
WebSocket 활성 기기, Web Push 비활성 기기, SMTP/Webhook/MQTT 비상 선택 채널. 기기별 구독·공통 읽음/확인 상태, 중복 억제, 딥링크. 시스템 채널 장애 조치, 전달 로그, 민감정보 최소 Push payload. 등급 및 방해금지 예외 사용자 설정. 외부 발송 시스템 권한과 AI 도구 권한 분리.

## 6. 에이전트·도구·스케줄링 (FR-08, FR-11, FR-14)
### FR-08
단일 Main 인격, 내부 전문 역할(Infrastructure, Secretary, Research, Memory, Emotion, Proactive). 자체 경량 런타임. 역할별 시스템 프롬프트·도구·입력/출력 스키마·컨텍스트 격리, 중앙 오케스트레이션. 전문 역할은 독립 사용자/별도 구독 에이전트로 제공하지 않는다. 추적·중단·재개·재시도.
### FR-11
메일 MCP 전용, 캘린더/할 일 MCP+CalDAV, 문서 MCP+WebDAV, 검색 MCP, 스마트홈 MCP/MQTT/Matterbridge, 날씨 MCP, 모니터링 네이티브. STDIO, Streamable HTTP, 원격 인증, 연동 등록/활성/삭제/도구 검색, 스키마 및 정책 검증. 외부 응답은 불신 데이터. STDIO 실행 대상은 관리자 검증된 실행 파일만. 도구별 읽기/쓰기/승인, 감사, 타임아웃·동시성 제한.
### FR-14
중앙 LLM Gateway P0 장애 분석, P1 대화, P2 사용자 업무, P3 브리핑/능동 메시지, P4 종합 점검, P5 기억, P6 조사. 진행 중 사용자 대화 기본 유지, 하위 작업 체크포인트에서 양보. 좁은 작업 단위, 안전한 취소/완료 확인 전 중복 제출 금지, 영속 상태·재시도·기아 방지·실행/토큰/호출 횟수 제한. 긴급 기본 알림은 별도 처리. 대체 Provider 선택 등록 및 비용 정책 적용.
- 개인 OpenAI-compatible LLM 소스는 **개인 단일 사용자·동시 1요청**을 기본 불변식으로 유지하며, 모든 LLM 요청은 서버에서만 처리한다(프론트엔드는 인터페이스 전용). 동일 키의 여러 인스턴스/사용자 공유·병렬 호출·릴레이 공개·제한 우회를 금지한다. 내부 역할 전부 하나의 개인 에이전트 실행기로 직렬화한다. 공개 저장소는 사용자가 자기 소스와 키로 설치하는 코드만 배포한다.
- 모델 ID는 활성 키에서 조회하고 capability를 검증; 미지원 API/모델을 가정하지 않는다.

## 7. 클라이언트, 인증 (FR-12, FR-13, FR-26, FR-27)
### FR-13
일반 메인, 대화 이력, 인박스, 일정/할 일, 서버 상태, 기억 관리; 별도 관리 화면. Companion/Assistant/Dashboard/Mini/Ambient 5가지 모드, 반응형 PC/PWA, 모드/레이아웃 저장, 다중 기기 대화/알림/감정 동기화. 관리 기능 모바일 접근.
### FR-12/26/27 — 인증
- 단일 사용자 및 공개 회원가입 미지원. 내부망 직접 HTTPS / 외부 Cloudflare Tunnel+Access 병행, 동일 도메인 Split DNS. 원격 경로는 Cloudflare Access JWT 유효성 검증 또는 보호된 커넥터 경로 강제(헤더 존재 확인만 금지). 내부망 경로는 분리된 신뢰 경계를 적용.
- 자체 인증 기본 enforce. 서버 관리자만 disabled 설정 가능(사용자 책임, 경고, 기본값 복귀 금지). 비활성화해도 상위 DENY·감사·도구/승인 정책 유지. 공개망 인증 우회 금지 경고; Cloudflare Access 계층 독립. 비상 운영에서도 자동으로 인증을 해제하지 않는다.
- WebAuthn/Passkey와 선택 OIDC Client(RP). OIDC Authorization Code+PKCE S256, state/nonce, Discovery/JWKS, 서명/iss/aud/exp/nonce 검증, 정확한 등록 redirect URI, issuer+subject 매핑, 복수 IdP 설정, 자동 계정 생성 기본 금지 및 초기 단일 사용자 연결. 지원 시 RP-initiated logout. IdP 역할 구현하지 않음.
- 복구 코드 일회성, 세션/등록 기기 조회·폐기; 서버 세션 쿠키 Secure HttpOnly SameSite, CSRF 및 WS origin 검사.
- 최초 Setup Token은 일회성/만료. 설정 완료 후 마법사 비활성화. 저장 자격 증명 및 민감 데이터 암호화, 운영 로그 제한. API Key 브라우저 금지. 초기 접속/기기 신규 등록 등 보안 정책 상세 SECURITY.md.

## 8. 기술·운영·배포 (FR-09, FR-19, FR-20, FR-23~26)
### FR-09
React+TypeScript+Vite, LangCore, Web Audio/AudioWorklet, PWA Service Worker/Firebase·Push(서버 env 구성), Python FastAPI asyncio, PostgreSQL+pgvector, Redis, WebSocket/SSE, MCP Client, APScheduler, WebAuthn/OIDC, OpenTelemetry/Prometheus, Docker Compose AMD64/ARM64; OpenAI-compatible AI 소스(LLM/STT/TTS/Embedding/Vision) 및 경량 로컬/외부 어댑터.
### FR-19/20
어시스턴트 별도 인스턴스, 모니터링 대상과 격리. Standalone / External DB / Distributed 프로파일, 외부 Watchdog 선택(C안 목표). 인터넷 단절은 재해 및 외부 서비스 사용 불가로 처리하며 로컬 기본 검사 가능한 부분만 유지. 기존 PG/Redis 이용 가능. 로컬 SQLite 최소 비상 저장소와 변경 저널, 핵심 페르소나/설정/관계/핵심 기억/Provider·MCP 참조/인증·Push/모니터링/미처리 작업 백업. 전체 원문·벡터·과거 메트릭 백업 대상 아님(정기 전체 백업 별도). 리소스별 비상 모드, 안전한 쓰기 소유권·재생·정합성 검사·복귀. 비상 중 제한 기능 사용자 표시.
### FR-23
LLM 사용량/TTFT/속도/오류, STT/TTS, 에이전트/도구/큐/기억/모니터링/알림/시스템 계측. Provider별 일/월 비용·사용량, Unlimited/Soft/Hard 정책, 사용량 단위별 설정, 장애조치. Unlimited라도 Provider 계약·rate limit 준수. 민감 원문 미로그.
### FR-24/25/26
7단계 개발과 테스트(ROADMAP.md). 모노레포, upstream submodule/adapter 검증, 프롬프트 파일 분리, DB/config migration, 비공개 초기→완성도 확보 후 공개. 설치 마법사, 멀티아키텍처 이미지, CI, 비밀/개인정보 제외 및 라이선스 검사, 설정 내보내기·가져오기, 세 프로파일.

## 9. 비기능·검수 기준
| ID | 검수 |
|---|---|
| NFR-01 | ARM64/AMD64 이미지 및 실제 아키텍처 smoke test; RPi5급 자원에서 기준 측정 후 예산 설정 |
| NFR-02 | PWA 설치·재접속·권한 거부·푸시·다중 기기·WS 끊김 복구. 오프라인 민감 응답 캐시 금지 |
| NFR-03 | 동시 작업·다중 Worker·Redis 장애·timeout에도 개인 LLM 소스 동시 요청 1 보장 |
| NFR-04 | LLM 중단 상태에서도 고위험 이벤트 탐지 및 기본 알림 발송 |
| NFR-05 | 상위 DENY, 서명된 승인, 에이전트별 도구 권한, 인젝션/SSRF 테스트 |
| NFR-06 | PG/Redis 장애 시 비상 운영 및 idempotent replay, 인증 fail-closed; 손실 구간/RPO 문서화 |
| NFR-07 | 원문 TTL, 임시 모드 비영속성, 기억 삭제·내보내기 및 백업 복원 후 삭제 재반영 |
| NFR-08 | 독립 Provider Mock/실제 capability 테스트; OIDC 정상/위조/만료/replay/미등록 계정 거부 |
| NFR-09 | 알림 등급·방해금지·중복·확인·fallback 테스트 |
| NFR-10 | 관측성/비용 한도·Unlimited, 로그 비밀 미노출, 감사 추적 |
| NFR-12 | 캐릭터 1:1:1 소유권·고정 ID·단일 활성 구성, 명시적 기존 데이터 매핑 및 호환 확장/rollback을 synthetic 저장/API/UI로 검증 (#11) |
정량 SLA/RTO/RPO/최대 사용자 입력·첨부 크기는 측정 및 환경 설정으로 확정한다. 표의 테스트는 요구사항 수용 기준이며 현재 구현이 완료되었다는 의미가 아니다.

## 10. 외부 참고 및 제약 (확인일 2026-12-19)
- LangCore https://github.com/Misakago/langcore-live2d-studio (코드 AGPL-3.0; 에셋별 별도 라이선스, 원본 README/라이선스 검증 필수).
- OpenAI-compatible HTTP API (`/v1/models`, `/v1/chat/completions` SSE 스트리밍; 모델 ID는 고정하지 않고 활성 엔드포인트에서 조회·검증, 프론트엔드 직통 호출 금지).
- Cloudflare Access JWT 검증 https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/ ; Tunnel 설정 https://developers.cloudflare.com/tunnel/reference/origin-parameters/
- OIDC Core https://openid.net/specs/openid-connect-core-1_0.html ; OAuth PKCE https://www.rfc-editor.org/rfc/rfc7636 (구현 시 공식 규격·지원 라이브러리 최신 보안 정책 확인).
