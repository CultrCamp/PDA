# Architecture Decision Record — AI Companion
버전 1.0 / 2026-12-19 KST. Accepted = 사용자 확정 방향; 구현 상세 예시는 검증 후 조정한다. 요구사항 ID는 SRS.md와 대응한다.

## ADR-001: 단일 개인 에이전트와 내부 전문가 (FR-01/02/08/14)
**결정**: Main만 사용자 인격을 표현한다. Infrastructure/Secretary/Research/Memory/Emotion/Proactive는 요청 단위의 내부 역할이며 별도의 사용자 에이전트 서비스가 아니다. 실제 LLM 호출은 단일 중앙 Gateway만 수행; 오케스트레이션, 정책, 타이머, 데이터 수집은 결정론적 코드 우선.
**이유**: 단일 페르소나 유지, 도구 최소 권한, 개인 OpenAI-compatible 소스 단일 슬롯 제한 준수.
**대안**: 독립 병렬 에이전트는 구독 사용 범위·동시 요청 제한과 충돌하여 채택하지 않음.
**결과**: 역할별 prompt/스키마, 실행 예산, 추적 ID. 다른 모델의 병렬 사용도 계약 및 사용자 명시 설정이 허용할 때만 가능.

## ADR-002: 런타임과 기술 경계 (FR-09/25)
React/TS/Vite+LangCore; FastAPI/asyncio, PostgreSQL+pgvector, Redis, APScheduler; REST/WS/SSE; Docker Compose ARM64/AMD64. 앱 코드와 vendor upstream 분리. Adapter로 표정·모션·립싱크 계약을 추상화한다. 자체 경량 루프와 schema validation, 표준 SDK/검증 라이브러리 활용(직접 암호 구현 금지). 특정 에이전트 프레임워크 필수 의존 없음.
**구조**:
```mermaid
flowchart TB
    Client["PC Web / PWA / Live2D"] --> API["FastAPI & Realtime"]
    API --> Main["Main & Orchestrator"]
    API --> Auth["Passkey / OIDC RP / Policy"]
    Main --> Role["Internal specialists"]
    Role --> Policy["Policy & approval"]
    Policy --> Tools["MCP / native adapters"]
    Role --> Queue["Durable priority scheduler"]
    Queue --> Gateway["Central LLM Gateway"]
    Gateway --> LLM["OpenAI-compatible source (1 request)"]
    Gateway --> Alt["Optional alternative"]
    Main --> Mem["Memory / Emotion"]
    Mem --> PG["PostgreSQL / pgvector"]
    Queue --> Redis["Redis coordination"]
    Monitor["Monitoring worker"] --> Queue
    Monitor --> Notify["Notification worker"]
    Notify --> Client
    Monitor --> SQLite["Local emergency store / journal"]
    API --> SQLite
    Queue --> SQLite
    Watchdog["External watchdog"] --> NotifyExt["Independent emergency channel"]
```
SQL은 repository interface 경유, 이벤트/스냅샷과 변경 저널로 비상 저장소 분리. 프론트엔드는 자격 증명 없이 BFF만 호출.

