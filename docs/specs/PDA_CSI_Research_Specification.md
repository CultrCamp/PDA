# PDA Character Speech Interface (CSI)

> Research Specification · v0.3 · 2026-12-21 · 설계 합의 확정·관련 명세 동기화 / 구현·실험 미완료

## 1. 연구 목적과 승인 범위

제공되는 TTS 모델의 제어 기능을 활용해 PDA의 음성에 캐릭터성을 부여하는 것이 가장 큰 목적이다. 음색/화자 정체성과 속도·억양·강세·쉼·웃음 등 표현 습관을 분리하여 설정·평가한다. 공통 의미론적 계약으로 캐릭터의 표현 의도를 유지하면서 각 모델의 고급 제어를 활용한다. 모델마다 표현 품질이 다를 수 있으며, 음성 정체성의 완전한 동일성은 보장하지 않는다.

2026-12-21 CSI 인터뷰 Q1~Q38과 최종 합의 및 문서 반영 승인을 근거로 v0.1 초안을 갱신했다. 본 문서의 확정 결정은 [SRS](../srs/README.md)의 FR-03/04/06/08/10/13/15/21/22/23, NFR-11/12 및 [ADR-013](../adrs/ADR-013.md), [ADR-014](../adrs/ADR-014.md)와 연결된다. 기존 단일 저장 인격·다중 외형 교체 방향은 여러 캐릭터 묶음 저장·전역 단일 활성으로 대체한다.

설계 결정은 확정이지만 예제 수치·세부 스키마·API 기능 조합·음성 품질·성능은 검증 대상이다. 실제 합성·청취·교차 엔진·실기기 검증은 수행하지 않았다. 인터페이스 동작만으로 연구 완료를 주장하지 않는다. 아래 미확정 항목을 승인된 설계와 혼동하지 않는다.

## 2. 연구 질문 및 가설

| ID | 연구 질문 | 가설 |
|---|---|---|
| RQ-01 | 모델 제어로 원하는 캐릭터성을 부여할 수 있는가? | 같은 음성에서 캐릭터 표현 정책을 적용하면 기본 TTS보다 원하는 캐릭터에 가까워질 수 있다. |
| RQ-02 | 캐릭터성과 현재 감정을 구분할 수 있는가? | 기본 표현과 감정·의도를 분리하면 중립 상태에서도 정체성을 유지할 수 있다. |
| RQ-03 | 모델 변경 시 음성 정체성을 유지할 수 있는가? | 설정된 모델별 바인딩으로 유사성을 높일 수 있으나 동일성은 보장하지 않는다. |
| RQ-04 | 스트리밍과 표현 품질을 양립시킬 수 있는가? | 문장/자연스러운 구절 단위 IR과 세션 합성으로 초기 지연과 경계 품질을 조절할 수 있다. |
| RQ-05 | 기능 차이와 장애를 안전하게 처리할 수 있는가? | Capability 협상과 명시적 손실/폴백으로 필수 조건을 보존할 수 있다. |
| RQ-06 | 별도 연출 LLM 없이 충분한 품질을 달성할 수 있는가? | Dialogue LLM의 제안과 결정론적 Director가 초기 구현에 충분할 수 있다. |

## 3. 확정 설계 원칙과 캐릭터 결합

- TTS는 표현의 렌더링 엔진이다. 캐릭터 인격은 기존 인격 계층, 모든 감정·기분 상태는 기존 감정 엔진이 관리한다.
- `캐릭터 = Live2D 모델 1개 + 성격 프로파일 1개 + 음성 구성 1개`를 1:1:1로 결합한다. Speech Model은 TTS 엔진 자체가 아니라 엔진·음성 ID·발화 프로파일·매핑을 묶은 캐릭터 전용 음성 구성을 뜻한다.
- 고정 `character_id`는 파일명/경로와 독립적이다. 구성 요소를 버전 관리하며 같은 캐릭터의 모델 파일 업데이트는 ID와 경험을 유지한다. 같은 TTS 엔진을 여러 캐릭터에서 사용할 수 있다.
- 여러 캐릭터를 저장·생성·전환하되 활성 캐릭터는 서버 전체에서 하나이며 모든 기기에 동기화한다. 기기별 독립 캐릭터/병렬 인격 실행을 제공하지 않는다. Main만 활성 인격을 표현한다.
- 캐릭터별 고정 핵심 성격은 사용자만 편집·버전 변경한다. 자동 성장은 세부 말투·취향·습관·관계 표현에 제한하며 다른 캐릭터나 공통 권한 정책을 바꾸지 못한다.
- 공통 IR에 모델별 태그/프롬프트 문법을 넣지 않는다. IR을 최소 공통 기능으로 축소하지 않으며 모델별 고급 기능을 활용하고 적용·근사·생략을 보고한다.
- 원문 단어·의미, 설정된 음성 및 언어 등 필수 조건을 표현 효과보다 우선한다. 사용자 정의 매핑은 검증된 선언형 데이터로 제한한다.
- 단일 사용자, 중앙 LLM Gateway(개인 OpenAI-compatible 소스)의 동시 활성 LLM 요청 1개, 상위 DENY, 임시 모드, 삭제/TTL 및 Provider별 사용량 제한(무제한 포함)을 유지한다. 캐릭터 추가로 별도 에이전트나 구독 실행기를 만들지 않는다.

### 3.1 기억과 관계 경계

| 범위 | 대상 | 규칙 |
|---|---|---|
| 사용자 공유 | 사용자 기본 정보·선호, 일정·할 일, 개인 지식, 인프라 정보 | 기존 권한·출처·TTL·삭제 정책을 적용한다. |
| 캐릭터별 | 성격 변화, 감정 상태, 친밀도·관계 이력, 자기 기억 | 캐릭터별로 분리하고 다른 캐릭터의 경험으로 승격하지 않는다. |
| 캐릭터별 대화·일화 | 대화 원문과 일화 기억 | 원래 캐릭터와 출처를 보존하고 다른 캐릭터의 자동 조회를 기본 차단한다. |

전환/모델 업데이트로 기존 기억을 삭제하거나 덮어쓰지 않는다. 캐릭터 복제는 외형·성격·음성 설정만 복사하고 감정·관계·대화·일화·자기 기억 등 경험 상태는 새로 시작한다. 새 캐릭터도 사용자 공유 영역에는 기존 정책에 따라 접근한다. 임시 모드에서는 어느 공유/캐릭터 범위에도 장기 기억 추출·인격/관계 학습·원문 영구 저장을 수행하지 않는다.

### 3.2 전환과 설정 버전

