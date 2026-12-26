export type GazePoint = { x: number; y: number };

export type FaceBox = { x: number; y: number; width: number; height: number };

export type FaceTrackingSnapshot = {
  present: boolean;
  gaze: GazePoint | null;
  faceBox: FaceBox | null;
  updatedAt: number | null;
};

export type FaceDetectorBox = { x: number; y: number; width: number; height: number };

export type FaceDetectorResult = { boundingBox?: FaceDetectorBox };

export type FaceDetectorInstance = {
  detect(source: unknown): Promise<FaceDetectorResult[]>;
};

export type FaceDetectorCtor = new (options?: {
  fastMode?: boolean;
  maxDetectedFaces?: number;
}) => FaceDetectorInstance;

export type TrackerCanvasContext = {
  drawImage(source: unknown, dx: number, dy: number, dw: number, dh: number): void;
  getImageData(x: number, y: number, width: number, height: number): { data: Uint8ClampedArray };
};

export type TrackerCanvas = {
  width: number;
  height: number;
  getContext(contextId: "2d"): TrackerCanvasContext | null;
};

export type TrackerCanvasFactory = (width: number, height: number) => TrackerCanvas;

export type TrackerTimer = {
  setInterval(handler: () => void, ms: number): unknown;
  clearInterval(id: unknown): void;
};

export type TrackerVideo = {
  videoWidth: number;
  videoHeight: number;
};

export type LocalFaceTrackerOptions = {
  faceDetector?: FaceDetectorCtor | null;
  createCanvas?: TrackerCanvasFactory;
  timer?: TrackerTimer;
  now?: () => number;
  reducedMotion?: boolean;
  intervalMs?: number;
};

export const TRACK_INTERVAL_MS = 250;
export const FALLBACK_WIDTH = 48;
export const FALLBACK_HEIGHT = 36;
export const FALLBACK_LUMA_DELTA = 24;
export const FALLBACK_CHANGE_THRESHOLD = 0.02;
export const GAZE_SMOOTHING_SAMPLES = 3;
export const GAZE_DEADZONE = 0.08;

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function defaultCanvasFactory(width: number, height: number): TrackerCanvas {
  if (typeof OffscreenCanvas !== "undefined") {
    return new OffscreenCanvas(width, height) as unknown as TrackerCanvas;
  }
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  return canvas as unknown as TrackerCanvas;
}

const defaultTimer: TrackerTimer = {
  setInterval: (handler, ms) => globalThis.setInterval(handler, ms),
  clearInterval: (id) => globalThis.clearInterval(id as ReturnType<typeof setInterval>),
};

function validBox(box: FaceDetectorBox | undefined): box is FaceDetectorBox {
  return (
    box !== undefined &&
    Number.isFinite(box.x) &&
    Number.isFinite(box.y) &&
    Number.isFinite(box.width) &&
    Number.isFinite(box.height) &&
    box.width > 0 &&
    box.height > 0
  );
}

function normalizeFaceBox(box: FaceDetectorBox, videoWidth: number, videoHeight: number): FaceBox {
  const x = clamp(box.x / videoWidth, 0, 1);
  const y = clamp(box.y / videoHeight, 0, 1);
  const width = clamp(box.width / videoWidth, 0, 1 - x);
  const height = clamp(box.height / videoHeight, 0, 1 - y);
  return { x, y, width, height };
}

/**
 * Local-only face presence/gaze tracker.
 * Uses the browser FaceDetector when available and falls back to a 48x36
 * luminance-diff heuristic. Never performs network requests or logs frame data.
 */
export class LocalFaceTracker {
  private readonly faceDetectorCtor: FaceDetectorCtor | null;
  private readonly createCanvas: TrackerCanvasFactory;
  private readonly timer: TrackerTimer;
  private readonly now: () => number;
  private readonly intervalMs: number;

  private reducedMotion: boolean;
  private detector: FaceDetectorInstance | null = null;
  private fallbackContext: TrackerCanvasContext | null = null;
  private previousLuma: Float32Array | null = null;
  private gazeSamples: GazePoint[] = [];

