export const VOICE_SAMPLE_RATE = 24000;
const MAX_CHUNK_DECODED_BYTES = 32768;
const MAX_PLAYBACK_SECONDS = 30;

/**
 * Shared PCM playback queue for voice-session and text-turn speech events.
 * Audio is scheduled from a single AudioContext so chunks stay gapless.
 */
export class VoicePlayer {
  private context: AudioContext | null;
  private readonly sources = new Set<AudioBufferSourceNode>();
  private end = 0;
  private played = false;
  private stopped = false;
  private completed = false;
  private readonly onStatus: (status: string) => void;

  constructor(onStatus: (status: string) => void = () => {}, context: AudioContext | null = null) {
    this.onStatus = onStatus;
    this.context = context;
  }

  get isStopped(): boolean {
    return this.stopped;
  }

  get hasPlayed(): boolean {
    return this.played;
  }

  /** Stops any in-flight audio and prepares the player for a new turn. */
  begin(): void {
    this.stopSources();
    this.end = 0;
    this.played = false;
    this.stopped = false;
    this.completed = false;
  }

  /** Creates or resumes the AudioContext; call from a user gesture. */
  prepare(): void {
    if (!this.context) {
      this.context = new AudioContext({ sampleRate: VOICE_SAMPLE_RATE });
    }
    if (this.context.state === "suspended") {
      void this.context.resume();
    }
  }

  play(audio: string): void {
    if (this.stopped || !this.context) return;
    let raw: string;
    try {
      raw = atob(audio);
    } catch {
      return;
    }
    if (!raw.length || raw.length > MAX_CHUNK_DECODED_BYTES || raw.length % 2) return;
    const context = this.context;
    const duration = raw.length / (VOICE_SAMPLE_RATE * 2);
    if (Math.max(0, this.end - context.currentTime) + duration > MAX_PLAYBACK_SECONDS) {
      this.stop("음성 버퍼 한도 초과. 텍스트 응답을 확인하세요.");
      return;
    }
    const pcm = new DataView(Uint8Array.from(raw, character => character.charCodeAt(0)).buffer);
    const buffer = context.createBuffer(1, raw.length / 2, VOICE_SAMPLE_RATE);
    const output = buffer.getChannelData(0);
    for (let index = 0; index < output.length; index++) {
      output[index] = pcm.getInt16(index * 2, true) / 32768;
    }
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    this.sources.add(source);
    source.onended = () => {
      this.sources.delete(source);
      if (!this.stopped && this.completed && this.sources.size === 0) {
        this.onStatus("음성 재생 완료");
      }
    };
    const at = Math.max(context.currentTime, this.end);
    source.start(at);
    this.played = true;
    this.end = at + buffer.duration;
    this.onStatus("AI 생성 음성 재생 중");
  }

  complete(): void {
    if (this.stopped) return;
    this.completed = true;
    if (this.sources.size === 0) {
      this.onStatus(this.played ? "음성 재생 완료" : "음성 합성 결과가 없습니다.");
    }
  }

  /** Stops playback immediately and returns whether audio had been queued. */
  stop(status?: string): boolean {
    const hadPlayback = this.played && !this.stopped;
    this.stopped = true;
    this.completed = false;
    this.stopSources();
    if (this.context) this.end = this.context.currentTime;
    if (status !== undefined) this.onStatus(status);
    return hadPlayback;
  }

  private stopSources(): void {
    for (const source of this.sources) {
      try {
        source.stop();
      } catch {
        /* Already ended. */
      }
    }
    this.sources.clear();
  }
}
