# PDA Character Speech Interface (CSI)

> Research Specification · Draft 0.1 · 2026-12-21

## 1. 연구 목적

PDA의 인격, 감정, 발화 의도 및 음성 정체성을 TTS 모델과 독립적으로 정의하고, 서로 다른 음성 합성 엔진에서 일관된 캐릭터 표현을 구현할 수 있는 인터페이스를 연구한다. Qwen-Audio-3.1-TTS Flash를 참조 구현 후보로 사용하되, 특정 모델이나 API에 대한 의존성을 공통 계약에 포함하지 않는다.

본 문서는 확정 요구사항이 아닌 연구 초안이다. 모델별 실제 API 사양, 태그 문법, 언어별 기능 및 성능은 검증 대상이다.

## 2. 연구 질문 및 가설

  -------------------------------------------------------------------------------------------------------------------------------------------------------------------------
  ID                      연구 질문                                            가설
  ----------------------- ---------------------------------------------------- --------------------------------------------------------------------------------------------
  RQ-01                   모델 독립적 감정 표현이 가능한가?                    공통 의미론적 표현과 모델별 매핑으로 표현 손실을 줄일 수 있다.

  RQ-02                   캐릭터성을 감정과 분리할 수 있는가?                  동일 감정에 캐릭터별 표현 정책을 적용하면 인격 일관성이 향상된다.

  RQ-03                   모델 변경 시 음성 정체성을 유지할 수 있는가?         동일한 참조 음성과 모델별 음성 바인딩으로 유사성을 높일 수 있으나 동일성은 보장할 수 없다.

  RQ-04                   스트리밍과 감정 표현을 양립시킬 수 있는가?           구절 단위 IR과 세션 기반 합성으로 초기 지연을 줄일 수 있다.

  RQ-05                   미지원 기능을 안전하게 처리할 수 있는가?             Capability Negotiation과 명시적 폴백으로 의미 손실 및 오류를 통제할 수 있다.

  RQ-06                   별도 연출 LLM 없이 충분한 품질을 달성할 수 있는가?   Dialogue LLM의 메타데이터와 결정론적 Speech Director가 초기 구현에 충분할 수 있다.
  -------------------------------------------------------------------------------------------------------------------------------------------------------------------------

## 3. 설계 원칙

-   TTS는 캐릭터 표현의 결정 주체가 아니라 렌더링 엔진이다.
-   인격, 음성 정체성, 기분, 감정, 의도, 운율을 분리한다.
-   공통 계약은 특정 모델의 태그나 프롬프트 문법을 포함하지 않는다.
-   모델별 기능 차이는 Capability Manifest와 Adapter로 처리한다.
-   미지원 기능은 조용히 성공한 것으로 보고하지 않는다.
-   사용자 정의 매핑은 선언형 데이터로 제한한다.
-   원문 의미와 음성 정체성 보존을 표현 효과보다 우선한다.
-   기존 PDA의 단일 인격 및 프로바이더별 사용량 제한 정책(무제한 포함)을 유지한다.

## 4. 아키텍처

``` mermaid
flowchart TD
    P[Persona Engine] --> L[Dialogue LLM]
    P --> D[Speech Director]
    L -->|Text and semantic metadata| D
    D --> IR[Speech IR]
    IR --> C[Capability Resolver]
    M[Capability Manifest] --> C
    V[Voice Profile and Bindings] --> C
    C --> E[Expression Compiler]
    T[Mapping Templates] --> E
    E --> Q[Qwen Adapter]
    E --> F[Other Provider Adapter]
    E --> S[SSML or Basic Adapter]
    Q --> B[Speech Event Bus]
    F --> B
    S --> B
    B --> A[Audio Playback]
    B --> X[Live2D and Lip Sync]
    B --> U[Usage and Telemetry]
```

  구성요소              책임
  --------------------- -----------------------------------------------
  Dialogue LLM          발화 내용, 감정, 의도 생성
  Speech Director       캐릭터 정책 적용, 감정 전이 및 표현 강도 조정
  Speech IR             모델 독립적 발화 계약
  Capability Resolver   지원 기능 협상 및 폴백 계획
  Expression Compiler   IR을 모델별 요청으로 결정론적으로 변환
  Adapter               인증, API 호출, 스트리밍, 오류 및 사용량 처리
  Event Bus             오디오, 타이밍, 취소, 오류, 사용량 전달