전환 대상 묶음을 먼저 검증·로딩하고 한 번에 활성화한다. 실패 시 기존 묶음을 유지한다. 성공 전환 시 기존 답변·음성·연출을 중단하고 이전 세대의 지연 오디오/표정 이벤트를 폐기한다. 새 캐릭터의 다음 발화부터 시작하며 외부 업무를 자동 재실행하지 않는다. 로컬 재생 중단은 원격 LLM 요청의 종료 확인이나 Gateway 슬롯 해제를 뜻하지 않는다.

발화마다 캐릭터·성격·음성·매핑의 버전을 고정한다. 일반 설정 변경은 현재 발화를 기존 설정으로 마친 뒤 다음 발화부터 적용하고, 캐릭터 전환에는 즉시 중단 규칙을 적용한다.

## 4. 아키텍처와 책임

```mermaid
flowchart TD
    K[Active Character and Version] --> P[Persona Engine]
    K --> V[Speech Configuration and Bindings]
    P --> L[Dialogue LLM]
    P --> D[Speech Director]
    G[Emotion Engine] -->|Validated state and limits| D
    L -->|Text and metadata proposals| D
    D --> IR[Speech IR and Direction Plan]
    IR --> C[Capability Resolver]
    M[Capability Manifest] --> C
    V --> C
    C --> E[Expression Compiler]
    T[Validated Mapping Templates] --> E
    E --> Q[Qwen Adapter]
    E --> F[Other Provider Adapter]
    E --> S[SSML or Basic Adapter]
    Q --> B[Speech Event Bus]
    F --> B
    S --> B
    B --> A[Audio Playback Clock]
    B --> U[Usage and Telemetry]
    IR --> X[Live2D Direction]
    B -->|Applied features and losses| X
    A -->|Playback time| X
```

| 구성요소 | 책임 |
|---|---|
| Persona Engine | 캐릭터별 고정 핵심·세부 성향 및 변경 이력 관리 |
| Emotion Engine | 감정/기분 상태, 전이·검증·감쇠·범위 관리의 유일한 소유자 |
| Dialogue LLM | 발화 단어 확정, 의도·구절별 표현 제안 |
| Speech Director | 인격·검증된 감정 상태·상황 제약으로 제안을 검증하고 표현 계획 생성 |
| Speech IR | 모델 독립 표현 의도 및 고정된 발화 설정 버전 전달 |
| Capability Resolver | 모델/음성/언어/리전별 기능 협상, 필수 조건 검사와 폴백 계획 |
| Expression Compiler | 검증된 템플릿/제어값을 모델별 요청으로 결정론적으로 변환 |
| Adapter | 인증·API·스트리밍·오류·취소·사용량 처리 |
| Event Bus / Playback | 세대/순서/타이밍·실제 재생 클록·종료 상태 전달 |

초기에는 별도 연출 LLM을 사용하지 않는다. 메타데이터가 없거나 잘못되면 Director는 기존 감정 상태와 기본 프로파일로 동작한다. 자유 형식 LLM 연출 지시를 TTS에 그대로 전달하지 않는다. Director는 감정/기분 상태를 쓰거나 독자적으로 인격을 학습하지 않는다.

## 5. 의미론적 표현 모델

| 개념 | 범위 | 소유권/의미 |
|---|---|---|
| Voice Identity | 장기 | 캐릭터 음성 구성의 음색·화자 정체성 |
| Character Speech Profile | 장기 | 인격에 맞춘 음성 표현 설정이며 별도 인격이 아님 |
| Mood | 대화 간 | 감정 엔진이 관리하는 지속 기분 |
| Emotion | 발화/구절 | 감정 엔진의 상태와 허용 범위 안에서 표현 |
| Communicative Intent | 발화/구절 | 위로·경고·장난·정보 전달 등의 의도 |
| Prosody | 구절 | 속도·음높이·강세·음량·쉼 |
| Paralinguistics | 시점 | 웃음·한숨·호흡 등 비언어 발성 |

### 5.1 감정 Registry와 의도

감정 후보는 `neutral`, `joy`, `sadness`, `anger`, `fear`, `surprise`, `disgust`, `affection`, `embarrassment`, `anxiety`, `relief`, `loneliness`, `amusement`, `frustration`, `boredom`, `disappointment`, `curiosity`, `pride`, `gratitude`, `jealousy`다. 분류 목록 자체의 적절성은 연구 대상이며, 사용자 정의 감정은 네임스페이스와 기본 감정 폴백을 정의한다.

의도는 `comfort`, `warn`, `tease`, `inform`, `reassure` 등 별도 축이다. 캐릭터 자신이 슬프지 않아도 차분히 위로할 수 있다. 감정 라벨과 VAD가 충돌하면 감정 엔진의 검증된 상태/허용 범위를 우선한다. 구절별 제안도 이를 우회하지 못한다.

### 5.2 연속형 감정 모델

| 속성 | 범위 | 의미 |
|---|---|---|
| Valence | [-1,1] | 부정적~긍정적 |
| Arousal | [0,1] | 낮은~높은 각성 |
| Dominance | [0,1] | 낮은~높은 통제감 |
| Intensity | [0,1] | 음성 표현 강도 |

VAD는 여기서 Valence/Arousal/Dominance를 뜻하며 음성 활동 감지와 구별한다. 값은 의미론적 제어값으로 음향 측정값이나 검증된 심리 척도가 아니다. 기존 SRS의 Energy/Affection/Familiarity [0,1]도 유지한다. 다른 좌표계가 필요한 모델은 Adapter에서 변환한다. Mood의 유지·전이 알고리즘은 기존 감정 엔진의 후속 검증 과제이며 CSI에서 별도 상태 관리자를 만들지 않는다.

## 6. Character Speech Profile

첫 목표는 따뜻하고 차분한 존댓말·약한 장난기·과장하지 않는 감정 표현이다. 아래 수치는 예시이며 확정 기본값이 아니다. 따뜻함·장난기·격식 등은 기존 인격을 표현하는 설정이며 사용자는 음성 표현 강도와 습관을 조정할 수 있다.

```yaml
schema_version: '1.0'
character_id: pda.default
speech_config_id: pda.default.speech
profile_version: 1
voice_profile_id: pda.default.voice
expression:
  expressiveness: 0.65
  warmth: 0.85
  playfulness: 0.40
  assertiveness: 0.35
  formality: 0.70
  emotional_restraint: 0.45
baseline:
  language: ko-KR
  speaking_rate: 0.95
  pitch_offset_semitones: 0
  pitch_variation: 0.35
  volume_gain_db: 0
  breathiness: 0.20
habits:
  nonverbal_hesitation: 0.15
  laughter: 0.25
  sighing: 0.10
  dramatic_pauses: 0.20
expression_policy:
  max_intensity: 0.85
  transition_smoothing: 0.65
  preserve_voice_identity: true
emotion_overrides:
  joy:
    intensity_multiplier: 0.85
    speaking_rate_multiplier: 1.08
  anger:
    intensity_multiplier: 0.55
  affection:
    intensity_multiplier: 1.10
    speaking_rate_multiplier: 0.92
```

