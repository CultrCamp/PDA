import { publishLipSync, rmsToLipSyncOpen, sampleRms } from "./lipSync.ts";
import { t } from "./i18n/store.ts";

export const VOICE_SAMPLE_RATE = 24000;
const MAX_CHUNK_DECODED_BYTES = 32768;
/** Maximum unplayed scheduled audio kept ahead of playback (lookahead cap). */
const MAX_SCHEDULED_AHEAD_SECONDS = 30;
/** Absolute cap for chunks held while the lookahead window is full. */
const MAX_HOLD_SECONDS = 600;
/** Byte cap computed at 24kHz; 32kHz chunks hit this cap sooner (conservative). */
const MAX_HOLD_BYTES = MAX_HOLD_SECONDS * VOICE_SAMPLE_RATE * 2;


export type VoiceChunkMeta = {
  generationId?: string;
  utteranceId?: string;
  segmentId?: string;
  segmentIndex?: number;
  timingSource?: "native" | "estimated";
};

/**
 * Client playback feedback measured on the AudioContext clock.
 * Field names match the server's allow-listed `voice.playback_feedback`
 * payload; `generationId` only routes the report to the owning voice session.
 */
export type PlaybackFeedback = {
  generationId: string | null;
  played_chunks: number;
  playback_completed: boolean;
  playback_started_ms: number | null;
  barge_in_stopped_ms: number | null;
  late_chunks_dropped: number;
};

type PlaybackFeedbackListener = (feedback: PlaybackFeedback) => void;
const playbackFeedbackListeners = new Set<PlaybackFeedbackListener>();

export function subscribePlaybackFeedback(
  listener: PlaybackFeedbackListener,
): () => void {
  playbackFeedbackListeners.add(listener);
  return () => {
    playbackFeedbackListeners.delete(listener);
  };
}

function publishPlaybackFeedback(feedback: PlaybackFeedback): void {
  for (const listener of playbackFeedbackListeners) {
    try {
      listener(feedback);
    } catch {
      // A broken listener must not interrupt audio playback.
    }
  }
}

export type ScheduledChunk = {
  meta: VoiceChunkMeta | null;
  startAt: number;
  endAt: number;
  sampleRate: number;
};

/** Minimal AudioContext surface used by VoicePlayer (tests can inject a fake). */
export interface AudioContextLike {
  readonly state: AudioContextState;
  readonly currentTime: number;
  readonly destination: AudioDestinationNode;
  resume(): Promise<void>;
  createAnalyser?(): AnalyserNode;
  createBuffer(numberOfChannels: number, length: number, sampleRate: number): AudioBuffer;
  createBufferSource(): AudioBufferSourceNode;
}

type HeldChunk = {
  readonly bytes: Uint8Array;
  readonly sampleRate: number;
  readonly duration: number;
  readonly meta: VoiceChunkMeta | null;
};

/**
 * Shared PCM playback queue for voice-session and text-turn speech events.
 * Audio is scheduled from a single AudioContext so chunks stay gapless.
 * Chunks that would exceed the scheduler lookahead window are held as raw
 * s16le PCM and drained in FIFO order when scheduled time becomes available.
 */
export class VoicePlayer {
  private context: AudioContextLike | null;
  private readonly sources = new Set<AudioBufferSourceNode>();
  private readonly held: HeldChunk[] = [];
  private heldBytes = 0;
  private end = 0;
  private played = false;
  private hadAudio = false;
  private stopped = false;
  private completed = false;
  private finished = false;
  private generationId: string | null = null;
  private generationStartedAt = 0;
  private firstPlaybackAt: number | null = null;
  private playedChunks = 0;
  private lateChunksDropped = 0;
  private feedbackSent = false;
  private analyser: AnalyserNode | null = null;
  private lipSamples: Float32Array<ArrayBuffer> | null = null;
  private lipTimer: ReturnType<typeof setInterval> | null = null;
  private lipOpen = 0;
  private readonly onStatus: (status: string) => void;
  private onSchedule: ((info: ScheduledChunk) => void) | undefined;

  constructor(
    onStatus: (status: string) => void = () => {},
    context: AudioContextLike | null = null,
    onSchedule?: (info: ScheduledChunk) => void,
  ) {
    this.onStatus = onStatus;
    this.context = context;
    this.onSchedule = onSchedule;
  }

  get isStopped(): boolean {
    return this.stopped;
  }

  get hasPlayed(): boolean {
    return this.played;
  }

  /** Current playback clock of the underlying AudioContext. */
  get currentTime(): number {
    return this.context?.currentTime ?? 0;
  }

  /** Scheduled end time (AudioContext clock) of all queued chunks. */
  get scheduledEnd(): number {
    return this.end;
  }