## ADR-003: AI Provider 통합 및 단일 슬롯 제한 (FR-06/09/14/17/23)
AI Provider는 모델 추론 기능(**LLM, STT, TTS, Embedding, Vision**)만 담당한다. 하나의 OpenAI-compatible 소스(단일 Base URL + write-only 암호화 `secret_ref`)에 여러 AI 기능과 기능별 모델을 함께 바인딩하거나, 필요 시 기능별 별도 소스를 등록할 수 있다. 검색·날씨는 MCP 연동(`/settings/integrations`), 알림(Firebase/FCM 등)은 서버 `.env` 기반 알림 하위 시스템으로 분리한다. 최소 포트:
```python
class LLMProvider(Protocol):
    async def capabilities(self) -> Capabilities: ...
    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]: ...
    async def cancel(self, request_id: str) -> CancelResult: ...
class STTProvider(Protocol):
    async def transcribe(self, source: AudioSource) -> AsyncIterator[TranscriptEvent]: ...
class TTSProvider(Protocol):
    async def synthesize(self, request: SpeechRequest) -> AsyncIterator[AudioChunk]: ...
class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> EmbeddingBatch: ...
class VisionProvider(Protocol):
    async def analyze(self, request: VisionRequest) -> VisionResult: ...
class NotificationProvider(Protocol):
    async def send(self, event: NotificationEnvelope) -> DeliveryResult: ...
```
예시 인터페이스이며 지원 여부/버전과 오류 모델을 먼저 확정. 표준 OpenAI 호환 요청(`/v1/models`, `/v1/chat/completions`)을 서버에서만 실행하며(프론트엔드는 BFF 인터페이스 전용), 기본 HTTPS + SSRF IP pinning 및 명시적 서버 allowlist 로컬 호스트만 허용한다.
단일 계정/키별 LLM executor 활성 슬롯 1(`owner_epoch` 영속 생명주기). 동일 키 해시 중복 등록이나 병렬 우회를 금지한다. Gateway failover는 기존 요청 종료 확인 전 동일 키에서 재호출하지 않는다. gateway는 한 인스턴스의 단일 실행 소유권, 수동/안전한 takeover만; Redis 락 단독으로 동시성 보장을 의존하지 않음. 불명확 종료 상태에서는 신규 요청을 보류하고 상태 확인 또는 `(request_id, owner_epoch, reason)` 결합 운영자 해제로 복구한다.
개인 키는 서버 전용이므로 공개 도구/API relay, shared key, 다중 사용자 제공 금지. 저장소 공개는 코드 배포이며 개인 접근권·호스트·자격 증명을 포함하지 않는다.

## ADR-004: 스케줄링과 이벤트 (FR-05/07/14/18)
Job state: QUEUED → RUNNING → SUCCEEDED/FAILED; 중간 PAUSED/WAIT_APPROVAL/RETRY_WAIT/CANCEL_PENDING/CANCELLED/DEAD_LETTER. 분할 지점에서 P0~P6 우선순위 반영. P0 기본 알림은 즉시 별도 채널로 발송; 진행 중 P1 대화는 기본 유지하고 신규 LLM 단계에서 P0 선택. 중단은 provider가 취소를 확정했을 때만 슬롯 해제. 실행당 cost/time/calls/tokens budget, 지수 backoff+jitter, 영속 lease·checkpoint, 오래 밀린 하위 작업은 P1/P0을 넘지 않는 범위에서 aging.
APScheduler는 단일 활성 scheduler로 due job을 durable store에 enqueue. scheduler event ID와 idempotency key로 중복 방지. Redis는 wake-up/cache/ephemeral coordination, PG가 정상 모드의 커밋 근거. outbox로 WS/MQTT/Push 이벤트 처리. 장애 시 로컬 emergency store를 사용. 자세한 상태·이력은 DATA_MODEL.

## ADR-005: 메모리·인격·감정 (FR-03/04/10/15/21/22)
캐릭터별 persona와 Live2D binding·음성 구성을 ADR-013에 따라 결합하고 활성 실행은 하나로 유지한다. immutable core version + mutable traits + memory store + emotion snapshot. 추론을 사실로 승격하지 않는다. 신규 기억 추출은 스키마·중복/충돌 검사; 신뢰도, 근거, 유효 시점 보존. 검색은 영역별 filtering prior to retrieval → keyword/vector rank fusion → rerank/clip → provenance. 임베딩 space/model/version 차원 분리, 새 버전은 재색인 후 전환. 암호화 원문과 searchable derived index의 보안 경계를 분리(SECURITY).
감정 제안 = 제한된 delta+표현 힌트. 적용은 엔진만, 시간 경과 감쇠 및 사용자 강도 설정. 친밀도·애정 표현 성향은 별도 장기 상태, 사용자 방문/부재만으로 의존적 패널티 금지. 임시 모드는 성장/장기 업데이트를 차단. 실제 감정/의식 주장 금지.
원문 TTL, 기억 별도 보존; 삭제 요청은 제어 가능한 파생 인덱스, 캐시, 동기화 저널에 propagate. 별도 백업은 만료 후 삭제된 자료 복원되지 않도록 tombstone replay.