Director/Compiler는 발화 단어를 추가·삭제·재작성하지 않는다. 추임새 등 단어가 필요하면 Dialogue LLM이 발화 내용으로 확정한다. Director는 허용된 쉼·비언어 발성을 별도 세그먼트로 추가할 수 있다. 습관 수치는 매 발화마다 독립적인 이벤트 삽입 확률이 아니다. 상황별 허용 목록·빈도 제한·최근 이력과 종류별 사용자 OFF 설정을 함께 적용한다.

계산 순서는 기본 프로파일 → 감정 엔진의 기분 → 현재 감정/의도 → 감정별 보정 → 검증된 구절 오버라이드 → 범위 제한 → 기능 협상이다. 제약 우선순위는 업무/상황 > 감정/의도 > 평소 표현 습관이다. 경고·민감한 안내에서는 웃음·장난을 억제하며, 중립 상태에서도 기본 운율로 캐릭터성을 유지한다. 표현 smoothing은 음성 연출 조정이며 감정 엔진의 상태 전이가 아니다.

## 7. Speech Intermediate Representation

다음은 검증된 Director 출력의 설계 예시다. 구체적인 필드·스키마 버전은 CSI P1에서 확정한다.

```json
{
  "schema_version": "1.0",
  "utterance_id": "utt_001",
  "generation_id": "gen_001",
  "character_id": "pda.default",
  "character_version": 1,
  "speech_config_id": "pda.default.speech",
  "profile_version": 1,
  "mapping_version": 1,
  "voice_profile_id": "pda.default.voice",
  "language": "ko-KR",
  "emotion": {
    "primary": "affection",
    "secondary": "relief",
    "intensity": 0.65,
    "valence": 0.8,
    "arousal": 0.35,
    "dominance": 0.55
  },
  "intent": "comfort",
  "delivery": {
    "style": ["gentle", "warm"],
    "rate": 0.92,
    "pitch_semitones": 0,
    "gain_db": -1.5,
    "breathiness": 0.2
  },
  "segments": [
    {"id": "seg_1", "type": "speech", "text": "오늘도 고생 많으셨어요."},
    {"id": "seg_2", "type": "pause", "duration_ms": 300},
    {"id": "seg_3", "type": "speech", "text": "이제 조금 쉬셔도 괜찮아요.", "emotion": {"primary": "affection", "intensity": 0.7}}
  ]
}
```

지원 세그먼트 후보는 `speech`, `pause`, `vocalization`, `phoneme`, `emphasis`, `marker`다. 비언어 발성 예시는 `{"id":"seg_v1","type":"vocalization","event":"giggle","intensity":0.2}`이며 실제 삽입은 상황 정책을 통과해야 한다. 발음/강조를 텍스트 범위 annotation으로 표현하는 대안도 비교한다. 오버라이드 상속·null 의미·문자 오프셋 단위·ID/순서·버전 호환성은 JSON Schema와 규범 계약으로 확정한다. 추가 연출은 원문 단어를 변경하지 않아야 한다.

## 8. Capability Manifest

지원 수준은 `native`(직접), `approximate`(근사), `emulated`(전후처리), `unsupported`, `unknown`이다. 아래는 런타임 검증 전 템플릿으로 공식 문서 확인만으로 모든 기능 조합을 지원 처리하지 않는다.

```yaml
provider: qwencloud
model: qwen-audio-3.1-tts-flash
verification_status: unverified
capabilities:
  streaming:
    text_input: unknown
    audio_output: unknown
  voice:
    system_voice: unknown
    cloning: unknown
    design: unknown
  expression:
    natural_language_instruction: unknown
    emotion: unknown
    emotion_intensity: unknown
    emotion_mixing: unknown
    segment_emotion: unknown
  prosody:
    rate: unknown
    pitch: unknown
    volume: unknown
    breathiness: unknown
  vocalization:
    laugh: unknown
    giggle: unknown
    sigh: unknown
    gasp: unknown
    cough: unknown
    throat_clear: unknown
    snort: unknown
  alignment:
    phoneme_timestamps: unknown
    word_timestamps: unknown
    viseme_timestamps: unknown
```

Manifest는 모델 버전·API 리전·언어·음성 종류/ID·파라미터 범위·검증 날짜·근거 URL·테스트 결과를 포함한다. 문서 근거와 실험 근거를 구분하며 `unknown`은 지원으로 간주하지 않는다. 특정 음성/언어에서만 가능한 기능 등 조합 제약도 표현한다. QwenCloud와 Alibaba Cloud Model Studio의 계정·endpoint·가격·리전·음성 목록을 상호 대체하지 않는다.

## 9. Expression Compiler와 Mapping Template

Compiler는 검증된 IR과 검증된 템플릿/제어값만으로 모델별 요청을 생성한다. LLM 자유 형식 지시나 사용자 원문의 태그를 제어 명령으로 사용하지 않는다. 공통 계약과 모델 문법의 경계는 Adapter/매핑에 둔다.

```yaml
schema_version: '1.0'
target:
  provider: qwencloud
  model: qwen-audio-3.1-tts-flash
verification_status: unverified
emotion_mapping:
  neutral:
    instruction: Speak naturally.
  joy:
    instruction: Speak happily without exaggeration.
  affection:
    instruction: Speak warmly and affectionately.
  embarrassment:
    instruction: Speak shyly with slight hesitation.
  anger:
    instruction: Express controlled anger.
  sadness:
    instruction: Speak with restrained sadness.
  curiosity:
    instruction: Speak with curiosity.
  amusement:
    instruction: Speak playfully.
fallback:
  unsupported_emotion: natural_language_if_supported
  unsupported_vocalization: omit
  unsupported_prosody: approximate_if_supported
  unsupported_language: configured_binding_or_text_only
```

위 자연어 지시와 모델별 태그의 실제 효과는 아직 검증하지 않았다.

Instruction형은 따뜻함·속도 등의 지시를 생성하고, SSML형은 지원되는 prosody/break로 근사하며, Basic TTS는 원문만 전달한다. 컴파일 결과에는 실제 적용·근사·생략·경고·매핑 버전을 포함한다.

사용자 텍스트와 제어 데이터를 분리하고 모델 문법에 맞춰 이스케이프한다. 원문 의미/단어 보존과 태그 무해화를 동시에 충족할 수 없는 입력은 조용히 변형하거나 제어로 실행하지 말고 검증 오류/텍스트 폴백으로 처리한다. Qwen 태그의 정확한 문법과 한국어/음성/세션별 지원을 확인한 뒤 등록한다. 초안의 `empathetic`, `mischievously`, `whispers`, `giggles`, `laughing`, `sighing` 등을 검증 없이 유효 태그로 간주하지 않는다. 템플릿 코드 실행은 금지한다.