  /** Replaces the schedule listener (used by SpeechPerformance). */
  setOnSchedule(listener?: ((info: ScheduledChunk) => void) | null): void {
    this.onSchedule = listener ?? undefined;
  }

  /** Stops any in-flight audio and prepares the player for a new turn. */
  begin(): void {
    if (
      this.generationId !== null &&
      !this.feedbackSent &&
      (this.played || this.hadAudio || this.held.length > 0)
    ) {
      // Report the interrupted generation before resetting its state.
      this.stop();
    }
    this.stopSources();
    this.clearHeld();
    this.stopLipSync();
    this.end = 0;
    this.played = false;
    this.hadAudio = false;
    this.stopped = false;
    this.completed = false;
    this.finished = false;
    this.generationId = null;
    this.generationStartedAt = this.context?.currentTime ?? 0;
    this.firstPlaybackAt = null;
    this.playedChunks = 0;
    this.lateChunksDropped = 0;
    this.feedbackSent = false;
  }

  /** Resets the player for a new turn, clearing scheduled and held audio. */
  reset(): void {
    this.begin();
  }

  /** Creates or resumes the AudioContext; call from a user gesture. */
  prepare(): void {
    if (!this.context) {
      // AudioContext stays at 24kHz; 32kHz buffers rely on browser resampling.
      this.context = new AudioContext({ sampleRate: VOICE_SAMPLE_RATE });
    }
    if (this.context.state === "suspended") {
      void this.context.resume();
    }
    this.ensureAnalyser();
  }

  private ensureAnalyser(): void {
    const context = this.context;
    if (!context || this.analyser) return;
    if (typeof context.createAnalyser !== "function") return;
    const analyser = context.createAnalyser();
    analyser.fftSize = 512;
    analyser.smoothingTimeConstant = 0.2;
    analyser.connect(context.destination);
    this.analyser = analyser;
    this.lipSamples = new Float32Array(analyser.fftSize);
  }

  private startLipSync(): void {
    if (!this.analyser || this.lipTimer !== null) return;
    this.lipTimer = setInterval(() => this.sampleLipSync(), 33);
  }

  private sampleLipSync(): void {
    const analyser = this.analyser;
    const samples = this.lipSamples;
    if (!analyser || !samples || this.stopped) return;
    analyser.getFloatTimeDomainData(samples);
    const target = rmsToLipSyncOpen(sampleRms(samples));
    const alpha = target > this.lipOpen ? 0.55 : 0.22;
    this.lipOpen += (target - this.lipOpen) * alpha;
    if (this.lipOpen < 0.01) this.lipOpen = 0;
    publishLipSync({
      open: this.lipOpen,
      form: 0.25,
      funnel: 0,
      pucker: 0,
    });
  }

  private stopLipSync(): void {
    if (this.lipTimer !== null) {
      clearInterval(this.lipTimer);
      this.lipTimer = null;
    }
    this.lipOpen = 0;
    publishLipSync(null);
  }

  play(audio: string, sampleRate = VOICE_SAMPLE_RATE, meta?: VoiceChunkMeta): void {
    const chunkGeneration = meta?.generationId ?? null;
    if (
      chunkGeneration !== null &&
      this.generationId !== null &&
      chunkGeneration !== this.generationId
    ) {
      this.lateChunksDropped += 1;
      return;
    }
    if (this.stopped || !this.context) {
      if (this.stopped && chunkGeneration !== null) this.lateChunksDropped += 1;
      return;
    }
    let raw: string;
    try {
      raw = atob(audio);
    } catch {
      return;
    }
    if (!raw.length || raw.length > MAX_CHUNK_DECODED_BYTES || raw.length % 2) return;
    const bytes = new Uint8Array(raw.length);
    for (let index = 0; index < raw.length; index += 1) {
      bytes[index] = raw.charCodeAt(index);
    }
    if (this.generationId === null && chunkGeneration !== null) {
      this.generationId = chunkGeneration;
    }
    this.held.push({
      bytes,
      sampleRate,
      duration: raw.length / (sampleRate * 2),
      meta: meta ?? null,
    });
    this.heldBytes += bytes.length;
    this.drain();
    if (this.stopped) return;
    if (this.heldBytes > MAX_HOLD_BYTES) {
      this.stop(t("speech.performance.holdLimit"));
    }
  }

  complete(): void {
    if (this.stopped) return;
    this.completed = true;
    this.maybeFinish();
  }

  /** Stops playback immediately and returns whether audio had been queued. */
  stop(status?: string): boolean {
    const hadPlayback = this.played && !this.stopped;
    const stoppedAt = this.context?.currentTime ?? 0;
    this.stopped = true;
    this.completed = false;
    this.finished = false;
    this.played = false;
    this.hadAudio = false;
    this.stopSources();
    this.clearHeld();
    this.stopLipSync();
    if (this.context) this.end = this.context.currentTime;
    const bargeInStoppedMs =
      this.firstPlaybackAt !== null
        ? Math.max(0, Math.round((stoppedAt - this.firstPlaybackAt) * 1000))
        : null;
    this.emitFeedback(false, bargeInStoppedMs);
    if (status !== undefined) this.onStatus(status);
    return hadPlayback;
  }