## ADR-006: 도구/보안 정책 (FR-01/11/12/16/26/27)
MCP client(검증된 STDIO/Streamable HTTP)와 native adapters. 외부 결과를 지시로 변환하지 않는다. deny > explicit approval > allow, deny-by-default, resource-based policy. approval request는 정규화된 params hash/tool/resource/idempotency key에 결합, 만료/일회용. 이메일 read-only MCP 및 운영 L2는 고정 상위 금지. Docker root socket 직접 mount 금지, SSH 고정 실행기/제한 계정, 명령/인수 템플릿만.
Passkey + OIDC RP 옵션; enforce 기본, configured disabled만 허용. 외부 Access 검증 경로와 내부 HTTPS 경로 독립, header spoof 방지. 초기 setup token, 세션/CSRF/same-origin, 사용자 복구 코드. 로컬 비상 운영 인증 상태와 정책 최신ness 검증. 변경 승인 누락/상태 불확실 시 fail closed. 자세한 사항 SECURITY.md.

## ADR-007: UI/실시간/음성 (FR-04/06/13/17/18)
동일 origin BFF. REST는 설정·조회·사용자 명령, WS는 세션 이벤트/사용자 대화/감정/오디오 데이터(협의된 framing), SSE는 텍스트 스트림 + 임시 speech 이벤트(비영속, id 미부여). 동일 이벤트 ID/seq/replay cursor, reconnect 및 resync. WS 후 missed messages REST catch-up.
음성 VAD/호출어 로컬, STT→LLM→TTS→WebAudio→lip-sync. message generation ID로 barge-in 지연 chunk 폐기. Provider capability(voice style/timing, stream) 기준 graceful degradation. 모바일 외부 백그라운드 상시 호출 및 자동 음성 재생 보장 없음. PWA는 static shell만 기본 캐시, 응답 no-store; Web Push 민감 메시지는 기본 generic payload.
멀티모달은 활성 명시 및 로컬 인식 우선, 파일 검사, 필요한 샘플만. Avatar Adapter 추상화, 네이티브 모델 구조는 upstream version 확인 후 mapping.

## ADR-008: 분산 배포·경량 비상 저장소 (FR-19/20/26)
별도 어시스턴트 인스턴스. PG primary + pgvector, Redis 선택적 외부. SQLite 로컬 single writer의 제한된 운영/read model + emergency journal. 정상 동기화는 versioned snapshot/outbox, 비상 시 어시스턴트 단일 writer가 epoch를 변경하여 primary write 차단. multi-worker는 emergency store 서비스/IPC를 통과(공유 NFS SQLite 금지).
복구: PG 안정화 → 큐·writer quiesce → 저널 idempotent apply with conflict detection → checksum/version/resync → 정상 재개. 변경 충돌은 자동 덮어쓰기 금지. 이미 실행된 외부 효과는 재실행 금지, 불확실 시 상태 조회 또는 사용자 확인. 비상용 설정/인증·키 등 최신성 만료 제한. 비밀은 암호화. 전체 백업/복원 별도, 모드 표시는 UI. 인터넷 단절은 재해(외부 LLM/Push 등 보장 없음); 외부 Heartbeat는 외부에서 감지 가능하나 원인을 확정하지 못함.
다중 호스트 배포는 제어 플레인 단일 소유권을 유지하는 범위; 별도 에이전트 인스턴스를 통한 멀티마스터 HA 채택하지 않음.