  private active = false;
  private ticking = false;
  private generation = 0;
  private timerId: unknown = null;
  private video: TrackerVideo | null = null;

  private present = false;
  private gaze: GazePoint | null = null;
  private faceBox: FaceBox | null = null;
  private updatedAt: number | null = null;
  private updateListener: ((snapshot: FaceTrackingSnapshot) => void) | null = null;

  constructor(options: LocalFaceTrackerOptions = {}) {
    this.faceDetectorCtor = options.faceDetector ?? null;
    this.createCanvas = options.createCanvas ?? defaultCanvasFactory;
    this.timer = options.timer ?? defaultTimer;
    this.now = options.now ?? (() => Date.now());
    this.intervalMs = options.intervalMs ?? TRACK_INTERVAL_MS;
    this.reducedMotion = options.reducedMotion ?? false;
  }

  setUpdateListener(listener: ((snapshot: FaceTrackingSnapshot) => void) | null): void {
    this.updateListener = listener;
  }

  setReducedMotion(value: boolean): void {
    this.reducedMotion = value;
    if (value && this.gaze !== null) {
      this.gaze = null;
      this.notify();
    }
  }

  start(video: TrackerVideo): void {
    this.clearTimer();
    this.generation += 1;
    this.active = true;
    this.ticking = false;
    this.video = video;
    this.previousLuma = null;
    this.fallbackContext = null;
    this.resetState();
    this.detector = this.createDetector();
    this.timerId = this.timer.setInterval(() => {
      void this.tick();
    }, this.intervalMs);
  }

  stop(): void {
    this.generation += 1;
    this.active = false;
    this.clearTimer();
    this.video = null;
    this.detector = null;
    this.fallbackContext = null;
    this.previousLuma = null;
    this.ticking = false;
    this.resetState();
  }

  latest(): FaceTrackingSnapshot {
    return {
      present: this.present,
      gaze: this.gaze ? { ...this.gaze } : null,
      faceBox: this.faceBox ? { ...this.faceBox } : null,
      updatedAt: this.updatedAt,
    };
  }

  getFaceBox(): { box: FaceBox; updatedAt: number } | null {
    if (!this.faceBox || this.updatedAt === null) return null;
    return { box: { ...this.faceBox }, updatedAt: this.updatedAt };
  }

  private createDetector(): FaceDetectorInstance | null {
    if (!this.faceDetectorCtor) return null;
    try {
      return new this.faceDetectorCtor({ fastMode: true, maxDetectedFaces: 1 });
    } catch {
      return null;
    }
  }

  private clearTimer(): void {
    if (this.timerId !== null) {
      this.timer.clearInterval(this.timerId);
      this.timerId = null;
    }
  }

  private resetState(): void {
    this.present = false;
    this.gaze = null;
    this.faceBox = null;
    this.updatedAt = null;
    this.gazeSamples = [];
  }

  private notify(): void {
    this.updateListener?.(this.latest());
  }

  private setResult(present: boolean, gaze: GazePoint | null, faceBox: FaceBox | null): void {
    this.present = present;
    this.gaze = gaze;
    this.faceBox = faceBox;
    this.updatedAt = this.now();
    this.notify();
  }

  private async tick(): Promise<void> {
    if (!this.active || !this.video || this.ticking) return;
    const generation = this.generation;
    const video = this.video;
    this.ticking = true;
    try {
      let handled = false;
      if (this.detector) {
        try {
          const results = await this.detector.detect(video);
          if (generation !== this.generation || !this.active) return;
          this.applyDetectorResults(results, video);
          handled = true;
        } catch {
          if (generation !== this.generation || !this.active) return;
          this.detector = null;
        }
      }
      if (!handled) {
        if (generation !== this.generation || !this.active) return;
        this.applyFallback(video);
      }
    } catch {
      // Tracking failures must never leak frame data or error details to logs.
    } finally {
      if (generation === this.generation) this.ticking = false;
    }
  }

