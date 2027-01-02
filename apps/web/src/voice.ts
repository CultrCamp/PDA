import type { ChatMode } from './devicePrefs';
import { subscribePlaybackFeedback } from './voicePlayer.ts';
import type { PlaybackFeedback } from './voicePlayer.ts';
import { t } from './i18n/store.ts';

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
  get not_configured() {
    return t('voice.failure.notConfigured');
  },
  get quota_unavailable() {
    return t('voice.failure.quotaUnavailable');
  },
  get quota_exhausted() {
    return t('voice.failure.quotaExhausted');
  },
  get unsupported_model() {
    return t('voice.failure.unsupportedModel');
  },
  get unsupported_option() {
    return t('voice.failure.unsupportedOption');
  },
  get unsupported_format() {
    return t('voice.failure.unsupportedFormat');
  },
  get invalid_request() {
    return t('voice.failure.invalidRequest');
  },
  get invalid_response() {
    return t('voice.failure.invalidResponse');
  },
  get invalid_audio() {
    return t('voice.failure.invalidAudio');
  },
  get empty_audio() {
    return t('voice.failure.emptyAudio');
  },
  get authentication() {
    return t('voice.failure.authentication');
  },
  get endpoint_blocked() {
    return t('voice.failure.endpointBlocked');
  },
  get rate_limit() {
    return t('voice.failure.rateLimit');
  },
  get timeout() {
    return t('voice.failure.timeout');
  },
  get transport_error() {
    return t('voice.failure.transportError');
  },
  get provider_error() {
    return t('voice.failure.providerError');
  },
  get REQUEST_QUEUE_FULL() {
    return t('voice.failure.requestQueueFull');
  },
  get provider_unavailable() {
    return t('voice.failure.providerUnavailable');
  },
  get response_too_large() {
    return t('voice.failure.responseTooLarge');
  },
  get audio_limit() {
    return t('voice.failure.audioLimit');
  },
};

export function voiceFallbackHint(mode: ChatMode) {
  return mode === 'voice' ? t('voice.hint.voiceMode') : t('voice.hint.normalMode');
}

export function voiceFailedMessage(payload: Payload, mode: ChatMode = 'normal') {
  if (payload.stage === 'stt' && payload.code === 'empty_transcript') {
    return t('voice.error.emptyTranscript');
  }
  if (payload.stage === 'tts') {
    const code = typeof payload.code === 'string' ? payload.code : 'provider_error';
    const reason = TTS_FAILURE_REASONS[code] ?? t('voice.failure.unknown');
    return mode === 'voice'
      ? t('voice.error.ttsFailedVoice', { reason })
      : t('voice.error.ttsFailedNormal', { reason });
  }
  if (mode === 'voice') {
    return t('voice.error.processFailedVoice', { hint: voiceFallbackHint(mode) });
  }
  return t('voice.error.processFailedNormal');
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