## ADR-009: 릴리스와 라이선스 (FR-24/25/26)
원본 프로젝트와 adapter 분리(수정 필요 시 patch 관리); 초기 private repo, 완성도 확보 후 public. 라이선스 텍스트, attribution, source offer 및 asset manifest 준수, vendor commit pin. 원본 코드의 AGPL-3.0 조건 및 자산별 CC BY-NC-ND/별도 조건을 확인하고 변경·재배포가 허용되지 않는 자산 제외. 비공개 저장소 자체가 라이선스 의무의 면제를 의미하지 않는다. 최종 본체 라이선스는 결합 방식 검토 후 명시; 현재 미확정.
컨테이너 pin/SBOM, CI test, migration compatibility, secret scan, clean installation, backup restore drill. 별도 API key/인프라 명세/캐릭터 개인 파일을 공개 이력에 포함하지 않는다.

## ADR-010: 구현 중 확정할 운영 세부값
보존 기간·타임아웃·점검 임계치·모델/voice ID·provider retry/cancel·의미 기억 embedding·리소스 budget·백업 스케줄·RPO/RTO·CF/IdP 실제 도메인 및 계정은 설정 기반으로 결정. 샘플 기본값은 사용자가 변경 가능하며 안전 관련 상위 규칙을 완화하지 않는다. 인격 이름/호칭/가치관·에셋 라이선스는 사용자 입력 필요. OIDC disabled/offline 의미는 SECURITY.md대로 한다.

## ADR-011: 감정 엔진과 활성 대화는 각각 하나만 운영 (FR-04/06/10/13/15)

**결정**

- 배포당 활성 감정 엔진 인스턴스는 하나만 허용한다. 단일 서버 엔진이 Main 인격의 감정·관계 상태를 검증하고 갱신한다. 모든 클라이언트는 같은 서버 상태를 구독한다.
- 배포당 활성 대화 인스턴스는 하나만 허용한다. PC 웹과 모바일 PWA, 여러 탭의 텍스트·음성 입력은 같은 활성 대화를 사용한다. 신규 접속과 재접속은 서버가 관리하는 활성 대화에 연결한다. 저장된 과거 대화는 이력에서 조회할 수 있다.
- 임시 모드가 활성화되면 임시 대화가 유일한 활성 대화가 된다. 일반 대화의 활성 처리가 종료된 뒤 전환하며, 임시 대화는 기존 비영속 정책을 따른다.
- 다중 워커, 재시작, 정상↔비상 모드 전환에도 감정 상태 갱신과 활성 대화 변경의 소유권을 각각 하나로 유지한다. 이전 소유자의 처리가 끝나거나 차단된 것이 확인될 때까지 새 소유자의 처리를 보류한다. 비상 모드의 소유권 전환은 ADR-008을 따른다.

**이유**

어느 기기에서 접속해도 대화 맥락과 감정 표현을 이어가고, 동시 입력이나 복구 과정에서 대화가 갈라지거나 감정 변화가 중복 적용되는 일을 방지한다.

**검수 기준**

두 클라이언트의 동시 접속·입력·재접속에서 활성 대화가 하나로 유지되고 동일한 감정 상태를 받는지 확인한다. 다중 워커 및 소유권 전환 테스트에서 활성 인스턴스가 중복되지 않는지 확인한다. 임시 모드 진입·종료 시 활성 대화가 하나로 유지되고 임시 상태가 영속화되지 않는지 검증한다.

## ADR-012: OpenAI-compatible 단일 AI 소스 통합 및 비-AI 설정 분리 (2026-12-20, FR-06/09/11/14/18/23)

**결정**

