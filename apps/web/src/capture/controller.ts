import {
  analyzeFrame as requestFrameAnalysis,
  cancelCaptureSession as requestCancelCaptureSession,
  VisionRequestError,
  type AnalyzeFrameInput,
  type FrameAnalysisResult,
  type FrameSource,
} from "./api.ts";
import { t } from "../i18n/store.ts";
import type { FaceTrackingSnapshot, GazePoint } from "./faceTracker.ts";
import {
  FrameSampler,
  type FaceBoxSource,
  type MaskRect,
  type SampleFrameOptions,
  type SampledFrame,
} from "./sampler.ts";

export type CaptureStatus = "idle" | "requesting" | "active" | "denied" | "unsupported";

export type CaptureStopReason =
  | "user"
  | "track_ended"
  | "track_muted"
  | "stream_inactive"
  | "hidden"
  | "offline"
  | "pagehide"
  | "unmount"
  | "conversation_changed"
  | "chat_mode_changed";

export type CaptureTrack = {
  kind?: string;
  readyState: "live" | "ended";
  stop(): void;
  addEventListener(type: string, listener: () => void): void;
  removeEventListener(type: string, listener: () => void): void;
};

export type CaptureStream = {
  active?: boolean;
  getTracks(): CaptureTrack[];
  addEventListener?(type: string, listener: () => void): void;
  removeEventListener?(type: string, listener: () => void): void;
};

export type CaptureVideo = {
  srcObject: unknown;
  videoWidth: number;
  videoHeight: number;
};

export type CaptureMediaDevices = {
  getUserMedia?(constraints?: MediaStreamConstraints): Promise<CaptureStream>;
  getDisplayMedia?(constraints?: DisplayMediaStreamOptions): Promise<CaptureStream>;
};

export type FaceTrackerLike = FaceBoxSource & {
  start(video: CaptureVideo): void;
  stop(): void;
  setUpdateListener?(listener: ((snapshot: FaceTrackingSnapshot) => void) | null): void;
  setReducedMotion?(value: boolean): void;
};

export type FrameSamplerLike = {
  sample(options: SampleFrameOptions): Promise<SampledFrame | null>;
};

export const DEFAULT_SCREEN_MASK_RECTS: readonly MaskRect[] = [
  { x: 0, y: 0, width: 1, height: 0.08 },
  { x: 0, y: 0.92, width: 1, height: 0.08 },
];

export type CaptureControllerOptions = {
  mediaDevices: CaptureMediaDevices;
  video: CaptureVideo;
  faceTracker: FaceTrackerLike;
  sampler?: FrameSamplerLike;
  analyzeFrame?: (
    input: AnalyzeFrameInput,
    signal?: AbortSignal,
  ) => Promise<FrameAnalysisResult>;
  cancelSession?: (sessionId: string) => Promise<void>;
  createSessionId?: () => string;
  onStatusChange?: (status: CaptureStatus) => void;
  onGazeChange?: (gaze: GazePoint | null) => void;
  maskRects?: readonly MaskRect[];
  maskSensitiveBars?: boolean;
  reducedMotion?: boolean;
};

export type CaptureFrameRequest = {
  conversationId: string;
  turnIdempotencyKey: string;
};

export type CaptureFrameOutcome =
  | { ok: true; analysis: FrameAnalysisResult }
  | {
      ok: false;
      reason:
        | "inactive"
        | "busy"
        | "no_frame"
        | "sample_failed"
        | "stale"
        | "analysis_failed";
      errorCode?: string;
      message?: string;
    };

type TrackListenerEntry = { track: CaptureTrack; type: string; listener: () => void };
type StreamListenerEntry = { type: string; listener: () => void };

function errorName(error: unknown): string {
  if (typeof error === "object" && error !== null && "name" in error) {
    const name = (error as { name?: unknown }).name;
    if (typeof name === "string") return name;
  }
  return "";
}

function visionErrorCode(error: unknown): string | undefined {
  if (error instanceof VisionRequestError) return error.code;
  if (typeof error === "object" && error !== null && "code" in error) {
    const code = (error as { code?: unknown }).code;
    if (typeof code === "string" && code) return code;
  }
  return undefined;
}