## 5. 의미론적 표현 모델

  개념                       범위        설명
  -------------------------- ----------- --------------------------
  Voice Identity             장기        음색과 화자 정체성
  Character Speech Profile   장기        표현력, 말투, 발화 습관
  Mood                       대화 간     지속되는 기분
  Emotion                    발화/구절   현재 감정
  Communicative Intent       발화/구절   위로, 경고, 장난 등
  Prosody                    구절        속도, 음높이, 강세, 음량
  Paralinguistics            시점        웃음, 한숨, 호흡 등

### 5.1 감정 Registry

초기 후보: `neutral`, `joy`, `sadness`, `anger`, `fear`, `surprise`, `disgust`, `affection`, `embarrassment`, `anxiety`, `relief`, `loneliness`, `amusement`, `frustration`, `boredom`, `disappointment`, `curiosity`, `pride`, `gratitude`, `jealousy`.

사용자 정의 감정은 네임스페이스를 사용하고 기본 감정으로의 폴백을 정의한다. 의도는 감정과 별개로 `comfort`, `warn`, `tease`, `inform`, `reassure` 등을 정의한다.

### 5.2 연속형 감정 모델

  속성        범위      의미
  ----------- --------- -------------------
  Valence     -1 \~ 1   부정적 \~ 긍정적
  Arousal     -1 \~ 1   낮은 \~ 높은 각성
  Dominance   -1 \~ 1   위축 \~ 통제감
  Intensity   0 \~ 1    표현 강도

VAD는 의미론적 제어값이며 음향 측정값이 아니다. 감정별 기본 좌표, 강도와의 중복, 혼합 감정, 문화적 차이는 연구 대상이다. 감정 ID와 VAD가 충돌하는 경우의 우선순위를 명시해야 한다.

## 6. Character Speech Profile

``` yaml
schema_version: '1.0'
character_id: pda.default
voice_profile_id: pda.default.voice
personality:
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
  hesitation: 0.15
  laughter: 0.25
  sighing: 0.10
  filler_words: 0.05
  dramatic_pauses: 0.20
emotion_policy:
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

수치는 예시이며 검증된 심리측정 척도가 아니다. 습관 수치는 발화마다 독립적으로 이벤트를 삽입하는 확률로 간주하지 않는다. 문맥 적합성, 빈도 제한, 최근 이벤트 이력을 함께 적용한다.

Speech Director의 권장 처리 순서: 기본 프로파일 → 기분 → 현재 감정 및 의도 → 감정별 보정 → 구절별 오버라이드 → 범위 제한 → 기능 협상. 강제 제약은 마지막까지 유지한다.

## 7. Speech Intermediate Representation

``` json
{
  "schema_version": "1.0",
  "utterance_id": "utt_001",
  "character_id": "pda.default",
  "voice_profile_id": "pda.default.voice",
  "language": "ko-KR",
  "emotion": {
    "primary": "affection",
    "secondary": "relief",
    "intensity": 0.65,
    "valence": 0.8,
    "arousal": -0.3,
    "dominance": 0.1
  },
  "intent": "comfort",
  "delivery": {
    "style": ["gentle", "intimate"],
    "rate": 0.92,
    "pitch_semitones": 0,
    "gain_db": -1.5,
    "breathiness": 0.2
  },
  "segments": [
    {"type": "speech", "text": "오늘도 고생 많으셨어요."},
    {"type": "pause", "duration_ms": 300},
    {"type": "vocalization", "event": "giggle", "intensity": 0.2},
    {"type": "speech", "text": "이제 조금 쉬셔도 괜찮아요.", "emotion": {"primary": "affection", "intensity": 0.8}}
  ]
}
```

지원 세그먼트 후보: `speech`, `pause`, `vocalization`, `phoneme`, `emphasis`, `marker`. 발음 및 강조는 텍스트 범위에 대한 annotation으로 표현하는 대안도 비교한다. 오버라이드 상속, null 의미, 문자 오프셋 단위, ID 및 순서, 스키마 버전 호환성은 JSON Schema와 별도 규범 문서로 정의한다.

## 8. Capability Manifest

지원 수준: `native`(직접), `approximate`(근사), `emulated`(전후처리), `unsupported`, `unknown`.

``` yaml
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