## 10. Provider 계약과 이벤트

Compiler는 IR→CompiledSpeech 변환, Adapter는 컴파일된 요청의 실행을 담당하여 책임 중복을 피한다. 다음은 TypeScript 형태의 설명용 의사 코드이며 실행 가능한 SDK나 서버 언어 변경 결정이 아니다. 백엔드는 SRS/ADR의 Python FastAPI 경계를 따른다. 실제 타입·전송 형식은 후속 구현에서 확정한다.

```typescript
interface SpeechCompiler {
  compile(request: SpeechIR, capabilities: TTSCapabilities): CompiledSpeech;
}
interface TTSProvider {
  readonly id: string;
  listModels(): Promise<ModelDescriptor[]>;
  getCapabilities(modelId: string): Promise<TTSCapabilities>;
  listVoices(modelId: string): Promise<VoiceDescriptor[]>;
  validate(request: CompiledSpeech): Promise<ValidationResult>;
  synthesize(request: CompiledSpeech, signal?: AbortSignal): AsyncIterable<SpeechEvent>;
  healthCheck(): Promise<HealthStatus>;
}
interface StreamingTTSProvider {
  openSession(config: SpeechSessionConfig, signal?: AbortSignal): Promise<SpeechSession>;
}
interface SpeechSession {
  append(segment: CompiledSegment): Promise<void>;
  flush(): Promise<void>;
  events(): AsyncIterable<SpeechEvent>;
  close(): Promise<void>;
  cancel(): Promise<void>;
}
```

목록 조회 미지원 API는 정적 Manifest로 대체할 수 있다. 음성 복제·설계는 별도 선택 capability의 후속 계약으로 두고 초기 필수 인터페이스에 넣지 않는다.

공통 이벤트 후보는 `SpeechStarted`, `AudioChunk`, `SegmentStarted`, `SegmentCompleted`, `WordTiming`, `PhonemeTiming`, `Viseme`, `CapabilityWarning`, `Usage`, `SpeechCompleted`, `SpeechCancelled`, `SpeechError`다. 이벤트는 character/generation/utterance/session/segment ID, 설정 버전, sequence, 타임베이스 및 기존 correlation/request/job ID 추적을 포함한다. 타이밍의 `native`/`estimated` 출처를 구분하고 종료 이벤트는 한 번만 발행한다. 취소/전환 이후 늦은 오디오·연출을 폐기하고 부분 실패를 최종 성공으로 저장하지 않는다.

## 11. Voice Identity와 바인딩

기존 제공 음성 또는 사용 권한이 확보된 음성 바인딩으로 첫 검증을 진행한다. 음성 복제·새 음성 설계는 후속 기능이며 CSI 제어 효과와 음성 제작 효과를 혼동하지 않는다.

```yaml
speech_configuration:
  id: pda.default.speech
  character_id: pda.default
  version: 1
  voice_profile:
    id: pda.default.voice
    description: 따뜻하고 차분한 목소리
  bindings:
    - role: primary
      provider: qwencloud
      model: qwen-audio-3.1-tts-flash
      voice_id: example_primary_voice
    - role: fallback
      provider: example_other_provider
      model: example_other_model
      voice_id: example_voice
  fallback:
    allow_cross_character_voice_change: false
    on_unavailable: text_only
```

음성 ID는 예시다. 1:1 음성 구성 내부에 해당 캐릭터의 주 바인딩과 설정된 대체 바인딩을 둘 수 있다. 다른 캐릭터의 음성을 임의로 빌리지 않는다. 모델 전환 시 동일성은 보장하지 않으며 해당 캐릭터에 설정된 대체를 사용한다. 참조 음성을 후속 도입할 때 권한·동의·암호화·접근 통제·삭제·외부 전송 및 Provider 보존 정책을 검증한다.

## 12. 스트리밍과 Live2D

기본 대화는 전체 답변을 기다리지 않고 검증된 문장 또는 자연스러운 구절부터 합성한다. 단어 몇 개씩 과도하게 분할하지 않는다. 이미 재생한 부분은 확정하고 뒤늦은 감정 제안으로 다시 합성하지 않는다.

```mermaid
sequenceDiagram
    participant L as Dialogue LLM
    participant D as Speech Director
    participant T as TTS Adapter
    participant A as Audio Playback
    participant X as Live2D
    L->>D: Text segment and metadata proposal
    D->>D: Validate against persona, emotion and context
    D->>T: Compiled segment with fixed versions
    D->>X: Shared direction plan
    T-->>A: Audio chunks and applied features/losses
    A-->>X: Actual playback clock and feature results
    L->>D: Next segment or utterance end
    D->>T: Append or flush
    T-->>A: Completed, cancelled or error
```

NDJSON/구조화 이벤트 또는 검증된 구절 파서를 사용하며, 안전한 증분 검증이 불가능하면 전체 응답 후 합성한다. 원시/불완전 JSON을 확정된 제어로 실행하지 않는다. 입력/출력 스트리밍 지원은 각각 협상한다. 입력 스트리밍 미지원 시 순서 있는 구절 요청 큐를 사용할 수 있다.

Backpressure·큐 상한·timeout·barge-in·취소 전파·재시도 중복 방지를 구현한다. 일부 오디오가 재생된 뒤 실패하면 해당 음성을 중단하고 남은 내용을 텍스트로 제공하며 음성 중단을 표시한다. 전체 문장 자동 재합성/중복 재생이나 다른 캐릭터 음성으로의 임의 전환을 하지 않는다.

음성과 Live2D는 동일한 검증된 발화 계획과 실제 기능 적용/생략 정보를 공유한다. 표정·동작·립싱크는 실제 오디오 재생 클록에 맞춘다. PCM 기반 공통 내부 형식과 RMS 립싱크를 우선 검토하고, 실제 sample rate/channels/encoding을 이벤트에 명시한다. viseme/phoneme 기반 제어·별도 alignment는 확장 후보이며 수치와 포맷은 아직 확정하지 않는다.

## 13. Graceful Degradation

기본 정책은 `best_effort`다. 원문·설정된 음성·언어 등 필수 조건을 보존하면 합성을 계속하고, 선택 표현은 근사/생략하며 손실을 표시한다. 사용자가 특정 표현을 필수로 지정하면 충족 여부를 먼저 검사한다. `strict`/`neutral` 세부 모드 형식은 후속 설계 대상이며 필수 조건을 약화하지 않는다.