function captureErrorStatus(error: unknown): CaptureStatus {
  const name = errorName(error);
  if (name === "NotAllowedError" || name === "SecurityError") return "denied";
  if (name === "NotSupportedError" || name === "NotFoundError") return "unsupported";
  return "idle";
}

function stopStreamTracks(stream: CaptureStream): void {
  for (const track of stream.getTracks()) {
    try {
      track.stop();
    } catch {
      // Releasing a late stream must not throw.
    }
  }
}

/**
 * Explicit-start capture controller for camera/screen sharing.
 * Never starts on construction, never restarts after stop, and keeps at most
 * one frame in flight per session.
 */
export class CaptureController {
  private readonly mediaDevices: CaptureMediaDevices;
  private readonly video: CaptureVideo;
  private readonly faceTracker: FaceTrackerLike;
  private readonly sampler: FrameSamplerLike;
  private readonly analyzeFrame: (
    input: AnalyzeFrameInput,
    signal?: AbortSignal,
  ) => Promise<FrameAnalysisResult>;
  private readonly cancelSession: (sessionId: string) => Promise<void>;
  private readonly createSessionId: () => string;
  private readonly onStatusChange: ((status: CaptureStatus) => void) | undefined;
  private readonly onGazeChange: ((gaze: GazePoint | null) => void) | undefined;

  private currentStatus: CaptureStatus = "idle";
  private currentKind: FrameSource | null = null;
  private currentGaze: GazePoint | null = null;
  private currentSessionId: string | null = null;
  private lastStop: CaptureStopReason | null = null;

  private generation = 0;
  private stream: CaptureStream | null = null;
  private tracks: CaptureTrack[] = [];
  private trackListeners: TrackListenerEntry[] = [];
  private streamListeners: StreamListenerEntry[] = [];
  private abortController: AbortController | null = null;
  private pendingCapture: object | null = null;
  private frameSeq = 0;
  private sessionSentFrames = false;
  private maskRects: MaskRect[];
  private maskSensitiveBars: boolean;
  private reducedMotion: boolean;

  constructor(options: CaptureControllerOptions) {
    this.mediaDevices = options.mediaDevices;
    this.video = options.video;
    this.faceTracker = options.faceTracker;
    this.sampler = options.sampler ?? new FrameSampler();
    this.analyzeFrame =
      options.analyzeFrame ??
      ((input, signal) => requestFrameAnalysis(input, fetch, signal));
    this.cancelSession =
      options.cancelSession ??
      ((sessionId) => requestCancelCaptureSession(sessionId, fetch));
    this.createSessionId = options.createSessionId ?? (() => crypto.randomUUID());
    this.onStatusChange = options.onStatusChange;
    this.onGazeChange = options.onGazeChange;
    this.maskRects = [...(options.maskRects ?? [])];
    this.maskSensitiveBars = options.maskSensitiveBars ?? true;
    this.reducedMotion = options.reducedMotion ?? false;
    this.faceTracker.setUpdateListener?.((snapshot) => {
      if (this.currentStatus !== "active" || this.currentKind !== "camera") return;
      this.setGaze(snapshot.gaze);
    });
    this.faceTracker.setReducedMotion?.(this.reducedMotion);
  }

  get status(): CaptureStatus {
    return this.currentStatus;
  }

  get kind(): FrameSource | null {
    return this.currentKind;
  }

  get gaze(): GazePoint | null {
    return this.currentGaze;
  }

  get sessionId(): string | null {
    return this.currentSessionId;
  }

  get lastStopReason(): CaptureStopReason | null {
    return this.lastStop;
  }

  setMaskRects(rects: readonly MaskRect[]): void {
    this.maskRects = [...rects];
  }

  setMaskSensitiveBars(value: boolean): void {
    this.maskSensitiveBars = value;
  }

