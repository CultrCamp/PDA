export type VoiceOptions = {
  sample_rate: 24000;
  speech?: boolean;
  mode?: "normal" | "sfw";
};
type Payload = Record<string, unknown>;

export function speechChunkAudio(
  payload: Payload,
): { audio: string; sampleRate: 24000 | 32000 } | null {
  const sampleRate = payload.sample_rate;
  if (payload.format !== 'pcm_s16le'
    || (sampleRate !== 24000 && sampleRate !== 32000)
    || typeof payload.audio !== 'string' || payload.audio.length > 43692
    || !/^[A-Za-z0-9+/]*={0,2}$/.test(payload.audio)) return null;
  return { audio: payload.audio, sampleRate };
}

const TTS_FAILURE_REASONS: Record<string, string> = {
  not_configured: 'TTS Provider가 설정되지 않았습니다',
  quota_unavailable: '사용량 정책으로 TTS를 사용할 수 없습니다',
  quota_exhausted: 'TTS Provider 크레딧이 소진되었습니다',
  unsupported_model: '설정된 TTS 모델을 사용할 수 없습니다',
  unsupported_option: '설정된 TTS 옵션(보이스/스타일)을 사용할 수 없습니다',
  unsupported_format: 'TTS 응답 오디오 형식이 지원되지 않습니다',
  invalid_request: 'TTS 요청이 거부되었습니다',
  invalid_response: 'TTS 응답 형식이 올바르지 않습니다',
  invalid_audio: 'TTS 응답 오디오가 올바르지 않습니다',
  empty_audio: 'TTS 응답에 재생할 오디오가 없습니다',
  authentication: 'TTS 인증에 실패했습니다',
  endpoint_blocked: 'TTS 엔드포인트가 허용되지 않습니다',
  rate_limit: 'TTS 요청 한도에 도달했습니다',
  timeout: 'TTS 응답 시간이 초과되었습니다',
  transport_error: 'TTS 엔드포인트에 연결할 수 없습니다',
  provider_error: 'TTS Provider 오류가 발생했습니다',
  REQUEST_QUEUE_FULL: 'TTS Provider 요청 대기열이 가득 찼습니다',
  provider_unavailable: 'TTS Provider를 사용할 수 없습니다',
  response_too_large: 'TTS 응답이 크기 한도를 초과했습니다',
  audio_limit: 'TTS 응답이 길이 한도를 초과했습니다',
};

export function voiceFailedMessage(payload: Payload) {
  if (payload.stage === 'stt' && payload.code === 'empty_transcript') {
    return '음성을 인식하지 못했습니다. 다시 말씀해 주세요.';
  }
  if (payload.stage === 'tts') {
    const code = typeof payload.code === 'string' ? payload.code : 'provider_error';
    const reason = TTS_FAILURE_REASONS[code] ?? '알 수 없는 오류';
    return `음성 합성에 실패했습니다. (사유: ${reason}, 코드: ${code}) 텍스트로 확인하세요.`;
  }
  return `음성 처리 실패 (${String(payload.stage)}). 텍스트 응답을 확인하세요.`;
}

// Preserve frame length and sequence while muted so the server stream stays continuous.
function silentAudio(audio: string) {
  return btoa('\0'.repeat(atob(audio).length));
}

export class VoiceSession {
  private id: string | null = null;
  private seq = 0;
  private receivedSeq = -1;
  private muted = false;
  private send: (frame: string) => void;
  private onStatus: () => void;
  private event: (type: string, payload: Payload) => void;

  constructor(send: (frame: string) => void, onStatus: () => void,
    event: (type: string, payload: Payload) => void = () => {}) {
    this.send = send;
    this.onStatus = onStatus;
    this.event = event;
  }

  start(options: VoiceOptions = { sample_rate: 24000 }) {
    this.cancel();
    this.id = crypto.randomUUID();
    this.seq = 0;
    this.receivedSeq = -1;
    this.muted = false;
    const payload: VoiceOptions = { sample_rate: options.sample_rate };
    if (options.speech !== undefined) payload.speech = options.speech;
    if (options.mode !== undefined) payload.mode = options.mode;
    this.frame('voice.start', payload);
    return this.id;
  }

  private frame(type: string, payload?: object) {
    if (!this.id) return;
    if (!Number.isSafeInteger(this.seq)) throw new Error('Voice sequence exhausted');
    this.send(JSON.stringify({ schema_version: 1, type, generation_id: this.id,
      seq: this.seq++, ...(payload ? { payload } : {}) }));
  }

  setMuted(muted: boolean) { this.muted = muted; }
  setSpeech(speech: boolean) { this.frame('voice.output', { speech }); }
  audio(audio: string) {
    this.frame('voice.audio', { audio: this.muted ? silentAudio(audio) : audio });
  }
  commit() { this.frame('voice.commit'); }
  cancel() {
    this.frame('voice.cancel');
    this.id = null;
  }

  receive(raw: string) {
    if (raw.length > 262144) return;
    let type: string;
    let payload: Payload;
    try {
      const parsed: unknown = JSON.parse(raw);
      if (typeof parsed !== 'object' || parsed === null) return;
      const envelope = parsed as Record<string, unknown>;
      const seq = envelope.seq;
      if (!this.id || envelope.schema_version !== 1 || envelope.stream_id !== this.id
        || typeof envelope.type !== 'string'
        || typeof seq !== 'number' || !Number.isSafeInteger(seq) || seq <= this.receivedSeq
        || typeof envelope.payload !== 'object' || !envelope.payload) return;
      payload = envelope.payload as Payload;
      if (envelope.type === 'speech.chunk' && speechChunkAudio(payload) === null) return;
      this.receivedSeq = seq;
      type = envelope.type;
    } catch { /* Ignore malformed remote envelopes. */ return; }
    try {
      if (type === 'voice.transcript' && typeof payload.text === 'string') {
        this.onStatus();
      }
      this.event(type, payload);
    } catch (error) {
      console.error('[voice] event handler failed', type,
        error instanceof Error ? error.name : typeof error);
    }
  }
}
