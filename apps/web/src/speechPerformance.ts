import type { ScheduledChunk, VoiceChunkMeta } from "./voicePlayer.ts";
import { parseSpeechPlan, speechChunkMeta } from "./speechPlan.ts";
import type { SpeechPlanPayload } from "./speechPlan.ts";
import { publishSpeechCue } from "./speechSync.ts";
import type { SpeechDirectionCue } from "./speechSync.ts";
import { speechChunkAudio, voiceFailedMessage } from "./voice.ts";
import type { ChatMode } from "./devicePrefs";
import { t } from "./i18n/store.ts";

export const MAX_PENDING_PLANS = 16;
const MAX_ENDED_GENERATIONS = 64;

export interface SpeechPlayer {
  readonly currentTime: number;
  readonly scheduledEnd?: number;
  readonly isStopped?: boolean;
  begin?(): void;
  play(audio: string, sampleRate?: number, meta?: VoiceChunkMeta): void;
  complete(): void;
  stop(status?: string): boolean | void;
  setOnSchedule?(listener: ((info: ScheduledChunk) => void) | null): void;
}

export type SpeechPerformanceOptions = {
  player: SpeechPlayer;
  owner: string;
  failureMode?: ChatMode;
  onStatus?: (status: string) => void;
  publishCue?: (owner: string, cue: SpeechDirectionCue | null) => void;
  scheduleFrame?: (callback: () => void) => number;
  cancelFrame?: (id: number) => void;
};

export type SpeechPerformanceEvent = {
  type: string;
  payload: Record<string, unknown>;
  generationId?: string;
};

type TimelineEntry = {
  readonly cue: SpeechDirectionCue;
  readonly startAt: number;
  endAt: number;
};

type ActiveSegment = {
  readonly key: string;
  readonly generationId: string | undefined;
  readonly segmentId: string | undefined;
  entry: TimelineEntry | null;
  cue: SpeechDirectionCue | null;
  planKey: string | null;
};

function defaultScheduleFrame(callback: () => void): number {
  if (typeof globalThis.requestAnimationFrame === "function") {
    return globalThis.requestAnimationFrame(() => callback());
  }
  return setTimeout(callback, 16) as unknown as number;
}