  setReducedMotion(value: boolean): void {
    this.reducedMotion = value;
    this.faceTracker.setReducedMotion?.(value);
    if (value && this.currentGaze !== null) {
      this.setGaze(null);
    }
  }

  async start(kind: FrameSource): Promise<CaptureStatus> {
    if (this.currentStatus === "requesting" || this.currentStatus === "active") {
      this.stop("user");
    }
    this.generation += 1;
    const generation = this.generation;
    this.currentKind = kind;
    this.setStatus("requesting");

    try {
      let stream: CaptureStream;
      if (kind === "camera") {
        if (typeof this.mediaDevices.getUserMedia !== "function") {
          throw new DOMException("getUserMedia unavailable", "NotSupportedError");
        }
        stream = await this.mediaDevices.getUserMedia({ video: true, audio: false });
      } else {
        if (typeof this.mediaDevices.getDisplayMedia !== "function") {
          throw new DOMException("getDisplayMedia unavailable", "NotSupportedError");
        }
        stream = await this.mediaDevices.getDisplayMedia({ video: true, audio: false });
      }

      if (generation !== this.generation) {
        stopStreamTracks(stream);
        return this.currentStatus;
      }

      this.attachStream(stream, generation);
      return this.currentStatus;
    } catch (error) {
      if (generation !== this.generation) return this.currentStatus;
      this.currentKind = null;
      this.setStatus(captureErrorStatus(error));
      return this.currentStatus;
    }
  }

  stop(reason: CaptureStopReason = "user"): void {
    this.lastStop = reason;

    // (1) idle state and invalidated generation
    const previous = this.currentStatus;
    this.currentStatus = "idle";
    this.currentKind = null;
    this.generation += 1;
    if (previous !== "idle") this.onStatusChange?.("idle");

    // (2) cancel/reset any pending capture
    this.pendingCapture = null;

    // (3) abort in-flight analysis
    const abort = this.abortController;
    this.abortController = null;
    abort?.abort();

    // (4) stop tracks, detach listeners, clear the video source
    const tracks = this.tracks.length > 0 ? [...this.tracks] : (this.stream?.getTracks() ?? []);
    for (const track of tracks) {
      try {
        track.stop();
      } catch {
        // Continue releasing remaining tracks.
      }
    }
    for (const entry of this.trackListeners) {
      entry.track.removeEventListener(entry.type, entry.listener);
    }
    this.trackListeners = [];
    if (this.stream) {
      for (const entry of this.streamListeners) {
        this.stream.removeEventListener?.(entry.type, entry.listener);
      }
    }
    this.streamListeners = [];
    this.stream = null;
    this.tracks = [];
    this.video.srcObject = null;

    // (5) stop local face tracking and clear gaze
    this.faceTracker.stop();
    this.setGaze(null);

    // (6) best-effort session cancellation once frames were transmitted
    const sessionId = this.currentSessionId;
    const shouldCancel = this.sessionSentFrames && sessionId !== null;
    this.currentSessionId = null;
    this.frameSeq = 0;
    this.sessionSentFrames = false;
    if (shouldCancel && sessionId !== null) {
      try {
        void Promise.resolve(this.cancelSession(sessionId)).catch(() => {});
      } catch {
        // Best-effort cleanup only.
      }
    }
  }

