import type { ChatMode } from './devicePrefs';
import { subscribePlaybackFeedback } from './voicePlayer.ts';
import type { PlaybackFeedback } from './voicePlayer.ts';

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
  not_configured: '음성 합성이 설정되지 않았습니다',
  quota_unavailable: '사용량 정책으로 음성 합성을 사용할 수 없습니다',
  quota_exhausted: '음성 합성 사용량을 모두 사용했습니다',
  unsupported_model: '설정된 음성 모델을 사용할 수 없습니다',
  unsupported_option: '설정된 음성 옵션(보이스/스타일)을 사용할 수 없습니다',
  unsupported_format: '음성 응답 형식이 지원되지 않습니다',
  invalid_request: '음성 합성 요청이 거부되었습니다',
  invalid_response: '음성 응답 형식이 올바르지 않습니다',
  invalid_audio: '음성 응답 데이터가 올바르지 않습니다',
  empty_audio: '음성 응답에 재생할 오디오가 없습니다',
  authentication: '음성 인증에 실패했습니다',
  endpoint_blocked: '음성 엔드포인트가 허용되지 않습니다',
  rate_limit: '음성 요청 한도에 도달했습니다',
  timeout: '음성 응답 시간이 초과되었습니다',
  transport_error: '음성 엔드포인트에 연결할 수 없습니다',
  provider_error: '음성 합성 중 오류가 발생했습니다',
  REQUEST_QUEUE_FULL: '음성 요청이 많아 대기 중입니다. 잠시 후 다시 시도해 주세요',
  provider_unavailable: '음성 합성을 사용할 수 없습니다',
  response_too_large: '음성 응답이 크기 한도를 초과했습니다',
  audio_limit: '음성 응답이 길이 한도를 초과했습니다',
};

export function voiceFallbackHint(mode: ChatMode) {
  return mode === 'voice' ? 'Normal 모드에서 텍스트를 사용하세요.' : '텍스트를 사용하세요.';
}

export function voiceFailedMessage(payload: Payload, mode: ChatMode = 'normal') {
  if (payload.stage === 'stt' && payload.code === 'empty_transcript') {
    return '음성을 인식하지 못했습니다. 다시 말씀해 주세요.';
  }
  if (payload.stage === 'tts') {
    const code = typeof payload.code === 'string' ? payload.code : 'provider_error';
    const reason = TTS_FAILURE_REASONS[code] ?? '알 수 없는 오류';
    return mode === 'voice'
      ? `음성 합성에 실패했습니다. (${reason}) 응답 텍스트는 대화 영역에서 확인할 수 있습니다.`
      : `음성 합성에 실패했습니다. (${reason}) 텍스트로 확인하세요.`;
  }
  if (mode === 'voice') {
    return `음성 처리에 실패했습니다. ${voiceFallbackHint(mode)}`;
  }
  return '음성 처리에 실패했습니다. 텍스트 응답을 확인하세요.';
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
  private generationCounter = 0;
  private unsubscribeFeedback: (() => void) | null = null;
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
    this.generationCounter += 1;
    this.unsubscribeFeedback = subscribePlaybackFeedback(feedback =>
      this.sendPlaybackFeedback(feedback));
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
    this.unsubscribeFeedback?.();
    this.unsubscribeFeedback = null;
  }

  private sendPlaybackFeedback(feedback: PlaybackFeedback) {
    if (!this.id || feedback.generationId !== this.id) return;
    this.frame('voice.playback_feedback', {
      generation: this.generationCounter,
      played_chunks: feedback.played_chunks,
      playback_completed: feedback.playback_completed,
      playback_started_ms: feedback.playback_started_ms,
      barge_in_stopped_ms: feedback.barge_in_stopped_ms,
      late_chunks_dropped: feedback.late_chunks_dropped,
    });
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