  private applyDetectorResults(results: FaceDetectorResult[], video: TrackerVideo): void {
    const videoWidth = video.videoWidth;
    const videoHeight = video.videoHeight;
    if (!(videoWidth > 0) || !(videoHeight > 0)) return;

    const box = results[0]?.boundingBox;
    if (!validBox(box)) {
      this.gazeSamples = [];
      this.setResult(false, null, null);
      return;
    }

    const cx = (box.x + box.width / 2) / videoWidth;
    const cy = (box.y + box.height / 2) / videoHeight;
    const gaze = this.reducedMotion
      ? null
      : {
          x: clamp(cx * 2 - 1, -1, 1),
          y: clamp(-(cy * 2 - 1), -1, 1),
        };
    this.setResult(true, gaze, normalizeFaceBox(box, videoWidth, videoHeight));
  }

  private applyFallback(video: TrackerVideo): void {
    const context = this.ensureFallbackContext();
    if (!context) return;

    context.drawImage(video, 0, 0, FALLBACK_WIDTH, FALLBACK_HEIGHT);
    const image = context.getImageData(0, 0, FALLBACK_WIDTH, FALLBACK_HEIGHT);
    const data = image.data;
    const total = FALLBACK_WIDTH * FALLBACK_HEIGHT;
    if (data.length < total * 4) return;

    const luma = new Float32Array(total);
    for (let index = 0; index < total; index += 1) {
      const offset = index * 4;
      luma[index] = 0.299 * data[offset] + 0.587 * data[offset + 1] + 0.114 * data[offset + 2];
    }

    const previous = this.previousLuma;
    this.previousLuma = luma;
    if (!previous) {
      this.gazeSamples = [];
      this.setResult(false, null, null);
      return;
    }

    let changed = 0;
    let sumX = 0;
    let sumY = 0;
    let minX = FALLBACK_WIDTH;
    let maxX = -1;
    let minY = FALLBACK_HEIGHT;
    let maxY = -1;
    for (let y = 0; y < FALLBACK_HEIGHT; y += 1) {
      for (let x = 0; x < FALLBACK_WIDTH; x += 1) {
        const index = y * FALLBACK_WIDTH + x;
        if (Math.abs(luma[index] - previous[index]) >= FALLBACK_LUMA_DELTA) {
          changed += 1;
          sumX += x;
          sumY += y;
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }

    if (changed === 0 || changed / total < FALLBACK_CHANGE_THRESHOLD) {
      this.gazeSamples = [];
      this.setResult(false, null, null);
      return;
    }

    const cx = (sumX / changed + 0.5) / FALLBACK_WIDTH;
    const cy = (sumY / changed + 0.5) / FALLBACK_HEIGHT;
    const raw: GazePoint = {
      x: clamp(cx * 2 - 1, -1, 1),
      y: clamp(-(cy * 2 - 1), -1, 1),
    };
    this.gazeSamples.push(raw);
    if (this.gazeSamples.length > GAZE_SMOOTHING_SAMPLES) this.gazeSamples.shift();
    const count = this.gazeSamples.length;
    const avgX = this.gazeSamples.reduce((sum, point) => sum + point.x, 0) / count;
    const avgY = this.gazeSamples.reduce((sum, point) => sum + point.y, 0) / count;
    const smoothed: GazePoint = {
      x: Math.abs(avgX) < GAZE_DEADZONE ? 0 : avgX,
      y: Math.abs(avgY) < GAZE_DEADZONE ? 0 : avgY,
    };
    const faceBox: FaceBox = {
      x: minX / FALLBACK_WIDTH,
      y: minY / FALLBACK_HEIGHT,
      width: (maxX - minX + 1) / FALLBACK_WIDTH,
      height: (maxY - minY + 1) / FALLBACK_HEIGHT,
    };
    this.setResult(true, this.reducedMotion ? null : smoothed, faceBox);
  }

  private ensureFallbackContext(): TrackerCanvasContext | null {
    if (this.fallbackContext) return this.fallbackContext;
    try {
      const canvas = this.createCanvas(FALLBACK_WIDTH, FALLBACK_HEIGHT);
      const context = canvas.getContext("2d");
      this.fallbackContext = context;
      return context;
    } catch {
      return null;
    }
  }
}