  async captureFrameForTurn(request: CaptureFrameRequest): Promise<CaptureFrameOutcome> {
    if (this.currentStatus !== "active") return { ok: false, reason: "inactive" };
    const track = this.primaryTrack();
    if (!track || track.readyState !== "live") return { ok: false, reason: "inactive" };
    if (this.stream && this.stream.active === false) return { ok: false, reason: "inactive" };
    if (this.pendingCapture) return { ok: false, reason: "busy" };

    const generation = this.generation;
    const sessionId = this.currentSessionId;
    const kind = this.currentKind;
    if (!sessionId || !kind) return { ok: false, reason: "inactive" };

    const token = {};
    this.pendingCapture = token;
    const isStale = () =>
      generation !== this.generation || this.currentStatus !== "active";

    try {
      let frame: SampledFrame | null;
      try {
        frame = await this.sampler.sample({
          source: kind,
          video: this.video,
          videoWidth: this.video.videoWidth,
          videoHeight: this.video.videoHeight,
          faceTracker: this.faceTracker,
          maskRects: this.activeMaskRects(kind),
          isStale,
        });
      } catch (error) {
        if (isStale()) return { ok: false, reason: "stale" };
        return {
          ok: false,
          reason: "sample_failed",
          message: error instanceof Error ? error.message : undefined,
        };
      }
      if (isStale()) return { ok: false, reason: "stale" };
      if (!frame) return { ok: false, reason: "no_frame" };

      const liveTrack = this.primaryTrack();
      if (!liveTrack || liveTrack.readyState !== "live") {
        return { ok: false, reason: "inactive" };
      }

      const seq = this.frameSeq + 1;
      this.frameSeq = seq;
      const abort = new AbortController();
      this.abortController = abort;
      this.sessionSentFrames = true;
      try {
        const analysis = await this.analyzeFrame(
          {
            schema_version: 1,
            capture_session_id: sessionId,
            frame_seq: seq,
            source: kind,
            conversation_id: request.conversationId,
            turn_idempotency_key: request.turnIdempotencyKey,
            mime: frame.mime,
            image_base64: frame.imageBase64,
          },
          abort.signal,
        );
        if (isStale()) return { ok: false, reason: "stale" };
        return { ok: true, analysis };
      } catch (error) {
        if (isStale()) return { ok: false, reason: "stale" };
        const errorCode = visionErrorCode(error);
        return {
          ok: false,
          reason: "analysis_failed",
          ...(errorCode ? { errorCode } : {}),
          message:
            error instanceof Error && error.message
              ? error.message
              : t("capture.vision.failure"),
        };
      } finally {
        if (this.abortController === abort) this.abortController = null;
      }
    } finally {
      if (this.pendingCapture === token) this.pendingCapture = null;
    }
  }

  private attachStream(stream: CaptureStream, generation: number): void {
    this.stream = stream;
    const tracks = stream.getTracks();
    this.tracks = tracks;
    for (const track of tracks) {
      const onEnded = () => this.handleTrackEvent(generation, "track_ended");
      const onMute = () => this.handleTrackEvent(generation, "track_muted");
      track.addEventListener("ended", onEnded);
      track.addEventListener("mute", onMute);
      this.trackListeners.push({ track, type: "ended", listener: onEnded });
      this.trackListeners.push({ track, type: "mute", listener: onMute });
    }
    if (stream.addEventListener) {
      const onInactive = () => this.handleTrackEvent(generation, "stream_inactive");
      stream.addEventListener("inactive", onInactive);
      this.streamListeners.push({ type: "inactive", listener: onInactive });
    }
    this.video.srcObject = stream;
    this.currentSessionId = this.createSessionId();
    this.frameSeq = 0;
    this.sessionSentFrames = false;
    if (this.currentKind === "camera") {
      this.faceTracker.start(this.video);
    } else {
      this.setGaze(null);
    }
    this.setStatus("active");
  }

  private activeMaskRects(kind: FrameSource): MaskRect[] {
    if (kind !== "screen") return [];
    if (!this.maskSensitiveBars) return [...this.maskRects];
    return [...DEFAULT_SCREEN_MASK_RECTS, ...this.maskRects];
  }

  private handleTrackEvent(generation: number, reason: CaptureStopReason): void {
    if (generation !== this.generation || this.currentStatus !== "active") return;
    this.stop(reason);
  }

  private primaryTrack(): CaptureTrack | null {
    return this.tracks.find((track) => track.kind === "video") ?? this.tracks[0] ?? null;
  }

  private setStatus(next: CaptureStatus): void {
    if (this.currentStatus === next) return;
    this.currentStatus = next;
    this.onStatusChange?.(next);
  }

  private setGaze(gaze: GazePoint | null): void {
    if (this.currentGaze === null && gaze === null) return;
    this.currentGaze = gaze;
    this.onGazeChange?.(gaze);
  }
}