위 Manifest는 검증 전 템플릿이다. 모델 버전, API 리전, 언어, 음성 종류, 지원 파라미터 범위, 검증 날짜, 근거 URL 및 테스트 결과를 함께 저장한다. `unknown`은 지원으로 간주하지 않는다. 기능 조합 제약(예: 특정 음성에서만 감정 지원)도 표현해야 한다.

## 9. Expression Compiler 및 Mapping Template

``` yaml
schema_version: '1.0'
target:
  provider: qwencloud
  model: qwen-audio-3.1-tts-flash
verification_status: unverified
emotion_mapping:
  neutral:
    instruction: Speak naturally.
  joy:
    instruction: Speak with genuine happiness.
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
  unsupported_language: reject
```

Qwen의 인라인 감정·비언어 태그는 실제 문법과 지원 범위를 검증한 후 등록한다. 이전 논의에서 제시된 `empathetic`, `mischievously`, `whispers`, `giggles`, `laughing`, `sighing` 등은 검증 후보이지 확정 API 계약이 아니다.

동일 IR에 대한 변환 예시:

-   Instruction 기반: 따뜻하고 다정한 말투, 약간 느린 속도라는 지시를 생성한다.
-   SSML 기반: 지원되는 prosody 및 break 요소로 근사한다.
-   Basic TTS: 원문만 전달하고 표현 손실을 기록한다.

컴파일 결과에는 실제 적용된 기능, 근사된 기능, 생략된 기능, 경고 및 매핑 버전을 포함한다. 사용자 입력의 태그/SSML 삽입을 방지하기 위해 텍스트와 제어 데이터를 분리하고 이스케이프한다. 임의 코드 실행은 허용하지 않는다.

## 10. Provider SDK 계약 (TypeScript 의사 코드)

``` typescript
interface TTSProvider {
  readonly id: string;
  listModels(): Promise<ModelDescriptor[]>;
  getCapabilities(modelId: string): Promise<TTSCapabilities>;
  listVoices(modelId: string): Promise<VoiceDescriptor[]>;
  validate(request: SpeechIR): Promise<ValidationResult>;
  compile(request: SpeechIR): Promise<CompiledSpeech>;
  synthesize(request: CompiledSpeech, signal?: AbortSignal): AsyncIterable<SpeechEvent>;
  healthCheck(): Promise<HealthStatus>;
}
interface VoiceCloningProvider {
  cloneVoice(request: VoiceCloneRequest): Promise<VoiceDescriptor>;
}
interface VoiceDesignProvider {
  designVoice(request: VoiceDesignRequest): Promise<VoiceDescriptor>;
}
interface StreamingTTSProvider {
  openSession(config: SpeechSessionConfig, signal?: AbortSignal): Promise<SpeechSession>;
}
interface SpeechSession {
  append(segment: SpeechSegment): Promise<void>;
  flush(): Promise<void>;
  events(): AsyncIterable<SpeechEvent>;
  close(): Promise<void>;
  cancel(): Promise<void>;
}
```

모델 및 음성 목록 조회를 지원하지 않는 API는 정적 Manifest로 대체할 수 있도록 한다. 위 코드는 타입 정의가 생략된 설계 예시이며 실행 가능한 SDK가 아니다. 컴파일러와 Adapter의 책임 중복 여부는 구현 전 검토한다.

공통 이벤트: `SpeechStarted`, `AudioChunk`, `SegmentStarted`, `SegmentCompleted`, `WordTiming`, `PhonemeTiming`, `Viseme`, `CapabilityWarning`, `Usage`, `SpeechCompleted`, `SpeechCancelled`, `SpeechError`.

