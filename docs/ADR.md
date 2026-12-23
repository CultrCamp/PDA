# Architecture Decision Record — AI Companion
버전 1.8 / 2026-12-24 KST. Accepted = 사용자 확정 방향; 구현 상세 예시는 검증 후 조정한다. 2026-12-24 SQLAlchemy 전면 도입·비동기 Alembic·raw SQL 금지 결정(ADR-023), MCP 입력 데이터의 디시전 모델 필터링과 프로바이더 어댑터 계층 결정(ADR-022), 메일 송수신 라이브러리와 용도별 정책 결정(ADR-021)을 추가했다. 2026-12-23 레이아웃 프리셋과 Catppuccin 기반 컬러 스킨·커스텀 스킨 결정(ADR-018)을 추가했다. 2026-12-22 데이터소스별 독립 MCP와 위젯 엔진 결정(ADR-015/016), 사용자 책임·즉시 사용·활성/비활성 제어(ADR-017)을 추가하고 모니터링·MCP 관련 이슈(#15~19, #22~29)를 대체했다. 같은 날 TTS 음성·말하기 스타일의 캐릭터 소유 결정을 ADR-013에 추가했다. 요구사항 ID는 SRS.md와 대응한다. CSI 인터뷰 Q1~Q38 및 최종 합의에 따라 ADR-013/014를 Accepted로 추가하고 ADR-001/003/005/007의 관련 결정을 갱신했다. 구현·성능 검증 완료를 의미하지 않는다.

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
    Role --> Policy["Scope & activation"]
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
Job state: QUEUED → RUNNING → SUCCEEDED/FAILED; 중간 PAUSED/RETRY_WAIT/CANCEL_PENDING/CANCELLED/DEAD_LETTER. 분할 지점에서 P0~P6 우선순위 반영. P0 기본 알림은 즉시 별도 채널로 발송; 진행 중 P1 대화는 기본 유지하고 신규 LLM 단계에서 P0 선택. 중단은 provider가 취소를 확정했을 때만 슬롯 해제. 실행당 cost/time/calls/tokens budget, 지수 backoff+jitter, 영속 lease·checkpoint, 오래 밀린 하위 작업은 P1/P0을 넘지 않는 범위에서 aging.
APScheduler는 단일 활성 scheduler로 due job을 durable store에 enqueue. scheduler event ID와 idempotency key로 중복 방지. Redis는 wake-up/cache/ephemeral coordination, PG가 정상 모드의 커밋 근거. outbox로 WS/MQTT/Push 이벤트 처리. 장애 시 로컬 emergency store를 사용. 자세한 상태·이력은 DATA_MODEL.

## ADR-005: 메모리·인격·감정 (FR-03/04/10/15/21/22)
캐릭터별 immutable core version + mutable traits + memory store + emotion snapshot. 기존의 단일 persona·복수 avatar 자유 교체 결정은 ADR-013의 Live2D·성격·음성 1:1:1 결합 및 전역 단일 활성 캐릭터로 대체한다. 구성 요소는 별도 레코드로 버전 관리할 수 있으나 런타임 선택은 캐릭터 묶음 단위다. 공유 사용자 정보/업무/지식과 캐릭터별 경험·감정·관계의 경계는 ADR-013을 따른다. 추론을 사실로 승격하지 않는다. 신규 기억 추출은 스키마·중복/충돌 검사; 신뢰도, 근거, 유효 시점 보존. 검색은 영역별 filtering prior to retrieval → keyword/vector rank fusion → rerank/clip → provenance. 임베딩 space/model/version 차원 분리, 새 버전은 재색인 후 전환. 암호화 원문과 searchable derived index의 보안 경계를 분리(SECURITY).
감정 제안 = 제한된 delta+표현 힌트. 모든 감정·기분 상태 관리는 감정 엔진만 담당하며 Director는 상태를 읽고 표현만 결정한다(ADR-014). Valence [-1,1], Arousal/Dominance [0,1], 시간 경과 감쇠 및 사용자 강도 설정. 친밀도·애정 표현 성향은 캐릭터별 장기 상태, 사용자 방문/부재만으로 의존적 패널티 금지. 임시 모드는 성장/장기 업데이트를 차단. 실제 감정/의식 주장 금지.
원문 TTL, 기억 별도 보존; 삭제 요청은 제어 가능한 파생 인덱스, 캐시, 동기화 저널에 propagate. 별도 백업은 만료 후 삭제된 자료 복원되지 않도록 tombstone replay.

## ADR-006: 도구/보안 정책 (FR-01/11/12/16/26/27)
MCP client(검증된 STDIO/Streamable HTTP)와 native adapters. 데이터소스는 ADR-016에 따라 각각 독립 MCP로 운영하며 단일 MCP 관리자가 widget capability를 관리한다. 위젯 템플릿 렌더와 structured 응답은 ADR-015를 따른다. 외부 결과를 지시로 변환하지 않는다. 사용자 직접 선택·입력에는 별도 승인이나 정책 필터를 두지 않으며 사용자가 책임진다. Provider/MCP 제어는 활성/비활성 토글만 존재한다(ADR-017). 시스템·모델 작업도 설정된 범위에서 즉시 실행한다. 실행 인수·리소스 범위·활성 상태와 idempotency key를 검증한다. 이메일 삭제/이동 및 운영 L2는 고정 상위 금지. 이메일 조회·검색·읽음 처리·발송은 계정별 R/W 설정과 화이트리스트, 사이드채널 알림의 송신 전용 정책으로 제한한다(ADR-021). Docker root socket 직접 mount 금지, SSH 고정 실행기/제한 계정, 명령/인수 템플릿만.
Passkey + OIDC RP 옵션; enforce 기본, configured disabled만 허용. 외부 Access 검증 경로와 내부 HTTPS 경로 독립, header spoof 방지. 초기 setup token, 세션/CSRF/same-origin, 사용자 복구 코드. 로컬 비상 운영 인증 상태와 정책 최신ness 검증. 인증·소유권·설정 상태가 불확실하면 fail closed. 자세한 사항 SECURITY.md.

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

**검증 기준**

두 클라이언트의 동시 접속·입력·재접속에서 활성 대화가 하나로 유지되고 동일한 감정 상태를 받는지 확인한다. 다중 워커 및 소유권 전환 테스트에서 활성 인스턴스가 중복되지 않는지 확인한다. 임시 모드 진입·종료 시 활성 대화가 하나로 유지되고 임시 상태가 영속화되지 않는지 검증한다.

## ADR-012: OpenAI-compatible 단일 AI 소스 통합 및 비-AI 설정 분리 (2026-12-20, FR-06/09/11/14/18/23)

**결정**

- CoralBricks 전용 연동 대신 **표준 OpenAI-compatible HTTP 소스**를 기본 AI 백엔드로 사용한다. 모든 LLM 요청은 서버 Gateway에서만 실행하며 프론트엔드는 BFF 인터페이스 전용으로 동작한다.
- AI Provider 설정은 AI 모델 기능(`llm`, `stt`, `tts`, `embedding`, `vision`)만 관리한다. 하나의 소스(Base URL + write-only 암호화 비밀 참조)에서 여러 AI 기능을 함께 활성화하고 기능별 활성 모델을 개별 지정할 수 있으며, 필요 시 별도 소스를 추가할 수 있다.
- 검색·날씨는 Provider가 아니라 **MCP 연동**으로 관리하고, 푸시·알림 채널(Firebase 등)은 **서버 `.env` 및 알림 설정**으로 분리한다.
- 비동기 DNS 검증 및 IP pinning으로 SSRF를 차단하며, 사용자가 지정한 Provider endpoint는 별도 allowlist 없이 사용한다(ADR-017).

**이유**

홈랩 게이트웨이·사설 OpenAI 호환 서버에서 단일 엔드포인트/키로 LLM·STT·TTS·Embedding을 함께 제공하는 운영 현실을 반영해 중복 등록을 없애고, 도메인 경계(AI 모델 vs MCP 도구 vs 서버 알림 인프라)를 명확히 유지하기 위함이다.

**검증 기준**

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

**검증**: SRS NFR-12 및 ROADMAP Phase 1~3의 단일 활성·전환·격리·복제·패키지 검증. 현재 미구현/미검증.

## ADR-014: Character Speech Interface와 표현 제어 (FR-03/04/06/13/15/21/23)

**상태**: Accepted / 2026-12-21 사용자 승인. CSI 인터뷰 Q1~Q25/Q37~Q38 및 최종 합의. 상세 규범과 추적은 [연구 명세](PDA_CSI_Research_Specification.md)를 따른다. 모델 품질·수치·개별 기능 조합은 실험 과제로 남긴다.

**목표와 결정**: 제공 TTS 모델의 제어 기능으로 캐릭터성을 부여한다. 음색/화자 정체성과 속도·억양·강세·쉼·비언어 발성의 표현 습관을 분리해 설정·평가한다. 특정 모델 문법을 공통 계약에 넣지 않는 풍부한 Speech IR, Capability Resolver, 결정론적 Expression Compiler 및 Provider Adapter를 사용한다. 최소 공통 기능으로 IR을 축소하지 않고 모델별 고급 기능을 활용하되 적용·근사·생략을 보고한다.

- 감정/기분 상태는 감정 엔진만 관리한다. Director는 기존 인격과 검증된 상태/허용 범위 안에서 구절 표현을 결정한다. VAD는 SRS 범위를 유지하고 충돌 시 감정 엔진을 우선한다. 의도는 감정과 별개여서 자신의 감정과 동일하지 않은 위로/경고도 표현할 수 있다.
- 별도 연출 LLM 없이 Dialogue LLM의 구절별 표현/의도 제안으로 시작한다. 메타데이터 누락·오류 시 기존 감정 상태와 기본 프로파일을 사용한다. 연출 지시는 검증된 템플릿과 제어값으로 생성하며 자유 형식 LLM 지시를 직접 전달하지 않는다.
- Director/Compiler는 발화 단어를 추가·삭제·재작성하지 않는다. 원문의 태그·SSML은 제어 데이터와 분리한다. 비언어 발성은 상황별 허용 목록·빈도 제한·종류별 opt-out으로 제어한다. 업무/상황 제약 > 감정/의도 > 평소 습관이며 민감한 안내/경고에서 웃음·장난을 억제한다.
- 기존 제공 음성 또는 사용 권한이 확보된 바인딩으로 시작하며 복제/음성 설계는 후속 기능이다. 초기 목표는 따뜻하고 차분한 존댓말·약한 장난기·절제된 표현이다. 프로파일 수치는 청취로 조정하며 검증된 심리 척도로 주장하지 않는다.
- 기본 폴백은 best effort로 필수 조건(원문·선택된 음성·언어)을 보존하며 선택 표현을 근사/생략한다. 사용자는 표현을 필수로 지정할 수 있다. 캐릭터 전용 대체가 없거나 필수 조건을 만족하지 못하면 텍스트로 전환한다. DSP는 기본 OFF이며 사용자 설정으로 활성화한다.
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
- 데이터 흐름: 모델이 MCP 데이터 도구를 먼저 호출해 데이터를 가져오고, 서버 렌더 도구가 위젯 ID와 그 데이터를 받아 Jinja2를 렌더한다. 사용자 직접 입력·선택에는 승인·필터를 적용하지 않고, 시스템·모델 작업도 설정된 범위에서 실행한다(ADR-017). ②는 모델이 가이드라인에 따라 선언적 JSON을 출력하고 범용 렌더러가 표시한다.
- 저장: 렌더 완료된 정제 HTML과 템플릿/가이드라인 JSON·데이터를 모두 저장한다. 모델 응답 전체는 이스케이핑 후 저장하며, 승격되지 않은 모델 생성 위젯도 다른 기기에서 렌더링된다. 일반 대화는 응답 내용 전체를 보존하고 임시 대화의 비영속 규칙은 ADR-011을 따른다.
- 렌더 실패·타임아웃 시 위젯을 생략하고 텍스트만 표시한다.
- 보안: 서버 측 Jinja2 `SandboxedEnvironment` + autoescape + `StrictUndefined`, 템플릿/렌더 크기·시간·루프 제한, `nh3` 등 허용 목록 sanitizer, 클라이언트 CSP, 필요 시 iframe sandbox를 적용한다. 이스케이핑·sanitize는 데이터가 깨지지 않는 한 데이터를 핸들링할 때마다 적용한다. 템플릿·가이드라인은 불신 데이터이며 임의 코드/플러그인을 실행하지 않는다.
- 단일 사용자 제품이며 사용자가 곧 엔드유저다. 별도의 서버(서비스) 관리자는 존재하지 않는다. 등록 템플릿·가이드라인 변경은 별도 승인 없이 자동 반영하되 검증·보안 필터를 통과해야 한다. 사용자 입력 자체에는 별도 필터를 적용하지 않는다.

**이유**: 각 데이터소스 MCP가 자기 화면 템플릿 또는 모델용 가이드라인을 제공하면 화면마다 전용 UI 코드를 반복하지 않고 모니터링·생산성·지식 화면을 일관되게 표시할 수 있다. structured 응답으로 위젯을 텍스트와 같은 응답 흐름에 배치한다.

**검증 기준**: structured parts 스키마 검증·텍스트 폴백, 텍스트 스트리밍과 위젯 완료 이벤트 순서, 세대 폐기, 3경로 렌더, 실패 시 텍스트 표시, 이중 기기 렌더, 저장·이력 재생, XSS/템플릿 주입/sanitize/CSP 테스트. 런타임 구현과 검증은 별도 이슈에서 수행한다.

## ADR-016: MCP 관리자와 데이터소스별 독립 MCP (FR-01/02/07/08/09/11/13/16, NFR-05/08)

**상태**: Accepted / 2026-12-22 사용자 승인. 이슈 #15~19, #22~29의 데이터소스·도구 연동을 대체한다.

**결정**

- 각 데이터소스는 별도의 MCP 서버로 분리 운영한다. 모니터링(HTTP/TLS, DNS·TCP·ICMP·MQTT, Prometheus/Alertmanager, SSH·컨테이너), 생산성(일정/VTODO, 리마인더, 이메일 R/W, 문서/WebDAV, 검색·날씨, 스마트홈), 지식(Knowledge Base 조회)이 대상이다. 구체 목록은 별도 이슈로 관리하고 ADR은 분류와 계약만 정한다.
- MCP 관리자는 하나다. MCP별 `widget_enabled` capability가 OFF면 일반 MCP, ON이면 위젯 MCP가 된다. ON이어도 일반 도구 목록은 함께 노출한다. 별도의 위젯 MCP 관리자나 별도 레지스트리를 두지 않으며 widget 관련 정책·감사만 네임스페이스를 분리할 수 있다.
- 위젯 MCP는 ADR-015의 Jinja2 템플릿 또는 모델용 가이드라인 프롬프트를 제공한다. 위젯 엔진은 같은 MCP 관리자 아래에서 템플릿 발견·렌더를 담당한다.
- 데이터 수집·도구 실행은 각 데이터소스 MCP가 담당하고 주기·스케줄은 기존 worker가 MCP 도구 호출로 수행한다. 사용자 직접 입력·선택과 시스템·모델 작업은 설정된 범위에서 즉시 실행된다(ADR-017). 각 MCP는 자체 자격 증명·네트워크·프로세스 경계를 가지며 STDIO/Streamable HTTP와 allowlist·타임아웃·감사 규칙(ADR-006)을 따른다. Provider/MCP 제어는 활성/비활성 토글만 존재한다.
- 템플릿·가이드라인 변경은 단일 사용자 환경에서 별도 승인 없이 자동 반영하며 검증·보안 필터를 통과해야 한다. 서버(서비스) 관리자는 없으며 사용자가 곧 엔드유저다.

**이유**: 데이터소스마다 수명주기·자격 증명·장애 격리가 다르고, 하나의 MCP에 여러 데이터소스를 묶으면 권한과 장애 범위가 커진다. MCP 관리자는 하나로 유지해 설정·정책 경험을 단순화한다.

**영향 및 검증 기준**: 각 데이터소스 MCP 등록·발견·호출, widget capability ON/OFF 전환 시 도구·위젯 노출, 위젯 템플릿/가이드라인 자동 반영, MCP 격리·자격 증명·감사, 사용자 직접 입력과 시스템/모델 작업의 즉시 실행을 검증한다. 데이터소스별 구현은 별도 이슈에서 수행한다.

## ADR-017: 사용자 책임·즉시 사용·활성/비활성 제어 (FR-01/02/06/11/16, NFR-05)

**상태**: Accepted / 2026-12-22 사용자 결정. 운영 승인·재심사·사람의 확인 대기에 관한 이전 결정을 대체한다.

**결정**

- 단일 사용자 제품이며 별도 서버 관리자를 두지 않는다. 사용자는 자신의 선택과 입력에 책임을 진다.
- 종류를 불문하고 등록·설정·활성화 후 즉시 사용·테스트한다. LangCore 캐릭터팩, AI 백엔드, Provider 타입, 모델, 음성, MCP, 도구, 스케줄러, 자동화, 알림, 백업·복원에도 같은 원칙을 적용한다.
- 사용자 직접 조작과 시스템·모델의 능동 작업에는 별도 운영 승인·재심사·사람의 확인 대기, 관리자 허가, 승인 대기 상태를 두지 않는다. 활성/비활성과 사용자 설정으로 제어한다.
- 인증, 리소스 범위, 스키마·호환성 검사, 이스케이프, 샌드박스, 중복 실행 방지와 상위 DENY는 유지한다. 기술적 오류가 발생하면 원인과 해결 방법을 표시하며 승인 대기로 바꾸지 않는다.
- 캐릭터 파일·경로·모델 업데이트에도 ID와 기존 경험을 보존한다. 다른 캐릭터의 구성 소유권을 침범하지 않으며 기존 데이터는 사용자가 지정한 persona 매핑으로 연결한다. 불명확한 데이터를 자동 공유·복제·삭제하지 않는다.

**검증 기준**: 모든 종류의 추가·변경·실행에 별도 운영 확인 단계가 없고, 활성 항목은 즉시 사용·테스트할 수 있어야 한다. 비활성 항목은 실행하지 않는다. 인증·범위·상위 DENY·중복 실행 방지 검증을 유지한다.

문서 변경은 런타임 구현 완료를 뜻하지 않는다. 기존 코드·DB·API에 남은 승인 상태와 차단 경로는 이 결정에 맞춰 별도 이행해야 한다.

### ADR-013 추가 승인: Personality 베이스 캐릭터 카드 (#56, FR-03/21)

사용자는 배경스토리·초기 설정을 담는 `캐릭터 카드`를 Personality 베이스로 저장하고 성격 말투와 함께 편집하는 방향을 승인했다. 표시 명칭은 `캐릭터 카드`이며 저장 필드 `system_prompt`는 API·저장 호환성을 위해 유지한다. 초기 베이스는 persona에 결합해 암호화 저장하고 기존 대화 Gateway의 요청에 전달한다. 기존 persona에는 값을 추정해 채우지 않는다.

편집 보정은 기존 등록 LLM + 분리된 중립 컨텍스트를 사용한다 (사용자 선택). 현재 캐릭터·대화·감정/성격 엔진을 보정 컨텍스트에 적용하지 않는다. 보정 결과는 서버 검증을 거쳐 감정/성격에 반영하며 권한·보안 정책을 변경하지 않는다. 중립 호출도 기존 단일 Gateway/소유권/취소·비용 정책을 따른다. 사용자 요청에 따라 캐릭터 카드 내용으로 성격 말투와 말하기 스타일 입력을 채우는 중립 모델 기능을 제공하며, 결과는 사용자가 확인·수정한 뒤 저장한다. 사용자는 현재 없는 영역을 이번에 구현하지 않도록 지시했다. 따라서 #56은 입력/저장/조회/사용자 편집/다음 대화의 베이스 적용을 수행한다. 중립 보정의 감정/성격 엔진 연결은 #10·#12의 미구현 인수 기준으로 남긴다. 사용자의 편집 UI 요구를 엔진 의존성 때문에 미루지 않는다.

### ADR-013 추가 승인: TTS 음성·말하기 스타일의 캐릭터 소유 (#8, #11, PR #68, FR-03/13/21)

사용자는 Provider 설정 화면에서 TTS 음성과 말하기 스타일을 결정할 수 없으며 둘 다 캐릭터에 종속된다고 확정했다. Provider는 연결·모델·STT 인식 언어만 소유하고, TTS `voice`와 `style`은 캐릭터 음성 구성(`character_bundle`)이 소유한다. Provider 편집 UI에는 두 입력을 두지 않고 캐릭터 등록·수정 화면에서 선택한다. 발화 시 서버는 활성 캐릭터의 음성·스타일만 사용하며 Provider의 TTS 옵션으로 대체하지 않는다.

`PATCH /api/v1/characters/{id}/voice`는 `expected_version`으로 경합을 거부하고, 대기·실행 중 대화가 있으면 변경하지 않으며, 변경 시 묶음 버전을 올리고 감사 로그를 기록한다. migration `0010_character_voice_options.sql`은 기존 Provider의 TTS voice/style을 참조 캐릭터로 이관한 뒤 Provider JSON에서 `tts`를 제거한다. 이 migration은 Provider 쪽 데이터를 제거하는 단방향 변경이므로 적용 전 백업과 새 서버의 schema 의존성을 확인한다.

## ADR-018: 레이아웃 프리셋과 컬러 스킨 (FR-13)

**상태**: Accepted / 2026-12-23 사용자 요청. 레이아웃 변경과 Catppuccin 기반 컬러 스킨, 사용자 커스텀 컬러 스킨을 추가한다. 구현·검증 완료를 뜻하지 않는다.

### 문제 (Problem Statement)

현재 앱은 PC에서 좌측 내비게이션과 아바타 중심 Companion 화면을 고정으로 사용하며, 색상은 `style.css`에 하드코딩되어 있다. 사용자는 화면 배치를 바꾸거나 밝은/어두운 팔레트로 전환할 수 없고, 자신이 쓰는 색을 앱에 들일 방법도 없다. 설정에서 언제든 다시 고를 수 있는 선택지가 필요하다.

### 해결 (Solution)

설정의 `화면 설정` 화면에서 내장 레이아웃 프리셋과 컬러 스킨을 고른다. 내장 레이아웃은 `default`, `topbar`, `split` 세 가지이며 선택은 즉시 적용되고 기기별로 기억된다. 컬러 스킨은 `Catppuccin/Latte`, `Catppuccin/Frappé`, `Catppuccin/Macchiato`, `Catppuccin/Mocha` 네 가지 내장 팔레트를 제공하고, 사용자는 `{SCHEME_NAME}/{PALETTE_NAME}` 이름 규칙으로 커스텀 스킨을 추가·수정·삭제해 같은 방식으로 선택할 수 있다.

### 사용자 스토리 (User Stories)

1. 사용자로서 내장 레이아웃 중 하나를 골라 앱 화면 구성을 바꾸고 싶다. 내가 쓰는 화면 크기와 보기 방식에 맞춰 쓰기 위해서다.
2. 사용자로서 설정의 화면 설정 화면에 언제든 다시 들어가 레이아웃을 바꾸고 싶다. 작업 중에도 구성을 조정할 수 있어야 하기 때문이다.
3. 사용자로서 레이아웃을 바꾸면 새로고침 없이 즉시 화면에 반영되길 원한다. 선택 결과를 바로 확인하기 위해서다.
4. 사용자로서 선택한 레이아웃이 브라우저를 다시 열어도 유지되길 원한다. 매번 다시 고르지 않기 위해서다.
5. 사용자로서 같은 계정을 쓰는 다른 기기의 레이아웃은 그대로 두고 싶다. PC와 모바일은 필요한 배치가 다르기 때문이다.
6. 사용자로서 모바일에서는 어떤 레이아웃을 골라도 하단 내비게이션을 그대로 쓰고 싶다. 좁은 화면에서 길을 잃지 않기 위해서다.
7. 사용자로서 Companion 화면에서 아바타와 대화를 나란히 보고 싶다. 대화 내용을 읽으면서 아바타 표정도 함께 확인하기 위해서다.
8. 사용자로서 저장된 레이아웃 값이 없거나 알 수 없는 값이어도 앱이 기본 레이아웃으로 정상 동작하길 원한다. 설정 오류 때문에 화면이 깨지지 않아야 한다.
9. 사용자로서 Catppuccin의 밝은 팔레트(Latte)와 어두운 팔레트(Frappé, Macchiato, Mocha) 중 하나를 골라 앱 전체 색을 바꾸고 싶다. 시간대와 취향에 맞는 화면을 쓰기 위해서다.
10. 사용자로서 컬러 스킨 이름을 `Catppuccin/Latte`처럼 스킴과 팔레트가 함께 보이는 형식으로 확인하고 싶다. 어떤 스킴의 어떤 팔레트를 쓰는지 분명히 알기 위해서다.
11. 사용자로서 컬러 스킨을 바꾸면 대화 화면, 이력, 기억, 설정 화면의 색이 함께 바뀌길 원한다. 일부 화면만 이전 색으로 남지 않아야 한다.
12. 사용자로서 어두운 팔레트를 고르면 브라우저 기본 폼 컨트롤과 스크롤바도 어두운 모드에 맞춰지길 원한다. 화면 전체의 밝기를 일관되게 유지하기 위해서다.
13. 사용자로서 커스텀 컬러 스킨을 직접 추가하고 싶다. 내가 원하는 스킴 이름과 팔레트 이름, 색 값으로 앱을 꾸미기 위해서다.
14. 사용자로서 하나의 커스텀 스킴 아래 여러 팔레트를 만들고 싶다. 예를 들어 같은 스킴 이름으로 밝은 팔레트와 어두운 팔레트를 나눠 쓰기 위해서다.
15. 사용자로서 커스텀 스킨을 추가한 뒤 바로 선택해 적용하고 싶다. 별도의 저장 확인이나 승인 절차 없이 결과를 보기 위해서다.
16. 사용자로서 커스텀 스킨의 색 값을 잘못 입력하면 어디가 잘못됐는지 즉시 알고 싶다. 잘못된 값이 화면 전체를 깨뜨리지 않아야 하기 때문이다.
17. 사용자로서 이미 있는 스킴·팔레트 이름과 겹치거나 내장 `Catppuccin` 이름을 덮어쓰면 안내받고 싶다. 어떤 스킨을 고른 것인지 헷갈리지 않기 위해서다.
18. 사용자로서 커스텀 스킨을 수정하면 그 스킨을 쓰는 화면에 즉시 반영되길 원한다. 색을 고칠 때마다 새 스킨을 다시 만들지 않기 위해서다.
19. 사용자로서 커스텀 스킨을 삭제하고 싶다. 더 이상 쓰지 않는 스킨이 목록에 남지 않아야 하기 때문이다.
20. 사용자로서 사용 중인 커스텀 스킨을 삭제하면 기본 스킨으로 안전하게 돌아가길 원한다. 존재하지 않는 스킨을 가리키는 상태가 남지 않아야 한다.
21. 사용자로서 내장 Catppuccin 팔레트는 실수로 수정하거나 삭제하지 않았으면 좋겠다. 언제든 기준 팔레트로 돌아올 수 있어야 하기 때문이다.
22. 사용자로서 화면 설정을 기본값으로 되돌리고 싶다. 이것저것 바꾼 뒤 처음 상태로 쉽게 돌아가기 위해서다.
23. 사용자로서 키보드만으로 레이아웃과 컬러 스킨을 고르고 커스텀 스킨을 편집하고 싶다. 포인터 없이도 모든 설정에 접근하기 위해서다.
24. 사용자로서 같은 브라우저의 다른 탭에서 바꾼 화면 설정이 현재 탭에도 반영되길 원한다. 탭마다 다른 설정을 보지 않기 위해서다.
25. 사용자로서 브라우저 저장소를 쓸 수 없는 환경에서도 앱이 깨지지 않고 기본 화면으로 동작하길 원한다. 제한된 환경에서도 대화는 계속 가능해야 한다.
26. 사용자로서 커스텀 스킨에 임의의 코드나 외부 스타일시트를 넣지 않고 색 값만 입력하고 싶다. 안전하고 예측 가능한 방식으로 화면을 꾸미기 위해서다.

### 구현 결정 (Implementation Decisions)

- **용어**: 레이아웃은 앱 셸과 Companion 화면의 구조 프리셋이다. 컬러 스킨은 하나의 팔레트이며 정규 표기는 `{SCHEME_NAME}/{PALETTE_NAME}`이다. 내장 스킴 이름은 `Catppuccin`이고 팔레트 이름은 공식 표기를 그대로 쓴 `Latte`, `Frappé`, `Macchiato`, `Mocha`다. 커스텀 스킨도 같은 표기 규칙을 따른다.
- **내장 레이아웃**: `default`는 현재 구성(PC 좌측 세로 내비게이션 + 주 패널, Companion 아바타 중심 오버레이, 모바일 하단 내비게이션)을 유지한다. `topbar`는 PC에서 내비게이션을 상단 가로 바로 옮기고 주 패널과 Companion을 전체 폭으로 쓰며, 모바일은 하단 내비게이션을 유지한다. `split`은 PC Companion에서 아바타 영역과 대화 패널(응답과 입력)을 좌우로 나누고, 다른 화면과 모바일은 기본 배치를 따른다. 레이아웃 선택은 앱 셸 루트의 `data-layout` 값으로 적용하고 CSS가 배치를 바꾼다. 알 수 없거나 제거된 레이아웃 ID는 오류 없이 `default`로 폴백한다.
- **내장 컬러 스킴**: `Catppuccin` 스킴에 공식 팔레트 4종을 내장한다. 각 팔레트는 공식 Catppuccin 팔레트의 26색(rosewater, flamingo, pink, mauve, red, maroon, peach, yellow, green, teal, sky, sapphire, blue, lavender, text, subtext1, subtext0, overlay2, overlay1, overlay0, surface2, surface1, surface0, base, mantle, crust)을 값으로 가진다. 값의 출처는 `https://catppuccin.com/palette/`이며 2026-12-23 확인 기준이다. Catppuccin은 MIT 라이선스이므로 배포 시 저작권 고지와 라이선스 문구를 포함한다.
- **색 토큰 계층**: 기존 하드코딩 색을 의미 토큰(배경, 표면, 테두리, 본문, 보조 텍스트, 주요 강조, 위험·경고·성공, 스테이지 배경, 포커스 등)으로 정리하고, 선택된 팔레트에서 토큰 값을 파생해 루트 CSS 사용자 속성으로 적용한다. `color-scheme`은 팔레트의 밝기 구분(Latte는 light, 나머지 내장 팔레트는 dark)에 맞춰 설정한다. 기본 선택은 현재 화면과 가장 가까운 `Catppuccin/Latte`다. 화면별로 색을 따로 하드코딩하지 않고 같은 토큰을 쓴다.
- **커스텀 컬러 스킨**: 사용자는 스킴 이름, 팔레트 이름, 밝기 구분(light/dark), 26색 값을 입력해 스킨을 추가한다. 같은 스킴 이름 아래 여러 팔레트를 둘 수 있다. 이름은 앞뒤 공백을 제거한 뒤 비어 있지 않아야 하고 `/`를 포함할 수 없으며 최대 길이를 둔다. 내장 `Catppuccin` 스킴 이름은 예약어라 커스텀 스킨이 덮어쓸 수 없고, 커스텀 스킨끼리 같은 `{SCHEME_NAME}/{PALETTE_NAME}`이 중복되면 안 된다. 색 값은 6자리 16진수 형식만 허용한다. 내장 팔레트는 읽기 전용이다. 색 대비가 낮으면 경고를 보여 주되 선택과 저장을 막지 않는다(사용자 책임, ADR-017).
- **적용과 저장**: 레이아웃, 선택한 컬러 스킨, 커스텀 스킨 정의는 한 개의 버전 있는 로컬 저장 레코드로 브라우저에 보관한다. IA §3에 따라 기기별 저장이며 서버 API, DB, migration은 추가하지 않는다. 선택 즉시 적용하고 별도 저장·승인 단계를 두지 않는다. 저장 레코드가 없거나 손상됐거나 알 수 없는 값을 가리키면 기본값(`default`, `Catppuccin/Latte`)으로 폴백하고 커스텀 스킨 정의 중 유효한 항목은 보존한다. 저장소 접근이 실패하면 메모리 상태로 동작한다. 같은 기기의 다른 탭에는 저장소 이벤트와 사용자 정의 이벤트로 변경을 전파한다. 활성 커스텀 스킨을 삭제하면 `Catppuccin/Latte`로 돌아간다.
- **설정 화면**: 설정 메뉴에 `화면 설정`을 추가하고 경로는 `/settings/appearance`로 둔다. 레이아웃 선택, 컬러 스킨 선택(스킴별 묶음), 커스텀 스킨 추가·수정·삭제, 기본값 복원을 제공한다. 내장 레이아웃과 팔레트는 미리보기 또는 이름과 함께 보여 주고 현재 선택을 표시한다. 모든 입력은 레이블과 키보드 조작을 지원하고 색만으로 상태를 구분하지 않는다. 모션 감소 설정을 존중한다.
- **보안과 격리**: 커스텀 스킨 값은 16진수 검증을 통과한 색만 CSS 사용자 속성으로 적용한다. 사용자 입력을 원시 CSS, HTML, 스크립트로 삽입하거나 외부 스타일·폰트를 불러오지 않는다. 이름은 React 텍스트로 렌더링한다. 커스텀 스킨은 임시 대화·기억과 무관하며 서버로 전송하지 않는다.
- **문서 동기화**: IA의 설정 경로와 화면 요구사항, SRS FR-13에 레이아웃·컬러 스킨 선택을 반영한다.

### 테스트 결정 (Testing Decisions)

- 좋은 테스트는 외부에서 관찰 가능한 동작을 확인한다. 레이아웃 ID 해석과 폴백, `{SCHEME_NAME}/{PALETTE_NAME}` 표기, 팔레트 검증, 저장 레코드 파싱과 폴백, 루트에 적용되는 `data-layout`과 CSS 사용자 속성, 설정 화면에서의 선택·편집·삭제·기본값 복원·새로고침 후 유지 여부를 검증한다. 내부 함수 구조나 CSS 선택자 세부 구현은 고정하지 않는다.
- **테스트 seam**: 새 seam은 두 개로 제한한다. 하나는 레이아웃·팔레트·커스텀 스킨 검증과 저장 직렬화를 담당하는 순수 모듈이고, 다른 하나는 앱 셸 루트에 `data-layout`과 색 사용자 속성을 적용하는 단일 지점이다. 설정 UI와 앱 셸은 이 두 seam만 사용한다. 순수 모듈은 기존 `apps/web/tests/avatar-preferences.test.ts`처럼 node 테스트로, 설정 흐름은 기존 `apps/web/e2e/avatar.spec.ts`, `providers.spec.ts`처럼 Playwright E2E로 검증한다.
- **단위 테스트 범위**: 내장 레이아웃 3종과 알 수 없는 ID 폴백, 내장 `Catppuccin` 팔레트 4종의 정규 이름과 26색 완전성, 기본 선택 `Catppuccin/Latte`, 커스텀 스킨 이름 규칙(공백, `/`, 예약어, 중복, 길이)과 색 형식 검증, 같은 스킴의 복수 팔레트, 손상된 저장 레코드 폴백, 활성 커스텀 스킨 삭제 시 기본값 복귀, 토큰 파생과 밝기 구분, 내장 팔레트 주요 텍스트/배경 대비 확인.
- **E2E 범위**: 설정 메뉴에서 화면 설정 진입, 레이아웃 3종 즉시 적용과 새로고침 후 유지, 모바일 폭에서 하단 내비게이션 유지, 컬러 스킨 4종 적용과 `color-scheme` 반영, 커스텀 스킨 추가·선택·수정·삭제, 잘못된 입력 안내, 기본값 복원, 다른 탭 동기화를 확인한다. 기기별 저장이므로 다른 브라우저 컨텍스트에는 선택이 전파되지 않는지도 확인한다.

### 범위 밖 (Out of Scope)

- Companion/Assistant/Dashboard/Mini/Ambient 5가지 화면 모드 전환과 다중 기기 상태 동기화(#32). 레이아웃 프리셋은 모드 전환과 별개다.
- 컬러 스킨·레이아웃의 서버 저장, 기기 간 동기화, 백업·내보내기·가져오기.
- 외부 테마 파일 가져오기, 임의 CSS·플러그인 실행, 폰트 변경.
- 캐릭터 아바타 위치·줌 설정과 모션 감소(기존 기기별 설정 유지).
- 위젯·MCP 화면의 전용 테마.
- 내장 Catppuccin 팔레트 편집.

### 추가 메모 (Further Notes)

- Catppuccin 공식 팔레트 페이지는 4개 팔레트(Latte, Frappé, Macchiato, Mocha)와 팔레트당 26색을 정의한다. 프로젝트 라이선스는 MIT다. 값은 구현 시 공식 페이지나 `catppuccin/palette` 패키지에서 다시 확인한다.
- 레이아웃 프리셋과 컬러 스킨은 독립적으로 조합할 수 있다. 예를 들어 `split` 레이아웃에 `Catppuccin/Mocha`를 적용할 수 있다.
- 기본값은 현재 화면과 가장 가까운 조합인 `default` + `Catppuccin/Latte`로 정해 기존 사용자의 첫인상을 크게 바꾸지 않는다.

### 검증 기준

내장 레이아웃 3종과 Catppuccin 팔레트 4종이 설정에서 선택·즉시 적용·새로고침 후 유지되고, 잘못된 저장 값과 삭제된 활성 스킨이 기본값으로 폴백된다. 커스텀 스킨이 `{SCHEME_NAME}/{PALETTE_NAME}` 규칙과 검증을 지켜 추가·수정·삭제·선택되며, 모든 화면이 같은 색 토큰을 사용하고 밝기 구분에 맞는 `color-scheme`을 적용한다. 키보드 조작, 모바일 하단 내비게이션, 다른 탭 동기화, 기기별 저장 분리가 확인된다. 런타임 구현과 검증은 별도 이슈에서 수행한다.

## ADR-019: 채팅 화면 UI 아키텍처 및 멀티 디바이스 컴포넌트 계약 (FR-01/02/06/07/10/13/14/17/21)

**상태**: Accepted / 2026-12-23 사용자 직접 승인. 캐릭터 중심 채팅 화면의 6대 영역 역할 분담, 현 버전 스코프, 3종 폼팩터 반응형 구조 및 프론트엔드 컴포넌트 계약을 확정한다. 런타임 구현·검증 완료를 뜻하지 않는다.

### 문제 (Problem Statement)

초기 IA(`docs/IA.md`)는 5개 화면 모드(`Companion`/`Assistant`/`Dashboard`/`Mini`/`Ambient`) 전환, 헤더 내 임시 대화 토글·Gateway 상태, 캐릭터 주변 감정/TTS 오버레이 등을 전제했으나, 캐릭터 중심 채팅 화면을 데스크톱(16:9)·폴더블(4:3)·모바일 PWA(9:16)로 구체화하는 과정에서 다음 문제가 드러났다.

1. 사이드바 앱 로고/명칭, 상단 5모드 스위처·중복 Gateway 표시, 캐릭터 위 TTS/감정 수치 오버레이가 캐릭터 몰입 경험을 방해한다.
2. `ADR-015`의 LLM 구조화 위젯을 대화 말풍선과 분리해 안정적으로 노출하고 다음 위젯이 올 때까지 유지하면서 스크롤할 전용 영역 계약이 필요하다.
3. 데스크톱, 폴더블 펼침(4:3, 중앙 힌지 회피), 모바일 PWA(9:16)에서 동일한 프론트엔드 컴포넌트와 디자인 토큰(`ADR-018`)을 재사용할 기준 설계가 필요하다.

### 결정 사항

#### 1. 현 버전 채팅 UI 스코프 (사용자 확정)
- **단일 `Companion` 모드 유지**: 현 버전 채팅 화면은 캐릭터 중심 `Companion` 구성만 유지하고 5모드 스위처는 렌더링하지 않는다.
- **임시 대화 UI 배제**: 현 버전 채팅 상단바에서 `임시 대화` 토글을 제외한다(백엔드 보존·비영속 계약은 `ADR-011` 유지, UI 노출은 후속 확장 범위).
- **표현 상태·TTS 오버레이 제거**: 채팅 화면에 감정 수치(`Valence`/`Energy`) 카드와 `TTS 대기 · 립싱크 준비` 플로팅 위젯을 두지 않는다. 감정·발화 표현은 Live2D 표정/모션/립싱크(`ADR-014`)로만 반영한다.

#### 2. 데스크톱(16:9, 기준 `1440×900`) 6대 영역 역할 계약
| 영역 | 컴포넌트 | 핵심 규칙 |
| --- | --- | --- |
| **1. 왼쪽 사이드바** | `AppSidebar` | 메뉴 역할 수행 및 접기/펼치기(`<` 토글, 기기별 저장). **앱 로고와 앱 이름을 표시하지 않는다.** 하단에 `설정`, `Gateway 1/1`(`ADR-003`), `정상 · WS` 상태를 통합 배치한다. |
| **2. 메인 상단바** | `ChatTopBar` | **현재 대화 주제를 30자 이내로 표시**(초과 시 말줄임 + 툴팁)하고 우측 음소거 아이콘만 둔다. `임시 대화`, 5모드 스위처, Gateway 상태를 제외한다. |
| **3. 컴패니언 왼쪽 위젯 영역** | `WidgetRail` | 표현 상태를 표시하지 않는다. LLM이 반환한 구조화 위젯(`ADR-015`)을 렌더링하며 **다음 위젯 데이터가 올 때까지 마지막 위젯을 유지(Sticky)**한다. 영역 내부 독립 세로 스크롤을 지원한다. |
| **4. 중앙 컴패니언 영역** | `CompanionStage` | Live2D 캐릭터 순수 히어로 뷰포트. `TTS 대기 · 립싱크 준비` 오버레이를 제거한다. 캐릭터 위치·줌은 기기별 저장한다(`IA.md §3`). |
| **5. 컴패니언 대화목록 영역** | `ChatDrawer` | `대화` 헤더 + `접기 >` 토글, 단일 Main 인격 대화 스트림 및 근거 칩(`Prometheus`·`CalDAV`·`장기 기억`)을 유지한다. 내부 전문 역할명·raw reasoning은 노출하지 않는다(`ADR-001`). |
| **6. 하단 채팅 입력 영역** | `ChatComposer` | 텍스트 입력, 상태 캡션(`마이크 꺼짐 · 원문 30일 보관`), `첨부`, **`화면 공유`**, `음성 · PTT`, `전송`(스트리밍 중 `중단`)을 제공한다. `화면 공유`와 마이크는 사용자 명시 시작 + 활성 시 적색 상태 및 원클릭 중지를 강제한다(`FR-06/17`). |

#### 3. 멀티 디바이스 반응형 브레이크포인트 계약
- **Desktop (`>= 1280px`, 16:9, `1440×900`)**: 접이식 `AppSidebar` + 스크롤형 `WidgetRail` + 중앙 `CompanionStage` + 접이식 `ChatDrawer` + 하단 `ChatComposer`.
- **Foldable / Tablet (`768px–1279px`, 4:3, `1024×768`)**: 접이식 `AppSidebar` + 좌측 `CompanionStage` + **중앙 힌지 회피 거터** + 우측 통합 `ChatDrawer`·스크롤형 `WidgetRail` + 우측 하단 엄지 동선 `ChatComposer`.
- **Mobile PWA (`< 768px`, 9:16, `390×844`)**: 30자 주제 `ChatTopBar` + 상단 `CompanionStage`(`Viewport=Compact`) + 드래그 가능 하단 메시지·위젯 시트(`BottomSheet`) + `ChatComposer`(첨부·`화면 공유`·`PTT`·`전송`) + 5탭 `MobileTabBar`(`대화`·`인박스`·`일정`·`서버`·`더보기`; `Gateway`/`WS`와 `설정`은 `더보기`에 수납).

#### 4. 컴포넌트 분해 및 토큰·기존 ADR 연계
- **색·레이아웃 토큰**: 화면별 하드코딩을 금지하고 `ADR-018`의 의미 토큰 계층(`--color-bg-*`, `--color-border-*`, `--color-text-*`, `--color-accent-*`, `--color-status-*`)과 공통 간격·반경 토큰(`spacing/4..24`, `radius/sm..full`)을 사용한다.
- **프론트엔드 핵심 컴포넌트 단위**: `AppSidebar`, `ChatTopBar`, `WidgetRail`(+ `ADR-015` 렌더러 슬롯), `CompanionStage`(`Viewport=Stage|Compact`), `ChatDrawer`, `ChatMessage`(`Role=User|Assistant`), `ChatComposer`(`Layout=Desktop|Fold|Mobile`), `MobileTabBar`, Atomic UI(`Button`, `Badge`, `StatusChip`, `NavItem`, `MobileTabItem`).
- **보안·정책 연계**: 위젯은 `ADR-015`의 읽기 전용 규칙을 따르며 운영 승인·확인 대기를 두지 않는다(`ADR-017`). 서버 L2 읽기 전용·상위 `DENY`(`ADR-006`) 및 `화면 공유`/마이크 명시적 옵트인(`FR-17`)을 UI에서 일관되게 표시한다.
- **Figma 디자인 기준**: Desktop / Fold / Mobile 3종 페이지와 토큰·컴포넌트 라이브러리는 프로젝트 Figma 파일(`https://www.figma.com/design/u02npeAI4fEc4z7jJ8YDXl/PDA`)에 반영한다.

### 범위 밖 (Out of Scope)

- 5모드(`Assistant`/`Dashboard`/`Mini`/`Ambient`) 전환 UI 및 다중 기기 화면 상태 동기화.
- 채팅 상단바 `임시 대화` 토글 UI(현 버전 배제, 후속 단계 재검토).
- 상호작용형 위젯 액션/모달(`ADR-015` 별도 ADR 대상) 및 `ADR-017`에서 제거된 런타임 운영 승인 게이트.

### 검증 기준

Desktop(16:9), Foldable(4:3), Mobile PWA(9:16) 구현 시 6대 영역 역할(사이드바 브랜드 미표시·접기·하단 상태, 30자 주제 상단바, 표현 상태 미표시·Sticky 스크롤 `WidgetRail`, 오버레이 없는 `CompanionStage`, `ChatDrawer`, `화면 공유` 포함 `ChatComposer`)이 일치하고, `ADR-018` 색 토큰 전환 및 키보드·모션 감소 접근성이 유지되어야 한다. 런타임 구현과 테스트는 별도 이슈에서 수행한다.

## ADR-020: 캐릭터 카드 채우기에서 말하기 스타일 제외 (FR-03/21)

**상태**: Accepted / 2026-12-23 사용자 직접 지시. #56이 구현한 채우기 기능 중 말하기 스타일(style) 채우기를 provider별 적용 방법 연구가 완료될 때까지 제외한다.

### 문제

채우기는 하나의 중립 모델 호출로 성격 말투(tone)와 말하기 스타일(style)을 함께 채웠다. 말하기 스타일은 선택한 TTS 모델이 지원하는 경우에만 적용되고 provider마다 받는 형식과 지원 범위가 다르다. 지원 방식이 확정되기 전에 추출한 스타일을 저장해도 실제 발화에 반영되는 방식을 보장할 수 없다.

### 결정 사항

- 중립 컨텍스트 채우기는 성격 말투(tone)만 요청·검증·반환한다. 프롬프트·파서·API 응답 스키마에서 style을 제거한다.
- 말하기 스타일 입력 필드와 저장·적용 경로는 그대로 두고 사용자가 직접 입력한 값만 사용한다. 기존 저장값을 지우지 않는다.
- provider별 연구(#87)가 완료되고 사용자가 재활성화 설계를 승인하면 style 채우기를 복원한다.

### 범위 밖

- 중립 보정·감정/성격 엔진 연동(#10·#12)은 그대로 미구현 상태로 둔다.
- 성격 말투 채우기·저장·다음 대화 적용(#56)은 변경하지 않는다.

### 검증 기준

채우기 API 응답에는 tone만 포함되고 UI는 tone만 채우며, 말하기 스타일 입력 필드는 수동 입력으로 남는다. 관련 단위·API 테스트와 lint·typecheck·build가 통과한다.


## ADR-021: 메일 송수신 라이브러리와 용도별 정책 (FR-11/16/18, NFR-05/08)

**상태**: Accepted / 2026-12-24 사용자 지시. 관련 이슈: #61 하위 Mail MCP 이슈.

### 결정

- 메일 송수신 라이브러리는 송신(SMTP)과 수신(IMAP)을 모두 제공한다. 라이브러리 자체는 정책을 제한하지 않는다.
- 프로젝트 내 사용 용도는 두 가지이며, 정책은 라이브러리가 아니라 호출 경로(용도)에 적용한다.
  1. **사이드채널 알림**: 송신만 허용한다. 수신·검색·읽음 처리는 불가.
  2. **MCP**: 읽기/쓰기 모두 가능하다. 단, 계정별 R/W 설정(`read`/`write`)으로 제어한다.
- 수신자 화이트리스트를 서버 설정에 두고 송신이 허용된 모든 경로에 공통 적용한다. 화이트리스트 미설정 시 발송을 거부한다(fail closed).
- 읽음 처리는 기본 non-mutating(`BODY.PEEK`)이며, 계정 `read`가 켜진 MCP 경로에서 `mark_read=True`일 때만 명시적으로 `\Seen`을 설정한다.
- MCP 전송은 STDIO와 Streamable HTTP를 모두 지원한다. 자격 증명은 암호화 저장·redaction하고 메일 내용은 불신 데이터로 취급한다.
- 이 결정은 ADR-006의 "이메일 read-only MCP" 및 "이메일 write 고정 DENY" 문구를 대체한다. 이메일 삭제·이동과 운영 L2는 고정 상위 금지로 유지한다.

### 이유

실제 메일 사용에는 수신 요약뿐 아니라 계정별 제한 발송과 알림용 송신이 필요하다. 라이브러리를 용도 중립적으로 두고 호출 경로에서 정책을 강제하면, 같은 구현으로 사이드채널 알림의 송신 전용과 MCP의 계정별 R/W를 모두 표현하면서 상위 DENY와 화이트리스트를 유지할 수 있다.

### 검증 기준

- 계정 모드(SMTP+IMAP/SMTP만/IMAP만), 사이드채널 송신 전용 거부, 계정별 R/W 허용·거부, 화이트리스트 거부, `BODY.PEEK` 보존과 `mark_read=True`의 명시적 플래그 변경, 자격 증명 비노출·redaction, STDIO/HTTP 기동을 mock 기반으로 검증한다.
- SRS FR-16·AGENT_SPEC SA·SECURITY 문구가 이 결정과 일치하는지 검토한다.

## ADR-022: MCP 입력 데이터의 디시전 모델 필터링과 프로바이더 어댑터 계층 (FR-11/16, NFR-05/13)

**상태**: Accepted / 2026-12-24 사용자 요청. 요구사항 원문은 [decision-model-provider-requirements.md](decision-model-provider-requirements.md). 런타임 구현·검증 완료를 뜻하지 않는다.

### 문제

MCP 데이터소스(메일, web-fetch, 문서, 검색, 위젯 설명, tool result 등)에서 LLM으로 들어오는 데이터에는 프롬프트 인젝션, 보안에 위험한 명령 지시, 스팸이 섞일 수 있다. 지금은 이를 그대로 LLM 컨텍스트에 넣는다. 또 필터에 쓰려는 디시전 모델 엔진은 `/v1/decisions` 리소스 지향 REST와 `/typesafe/v1/systemone` 타입 안전 RPC라는 서로 다른 프로토콜을 사용해, 호출자가 엔진별 경로·스키마·에러 코드 차이를 매번 처리해야 한다.

### 결정 사항

- **디시전 모델 프로바이더 어댑터 계층 도입**: 이기종 디시전 모델 API를 단일 내부 인터페이스(`DecisionClient`, Canonical Model)로 추상화하는 독립 패키지(예: `packages/decision-providers`)를 둔다. 기존 AI Provider(llm/stt/tts/embedding/vision) 계약(ADR-003/012)과 분리한다. 디시전 모델은 모델 추론이 아니라 판정 도메인이기 때문이다.
- **단일 진입점과 OCP**: 호출자는 `DecisionClient`를 통해서만 의사결정을 요청하고 구체 어댑터에 직접 의존하지 않는다. 어댑터는 `evaluate`, `batchEvaluate`, 선택적 `getDecision`, `healthCheck` 공통 계약을 구현한다. 신규 엔진은 어댑터 등록과 설정 추가만으로 확장하고 호출부·코어 라우터를 수정하지 않는다.
- **두 어댑터**: `RestDecisionProvider`(`/v1/decisions` 계열: `POST /v1/decisions`, `POST /v1/decisions:evaluate`, `:batchEvaluate`, `GET /v1/decisions/{id}`)와 `TypesafeSystemOneProvider`(`/typesafe/v1/systemone`: HTTP/JSON 트랜스코딩 또는 네이티브 gRPC `typesafe.v1.SystemOne/Decide`)를 구현한다. 경계 변환(Anti-Corruption Layer)은 어댑터 내부에서 완결해 엔진 응답·에러 구조가 코어로 새지 않게 한다.
- **필드 매핑과 타입 변환**: Canonical 필드를 각 프로바이더 규격으로 매핑한다(요구사항 문서 §4.2 표를 계약으로 채택). `subject.entityId`의 String→Int64 파싱·검증을 SystemOne 어댑터에서 필수 수행한다. `features.*`는 REST에서 `context.*`(snake_case), SystemOne에서 고정 스키마(`payload.*`, `segment_code`/`metrics`/`flags`)로 구조화한다.
- **정적 스키마 사전 검증**: TypesafeSystemOneProvider는 원격 전송 전 Protobuf/JSON Schema로 필수 필드·자료형·enum을 검증하고, 불일치 시 원격 호출 없이 `DECISION_INVALID_INPUT`을 즉시 반환한다.
- **헤더·멱등성·버전 라우팅**: `X-Request-Id`·`X-Trace-Id` 자동 주입·전파, `/v1/decisions` 호출 시 `Idempotency-Key` 생성·전달, `requestId` 미입력 시 UUID v4 생성, `timestamp`는 ISO-8601 UTC(`Z`) 강제. `modelVersion`/`policyName`/`experimentBucket`을 프로바이더 규격 본문으로 매핑한다.
- **에러 정규화**: HTTP 4xx/5xx·gRPC 상태 코드를 표준 내부 에러 코드(`DECISION_INVALID_INPUT`, `DECISION_UNAUTHORIZED`, `DECISION_MODEL_NOT_FOUND`, `DECISION_TIMEOUT`, `DECISION_RATE_LIMITED`, `DECISION_PROVIDER_UNAVAILABLE`, `DECISION_INTERNAL_ERROR`)로 일원화한다(요구사항 문서 §4.3 표 채택).
- **복원력·타임아웃**: 프로바이더 단위 독립 서킷 브레이커(최근 1분 실패율 50% 이상·최소 20건 기준 개방), 일시적 장애(`DECISION_PROVIDER_UNAVAILABLE`, `DECISION_RATE_LIMITED`)에 한해 최대 2회 지수 백오프+jitter 재시도, 클라이언트 오류 즉시 실패. 폴백은 기본 안전 의사결정 반환 / 보조 프로바이더 페일오버 / 명시적 예외 전파(Fail-Fast) 중 설정 선택. `options.timeoutMs`는 프로바이더 최대 상한으로 클램핑해 하위 네트워크 클라이언트 데드라인에 버퍼(예: +20ms)와 함께 전파한다.
- **요청 큐·동시성·버퍼**: 디시전 프로바이더로 들어오는 요청은 내부 리퀘스트 큐로 처리한다. 큐는 프로바이더별 **동시성(concurrency)** 과 **버퍼 크기(buffer size)** 설정으로 제어한다. **기본 동시성은 1, 기본 버퍼 크기는 20**이다. 동시성은 동시 실행 호출(worker 슬롯) 수의 상한이며 기본 1이면 순차 실행된다. 버퍼 크기는 대기 중인 요청 수의 상한이며, 버퍼가 가득 찬 상태의 추가 요청은 무한정 쌓지 않고 명확한 에러(`DECISION_QUEUE_FULL`)로 거부한다. 두 값은 코드 외부 설정으로 분리해 무중단으로 조정한다. 큐 처리량·대기열 길이·거부 건수·슬롯 사용량을 메트릭으로 노출한다.
- **섀도우 모드**: 네이티브 `shadow_mode` 지원 시 그대로 전달, 미지원 시 비동기 복제 호출 후 로그·메트릭에만 기록하고 주 응답 지연에 영향을 주지 않는다. 운영 경로로 예외를 전파하지 않는다.
- **인증·설정·관측성**: 프로바이더별 인증(Bearer, Service Token, mTLS) 독립 설정과 만료 토큰 자동 갱신, 비밀은 write-only 암호화 secret 참조로 관리한다. 엔드포인트·타임아웃·재시도·서킷 임계치·모델 매핑을 코드 외부 설정으로 분리하고 설정 리로드를 지원한다. `decision_adapter_requests_total`, `decision_adapter_latency_ms`, `decision_adapter_circuit_state`, `decision_adapter_fallback_total`, 큐 지표(`decision_adapter_queue_depth`, `decision_adapter_queue_rejected_total`, `decision_adapter_inflight_slots`)을 태그와 함께 노출한다. 디버그·감사 로그에서 `Authorization` 헤더와 지정 PII `features` 필드를 마스킹·해싱한다.
- **필터 정책 소비 경계**: 어댑터 계층은 판정 결과(outcome, score, reasons)만 제공한다. MCP 데이터를 통과·차단·격리하는 정책 적용은 호출자(향후 MCP intake 지점)가 담당한다. 이번 결정은 판정 계층과 그 계약까지 정의하고, MCP intake 지점 실제 연결은 후속 이슈로 남긴다.
- **기존 불변식 유지**: 단일 LLM Gateway·단일 슬롯(ADR-003), 상위 DENY(ADR-006), 외부 데이터 불신(ADR-006/016), 사용자 책임·즉시 사용(ADR-017)을 완화하지 않는다. 디시전 모델 호출은 AI Provider 슬롯과 별개 경로로 동작하며 LLM 요청 슬롯을 점유하지 않는다.

### 이유와 대안

외부 MCP 데이터를 LLM에 넣기 전에 판정 계층으로 걸러 프롬프트 인젝션·위험 명령·스팸 위험을 낮춘다. 이기종 엔진을 단일 Canonical 계약 뒤로 숨겨 호출부를 안정시키고 엔진 교체·추가를 설정만으로 가능하게 한다. 대안으로 기존 AI Provider 레지스트리에 decision capability를 추가하는 방식을 검토했으나, AI Provider를 모델 추론 기능으로 한정한 ADR-003/012 경계와 슬롯 불변식을 흐리므로 독립 패키지로 분리한다.

### 검증 기준

요구사항 문서 §6의 검증·인수 기준을 따른다: 매핑 단위 테스트(필수·선택 필드, `entityId` String→Int64, 헤더 주입 100% 일치), 스키마 단위 테스트(원격 호출 0회, `DECISION_INVALID_INPUT` 즉시 반환), 모의 서버 통합 테스트(에러 정규화 매핑표 100% 준수·타임아웃 준수), 복원력 테스트(재시도·서킷 개방/반개방·폴백·복구 후 닫힘), 큐·동시성 테스트(기본 동시성 1의 순차 처리, 동시성 N에서 동시 실행 호출 수가 N을 넘지 않음, 기본 버퍼 20의 수용 한계와 버퍼 가득 찬 상태의 명확한 거부 에러, 동시성·버퍼 설정 변경의 무중단 반영), 섀도우 모드 테스트(보조 장애 시 주 응답 지연 증가 5ms 이하), 보안·로깅 테스트(민감정보 평문 노출 0건, 모든 요청 로그에 `traceId`·`requestId` 포함). 테스트 seam은 `DecisionClient` Canonical 경계 하나로 제한한다. 실제 디시전 엔진·외부 서비스 실연동은 사용자 허용 범위에서만 수행하고 CI는 Mock을 사용한다.

### 범위 밖

- MCP 데이터소스·통합 자체의 구현과 MCP intake 지점에 필터를 실제로 연결하는 작업.
- 기존 AI Provider 레지스트리·테이블 확장과 필터 판정 결과 UI.
- 디시전 모델 자체의 학습·튜닝·프롬프트 설계.

## ADR-023: SQLAlchemy 전면 도입, 비동기 Alembic 마이그레이션, raw SQL 금지 (FR-09/24~26, NFR-05/10)

**상태**: Accepted / 2026-12-24 사용자 지시. 관련 작업: 이 결정을 따르는 저장소 계층 전환 이슈. 구현·검증 완료를 뜻하지 않는다.

### 결정

- **SQLAlchemy 2.x 비동기 전면 도입**: PostgreSQL 접근은 `create_async_engine` + `async_sessionmaker`(`postgresql+asyncpg` 드라이버) 기반 SQLAlchemy 2.0 asyncio ORM/Core 표현식으로 전환한다. 현재 `asyncpg` 풀·커넥션 직접 사용을 모두 대체한다. 풀 생성 지점(API 서버, 인증 프로세스, 워커/채팅 리소스)은 공용 엔진·세션 팩토리로 통합한다.
- **SQLite 슬롯 저장소**: `llm_slot`의 SQLite 접근은 별도의 SQLAlchemy 비동기 인스턴스(`sqlite+aiosqlite`)로 전환한다. PostgreSQL 엔진·세션과 섞지 않고 독립 엔진/세션과 독립 마이그레이션을 사용한다.
- **비동기 Alembic**: 마이그레이션은 Alembic 비동기 `env.py`(async engine + `run_sync`)로 전환한다. 현재의 SQL 파일 분할·실행기와 `schema_version` 테이블은 제거하고 Alembic `alembic_version`만 사용한다. 새 마이그레이션은 Alembic이 생성한다.
- **기존 마이그레이션 기준선**: 기존 `0001`~`0018` 마이그레이션은 Alembic revision으로 전환하고 revision ID는 원본 파일 이름의 해시를 사용한다. `schema_version` 테이블 생성·`INSERT`·검증·`range(1,19)` 가드는 마이그레이션과 런타임에서 제거한다. 기존(레거시) DB의 상태는 무시하며, Alembic 이력이 없는 기존 DB를 자동으로 채택·stamp하지 않는다.
- **raw SQL 금지**: 애플리케이션 코드에서 raw SQL 문자열, prepared statement 직접 작성, `text()`/`exec_driver_sql`/`session.execute("<SQL>")` 같은 raw SQL 사용을 금지한다. SQLAlchemy Core/ORM 표현식, 함수, 타입, 사용자 정의 타입으로 표현한다. Alembic 마이그레이션 내부(DDL, `DO $$`, 뷰, 확장, 데이터 이행)는 이 금지의 예외로 둔다.
- **예외 절차**: raw SQL이 불가피하다고 판단되면 사용자의 명시적 승인을 받고 ADR에 근거를 기록한 뒤에만 사용한다. 승인·ADR 없는 raw SQL은 코드 리뷰에서 거부한다.
- **테스트 seam 전환**: 테스트는 SQLAlchemy 엔진/세션 기준으로 전환하고, DB 인스턴스는 기존처럼 PGlite(pgvector 포함)를 사용한다. `asyncpg` 풀/커넥션을 흉내 내는 가짜 객체와 SQL 문자열 단언은 제거하고 외부 동작(저장 결과·트랜잭션·에러 매핑)을 검증한다.
- **문서 동기화**: `docs/DATA_MODEL.md`를 SQLAlchemy 기준(ORM 모델·타입·제약·Alembic 마이그레이션 운영)으로 갱신한다.

### 이유

- 현재 저장소 계층은 `asyncpg` SQL 문자열이 14개 모듈에 분산되어 있어 스키마 변경·타입 검증·테스트가 취약하고, `migrations.py`가 SQL을 직접 파싱·실행한다.
- SQLAlchemy 2.0 asyncio와 Alembic 비동기 마이그레이션으로 스키마 정의와 쿼리를 타입 있는 단일 모델로 관리하고, 마이그레이션 이력·롤백을 표준 도구로 운영한다.
- raw SQL 금지를 명시하고 예외를 ADR로 통제하면 pgvector 연산자·PostgreSQL 전용 함수 같은 불가피한 표현을 근거와 함께 관리할 수 있다.

### 결과

- `asyncpg` 직접 의존은 SQLAlchemy 드라이버 내부로 한정된다. `sqlalchemy[asyncio]`, `alembic`, `greenlet`, `aiosqlite` 의존성 추가와 ARM64 호환 검토가 필요하다.
- `alembic_version`이 유일한 스키마 이력 테이블이 된다. 기존 `schema_version` 기반 가드와 테스트 기대값은 제거·갱신한다.
- 배포 초기화 경로(`docker-entrypoint-initdb.d` 마운트)는 Alembic 실행 방식으로 대체해야 한다.
- pgvector 타입·연산자, `tsvector` 검색, `FOR UPDATE`, advisory lock, CTE·`RETURNING`·`ON CONFLICT` 같은 PostgreSQL 기능은 SQLAlchemy 표현식·커스텀 타입·함수로 구현하고, 필요 시 ADR 예외를 따른다.

### 검증 기준

- 저장소 계층 단위/통합 테스트가 PGlite 위에서 SQLAlchemy 세션으로 통과한다.
- 마이그레이션 테스트가 빈 DB에서 Alembic `upgrade head`로 전체 스키마를 만들고, 재실행이 no-op이며, 기존 SQL 마이그레이션과 동등한 스키마(테이블·제약·인덱스·뷰·확장)를 생성함을 검증한다.
- `schema_version` 테이블·참조가 코드·마이그레이션·테스트에서 제거되었음을 검증한다.
- raw SQL 문자열 사용이 애플리케이션 코드에 없음을 정적 검색으로 검증한다(Alembic 디렉터리 예외).
- SQLite 슬롯 저장소가 독립 SQLAlchemy 인스턴스로 동작하고 기존 슬롯 동시성·복구 테스트를 통과한다.
- API·워커·인증 프로세스 기동과 기존 PostgreSQL 통합 테스트가 회귀 없이 통과한다.
