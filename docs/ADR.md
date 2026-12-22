# Architecture Decision Record — AI Companion
버전 1.4 / 2026-12-22 KST. Accepted = 사용자 확정 방향; 구현 상세 예시는 검증 후 조정한다. 2026-12-22 데이터소스별 독립 MCP와 위젯 엔진 결정(ADR-015/016), 사용자 책임·무승인·활성/비활성과 시스템 작업 승인(ADR-017)을 추가하고 모니터링·MCP 관련 이슈(#15~19, #22~29)를 대체했다. 같은 날 TTS 음성·말하기 스타일의 캐릭터 소유 결정을 ADR-013에 추가했다. 요구사항 ID는 SRS.md와 대응한다. CSI 인터뷰 Q1~Q38 및 최종 합의에 따라 ADR-013/014를 Accepted로 추가하고 ADR-001/003/005/007의 관련 결정을 갱신했다. 구현·성능 검증 완료를 의미하지 않는다.

번호 배정: 원본 작업 폴더의 별도 승인 결정에서 ADR-011/012를 이미 사용하고 있어 이번 캐릭터/CSI 결정은 ADR-013/014로 배정한다. 기존 결정 번호나 원본 작업 폴더의 파일을 덮어쓰지 않는다. 이번 작업은 해당 별도 변경 전체를 병합하는 작업이 아니다.

## ADR-001: 단일 개인 에이전트와 내부 전문가 (FR-01/02/08/14)
**결정**: Main만 현재 활성 캐릭터의 인격을 표현한다. 여러 캐릭터 묶음을 저장·전환하되 활성 캐릭터는 서버 전체에서 하나이며 병렬 캐릭터 실행은 제공하지 않는다(ADR-013). Infrastructure/Secretary/Research/Memory/Emotion/Proactive는 요청 단위의 내부 역할이며 별도의 사용자 에이전트 서비스가 아니다. 실제 LLM 호출은 단일 중앙 Gateway만 수행; 오케스트레이션, 정책, 타이머, 데이터 수집은 결정론적 코드 우선.
**이유**: 활성 캐릭터의 일관된 인격 유지, 도구 최소 권한, 개인 OpenAI-compatible 소스 단일 슬롯 제한 준수(ADR-012).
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
    Policy --> Tools["MCP manager (widget capability) / datasource MCPs"]
    Tools --> Widget["Widget engine / Jinja2 render"]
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
예시 인터페이스이며 지원 여부/버전과 오류 모델을 먼저 확정. LLM은 표준 OpenAI 호환 요청(`/v1/models`, `/v1/chat/completions`)을 서버에서만 실행하며(프론트엔드는 BFF 인터페이스 전용), 사용자가 지정한 endpoint는 형식 검증과 SSRF IP pinning을 거쳐 별도 allowlist 없이 사용한다(ADR-017). OpenAI STT 우선. TTS는 ADR-014의 CSI 계약과 캐릭터별 음성 구성으로 선택하며 첫 참조 모델은 QwenCloud의 `qwen-audio-3.1-tts-flash`다. OpenAI TTS 등도 독립 Adapter로 연결하며 TTS에 OpenAI 호환 API를 강제하지 않는다. Vision 별도.
단일 계정/키별 LLM executor 활성 슬롯 1(`owner_epoch` 영속 생명주기). 동일 키 해시 중복 등록이나 병렬 우회를 금지한다. Gateway failover는 기존 요청 종료 확인 전 동일 키에서 재호출하지 않는다. gateway는 한 인스턴스의 단일 실행 소유권, 수동/안전한 takeover만; Redis 락 단독으로 동시성 보장을 의존하지 않음. 불명확 종료 상태에서는 신규 요청을 보류하고 상태 확인 또는 `(request_id, owner_epoch, reason)` 결합 사용자 해제로 복구한다.
개인 키는 서버 전용이므로 공개 도구/API relay, shared key, 다중 사용자 제공 금지. 저장소 공개는 코드 배포이며 개인 접근권·호스트·자격 증명을 포함하지 않는다.

## ADR-004: 스케줄링과 이벤트 (FR-05/07/14/18)
Job state: QUEUED → RUNNING → SUCCEEDED/FAILED; 중간 PAUSED/WAIT_APPROVAL/RETRY_WAIT/CANCEL_PENDING/CANCELLED/DEAD_LETTER. 분할 지점에서 P0~P6 우선순위 반영. P0 기본 알림은 즉시 별도 채널로 발송; 진행 중 P1 대화는 기본 유지하고 신규 LLM 단계에서 P0 선택. 중단은 provider가 취소를 확정했을 때만 슬롯 해제. 실행당 cost/time/calls/tokens budget, 지수 backoff+jitter, 영속 lease·checkpoint, 오래 밀린 하위 작업은 P1/P0을 넘지 않는 범위에서 aging.
APScheduler는 단일 활성 scheduler로 due job을 durable store에 enqueue. scheduler event ID와 idempotency key로 중복 방지. Redis는 wake-up/cache/ephemeral coordination, PG가 정상 모드의 커밋 근거. outbox로 WS/MQTT/Push 이벤트 처리. 장애 시 로컬 emergency store를 사용. 자세한 상태·이력은 DATA_MODEL.

## ADR-005: 메모리·인격·감정 (FR-03/04/10/15/21/22)
캐릭터별 immutable core version + mutable traits + memory store + emotion snapshot. 기존의 단일 persona·복수 avatar 자유 교체 결정은 ADR-013의 Live2D·성격·음성 1:1:1 결합 및 전역 단일 활성 캐릭터로 대체한다. 구성 요소는 별도 레코드로 버전 관리할 수 있으나 런타임 선택은 캐릭터 묶음 단위다. 공유 사용자 정보/업무/지식과 캐릭터별 경험·감정·관계의 경계는 ADR-013을 따른다. 추론을 사실로 승격하지 않는다. 신규 기억 추출은 스키마·중복/충돌 검사; 신뢰도, 근거, 유효 시점 보존. 검색은 영역별 filtering prior to retrieval → keyword/vector rank fusion → rerank/clip → provenance. 임베딩 space/model/version 차원 분리, 새 버전은 재색인 후 전환. 암호화 원문과 searchable derived index의 보안 경계를 분리(SECURITY).
감정 제안 = 제한된 delta+표현 힌트. 모든 감정·기분 상태 관리는 감정 엔진만 담당하며 Director는 상태를 읽고 표현만 결정한다(ADR-014). Valence [-1,1], Arousal/Dominance [0,1], 시간 경과 감쇠 및 사용자 강도 설정. 친밀도·애정 표현 성향은 캐릭터별 장기 상태, 사용자 방문/부재만으로 의존적 패널티 금지. 임시 모드는 성장/장기 업데이트를 차단. 실제 감정/의식 주장 금지.
원문 TTL, 기억 별도 보존; 삭제 요청은 제어 가능한 파생 인덱스, 캐시, 동기화 저널에 propagate. 별도 백업은 만료 후 삭제된 자료 복원되지 않도록 tombstone replay.

## ADR-006: 도구/보안 정책 (FR-01/11/12/16/26/27)
MCP client(검증된 STDIO/Streamable HTTP)와 native adapters. 데이터소스는 ADR-016에 따라 각각 독립 MCP로 운영하며 단일 MCP 관리자가 widget capability를 관리한다. 위젯 템플릿 렌더와 structured 응답은 ADR-015를 따른다. 외부 결과를 지시로 변환하지 않는다. 사용자 직접 선택·입력에는 별도 승인이나 정책 필터를 두지 않으며 사용자가 책임진다. Provider/MCP 제어는 활성/비활성 토글만 존재한다(ADR-017). 시스템·모델이 수행하는 작업은 사용자의 명시적 승인(스케줄러 등록 등)을 받는다. approval request는 정규화된 params hash/tool/resource/idempotency key에 결합, 만료/일회용. 이메일 read-only MCP 및 운영 L2는 고정 상위 금지. Docker root socket 직접 mount 금지, SSH 고정 실행기/제한 계정, 명령/인수 템플릿만.
Passkey + OIDC RP 옵션; enforce 기본, configured disabled만 허용. 외부 Access 검증 경로와 내부 HTTPS 경로 독립, header spoof 방지. 초기 setup token, 세션/CSRF/same-origin, 사용자 복구 코드. 로컬 비상 운영 인증 상태와 정책 최신ness 검증. 변경 승인 누락/상태 불확실 시 fail closed. 자세한 사항 SECURITY.md.

## ADR-007: UI/실시간/음성 (FR-04/06/13/17/18)
동일 origin BFF. REST는 설정·조회·사용자 명령, WS는 세션 이벤트/사용자 대화/감정/오디오 데이터(협의된 framing), SSE는 텍스트 스트림 + 임시 speech 이벤트(비영속, id 미부여). 동일 이벤트 ID/seq/replay cursor, reconnect 및 resync. WS 후 missed messages REST catch-up.
음성 VAD/호출어 로컬, STT→LLM→TTS→WebAudio→lip-sync. message generation ID로 barge-in 지연 chunk 폐기. Provider capability(voice style/timing, stream) 기준 graceful degradation. 모바일 외부 백그라운드 상시 호출 및 자동 음성 재생 보장 없음. PWA는 static shell만 기본 캐시, 응답 no-store; Web Push 민감 메시지는 기본 generic payload.
CSI의 음성과 Live2D는 동일한 검증된 발화 연출 계획 및 표현 손실 정보를 공유하고 실제 재생 클록으로 동기화한다. 발화마다 캐릭터/설정/매핑 버전을 고정하고 일반 설정은 다음 발화부터 적용한다. 캐릭터 전환 시에는 이전 발화와 연출을 중단하고 이전 세대 이벤트를 폐기한다. 부분 재생 후 장애는 남은 텍스트와 중단 표시로 처리하고 자동 중복 재생하지 않는다. 자세한 전환은 ADR-013, 합성 계약은 ADR-014를 따른다.
멀티모달은 활성 명시 및 로컬 인식 우선, 파일 검사, 필요한 샘플만. Avatar Adapter 추상화, 네이티브 모델 구조는 upstream version 확인 후 mapping. 채팅 응답은 plain text가 아닌 버전된 structured content parts이며 텍스트는 스트리밍하고 위젯 part는 완료 시 표시한다(ADR-015). 위젯은 읽기 전용이고 상호작용 모달은 별도 ADR로 결정한다.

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
- 비동기 DNS 검증 및 IP pinning으로 SSRF를 차단하며, 사용자가 지정한 Provider endpoint는 별도 allowlist 없이 사용한다(ADR-017).

**이유**

홈랩 게이트웨이·사설 OpenAI 호환 서버에서 단일 엔드포인트/키로 LLM·STT·TTS·Embedding을 함께 제공하는 운영 현실을 반영해 중복 등록을 없애고, 도메인 경계(AI 모델 vs MCP 도구 vs 서버 알림 인프라)를 명확히 유지하기 위함이다.

**검수 기준**

단일 소스 등록으로 다중 AI 기능과 기능별 모델이 저장·조회되고, `search`/`weather`/`notification`이 Provider API에서 거부(422)되며, 실제 OpenAI-compatible 엔드포인트에서 서버 경유 `/v1/models` 조회 및 `/v1/chat/completions` 스트리밍이 동작함을 확인한다.

## ADR-013: 캐릭터 결합과 상태 소유권 (FR-03/04/10/13/15/21/22)

**상태**: Accepted / 2026-12-21 사용자 승인. CSI 인터뷰 Q26~Q36 및 최종 합의에 근거한다. ADR-001/005의 단일 저장 인격·다중 외형 교체 부분을 대체하며 단일 사용자·단일 활성 실행기·상위 DENY는 유지한다.

**문제와 결정**: 사용자가 Live2D 모델·성격·Speech Model의 1:1 결합을 요구했다. `character_id`는 파일 경로나 이름과 독립된 고정 ID다. 캐릭터마다 Live2D 모델 1개, 성격 프로파일 1개, 음성 구성 1개를 1:1:1로 결합하고 버전 관리한다. Speech Model은 특정 엔진 자체가 아닌 엔진·음성 ID·발화 프로파일·매핑으로 구성된 캐릭터 전용 설정이다. 같은 엔진의 여러 캐릭터 사용은 가능하며, 각 음성 구성에 주 바인딩과 사전 선택된 대체 바인딩을 둘 수 있다.

- 여러 묶음을 저장·생성·전환하지만 서버 전체의 활성 캐릭터는 하나다. 전환 상태는 모든 기기에 동기화하며 기기별 독립 캐릭터 실행은 제공하지 않는다.
- 전환 대상 묶음을 먼저 검증/로딩하고 한 번에 활성화한다. 실패 시 기존 묶음을 유지한다. 성공 전환 시 기존 답변·음성·연출을 중단하고 이전 세대 지연 이벤트를 폐기한다. 진행 중 외부 업무를 자동 재실행하지 않는다.
- 사용자 기본 정보·선호, 일정·할 일, 개인 지식·인프라 정보는 사용자 범위에서 공유한다. 성격 변화·감정·관계/친밀도·자기 기억은 캐릭터 범위다. 대화·일화는 원래 캐릭터와 출처를 보존하며 다른 캐릭터의 자동 조회는 기본 차단한다. 공유가 권한·TTL·임시 모드·삭제 정책의 면제를 뜻하지 않는다.
- 모델 파일 업데이트는 같은 캐릭터의 ID와 경험 상태를 유지한다. 다른 캐릭터로 전환해도 기존 기억을 삭제·덮어쓰지 않는다. 복제는 설정만 복사하며 감정·관계·대화·일화·자기 기억 등 경험은 새로 시작한다.
- 고정 핵심은 사용자만 편집·버전 변경한다. 자동 성장은 세부 말투·취향·습관·관계 표현에 제한하며 다른 캐릭터/공통 권한 정책을 바꾸지 못한다. 발화별 설정 버전을 고정하고 일반 수정은 다음 발화부터 반영한다.
- 설정 패키지와 개인 데이터 백업을 분리한다. 기본 내보내기에 기억·경험·자격 증명을 넣지 않고, 재배포 허용 자산만 포함하며 나머지는 참조와 필요한 자산 목록으로 제공한다.

**이유와 대안**: 자유로운 외형/인격/음성 조합 대신 사용자가 선택한 캐릭터 정체성 묶음을 유지한다. 기기별/병렬 캐릭터는 활성 인격·스트림·공유 상태 소유권을 복잡하게 하므로 채택하지 않는다.

**영향 및 마이그레이션**: 캐릭터 결합·전역 활성 상태·공유/캐릭터별 기억 scope와 버전이 데이터 계약에 필요하다. 현재 문서 변경은 DB 마이그레이션이나 기존 데이터 재귀속을 실행하지 않는다. DATA_MODEL/AGENT_SPEC/IA/SECURITY/DEPLOYMENT 및 에이전트 지침을 본 결정과 동기화했다. 과거 singleton persona/복수 avatar 자유 교체 대신 캐릭터 결합을 사용하며 실제 구현 브랜치에서 데이터 매핑·호환 migration·롤백을 검토해야 한다. 소유권이 불명확한 데이터를 자동 공유·복제·삭제하지 않는다.

**검수**: SRS NFR-12 및 ROADMAP Phase 1~3의 단일 활성·전환·격리·복제·패키지 검증. 현재 미구현/미검증.

## ADR-014: Character Speech Interface와 표현 제어 (FR-03/04/06/13/15/21/23)

**상태**: Accepted / 2026-12-21 사용자 승인. CSI 인터뷰 Q1~Q25/Q37~Q38 및 최종 합의. 상세 규범과 추적은 [연구 명세](PDA_CSI_Research_Specification.md)를 따른다. 모델 품질·수치·개별 기능 조합은 실험 과제로 남긴다.

**목표와 결정**: 제공 TTS 모델의 제어 기능으로 캐릭터성을 부여한다. 음색/화자 정체성과 속도·억양·강세·쉼·비언어 발성의 표현 습관을 분리해 설정·평가한다. 특정 모델 문법을 공통 계약에 넣지 않는 풍부한 Speech IR, Capability Resolver, 결정론적 Expression Compiler 및 Provider Adapter를 사용한다. 최소 공통 기능으로 IR을 축소하지 않고 모델별 고급 기능을 활용하되 적용·근사·생략을 보고한다.

- 감정/기분 상태는 감정 엔진만 관리한다. Director는 기존 인격과 검증된 상태/허용 범위 안에서 구절 표현을 결정한다. VAD는 SRS 범위를 유지하고 충돌 시 감정 엔진을 우선한다. 의도는 감정과 별개여서 자신의 감정과 동일하지 않은 위로/경고도 표현할 수 있다.
- 별도 연출 LLM 없이 Dialogue LLM의 구절별 표현/의도 제안으로 시작한다. 메타데이터 누락·오류 시 기존 감정 상태와 기본 프로파일을 사용한다. 연출 지시는 검증된 템플릿과 제어값으로 생성하며 자유 형식 LLM 지시를 직접 전달하지 않는다.
- Director/Compiler는 발화 단어를 추가·삭제·재작성하지 않는다. 원문의 태그·SSML은 제어 데이터와 분리한다. 비언어 발성은 상황별 허용 목록·빈도 제한·종류별 opt-out으로 제어한다. 업무/상황 제약 > 감정/의도 > 평소 습관이며 민감한 안내/경고에서 웃음·장난을 억제한다.
- 기존 제공 음성 또는 사용 권한이 확보된 바인딩으로 시작하며 복제/음성 설계는 후속 기능이다. 초기 목표는 따뜻하고 차분한 존댓말·약한 장난기·절제된 표현이다. 프로파일 수치는 청취로 조정하며 검증된 심리 척도로 주장하지 않는다.
- 기본 폴백은 best effort로 필수 조건(원문·선택된 음성·언어)을 보존하며 선택 표현을 근사/생략한다. 사용자는 표현을 필수로 지정할 수 있다. 캐릭터 전용 대체가 없거나 필수 조건을 만족하지 못하면 텍스트로 전환한다. DSP는 기본 OFF이며 청취 후 별도 허용한다.
- 검증된 문장/자연스러운 구절부터 합성하고 재생한 구절은 확정한다. 뒤늦은 메타데이터로 재합성하지 않는다. 부분 재생 후 장애는 음성 중단·남은 텍스트·중단 표시로 처리한다. 음성과 Live2D가 공유 연출 계획/손실 정보를 사용하고 실제 재생 클록에 맞춘다.
- 일반 설정은 모델 독립 표현 항목, 고급 설정은 검증된 선언형 매핑과 미리 듣기를 제공한다. 새 API는 검증된 Adapter로 지원하며 설정 가져오기로 임의 코드/플러그인을 실행하지 않는다. 인증 정보는 백엔드 비밀 저장소 참조로 처리한다.

**참조와 검증 범위**: 첫 참조 모델은 QwenCloud `qwen-audio-3.1-tts-flash`다. QwenCloud와 Alibaba Cloud의 문서/서비스를 구분하고 계정·리전별 endpoint/음성/기능을 확인한다. 한국어·한영 혼용·숫자·약어를 우선 검증한다. 같은 음성·문장·감정에서 기본 TTS / 캐릭터 기본 표현 / 캐릭터+감정·의도 세 조건을 사용자 본인이 블라인드 청취한다. 음색과 CSI 효과를 구분하고 반복 합성의 변동성을 기록한다.

**완료와 한계**: 사용자 본인의 일관된 캐릭터성 개선 판단을 핵심으로 정확도·의미 보존·자연스러움을 검증한다. Qwen 외 다른 엔진 1개 이상에 동일 IR/캐릭터 프로파일을 적용하고 손실을 명시한다. 응답 전체 첫 음성 지연·TTS 구간 지연·끼어들기 후 정지 시간을 분리 측정해 파일럿 후 합격 수치를 확정한다. 전환·취소·장애에서 이전 음성 혼입과 중복 재생이 없어야 한다. 인터페이스만 동작하고 캐릭터성 개선이 없으면 연구 목표 미달이다. 실제 호출·비용 테스트는 사용자가 정한 범위에서만 수행한다.

**이행**: ROADMAP Phase 2/3에 CSI와 캐릭터 관리/기억 경계를 배치한다. 별도 제품·별도 에이전트 실행기는 추가하지 않는다. 현재는 문서 변경으로 런타임/스키마 마이그레이션이 없으며 구현 시 설정·이벤트 버전 호환성과 롤백을 설계한다.

## ADR-015: 위젯 엔진과 structured 응답 (FR-06/07/11/13/17, NFR-05/10)

**상태**: Accepted / 2026-12-22 사용자 승인. 이슈 #15~19, #22~29의 모니터링·도구 화면을 위젯 엔진으로 통합한다.

**결정**

- 채팅 모델의 응답은 plain text가 아닌 버전된 structured content parts 배열(`text`, `widget` 등)이다. 서버가 JSON 스키마로 검증하고 실패·미지원 part는 텍스트로 폴백한다. 기존 SSE/WS 계약은 parts 이벤트로 확장하며 텍스트는 스트리밍하고 위젯 part는 렌더 완료 시 한 번에 전송한다. 응답 세대 폐기·barge-in 규칙은 ADR-007/013을 따른다.
- 위젯은 읽기 전용이며 상호작용(버튼·모달 등)은 두지 않는다. 상호작용이 필요한 모달은 별도 ADR로 결정한다.
- 위젯은 대화 인라인과 전용 화면 양쪽에 표시할 수 있고 placement는 위젯 메타데이터로 선언한다. 구체적 화면 설계/디자인은 구현 시 정한다.
- 위젯 제공 방식은 ① 등록 Jinja2 템플릿, ② MCP 가이드라인 프롬프트에 따른 모델의 선언적 위젯 JSON(신뢰된 범용 렌더러), ③ 모델이 생성한 Jinja2 템플릿의 3경로다. 모델은 ①·②·③ 모두에서 사용할 수 있다.
- 데이터 흐름: 모델이 MCP 데이터 도구를 먼저 호출해 데이터를 가져오고, 서버 렌더 도구가 위젯 ID와 그 데이터를 받아 Jinja2를 렌더한다. 사용자 직접 입력·선택에는 승인·필터를 적용하지 않고, 시스템·모델 작업은 사용자의 명시적 승인을 받는다(ADR-017). ②는 모델이 가이드라인에 따라 선언적 JSON을 출력하고 범용 렌더러가 표시한다.
- 저장: 렌더 완료된 정제 HTML과 템플릿/가이드라인 JSON·데이터를 모두 저장한다. 모델 응답 전체는 이스케이핑 후 저장하며, 승격되지 않은 모델 생성 위젯도 다른 기기에서 렌더링된다. 일반 대화는 응답 내용 전체를 보존하고 임시 대화의 비영속 규칙은 ADR-011을 따른다.
- 렌더 실패·타임아웃 시 위젯을 생략하고 텍스트만 표시한다.
- 보안: 서버 측 Jinja2 `SandboxedEnvironment` + autoescape + `StrictUndefined`, 템플릿/렌더 크기·시간·루프 제한, `nh3` 등 허용 목록 sanitizer, 클라이언트 CSP, 필요 시 iframe sandbox를 적용한다. 이스케이핑·sanitize는 데이터가 깨지지 않는 한 데이터를 핸들링할 때마다 적용한다. 템플릿·가이드라인은 불신 데이터이며 임의 코드/플러그인을 실행하지 않는다.
- 단일 사용자 제품이며 사용자가 곧 엔드유저다. 별도의 서버(서비스) 관리자는 존재하지 않는다. 등록 템플릿·가이드라인 변경은 별도 승인 없이 자동 반영하되 검증·보안 필터를 통과해야 한다. 사용자 입력 자체에는 별도 필터를 적용하지 않는다.

**이유**: 각 데이터소스 MCP가 자기 화면 템플릿 또는 모델용 가이드라인을 제공하면 화면마다 전용 UI 코드를 반복하지 않고 모니터링·생산성·지식 화면을 일관되게 표시할 수 있다. structured 응답으로 위젯을 텍스트와 같은 응답 흐름에 배치한다.

**검수 기준**: structured parts 스키마 검증·텍스트 폴백, 텍스트 스트리밍과 위젯 완료 이벤트 순서, 세대 폐기, 3경로 렌더, 실패 시 텍스트 표시, 이중 기기 렌더, 저장·이력 재생, XSS/템플릿 주입/sanitize/CSP 테스트. 런타임 구현과 검증은 별도 이슈에서 수행한다.

## ADR-016: MCP 관리자와 데이터소스별 독립 MCP (FR-01/02/07/08/09/11/13/16, NFR-05/08)

**상태**: Accepted / 2026-12-22 사용자 승인. 이슈 #15~19, #22~29의 데이터소스·도구 연동을 대체한다.

**결정**

- 각 데이터소스는 별도의 MCP 서버로 분리 운영한다. 모니터링(HTTP/TLS, DNS·TCP·ICMP·MQTT, Prometheus/Alertmanager, SSH·컨테이너), 생산성(일정/VTODO, 리마인더, 이메일 read-only, 문서/WebDAV, 검색·날씨, 스마트홈), 지식(Knowledge Base 조회)이 대상이다. 구체 목록은 별도 이슈로 관리하고 ADR은 분류와 계약만 정한다.
- MCP 관리자는 하나다. MCP별 `widget_enabled` capability가 OFF면 일반 MCP, ON이면 위젯 MCP가 된다. ON이어도 일반 도구 목록은 함께 노출한다. 별도의 위젯 MCP 관리자나 별도 레지스트리를 두지 않으며 widget 관련 정책·감사만 네임스페이스를 분리할 수 있다.
- 위젯 MCP는 ADR-015의 Jinja2 템플릿 또는 모델용 가이드라인 프롬프트를 제공한다. 위젯 엔진은 같은 MCP 관리자 아래에서 템플릿 발견·렌더를 담당한다.
- 데이터 수집·도구 실행은 각 데이터소스 MCP가 담당하고 주기·스케줄은 기존 worker가 MCP 도구 호출로 수행한다. 시스템·모델이 수행하는 작업은 사용자의 명시적 승인(스케줄러 등록 등)을 받고, 사용자 직접 입력·선택은 승인 없이 실행된다(ADR-017). 각 MCP는 자체 자격 증명·네트워크·프로세스 경계를 가지며 STDIO/Streamable HTTP와 allowlist·타임아웃·감사 규칙(ADR-006)을 따른다. Provider/MCP 제어는 활성/비활성 토글만 존재한다.
- 템플릿·가이드라인 변경은 단일 사용자 환경에서 별도 승인 없이 자동 반영하며 검증·보안 필터를 통과해야 한다. 서버(서비스) 관리자는 없으며 사용자가 곧 엔드유저다.

**이유**: 데이터소스마다 수명주기·자격 증명·장애 격리가 다르고, 하나의 MCP에 여러 데이터소스를 묶으면 권한과 장애 범위가 커진다. MCP 관리자는 하나로 유지해 설정·정책 경험을 단순화한다.

**영향 및 검수 기준**: 각 데이터소스 MCP 등록·발견·호출, widget capability ON/OFF 전환 시 도구·위젯 노출, 위젯 템플릿/가이드라인 자동 반영, MCP 격리·자격 증명·감사, 사용자 직접 입력 무승인·무필터와 시스템/모델 작업 승인 경유를 검증한다. 데이터소스별 구현은 별도 이슈에서 수행한다.

## ADR-017: 사용자 책임·무승인·활성/비활성과 시스템 작업 승인 (FR-01/02/06/11/16, NFR-05)

**상태**: Accepted / 2026-12-22 사용자 결정. ADR-006의 승인·정책 필터 부분을 대체한다.

**결정**

- 단일 사용자 제품이며 서버(서비스) 관리자는 없다. 사용자는 곧 엔드유저이며 자신의 선택과 입력에 모든 책임을 진다.
- 사용자 직접 입력·선택·실행에는 별도의 승인이나 정책 필터를 두지 않는다. 입력값을 막거나 별도 확인 단계를 거치지 않으며, 사용자가 선택한 Provider/MCP를 그대로 사용한다.
- 각 Provider와 MCP의 제어는 활성/비활성 토글만 존재한다. 별도 검토·승인·재심사 상태나 관리자 승인 절차를 두지 않는다. 비활성 항목은 사용할 수 없고 활성 항목은 즉시 사용할 수 있다.
- 시스템이나 모델이 스스로 수행하는 작업(스케줄러 등록, 주기 실행, 능동 작업, 자동화 등)은 사용자의 명시적 승인이 필요하다. 사용자의 직접 요청·조작은 이 승인 대상이 아니다.
- 보안·안전을 위한 형식 검증·이스케이프·샌드박스 렌더는 데이터 처리에 적용하되, 사용자의 선택을 제한하는 별도 정책 필터로 취급하지 않는다.

**이유**: 단일 사용자 환경에서 본인이 본인을 다시 검사·승인하는 절차는 효용이 없다. 사용자 선택은 즉시 반영하고, 자율적으로 동작하는 시스템·모델 작업만 사용자 확인을 받아 예측 가능성을 유지한다.

파일명·경로·모델 업데이트에도 ID와 기존 경험을 보존한다. 다른 캐릭터의 구성 소유권을 서버 및 저장 경계에서 거부하고 기존 데이터는 사용자의 명시적 persona 매핑으로만 연결한다. 불명확한 기존 데이터를 자동 공유·복제·삭제하지 않는다. 감정 엔진·기억 검색/TTL·전환·복제·패키지는 별도 이슈다. 호환 확장 및 rollback은 issue-11-handoff.md를 따른다.

**검수 기준**: 사용자 직접 입력·선택이 승인·필터 없이 즉시 반영되는지, Provider/MCP가 활성/비활성만으로 제어되는지, 시스템·모델 작업(스케줄러 등록 등)이 사용자 명시적 승인을 거치는지, 별도 관리자/재심사 상태가 없는지 검증한다.

### ADR-013 추가 승인: Personality 베이스 캐릭터 카드 (#56, FR-03/21)

사용자는 배경스토리·초기 설정을 담는 `캐릭터 카드`를 Personality 베이스로 저장하고 성격 말투와 함께 편집하는 방향을 승인했다. 표시 명칭은 `캐릭터 카드`이며 저장 필드 `system_prompt`는 API·저장 호환성을 위해 유지한다. 초기 베이스는 persona에 결합해 암호화 저장하고 기존 대화 Gateway의 요청에 전달한다. 기존 persona에는 값을 추정해 채우지 않는다.

편집 보정은 기존 등록 LLM + 분리된 중립 컨텍스트를 사용한다 (사용자 선택). 현재 캐릭터·대화·감정/성격 엔진을 보정 컨텍스트에 적용하지 않는다. 보정 결과는 서버 검증을 거쳐 감정/성격에 반영하며 권한·보안 정책을 변경하지 않는다. 중립 호출도 기존 단일 Gateway/소유권/취소·비용 정책을 따른다. 사용자 요청에 따라 캐릭터 카드 내용으로 성격 말투와 말하기 스타일 입력을 채우는 중립 모델 기능을 제공하며, 결과는 사용자가 확인·수정한 뒤 저장한다. 사용자는 현재 없는 영역을 이번에 구현하지 않도록 지시했다. 따라서 #56은 입력/저장/조회/사용자 편집/다음 대화의 베이스 적용을 수행한다. 중립 보정의 감정/성격 엔진 연결은 #10·#12의 미구현 인수 기준으로 남긴다. 사용자의 편집 UI 요구를 엔진 의존성 때문에 미루지 않는다.

### ADR-013 추가 승인: TTS 음성·말하기 스타일의 캐릭터 소유 (#8, #11, PR #68, FR-03/13/21)

사용자는 Provider 설정 화면에서 TTS 음성과 말하기 스타일을 결정할 수 없으며 둘 다 캐릭터에 종속된다고 확정했다. Provider는 연결·모델·STT 인식 언어만 소유하고, TTS `voice`와 `style`은 캐릭터 음성 구성(`character_bundle`)이 소유한다. Provider 편집 UI에는 두 입력을 두지 않고 캐릭터 등록·수정 화면에서 선택한다. 발화 시 서버는 활성 캐릭터의 음성·스타일만 사용하며 Provider의 TTS 옵션으로 대체하지 않는다.

`PATCH /api/v1/characters/{id}/voice`는 `expected_version`으로 경합을 거부하고, 대기·실행 중 대화가 있으면 변경하지 않으며, 변경 시 묶음 버전을 올리고 감사 로그를 기록한다. migration `0010_character_voice_options.sql`은 기존 Provider의 TTS voice/style을 참조 캐릭터로 이관한 뒤 Provider JSON에서 `tts`를 제거한다. 이 migration은 Provider 쪽 데이터를 제거하는 단방향 변경이므로 적용 전 백업과 새 서버의 schema 의존성을 확인한다.