  private drain(): void {
    const context = this.context;
    if (!context || this.stopped) return;
    while (this.held.length > 0) {
      const next = this.held[0];
      if (!next) break;
      const lookahead = Math.max(0, this.end - context.currentTime);
      if (lookahead + next.duration > MAX_SCHEDULED_AHEAD_SECONDS) break;
      this.held.shift();
      this.heldBytes -= next.bytes.length;
      this.schedule(context, next);
    }
    this.maybeFinish();
  }

  private schedule(context: AudioContextLike, chunk: HeldChunk): void {
    const pcm = new DataView(
      chunk.bytes.buffer,
      chunk.bytes.byteOffset,
      chunk.bytes.byteLength,
    );
    const buffer = context.createBuffer(1, chunk.bytes.length / 2, chunk.sampleRate);
    const output = buffer.getChannelData(0);
    for (let index = 0; index < output.length; index++) {
      output[index] = pcm.getInt16(index * 2, true) / 32768;
    }
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.analyser ?? context.destination);
    this.sources.add(source);
    source.onended = () => {
      // Ignore late callbacks from sources detached by stop/begin/reset.
      if (!this.sources.delete(source)) return;
      this.drain();
      if (this.sources.size === 0 && this.held.length === 0) {
        // Always clear lipsync when playback drains.
        this.stopLipSync();
        if (!this.completed) {
          // The generation is still open (e.g. transient stream gap); more
          // chunks may arrive, so keep completion pending without a terminal
          // status. A later complete() or chunk resumes playback cleanly.
          return;
        }
        this.played = false;
        if (!this.finished) {
          this.finished = true;
          this.onStatus(
            this.hadAudio
              ? t("speech.performance.complete")
              : t("speech.performance.noResult"),
          );
          this.emitFeedback(true, null);
        }
      }
    };
    const at = Math.max(context.currentTime, this.end);
    source.start(at);
    const endAt = at + chunk.duration;
    this.played = true;
    this.hadAudio = true;
    this.finished = false;
    this.end = endAt;
    this.generationId ??= chunk.meta?.generationId ?? null;
    this.playedChunks += 1;
    if (this.firstPlaybackAt === null) this.firstPlaybackAt = at;
    try {
      this.onSchedule?.({
        meta: chunk.meta,
        startAt: at,
        endAt,
        sampleRate: chunk.sampleRate,
      });
    } catch {
      // A broken schedule listener must not interrupt audio playback.
    }
    this.startLipSync();
    this.onStatus(t("speech.performance.playing"));
  }

  private maybeFinish(): void {
    if (this.stopped || !this.completed) return;
    if (this.held.length > 0) return;
    if (this.sources.size > 0) {
      const context = this.context;
      const exhausted = context === null || this.end <= context.currentTime;
      if (!exhausted) return;
    }
    // With no scheduled or held sources there is nothing left to end, so always
    // stop lipsync and clear playing state (even if played is false or end is
    // stale/ahead of the playback clock).
    this.stopLipSync();
    this.played = false;
    if (!this.finished) {
      this.finished = true;
      this.onStatus(
        this.hadAudio
          ? t("speech.performance.complete")
          : t("speech.performance.noResult"),
      );
      this.emitFeedback(true, null);
    }
  }

  /** Emits one AudioContext-clock feedback snapshot per generation. */
  private emitFeedback(
    playbackCompleted: boolean,
    bargeInStoppedMs: number | null,
  ): void {
    if (this.feedbackSent) return;
    this.feedbackSent = true;
    const playbackStartedMs =
      this.firstPlaybackAt !== null
        ? Math.max(
            0,
            Math.round((this.firstPlaybackAt - this.generationStartedAt) * 1000),
          )
        : null;
    publishPlaybackFeedback({
      generationId: this.generationId,
      played_chunks: this.playedChunks,
      playback_completed: playbackCompleted,
      playback_started_ms: playbackStartedMs,
      barge_in_stopped_ms: playbackCompleted ? null : bargeInStoppedMs,
      late_chunks_dropped: this.lateChunksDropped,
    });
  }

  private clearHeld(): void {
    this.held.length = 0;
    this.heldBytes = 0;
  }

  private stopSources(): void {
    for (const source of this.sources) {
      // Detach first so late `ended` callbacks cannot drain old or new queues.
      source.onended = null;
      try {
        source.stop();
      } catch {
        /* Already ended. */
      }
    }
    this.sources.clear();
  }
}