이벤트는 utterance/session/segment ID, sequence, 타임베이스를 포함한다. 타이밍은 native 또는 estimated 출처를 구분한다. 종료 이벤트는 한 번만 발행하고 취소 이후 늦게 도착한 오디오를 폐기한다.

## 11. Voice Identity 및 바인딩

``` yaml
voice_profile:
  id: pda.default.voice
  description: 따뜻하고 차분한 목소리
  reference_audio:
    asset_id: voice_reference_001
    consent_verified: true
  bindings:
    - provider: qwencloud
      model: qwen-audio-3.1-tts-flash
      voice_id: example_qwen_voice
    - provider: custom_provider
      model: custom_tts_model
      voice_id: example_custom_voice
  fallback:
    allow_voice_change: false
    on_unavailable: text_only
```

참조 음성은 권한과 동의를 확인하고 암호화하여 관리한다. 프로바이더별 보존·삭제 정책 및 외부 전송 동의를 검토한다. 음성 복제 결과의 동일성은 보장하지 않으며, 사용자가 대체 음성을 승인할 수 있도록 한다.

## 12. 스트리밍 및 Live2D

``` mermaid
sequenceDiagram
    participant L as Dialogue LLM
    participant D as Speech Director
    participant T as TTS Adapter
    participant A as Audio and Live2D
    L->>D: utterance.start + emotion
    L->>D: speech segment 1
    D->>T: compiled segment 1
    T-->>A: audio chunks
    L->>D: speech segment 2
    D->>T: compiled segment 2
    T-->>A: audio chunks and timing
    L->>D: utterance.end
    D->>T: flush
    T-->>A: completed
```

NDJSON 또는 구조화된 스트리밍 이벤트를 사용한다. 일반 JSON만 지원하는 LLM은 검증된 구절 단위 파서를 사용하거나 전체 응답 후 합성으로 폴백한다.

``` jsonl
{"type":"utterance.start","emotion":"affection","intensity":0.6}
{"type":"speech","text":"오늘도 고생 많으셨어요."}
{"type":"pause","duration_ms":300}
{"type":"vocalization","event":"giggle"}
{"type":"speech","text":"이제 조금 쉬셔도 괜찮아요."}
{"type":"utterance.end"}
```

구절 분할은 문맥과 운율을 보존해야 한다. 너무 짧은 구절의 독립 합성은 음색 변화 및 부자연스러운 연결을 유발할 수 있다. Backpressure, 큐 상한, 타임아웃, Barge-in, 취소 전파, 재시도 중복 방지를 구현한다. 재생 시작 후 장애 발생 시 전체 문장을 자동 재합성하여 중복 재생하지 않는다.

PCM 기반 공통 내부 오디오 형식을 검토하고 실제 sample rate, channels, encoding을 이벤트에 명시한다. Live2D는 재생 클록을 기준으로 동기화하며 RMS 기반 립싱크를 기본 후보로, viseme 및 phoneme 기반 제어를 확장 후보로 둔다.

## 13. Graceful Degradation

  미지원 기능     처리 후보
  --------------- -------------------------------------
  감정            유사 감정 또는 지원되는 자연어 지시
  혼합 감정       주 감정 우선
  강도            표현 스타일 근사
  비언어 발성     생략 또는 승인된 음성 자산
  속도            선택적 time stretching
  음높이          선택적 DSP
  침묵            PCM 무음 삽입
  타이밍          별도 alignment 또는 추정
  입력 스트리밍   구절 단위 요청 큐
  음성 정체성     승인된 바인딩 또는 텍스트 전환
  언어            합성 거부 또는 승인된 대체 모델

정책 모드: `best_effort`, `strict`, `neutral` 후보. 필수 제약과 선택적 표현을 구분한다. DSP는 음질과 화자 유사성을 저하시킬 수 있으므로 별도 허용 정책을 둔다.

## 14. 사용자 설정 인터페이스