| 미지원 기능 | 기본 처리 |
|---|---|
| 감정 | 허용된 유사 표현/자연어 지시로 근사하거나 생략 |
| 혼합 감정 | 검증된 주 감정 중심으로 축소하고 손실 기록 |
| 강도 | 지원되는 표현 스타일로 근사하거나 생략 |
| 비언어 발성 | 생략; 설정된 음성 자산 방식은 후속 검증 |
| 속도·음높이 | 모델 제어 우선, DSP 기본 OFF; 사용자 설정으로 활성화 |
| 침묵 | 지원 break 또는 검증된 무음 삽입 |
| 타이밍 | 지원 시 native, 없으면 출처를 명시한 추정/검증된 alignment |
| 입력 스트리밍 | 구절 단위 요청 큐 또는 전체 응답 후 합성 |
| 음성 정체성·언어·필수 표현 | 해당 캐릭터의 설정된 대체 바인딩, 없거나 여전히 미충족이면 텍스트 |

DSP로 수치만 맞추면서 음색/자연스러움을 훼손하지 않는다. DSP·후처리의 품질·화자 유사성·지연 비용은 별도 평가한다. 무제한 사용량 정책도 Provider 계약·rate limit을 무시하지 않는다.

## 14. 사용자 설정과 패키지

- 일반 설정: 표현력·따뜻함·장난기·절제·기본 속도·비언어 발성 빈도와 종류별 OFF. 모델을 바꿔도 의미가 유지되는 항목을 제공한다.
- 캐릭터별 Live2D·성격·음성 구성/버전, 주/설정된 대체 바인딩, Provider/model 선택·연결·지원 검증.
- 감정별 오버라이드·프리셋, 테스트 문장·블라인드 비교·즉시 적용·선택적 미리 듣기.
- 고급 설정: 검증된 제어 항목의 선언형 Mapping Template 편집 및 스키마 검증. 설정 가져오기만으로 코드/플러그인을 실행하지 않는다. 기존 Adapter가 처리하지 못하는 API는 별도 구현·검증 후 지원한다.
- 기능 미지원·근사·생략, 음성 중단/텍스트 폴백 사유, Provider별 사용량 제한(무제한 포함)을 표시한다.
- 기본 캐릭터 패키지는 외형 참조·성격·음성 설정·매핑이다. 기억·경험·자격 증명을 제외하고 개인 데이터 백업과 분리한다. 재배포 권한 확인 자산만 포함하며 나머지는 참조/필요 자산 목록을 제공한다.

## 15. 연구 및 평가 계획

### 15.1 비교군과 초기 범위

첫 참조 모델은 QwenCloud `qwen-audio-3.1-tts-flash`다. 다른 TTS 엔진 하나 이상에서 동일 IR/캐릭터 프로파일을 검증해야 연구 완료로 본다. Instruction·태그·SSML·Basic 모델의 기능 차이를 비교할 수 있으나 모든 유형을 첫 구현의 필수 범위로 고정하지 않는다. 추가 엔진의 실제 모델명·버전·가격·라이선스·리전은 조사로 결정한다. Basic Adapter/Mock만 동작한 것으로 실엔진 간 검증을 대체하지 않는다.

한국어와 실제 대화의 한영 혼용·숫자·약어를 우선한다. 다른 언어는 확장 가능하게 설계하되 품질을 사전 보장하지 않는다. 실제 비용/외부 연동 테스트는 사용자가 제공한 자격 증명과 사용자가 지정한 테스트 범위에서만 수행한다. CI·장애 주입은 Mock과 synthetic 자료를 사용한다.

### 15.2 실험 설계

최종 청취 판단자는 사용자 본인이다. 같은 음성·문장·감정 조건을 고정하고 청취 순서를 가려 다음 세 조건을 비교한다.

1. 기본 TTS.
2. 캐릭터 기본 표현만 적용.
3. 기본 표현에 현재 감정·의도까지 적용.

문맥과 감정 목표는 동일하게 두되 조건 1/2에서는 해당 제어를 적용하지 않는다. 캐릭터의 평소 말투 효과와 감정 연출 효과를 구분한다. 초기 목표 프로파일을 먼저 조정하고 필요하면 연구용 표현 프리셋을 비교한다. 런타임 활성 캐릭터는 항상 하나다.

| 실험 | 비교 조건 | 관찰 항목 |
|---|---|---|
| E01 | 기본 / 캐릭터 기본 표현 / 캐릭터+감정·의도 | 목표 캐릭터 선호·적합성, 자연스러움 |
| E02 | 지원되는 태그 / instruction / 혼합 | 표현 정확도·안정성 |
| E03 | 같은 감정·다른 표현 프로파일 | 캐릭터 구분·일관성 |
| E04 | 같은 IR/프로파일·다른 엔진 | 표현 손실·화자 유사성·의미 보존 |
| E05 | 전체 합성 / 구절 스트리밍 | 지연·경계 부자연스러움 |
| E06 | native / approximate / emulated | 품질 손실·지연·비용; DSP는 설정으로 켠 경우만 |
| E07 | 미지원·장애·취소·캐릭터 전환 주입 | 폴백·이전 세대 혼입·중복 재생 |
| E08 | 유효 / 누락 / 잘못된 LLM 메타데이터 | 기본 프로파일 폴백·연출 제약 준수 |
| E09 | 한국어 / 한영 혼용·숫자·약어 | 발음·텍스트/의미 보존 |

별도 연출 LLM과의 비교는 초기 필수 실험이 아니다. 감정 후보·강도 3단계 등은 실험 설계 후보이며 구체적인 문장 수·반복 수·합격 수치는 파일럿 계획에서 확정한다. 감정 단서가 있는/없는 문장을 분리하고, 순서 무작위화·음량 차이 통제·반복 합성으로 편향과 비결정성을 확인한다.

### 15.3 지표와 합격 조건

| 지표 | 측정 방법 |
|---|---|
| 캐릭터성 — 핵심 | 사용자 본인이 블라인드 비교에서 목표 캐릭터에 더 가깝다고 일관되게 판단하는지 |
| 자연스러움 | 블라인드 MOS 1~5 및 사용자 청취; 모집단 전체 평가로 일반화하지 않음 |
| 감정/강도 | 목표 감정 적합성, 지각 강도 순서와 목표의 순위 상관 |
| 화자 유사성 | 청취, 선택적 speaker embedding cosine similarity; 동일성 보장 지표 아님 |
| 발화 정확도 | 한국어 CER 및 수기 단어·의미 보존 검토 |
| 응답 전체 첫 음성 지연 | 사용자 요청부터 실제 첫 음성 재생까지 p50/p95 |
| TTS 구간 지연 | 확정 구절 합성 요청부터 첫 재생 가능 오디오까지 p50/p95; 재생 대기 시간도 구분 |
| Barge-in | 중단 요청부터 실제 재생 정지까지 p95 |
| 합성 성능 | RTF·처리량·중단율·구절 경계 품질 |
| 표현 손실 | IR 기능별 적용·근사·생략 및 필수 조건 충족 여부 |
| 비용 | 문자/오디오 분당 비용과 재시도 포함 사용량 |