- CoralBricks 전용 연동 대신 **표준 OpenAI-compatible HTTP 소스**를 기본 AI 백엔드로 사용한다. 모든 LLM 요청은 서버 Gateway에서만 실행하며 프론트엔드는 BFF 인터페이스 전용으로 동작한다.
- AI Provider 설정은 AI 모델 기능(`llm`, `stt`, `tts`, `embedding`, `vision`)만 관리한다. 하나의 소스(Base URL + write-only 암호화 비밀 참조)에서 여러 AI 기능을 함께 활성화하고 기능별 활성 모델을 개별 지정할 수 있으며, 필요 시 별도 소스를 추가할 수 있다.
- 검색·날씨는 Provider가 아니라 **MCP 연동**으로 관리하고, 푸시·알림 채널(Firebase 등)은 **서버 `.env` 및 알림 설정**으로 분리한다.
- 기본 HTTPS + 비동기 DNS 검증 및 IP pinning으로 SSRF를 차단하고, 홈랩·로컬 OpenAI-compatible 호스트는 서버 환경 변수(`PDA_PROVIDER_ALLOWED_LOCAL_HOSTS`)의 명시적 allowlist에 등록된 경우에만 HTTP를 허용한다.

**이유**

홈랩 게이트웨이·사설 OpenAI 호환 서버에서 단일 엔드포인트/키로 LLM·STT·TTS·Embedding을 함께 제공하는 운영 현실을 반영해 중복 등록을 없애고, 도메인 경계(AI 모델 vs MCP 도구 vs 서버 알림 인프라)를 명확히 유지하기 위함이다.

**검수 기준**

단일 소스 등록으로 다중 AI 기능과 기능별 모델이 저장·조회되고, `search`/`weather`/`notification`이 Provider API에서 거부(422)되며, 실제 OpenAI-compatible 엔드포인트에서 서버 경유 `/v1/models` 조회 및 `/v1/chat/completions` 스트리밍이 동작함을 확인한다.


## ADR-013: 고정 ID의 캐릭터 묶음과 초기 단일 활성 구성 (FR-03/13/21, NFR-12)

**승인:** 2026-12-21 사용자 직접 승인: #11을 최신 요구사항으로 문서 정합화 및 구현.

캐릭터마다 고정 character_id와 1:1:1 Live2D binding·성격 profile·음성 configuration 및 결합 버전을 저장한다. Provider source는 같은 참조를 재사용하고 비밀을 복제하지 않는다. 캐릭터별 persona를 보관할 수 있지만 단일 활성 대화/실행기/Gateway 슬롯을 유지한다. 등록만으로 실행하거나 전환하지 않는다. 기존 자유 외형 교체 요구는 이 결정으로 대체한다.

파일명·경로·모델 업데이트에도 ID와 기존 경험을 보존한다. 다른 캐릭터의 구성 소유권을 서버 및 저장 경계에서 거부하고 기존 데이터는 사용자의 명시적 persona 매핑으로만 연결한다. 불명확한 기존 데이터를 자동 공유·복제·삭제하지 않는다. 감정 엔진·기억 검색/TTL·전환·복제·패키지는 별도 이슈다. 호환 확장 및 rollback은 issue-11-handoff.md를 따른다.

### ADR-013 추가 승인: Personality 베이스 System prompt (#56, FR-03/21)

사용자는 배경스토리·초기 설정을 담는 System prompt를 Personality 베이스로 저장하고 성격 말투와 함께 편집하는 방향을 승인했다. 초기 베이스는 persona에 결합해 암호화 저장하고 기존 대화 Gateway의 요청에 전달한다. 기존 persona에는 값을 추정해 채우지 않는다.

편집 보정은 기존 등록 LLM + 분리된 중립 컨텍스트를 사용한다 (사용자 선택). 현재 캐릭터·대화·감정/성격 엔진을 보정 컨텍스트에 적용하지 않는다. 보정 결과는 서버 검증을 거쳐 감정/성격에 반영하며 권한·보안 정책을 변경하지 않는다. 중립 호출도 기존 단일 Gateway/소유권/취소·비용 정책을 따른다. 사용자는 현재 없는 영역을 이번에 구현하지 않도록 지시했다. 따라서 #56은 입력/저장/조회/사용자 편집/다음 대화의 베이스 적용을 수행한다. 중립 보정·감정/성격 엔진 연결은 #10·#12의 미구현 인수 기준으로 남긴다. 사용자의 편집 UI 요구를 엔진 의존성 때문에 미루지 않는다.