-   프로바이더/모델 선택, 연결 및 기능 검증
-   논리적 음성 프로파일 및 모델별 음성 바인딩
-   따뜻함, 표현력, 장난기, 절제, 기본 발화 속도, 웃음 습관
-   감정별 오버라이드와 감정 프리셋
-   테스트 문장 합성 및 A/B 청취
-   기능 미지원 및 근사 처리 표시
-   고급 Mapping Template 편집 및 스키마 검증
-   폴백 정책, 음성 변경 허용 여부, 사용량 제한(무제한 포함)
-   설정 가져오기/내보내기(인증 정보 제외)

## 15. 연구 및 평가 계획

### 15.1 비교군

Qwen 참조 구현 후보, 다른 instruction 기반 모델, 감정 태그 기반 모델, SSML 모델, 텍스트 전용 모델을 최소 비교군으로 구성한다. 실제 모델명, 버전, 가격, 라이선스, API 리전은 연구 시작 시 확인한다. 로컬 모델은 선택적 비교군으로 포함한다.

### 15.2 실험 설계

동일한 한국어 문장, 동일한 의미론적 감정 및 캐릭터 프로파일을 사용한다. 중립/애정/기쁨/슬픔/분노/당황 등과 강도 3단계, 복수 캐릭터 표현 프리셋을 교차 비교한다. 실제 PDA의 런타임은 단일 인격을 유지하되 연구용 프리셋은 별도로 운용한다.

  실험   비교 조건                               관찰 항목
  ------ --------------------------------------- -------------------------
  E01    원문 vs 감정 제어                       감정 인식률, 자연스러움
  E02    감정 태그 vs instruction vs 혼합        표현 정확도, 안정성
  E03    동일 감정/다른 캐릭터                   캐릭터 구분 및 일관성
  E04    동일 캐릭터/다른 모델                   화자 유사성, 의미 보존
  E05    전체 합성 vs 구절 스트리밍              지연, 경계 부자연스러움
  E06    native vs approximate vs emulated       품질 손실 및 비용
  E07    미지원 기능 및 장애 주입                폴백, 취소, 중복 재생
  E08    직접 LLM 메타데이터 vs 별도 연출 모델   품질, 비용, 지연
  E09    한국어/영어 혼용, 숫자, 약어            발음 및 텍스트 보존

### 15.3 평가 지표

  ---------------------------------------------------------------------------------------------
  지표                                측정 방법
  ----------------------------------- ---------------------------------------------------------
  자연스러움                          블라인드 MOS 1\~5

  감정 적합성                         목표 감정 일치율, 청취자 평점

  강도 제어                           목표 강도 순서와 지각 강도 간 순위 상관

  캐릭터 일관성                       동일 인격 판단률 및 블라인드 비교

  화자 유사성                         청취 평가 및 선택적 speaker embedding cosine similarity

  발화 정확도                         한국어 CER 및 수기 의미 보존 검토

  초기 지연                           요청부터 첫 재생 가능 오디오까지 p50/p95

  합성 성능                           RTF, 처리량, 스트리밍 중단율

  Barge-in                            중단 요청부터 실제 재생 정지까지 p95

  표현 손실                           IR 기능별 적용/근사/생략 비율

  비용                                문자 또는 오디오 분당 비용, 재시도 포함
  ---------------------------------------------------------------------------------------------

평가 문장은 감정 단서가 없는 문장과 감정 단서가 있는 문장을 분리한다. 청취 순서를 무작위화하고, 음량 차이가 감정 평가를 교란하지 않도록 통제한다. 반복 합성으로 비결정성을 측정하고 표본 수 및 신뢰구간을 기록한다. MOS 등 통과 기준은 파일럿 결과를 기반으로 확정한다.

### 15.4 재현성

실험마다 모델 버전, 음성 ID의 비식별 참조, IR, 컴파일 결과, 매핑 버전, 언어, API 리전, 샘플링 설정, 합성 시각, 오디오 포맷, 오류 및 비용을 기록한다. 비밀 키 및 민감한 대화 원문은 기본 로그에서 제외한다.

## 16. 보안 및 운영