지연/품질 합격 수치는 파일럿 측정·사용자 청취 후 확정하여 최종 검증 전에 고정한다. 사용자 내 반복 결과·표본 수를 기록하고 계산 가능한 범위의 신뢰구간을 제시하며 단일 청취자 결과를 일반 대중의 MOS로 주장하지 않는다.

완료하려면 Qwen의 캐릭터성 개선, 다른 실엔진 1개 이상의 동일 계약 적용/손실 보고, 정확도·의미 보존·자연스러움과 확정 지연 기준, 캐릭터 전환·취소·장애에서 이전 음성 혼입/중복 재생 없음이 모두 필요하다. 인터페이스가 동작해도 캐릭터성 개선이 확인되지 않으면 목표 미달로 기록한다.

### 15.4 재현성

모델 버전·비식별 음성 참조·IR·캐릭터/설정/매핑 버전·컴파일 결과·언어·리전·샘플링·합성 시각·오디오 형식·오류·손실·비용을 기록한다. 벤치마크는 synthetic 문장을 사용하고 비밀 키·민감 대화 원문·내부 reasoning은 기본 로그에서 제외한다. 실제 데이터 보존은 기존 동의/삭제/TTL 정책을 따른다.

## 16. 보안 및 운영

- 사용자 텍스트/외부 데이터와 제어 태그 분리, 스키마·길이·리소스 범위 검증. LLM 제안은 신뢰하지 않고 백엔드에서 검증한다.
- 선언형 매핑만 허용하고 임의 템플릿 코드/설정 기반 플러그인 실행 금지. 새 API는 검증된 Adapter로 지원한다.
- 사용자 지정 URL의 SSRF·리다이렉트·인증 정보 전송 범위를 검증한다. 브라우저에 Provider 키를 전달하지 않는다.
- 참조 음성·자산의 동의/권한·접근 통제·삭제·외부 전송/Provider 보존을 확인한다.
- Provider별 사용량·동시성·큐 상한·timeout·재시도·circuit breaker를 적용한다. 로컬 취소와 원격 종료/과금 종료를 구분한다.
- 전환 중에도 단일 LLM 실행 소유권·idempotency를 유지한다. 외부 업무 결과가 불명확하면 자동 재실행하지 않는다.
- 공유/캐릭터별 기억 필터링을 검색 전에 적용하고 임시 모드·삭제/tombstone·백업 복원 정책을 유지한다.
- 기능 손실·폴백·종료 상태를 관측 가능하게 기록하되 원문/비밀을 로그에 넣지 않는다.

## 17. 모듈 구조 후보

다음은 논리적 책임 예시이며 독립 제품이나 새 저장소 루트가 아니다. 기존 providers/emotion/live2d-adapter/memory/agent-runtime 경계에 맞춰 배치한다. Python import identifier와 도메인/SDK 분리를 유지한다.

```text
speech/
  core/          # IR, registry, director, profiles, compiler
  providers/     # verified adapters, qwencloud, ssml/basic
  templates/     # capabilities, mappings, validated instructions
  runtime/       # sessions, resolver, fallback, usage, cancellation
  audio/         # playback clock, format conversion, optional DSP/alignment
  schemas/       # contracts and schema versions
  tests/         # contract, golden, integration, fault injection
  research/      # synthetic corpus, protocols, results
```

## 18. 단계별 연구 산출물과 제품 로드맵

CSI P0~P5는 연구 단계로, 큐 우선순위 P0~P6 및 제품 Phase 번호와 구별한다. 제품 배치는 [ROADMAP](../ROADMAP.md)을 따른다. 현재 어느 단계도 실검증 완료로 표시하지 않는다.

| 연구 단계 | 산출물 | 종료 조건 | 제품 배치 |
|---|---|---|---|
| P0 | 모델/리전/한국어 음성 사양과 근거표 | 문서 근거·unknown·허용된 실검증 결과를 구분, 정확한 API/태그/기능 조합 확인 | Phase 2 |
| P1 | IR·스키마·Registry·캐릭터/버전 참조 | 모델 독립 계약·범위/텍스트/상속 검증 | Phase 1 기반 / Phase 2 |
| P2 | Qwen Reference 및 Basic Adapter | 같은 IR 실행·오류/지원 계약 확인; 실엔진 간 완료 검증은 P5 | Phase 2 |
| P3 | Profile·Resolver·Compiler | 결정론적 매핑·제약·원문 보존·표현 손실 보고 | Phase 2 |
| P4 | 스트리밍·Live2D·취소·전환 연동 | 재생 클록/큐/버전, 지연 이벤트 폐기, 혼입/중복 재생 없음 | Phase 2, 전환 완성 Phase 3 |
| P5 | 사용자 청취·교차 엔진·설정 UI | NFR-11/12의 품질·지연·격리·전환 검증 및 결과 기록 | Phase 2 평가 / Phase 3 통합 |

## 19. 미확정·미검증 사항과 이행

다음은 확정 정책의 재논의가 아니라 검증/구현 입력이다.

- [ ] 실제 QwenCloud 계정·리전·endpoint·voice ID와 한국어/태그/세션별 기능 조합.
- [ ] 두 번째 실엔진·모델/버전·음성·가격·라이선스 및 대체 바인딩.
- [ ] 감정 Registry 세부 분류·혼합 감정 축소 매핑·강도 수치. 충돌 시 감정 엔진 우선과 VAD 범위는 확정.
- [ ] 기존 감정 엔진의 Mood 전이/감쇠 알고리즘, Director 표현 smoothing 수치.
- [ ] 구절 경계·버퍼 상한·timeout, LLM 스트리밍 메타데이터의 정확한 스키마.
- [ ] IR 상속/null/offset·이벤트 버전·Manifest 조합 제약의 구체적인 표현.
- [ ] 내부 오디오 형식·전송 framing·RMS/viseme/phoneme alignment 비용. 백엔드 Python 경계는 유지.
- [ ] 모델 간 화자 유사성 허용 기준, 선택 DSP/후처리 품질·성능.
- [ ] 벤치마크 문장/반복 수와 파일럿 후 확정할 품질·지연 합격 수치.
- [x] DATA_MODEL/AGENT_SPEC/IA/SECURITY/DEPLOYMENT 및 에이전트 지침의 character ID/결합/전역 활성/기억 scope·CSI 동기화. 과거 단일 저장 persona·복수 avatar 자유 교체 규칙은 ADR-013으로 대체됨. 실제 DDL/코드 이행은 완료를 뜻하지 않음.
- [ ] 실제 구현 브랜치의 캐릭터·발화·기억 데이터 계약 이행과 정상/비상 DB/config migration/rollback 검증.

