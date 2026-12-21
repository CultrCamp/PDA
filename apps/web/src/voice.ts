export type VoiceOptions = { sample_rate: 24000 };
type Payload = Record<string, unknown>;

export function voiceFailedMessage(payload: Payload) {
  if (payload.stage === 'stt' && payload.code === 'empty_transcript') {
    return '음성을 인식하지 못했습니다. 다시 말씀해 주세요.';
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
    this.frame('voice.start', options);
    return this.id;
  }

  private frame(type: string, payload?: object) {
    if (!this.id) return;
    if (!Number.isSafeInteger(this.seq)) throw new Error('Voice sequence exhausted');
    this.send(JSON.stringify({ schema_version: 1, type, generation_id: this.id,
      seq: this.seq++, ...(payload ? { payload } : {}) }));
  }

  setMuted(muted: boolean) { this.muted = muted; }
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
    try {
      const envelope = JSON.parse(raw);
      if (!this.id || envelope.schema_version !== 1 || envelope.stream_id !== this.id
        || !Number.isSafeInteger(envelope.seq) || envelope.seq <= this.receivedSeq
        || typeof envelope.payload !== 'object' || !envelope.payload) return;
      const payload = envelope.payload;
      if (envelope.type === 'speech.chunk' && (payload.format !== 'pcm_s16le'
        || payload.sample_rate !== 24000 || typeof payload.audio !== 'string'
        || payload.audio.length > 43692 || !/^[A-Za-z0-9+/]*={0,2}$/.test(payload.audio))) return;
      this.receivedSeq = envelope.seq;
      if (envelope.type === 'voice.transcript' && typeof payload.text === 'string') {
        this.onStatus();
      }
      this.event(envelope.type, payload);
    } catch { /* Ignore malformed remote envelopes. */ }
  }
}