-   사용자 텍스트와 제어 태그 분리, 스키마 및 길이 검증
-   선언형 매핑만 허용하고 템플릿 코드 실행 금지
-   사용자 지정 API URL의 SSRF 및 리다이렉트 정책 검토
-   인증 정보는 비밀 저장소에 보관하고 로그에서 마스킹
-   참조 음성의 동의, 접근 통제, 삭제 및 외부 전송 정책
-   모델별 사용량 집계, 동시성, 큐 제한, 재시도 및 circuit breaker
-   표현 손실 및 폴백 사유를 관측 가능하게 기록

## 17. 모듈 구조 후보

``` text
speech/
  core/          # IR, registry, director, profiles, compiler
  providers/     # interface, registry, qwencloud, ssml, custom-http
  templates/     # capabilities, mappings, instructions, presets
  runtime/       # sessions, streaming, resolver, fallback, usage, cancellation
  audio/         # normalization, resampling, alignment, lip-sync
  schemas/       # JSON Schema contracts
  tests/         # contract, golden, integration, fault injection
  research/      # benchmark corpus, protocols, results
```

## 18. 단계별 연구 산출물

  ----------------------------------------------------------------------------------------------------
  단계                    산출물                                    종료 조건
  ----------------------- ----------------------------------------- ----------------------------------
  P0                      모델 사양 조사 및 기능 검증표             실제 API 및 태그 검증, 근거 기록

  P1                      Speech IR 및 JSON Schema, 기본 Registry   모델 독립 계약 및 검증 테스트

  P2                      Qwen Reference Adapter와 Basic Adapter    동일 IR로 두 종류의 엔진 합성

  P3                      Character Speech Profile 및 Compiler      결정론적 매핑, 표현 손실 보고

  P4                      스트리밍 및 Live2D 연동                   취소, 큐, 재생 동기화 검증

  P5                      교차 모델 벤치마크 및 사용자 설정         평가 결과 및 최종 ADR 작성
  ----------------------------------------------------------------------------------------------------

## 19. 미확정 사항

-   [ ] 감정 분류 및 VAD 좌표의 적절성
-   [ ] 감정 혼합과 강도 충돌 처리 규칙
-   [ ] Mood의 유지 시간 및 전이 알고리즘
-   [ ] LLM 출력 계약과 구절 경계 결정 방법
-   [ ] Qwen 모델 ID, API 문법, 태그, 한국어 기능 조합의 실제 지원 여부
-   [ ] Capability Manifest의 세분화 및 확장 방식
-   [ ] Voice Identity의 교차 모델 유사성 허용 기준
-   [ ] DSP 및 alignment의 성능·품질 비용
-   [ ] 기본 폴백 정책 및 사용자 승인 범위
-   [ ] SDK 언어, 전송 프로토콜 및 오디오 포맷 확정
-   [ ] 사용자 정의 Adapter의 신뢰 및 격리 모델
-   [ ] 벤치마크 통과 기준과 운영 SLO

## 20. 조사 시작점

아래는 후속 연구를 위한 탐색 링크이며 본 문서 작성 과정에서 최신 내용을 재검증하지 않았다.

-   QwenCloud TTS 문서: https://docs.qwencloud.com/developer-guides/speech/tts-models
-   Qwen3-TTS: https://github.com/QwenLM/Qwen3-TTS
-   Fish Audio: https://fish.audio/
-   W3C SSML 1.1: https://www.w3.org/TR/speech-synthesis11/
-   JSON Schema: https://json-schema.org/
-   BCP 47: https://www.rfc-editor.org/rfc/rfc5646
-   ITU-T P.800 (주관적 음성 품질 평가): https://www.itu.int/rec/T-REC-P.800

## 21. 결론

공통 의미론적 Speech IR, 독립적인 캐릭터 및 음성 프로파일, Capability Negotiation, 선언형 Expression Compiler를 중심으로 연구한다. Qwen은 첫 번째 참조 구현이며, 최종 설계의 타당성은 다른 유형의 TTS 엔진에서도 동일한 계약을 유지할 수 있는지에 따라 판단한다. 모델 사양과 청취 품질, 수치 기본값 및 성능 목표는 아직 검증되지 않았다.