최초 합의는 연구 명세·SRS·ADR·ROADMAP에 반영했고 후속 사용자 승인으로 관련 분야 문서/에이전트 지침까지 동기화했다. 런타임/DB/config migration은 수행하지 않는다. 향후 구현 전 실제 브랜치의 캐릭터/공유 영역 매핑과 migration/rollback을 검토하고 소유권을 추측하여 재귀속·공유·복제·삭제하지 않는다. 설정 패키지와 개인 데이터 백업을 혼동하지 않는다.

## 20. 공식 근거와 후속 조사

2026-12-21 아래 공식 페이지를 문서 수준에서 확인했다. QwenCloud의 개별 계정/리전/음성으로 실제 API 호출이나 품질 검증을 수행한 것은 아니다.

- [QwenCloud TTS 개요](https://docs.qwencloud.com/developer-guides/speech/tts-models): 모델/서비스 및 실시간/비실시간 접근 설명. 첫 참조 모델의 실제 설정은 QwenCloud 문서를 기준으로 확인한다.
- [Alibaba Cloud Qwen-Audio-TTS 음성 목록](https://www.alibabacloud.com/help/en/model-studio/qwen-audio-tts-voice-list): 정확한 Flash 모델의 다국어 음성에서 한국어 및 instruction control을 문서화한다. 이는 Alibaba Cloud 해당 모델/음성의 문서 근거이며 QwenCloud 계정 설정을 대신하지 않는다.
- [Alibaba Cloud 실시간 합성](https://www.alibabacloud.com/help/en/model-studio/realtime-tts-user-guide): 해당 Flash 모델의 텍스트 조각 입력·오디오 스트리밍 예제와 모델/음성별 기능 차이를 안내한다.

아래는 후속 탐색 링크다. 이 문서에서 개별 기능·가격·라이선스 최신 검증을 완료한 것으로 간주하지 않는다.

- [Qwen3-TTS 공개 저장소](https://github.com/QwenLM/Qwen3-TTS): hosted Flash와 동일 모델로 간주하지 않는다.
- [Fish Audio](https://fish.audio/)
- [W3C SSML 1.1](https://www.w3.org/TR/speech-synthesis11/)
- [JSON Schema](https://json-schema.org/)
- [BCP 47](https://www.rfc-editor.org/rfc/rfc5646)
- [ITU-T P.800](https://www.itu.int/rec/T-REC-P.800)

## 21. 인터뷰 결정 추적과 변경 검증

### 21.1 승인된 결정

Q 번호는 이번 CSI 인터뷰이며 최초 제품 Grilling의 FR 번호가 아니다. Q1에서 제안한 두 엔진으로의 초기 범위 축소는 채택된 것으로 기록하지 않고, 사용자가 정정한 캐릭터성 목적을 반영한다.

| 질문 | 확정 내용 | 본문 |
|---|---|---|
| Q1 | TTS 제어를 통한 캐릭터성 부여가 가장 큰 목적 | §1, §15 |
| Q2 | 모든 감정 관리의 소유자는 감정 엔진, Director는 상태를 받아 표현 조정 | §4~5 |
| Q3 | 기존 SRS와 같은 VAD 범위 | §5.2 |
| Q4 | Director의 발화 단어 추가/삭제/재작성 금지 | §6~7 |
| Q5 | 음색과 표현 습관을 함께 다루되 별도 평가 | §1, §15 |
| Q6 | 인격에 맞는 음성 표현 설정, Director 독자 인격 학습 금지 | §4, §6 |
| Q7 | 풍부한 IR과 모델별 고급 기능 활용, 모델별 품질 차이 허용 | §3, §8~9 |
| Q8 | 업무/상황 > 감정/의도 > 습관 | §6 |
| Q9 | 필수 조건 보존 best effort, 손실 표시·필수 표현 지정 | §13 |
| Q10 | 별도 연출 LLM 없이 시작, 메타데이터 누락/오류 폴백 | §4 |
| Q11 | 제한된 비언어 발성 자동 삽입과 종류별 OFF | §6, §14 |
| Q12 | 검증된 문장/자연스러운 구절부터 합성, 재생 부분 확정 | §12 |
| Q13 | 모델 제어 우선, DSP 기본 OFF·사용자 설정으로 활성화 | §13 |
| Q14 | 한국어·한영 혼용·숫자·약어 우선 검증 | §15 |
| Q15 | 사용자 본인 블라인드 청취와 일관된 캐릭터성 개선 판단 | §15 |
| Q16 | 따뜻하고 차분한 존댓말·약한 장난기·절제된 표현 | §6 |
| Q17 | VAD/라벨 충돌 시 감정 엔진 우선, 의도는 별도 축 | §5 |
| Q18 | 기존 제공/권한 확보 음성 우선, 복제/설계는 후속 | §11 |
| Q19 | 일반 모델 독립 조절과 고급 선언형 매핑·미리 듣기 | §14 |
| Q20 | 부분 재생 실패 시 중단·남은 텍스트·중단 표시, 자동 반복 금지 | §12~13 |
| Q21 | 첫 참조 모델 QwenCloud qwen-audio-3.1-tts-flash | §8, §15, §20 |
| Q22 | 검증된 템플릿/제어값으로 지시 생성, 원문 태그는 발화 데이터 | §9 |
| Q23 | 음성과 Live2D의 공유 연출 계획·손실 정보·실제 재생 클록 | §12 |
| Q24 | 기본 / 캐릭터 기본 / 캐릭터+감정·의도 세 조건 | §15.2 |
| Q25 | 지연 분리 측정, 파일럿·청취 후 합격 수치 확정 | §15.3 |
| Q26 | Speech Model은 엔진·음성 ID·프로파일·매핑의 캐릭터 전용 구성 | §3 |
| Q27 | Live2D·성격·음성 1:1:1 묶음, 런타임 하나 활성 | §3 |
| Q28 | 공유 정보/업무/지식과 캐릭터별 상태/경험 분리 | §3.1 |
| Q29 | 검증 후 일괄 전환, 실패 시 기존 유지·이전 출력 폐기·업무 재실행 금지 | §3.2 |
| Q30 | 음성 구성 내 캐릭터 전용 주/설정된 대체 바인딩 | §11 |
| Q31 | 고정 character ID와 구성 버전, 모델 업데이트 시 경험 유지 | §3 |
| Q32 | 활성 캐릭터 서버 전체 하나·모든 기기 동기화 | §3 |
| Q33 | 복제는 설정만, 경험은 새로 시작 | §3.1 |
| Q34 | 발화별 설정 버전 고정·일반 변경 다음 발화·전환 즉시 중단 | §3.2 |
| Q35 | 설정 패키지에서 기억/자격 증명 제외·재배포 허용 자산만 포함 | §14 |
| Q36 | 사용자만 핵심 편집·버전 변경, 성장 제한 | §3 |
| Q37 | 검증된 Adapter로 새 API 지원, 설정으로 코드/플러그인 실행 금지 | §14, §16 |
| Q38 | 청취 개선·다른 실엔진·정확도/자연스러움/지연·전환/취소/장애 검증 | §15.3, §18 |

### 21.2 변경 제출 기록

- 변경: v0.1 초안을 승인 설계 v0.2로 갱신하고 SRS v1.1, ADR-013/014, ROADMAP v1.1과 정합성을 맞춘다. 이 작업 트리에 없던 연구 명세는 원본 체크아웃의 초안을 바탕으로 추가했다.
- 검증: `git diff --check` 통과. PowerShell here-string을 `node`에 전달해 4문서 상대 링크/앵커 8개, JSON 예제 1개와 VAD 범위, Q1~Q38의 순서/누락/중복, 코드 fence·공백·충돌 마커·과거 규범 문구를 검사해 통과했다. 네 문서의 결정 정합성을 수동 검토했다. 문서 검사로 기능 검증을 대체하지 않는다.
- migration/rollback: DB/config migration 없음. 문서 diff를 되돌려 롤백 가능하며 구현/데이터 마이그레이션은 별도 검토한다.
- 미검증/한계: 실합성·청취·교차 엔진·지연·기기/ARM64 및 세부 스키마·Provider 조합은 pending이다. 캐릭터성 개선은 아직 입증되지 않았다.
- 다음 과제(최초 기록): 분야별 데이터 계약 동기화 및 CSI P0의 실제 계정/리전별 근거표·파일럿 계획. 문서 동기화는 아래 후속 기록에서 완료했으며 테스트 환경과 자격 증명이 준비된 뒤 실검증한다.

### 21.3 관련 명세 동기화와 티켓 준비

- 후속 승인으로 DATA_MODEL/AGENT_SPEC/IA/SECURITY/DEPLOYMENT, AGENTS 및 도메인 지침을 동기화했다. 다른 작업 폴더의 기존 번호와 충돌하지 않도록 신규 캐릭터/CSI ADR을 013/014로 배정하고 참조를 갱신했다.
- 기존 GitHub 이슈의 본문/댓글과 네이티브 의존성을 확인해 음성·감정·기억 기반을 재사용하는 수직 슬라이스 분할안을 준비했다. #11은 부모/자식 없는 독립 이슈이며, 과거 자유 외형 교체 대신 최소 캐릭터 결합 등록/조회로 재작성하고 불필요한 감정 엔진 #10 blocker를 제거하는 안이다. 감정 기반 표현은 #10을 기다리며, 기존 #11의 전환/복제/패키지는 별도 신규 티켓으로 분리한다. 기존 기억 체인 #11→#12→#13→#14를 유지하고 전이적 blocker를 중복 추가하지 않는다. to-tickets의 분할안 승인 전 이슈를 생성/수정하지 않는다.
- 문서 동기화와 티켓 준비는 구현/Phase 완료를 뜻하지 않는다. 실제 계정/리전별 기능·청취 개선·두 번째 엔진·성능·실기기 검증은 계속 pending이며 DB/config migration은 실행하지 않는다.
- 검증: `git diff --check` 및 PowerShell here-string → `node` 문서 검사 통과. 대상 11문서의 상대 링크/앵커 37개, JSON 예제 2개/VAD 범위, Markdown 표 30개, Q1~Q38 누락/중복, ADR ID 중복·과거 규범·공백/fence를 확인했다. 티켓 초안 12건(기존 #11 갱신 1 + 신규 11)의 수용 기준/형식·작업 수·의존성 비순환을 확인했다. native blocking 관계 조회는 read-only였으며 아직 이슈 쓰기는 수행하지 않았다.

### 21.4 승인된 티켓 게시 결과

사용자가 분할안·기존 #11 갱신·신규 11건 생성·ready-for-agent 및 선행 관계 설정을 명시 승인하여 아래와 같이 게시했다. 12건 모두 제목/수용 기준·라벨·네이티브 blocked-by·OPEN 상태와 부모/자식 관계 없음을 재조회해 검증했다. #11의 기존 #10 blocker만 제거했으며 다른 기존 이슈의 본문·상태·선행 관계는 변경하지 않았다. 본문의 선행 관계를 중복 관리하지 않고 GitHub 네이티브 관계를 사용한다.

| 초안 | GitHub 이슈 | 직접 선행 이슈 |
|---|---|---|
| CSI-01 | [#11 캐릭터 묶음 등록·조회](https://github.com/CultrCamp/PDA/issues/11) — 갱신 | 없음 |
| CSI-02 | [#45 공유 정보·캐릭터 경험 분리](https://github.com/CultrCamp/PDA/issues/45) | #14 |
| CSI-03 | [#46 감정 기반 발화 계획·미리 듣기](https://github.com/CultrCamp/PDA/issues/46) | #11, #10 |
| CSI-04 | [#47 Qwen 참조 엔진 연결](https://github.com/CultrCamp/PDA/issues/47) | #46 |
| CSI-05 | [#48 표현 손실·대체·텍스트 폴백](https://github.com/CultrCamp/PDA/issues/48) | #46 |
| CSI-06 | [#49 구절 스트리밍·Live2D 동기화](https://github.com/CultrCamp/PDA/issues/49) | #48 |
| CSI-07 | [#50 전역 캐릭터 전환](https://github.com/CultrCamp/PDA/issues/50) | #45, #49 |
| CSI-08 | [#51 설정 복제·패키지 이동](https://github.com/CultrCamp/PDA/issues/51) | #45 |
| CSI-09 | [#52 표현 습관·고급 매핑 편집](https://github.com/CultrCamp/PDA/issues/52) | #49 |
| CSI-10 | [#53 두 번째 실엔진 연결](https://github.com/CultrCamp/PDA/issues/53) | #48 |
| CSI-11 | [#54 블라인드 청취·구간별 지연 평가](https://github.com/CultrCamp/PDA/issues/54) | #47, #49, #53 |
| CSI-12 | [#55 비상 운영·복원의 캐릭터 경계](https://github.com/CultrCamp/PDA/issues/55) | #50, #40 |

게시 검증은 `gh issue view --repo CultrCamp/PDA --json number,title,body,labels,state,url,parent,subIssues,blockedBy`로 승인안과 대조했다. 기능 구현·실합성/청취·DB/config migration 또는 Phase 완료를 의미하지 않는다. 문서 롤백과 GitHub 티켓의 변경 이력은 별도이며 문서 diff를 되돌려도 게시된 이슈를 자동으로 되돌리지 않는다.