function defaultCancelFrame(id: number): void {
  if (typeof globalThis.cancelAnimationFrame === "function") {
    globalThis.cancelAnimationFrame(id);
    return;
  }
  clearTimeout(id as unknown as ReturnType<typeof setTimeout>);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Coordinates validated phrase plans, audio scheduling and Live2D direction
 * cues for one owner ("text" or "voice"). Cues are published strictly on the
 * AudioContext playback clock so direction never leads or lags the audio.
 */
export class SpeechPerformance {
  private readonly player: SpeechPlayer;
  private readonly owner: string;
  private readonly failureMode: ChatMode;
  private readonly onStatus: ((status: string) => void) | undefined;
  private readonly publishCue: (owner: string, cue: SpeechDirectionCue | null) => void;
  private readonly scheduleFrame: (callback: () => void) => number;
  private readonly cancelFrame: (id: number) => void;
  private readonly pendingPlans = new Map<string, SpeechPlanPayload>();
  private readonly endedGenerations = new Set<string>();
  private timeline: TimelineEntry[] = [];
  private currentEntry: TimelineEntry | null = null;
  private activeSegment: ActiveSegment | null = null;
  private activeGeneration: string | null = null;
  private activeEnded = false;
  private suppressed = false;
  private characterGenerationIdValue: string | null = null;
  private characterEpochValue: number | null = null;
  private frameId: number | null = null;

  constructor(options: SpeechPerformanceOptions) {
    this.player = options.player;
    this.owner = options.owner;
    this.failureMode = options.failureMode ?? "normal";
    this.onStatus = options.onStatus;
    this.publishCue = options.publishCue ?? publishSpeechCue;
    this.scheduleFrame = options.scheduleFrame ?? defaultScheduleFrame;
    this.cancelFrame = options.cancelFrame ?? defaultCancelFrame;
    this.player.setOnSchedule?.((info) => this.handleScheduled(info));
  }

  /**
   * Starts a new generation and discards all pending plans, cues and timers.
   * Persistent suppression (SFW or speech disabled) is only cleared by resume().
   */
  beginGeneration(generationId: string): void {
    if (this.suppressed) return;
    if (this.activeGeneration === generationId && !this.activeEnded) {
      return;
    }
    this.markActiveEnded();
    this.clearState();
    this.emit(null);
    this.endedGenerations.delete(generationId);
    this.activeGeneration = generationId;
    this.activeEnded = false;
    this.player.begin?.();
  }

  /** Permanently discards a generation (e.g. a cancelled turn) and clears its state. */
  discardGeneration(generationId: string): void {
    if (!generationId) return;
    this.recordEndedGeneration(generationId);
    for (const [key, plan] of this.pendingPlans) {
      if (plan.generation_id === generationId) this.pendingPlans.delete(key);
    }
    if (this.activeGeneration === generationId) {
      this.clearState();
      this.emit(null);
      this.activeGeneration = null;
      this.activeEnded = false;
      return;
    }
    if (this.timeline.some(entry => entry.cue.generationId === generationId)) {
      this.timeline = this.timeline.filter(entry => entry.cue.generationId !== generationId);
      if (this.currentEntry && this.currentEntry.cue.generationId === generationId) {
        this.currentEntry = null;
        this.emit(null);
      }
      if (this.timeline.length === 0) this.cancelFrameIfAny();
    }
  }

  /**
   * Invalidates the previous generation; the next event adopts its own generation.
   * Persistent suppression (SFW or speech disabled) is only cleared by resume().
   */
  beginTurn(): void {
    this.markActiveEnded();
    this.clearState();
    this.emit(null);
    this.activeGeneration = null;
    this.activeEnded = false;
  }

  get characterGenerationId(): string | null {
    return this.characterGenerationIdValue;
  }

  get characterEpoch(): number | null {
    return this.characterEpochValue;
  }

  /**
   * Switches the expected character bundle generation. A change immediately
   * ends active playback/plans/cues while leaving suppression (e.g. SFW) as-is.
   */
  setCharacterGeneration(id: string | null, epoch?: number | null): void {
    const nextId = typeof id === "string" && id.length > 0 ? id : null;
    const nextEpoch =
      typeof epoch === "number" && Number.isFinite(epoch) ? epoch : null;
    if (this.characterGenerationIdValue === nextId && this.characterEpochValue === nextEpoch) {
      return;
    }
    this.characterGenerationIdValue = nextId;
    this.characterEpochValue = nextEpoch;
    this.markActiveEnded();
    this.clearState();
    this.emit(null);
    this.player.stop();
  }

  handleEvent(event: SpeechPerformanceEvent): void {
    if (this.suppressed) return;
    if (!this.matchesCharacterGeneration(event.payload)) return;
    switch (event.type) {
      case "voice.plan":
        this.handlePlan(event);
        break;
      case "speech.chunk":
        this.handleChunk(event);
        break;
      case "speech.completed":
        this.handleCompleted(event);
        break;
      case "speech.stopped":
        this.handleStopped(event);
        break;
      case "voice.failed":
        this.handleFailed(event);
        break;
      default:
        break;
    }
  }

  /**
   * Stops the active generation immediately without suppressing future
   * generations. Late events from the aborted generation stay discarded, and
   * the next valid generation is admitted and re-enables the player.
   */
  abort(reason?: string, status?: string): boolean {
    void reason;
    this.markActiveEnded();
    this.clearState();
    this.emit(null);
    this.activeGeneration = null;
    this.activeEnded = false;
    const hadPlayback = this.player.stop(status);
    return hadPlayback === true;
  }

  /** Permanently suppresses playback (e.g. SFW or speech disabled) until resume(). */
  suppress(reason?: string, status?: string): boolean {
    const hadPlayback = this.abort(reason, status);
    this.suppressed = true;
    return hadPlayback;
  }

  /** Backwards-compatible alias for persistent suppression. */
  stop(reason?: string, status?: string): boolean {
    return this.suppress(reason, status);
  }

  /** Re-enables event handling after suppression; discarded generations stay terminal. */
  resume(): void {
    this.suppressed = false;
  }

  /**
   * Finalizes playback when a turn ends even if speech.completed was lost.
   * Marks the active generation ended so late speech events are discarded.
   */
  completeGeneration(generationId?: string): void {
    if (this.suppressed) return;
    if (generationId !== undefined) {
      if (this.endedGenerations.has(generationId)) return;
      if (this.activeGeneration === null || generationId !== this.activeGeneration) return;
    } else if (this.activeGeneration === null) {
      return;
    }
    this.markActiveEnded();
    if (!this.player.isStopped) this.player.complete();
  }

  private handlePlan(event: SpeechPerformanceEvent): void {
    const payload =
      typeof event.payload.generation_id === "string" && event.payload.generation_id.length > 0
        ? event.payload
        : event.generationId
          ? { ...event.payload, generation_id: event.generationId }
          : event.payload;
    const plan = parseSpeechPlan(payload);
    if (!plan) return;
    if (!this.admitGeneration(plan.generation_id)) return;
    const key = `${plan.utterance_id}|${plan.segment_id}`;
    if (this.pendingPlans.has(key)) this.pendingPlans.delete(key);
    while (this.pendingPlans.size >= MAX_PENDING_PLANS) {
      const oldest = this.pendingPlans.keys().next().value;
      if (oldest === undefined) break;
      this.pendingPlans.delete(oldest);
    }
    this.pendingPlans.set(key, plan);
  }

  private handleChunk(event: SpeechPerformanceEvent): void {
    const payload = event.payload;
    const meta = speechChunkMeta(payload);
    const generationId = meta?.generationId ?? this.eventGeneration(payload, event.generationId);
    if (!this.admitGeneration(generationId)) return;
    const chunk = speechChunkAudio(payload);
    if (!chunk) return;
    let playMeta: VoiceChunkMeta | undefined;
    if (meta) {
      playMeta = {
        ...meta,
        ...(meta.generationId === undefined && this.activeGeneration
          ? { generationId: this.activeGeneration }
          : {}),
      };
    } else if (this.activeGeneration) {
      playMeta = { generationId: this.activeGeneration };
    }
    this.player.play(chunk.audio, chunk.sampleRate, playMeta);
  }

  private handleCompleted(event: SpeechPerformanceEvent): void {
    const payload = event.payload;
    const generationId = this.eventGeneration(payload, event.generationId);
    if (!this.admitGeneration(generationId)) return;
    const skipped = payload.skipped === true;
    const textFallback = payload.text_fallback === true;
    this.markActiveEnded();
    if (skipped) {
      this.clearState();
      this.emit(null);
      return;
    }
    if (!this.player.isStopped) this.player.complete();
    if (textFallback) {
      this.onStatus?.(t("speech.performance.noResult"));
    }
  }

  private handleStopped(event: SpeechPerformanceEvent): void {
    const payload = event.payload;
    const generationId = this.eventGeneration(payload, event.generationId);
    if (!this.admitGeneration(generationId)) return;
    this.markActiveEnded();
    this.player.stop(t("speech.performance.stopped"));
    this.clearState();
    this.emit(null);
  }

  private handleFailed(event: SpeechPerformanceEvent): void {
    const payload = event.payload;
    const generationId = this.eventGeneration(payload, event.generationId);
    if (!this.admitGeneration(generationId)) return;
    this.markActiveEnded();
    this.player.stop(voiceFailedMessage(payload, this.failureMode));
    this.clearState();
    this.emit(null);
  }

  private handleScheduled(info: ScheduledChunk): void {
    if (this.suppressed) return;
    const meta = info.meta;
    if (!meta) return;
    if (
      meta.generationId !== undefined &&
      this.activeGeneration !== null &&
      meta.generationId !== this.activeGeneration
    ) {
      return;
    }
    const segmentKey = this.segmentKey(meta);
    if (segmentKey !== null && this.activeSegment?.key !== segmentKey) {
      if (this.activeSegment) this.dropPendingSegmentPlan(this.activeSegment);
      this.activeSegment = {
        key: segmentKey,
        generationId: meta.generationId ?? this.activeGeneration ?? undefined,
        segmentId: meta.segmentId,
        entry: null,
        cue: null,
        planKey: null,
      };
    }
    const active = segmentKey !== null ? this.activeSegment : null;
    if (active) {
      const existing = active.entry ?? this.findSegmentEntry(meta);
      if (existing) {
        active.entry = existing;
        existing.endAt = Math.max(existing.endAt, info.endAt);
        this.tick();
        return;
      }
      if (active.cue) {
        // The previous entry for this segment already elapsed; resume the same cue.
        const entry: TimelineEntry = {
          cue: active.cue,
          startAt: info.startAt,
          endAt: info.endAt,
        };
        active.entry = entry;
        this.timeline.push(entry);
        this.timeline.sort((left, right) => left.startAt - right.startAt);
        this.tick();
        return;
      }
    }
    const taken = this.takePlan(meta);
    if (!taken) return;
    const { key, plan } = taken;
    const cue: SpeechDirectionCue = {
      owner: this.owner,
      generationId: plan.generation_id,
      segmentId: plan.segment_id,
      expression: plan.plan.expression,
      intensity: plan.plan.intensity,
      motion: plan.plan.motion,
      lossReport: plan.loss_report,
      timingSource: meta.timingSource ?? plan.timing_source,
    };
    const entry: TimelineEntry = { cue, startAt: info.startAt, endAt: info.endAt };
    if (active) {
      active.entry = entry;
      active.cue = cue;
      active.planKey = key;
    }
    this.timeline.push(entry);
    this.timeline.sort((left, right) => left.startAt - right.startAt);
    this.tick();
  }

  private segmentKey(meta: VoiceChunkMeta): string | null {
    if (!meta.segmentId && meta.segmentIndex === undefined) return null;
    const generationId = meta.generationId ?? this.activeGeneration ?? "";
    const utteranceId = meta.utteranceId ?? "";
    const segment = meta.segmentId ?? `#${meta.segmentIndex}`;
    return `${generationId}|${utteranceId}|${segment}`;
  }

  private findSegmentEntry(meta: VoiceChunkMeta): TimelineEntry | null {
    if (!meta.segmentId) return null;
    const generationId = meta.generationId ?? this.activeGeneration;
    for (const entry of this.timeline) {
      if (entry.cue.segmentId !== meta.segmentId) continue;
      if (generationId !== null && entry.cue.generationId !== generationId) continue;
      return entry;
    }
    return null;
  }

  private dropPendingSegmentPlan(segment: ActiveSegment): void {
    if (segment.planKey) this.pendingPlans.delete(segment.planKey);
    if (!segment.segmentId) return;
    for (const [key, plan] of this.pendingPlans) {
      if (plan.segment_id !== segment.segmentId) continue;
      if (segment.generationId && plan.generation_id !== segment.generationId) continue;
      this.pendingPlans.delete(key);
    }
  }

  private takePlan(meta: VoiceChunkMeta): { key: string; plan: SpeechPlanPayload } | null {
    if (!meta.segmentId && meta.segmentIndex === undefined) return null;
    for (const [key, plan] of this.pendingPlans) {
      if (meta.generationId && plan.generation_id !== meta.generationId) continue;
      if (meta.utteranceId && plan.utterance_id !== meta.utteranceId) continue;
      if (meta.segmentId && plan.segment_id !== meta.segmentId) continue;
      if (
        meta.segmentId === undefined &&
        meta.segmentIndex !== undefined &&
        plan.segment_index !== meta.segmentIndex
      ) {
        continue;
      }
      this.pendingPlans.delete(key);
      return { key, plan };
    }
    return null;
  }

  private tick(): void {
    if (this.suppressed) return;
    const now = this.player.currentTime;
    while (this.timeline.length > 0 && this.timeline[0]!.endAt <= now) {
      const ended = this.timeline.shift()!;
      if (this.activeSegment?.entry === ended) this.activeSegment.entry = null;
      if (this.currentEntry === ended) {
        this.currentEntry = null;
        this.emit(null);
      }
    }
    const active =
      this.timeline.find(entry => entry.startAt <= now && entry.endAt > now) ?? null;
    if (active) {
      if (this.currentEntry !== active) {
        this.currentEntry = active;
        this.emit(active.cue);
      }
    } else if (
      this.currentEntry &&
      (now >= this.currentEntry.endAt || now < this.currentEntry.startAt)
    ) {
      this.currentEntry = null;
      this.emit(null);
    }
    if (this.timeline.length > 0) this.requestFrame();
  }

  private requestFrame(): void {
    if (this.frameId !== null) return;
    this.frameId = this.scheduleFrame(() => {
      this.frameId = null;
      this.tick();
    });
  }

  private cancelFrameIfAny(): void {
    if (this.frameId === null) return;
    this.cancelFrame(this.frameId);
    this.frameId = null;
  }

  private clearState(): void {
    this.cancelFrameIfAny();
    this.timeline = [];
    this.currentEntry = null;
    this.activeSegment = null;
    this.pendingPlans.clear();
  }

  private recordEndedGeneration(generationId: string): void {
    this.endedGenerations.delete(generationId);
    this.endedGenerations.add(generationId);
    if (this.endedGenerations.size > MAX_ENDED_GENERATIONS) {
      const oldest = this.endedGenerations.values().next().value;
      if (oldest !== undefined) this.endedGenerations.delete(oldest);
    }
  }

  private markActiveEnded(): void {
    if (this.activeGeneration === null) return;
    this.recordEndedGeneration(this.activeGeneration);
    this.activeEnded = true;
  }

  private admitGeneration(generationId: string | undefined): boolean {
    if (this.suppressed) return false;
    if (generationId === undefined) return !this.activeEnded;
    if (this.endedGenerations.has(generationId)) return false;
    if (this.activeGeneration === null) {
      this.activeGeneration = generationId;
      this.activeEnded = false;
      this.player.begin?.();
      return true;
    }
    if (generationId !== this.activeGeneration) {
      if (!this.activeEnded) return false;
      this.clearState();
      this.emit(null);
      this.activeGeneration = generationId;
      this.activeEnded = false;
      this.player.begin?.();
      return true;
    }
    return !this.activeEnded;
  }

  private matchesCharacterGeneration(payload: Record<string, unknown>): boolean {
    const expectedId = this.characterGenerationIdValue;
    const expectedEpoch = this.characterEpochValue;
    const rawId = payload.character_generation_id;
    if (rawId !== undefined && rawId !== null) {
      if (typeof rawId !== "string") return false;
      if (expectedId !== null && rawId !== expectedId) return false;
    }
    const rawEpoch = payload.character_epoch;
    if (rawEpoch !== undefined && rawEpoch !== null) {
      if (typeof rawEpoch !== "number" || !Number.isFinite(rawEpoch)) return false;
      if (expectedEpoch !== null && rawEpoch !== expectedEpoch) return false;
    }
    return true;
  }

  private eventGeneration(
    payload: Record<string, unknown>,
    fallback?: string,
  ): string | undefined {
    const direct = payload.generation_id;
    if (typeof direct === "string" && direct.length > 0) return direct;
    if (isRecord(payload.meta)) {
      const nested = payload.meta.generation_id ?? payload.meta.generationId;
      if (typeof nested === "string" && nested.length > 0) return nested;
    }
    if (typeof fallback === "string" && fallback.length > 0) return fallback;
    return undefined;
  }

  private emit(cue: SpeechDirectionCue | null): void {
    this.publishCue(this.owner, cue);
  }
}
