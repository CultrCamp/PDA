export type VoiceOptions = { sample_rate: 24000 };
type Payload = Record<string, unknown>;

export class VoiceSession {
  private id: string | null = null;
  private seq = 0;
  private receivedSeq = -1;
  private send: (frame: string) => void;
  private transcript: (text: string) => void;
  private event: (type: string, payload: Payload) => void;

  constructor(send: (frame: string) => void, transcript: (text: string) => void,
    event: (type: string, payload: Payload) => void = () => {}) {
    this.send = send;
    this.transcript = transcript;
    this.event = event;
  }

  start(options: VoiceOptions = { sample_rate: 24000 }) {
    this.cancel();
    this.id = crypto.randomUUID();
    this.seq = 0;
    this.receivedSeq = -1;
    this.frame('voice.start', options);
    return this.id;
  }

  private frame(type: string, payload?: object) {
    if (!this.id) return;
    if (!Number.isSafeInteger(this.seq)) throw new Error('Voice sequence exhausted');
    this.send(JSON.stringify({ schema_version: 1, type, generation_id: this.id,
      seq: this.seq++, ...(payload ? { payload } : {}) }));
  }

  audio(audio: string) { this.frame('voice.audio', { audio }); }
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
        this.transcript(payload.text);
      }
      this.event(envelope.type, payload);
    } catch { /* Ignore malformed remote envelopes. */ }
  }
}


