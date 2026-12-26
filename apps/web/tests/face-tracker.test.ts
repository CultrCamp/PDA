import assert from "node:assert/strict";
import test from "node:test";
import {
  FALLBACK_HEIGHT,
  FALLBACK_WIDTH,
  LocalFaceTracker,
  TRACK_INTERVAL_MS,
  type FaceTrackingSnapshot,
  type TrackerCanvasFactory,
  type TrackerTimer,
} from "../src/capture/faceTracker.ts";

class FakeTimer implements TrackerTimer {
  intervals: Array<{ id: number; handler: () => void; ms: number; cleared: boolean }> = [];
  private nextId = 1;

  setInterval(handler: () => void, ms: number): unknown {
    const entry = { id: this.nextId++, handler, ms, cleared: false };
    this.intervals.push(entry);
    return entry.id;
  }

  clearInterval(id: unknown): void {
    const entry = this.intervals.find((item) => item.id === id);
    if (entry) entry.cleared = true;
  }

  tick(): void {
    for (const entry of this.intervals) {
      if (!entry.cleared) entry.handler();
    }
  }

  activeCount(): number {
    return this.intervals.filter((entry) => !entry.cleared).length;
  }
}

function flush(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}

type Box = { x: number; y: number; width: number; height: number };

function makeCanvasHarness(initial: Uint8ClampedArray) {
  let current = initial;
  const canvases: Array<{ width: number; height: number; draws: number }> = [];
  const factory: TrackerCanvasFactory = (width, height) => {
    const record = { width, height, draws: 0 };
    canvases.push(record);
    return {
      width,
      height,
      getContext: () => ({
        drawImage: () => {
          record.draws += 1;
        },
        getImageData: () => ({ data: current }),
      }),
    };
  };
  return {
    factory,
    canvases,
    setFrame: (data: Uint8ClampedArray) => {
      current = data;
    },
  };
}

function makeFrame(blocks: Array<{ x0: number; x1: number; y0: number; y1: number }>): Uint8ClampedArray {
  const data = new Uint8ClampedArray(FALLBACK_WIDTH * FALLBACK_HEIGHT * 4);
  for (let y = 0; y < FALLBACK_HEIGHT; y += 1) {
    for (let x = 0; x < FALLBACK_WIDTH; x += 1) {
      const lit = blocks.some((b) => x >= b.x0 && x <= b.x1 && y >= b.y0 && y <= b.y1);
      const value = lit ? 255 : 0;
      const index = (y * FALLBACK_WIDTH + x) * 4;
      data[index] = value;
      data[index + 1] = value;
      data[index + 2] = value;
      data[index + 3] = 255;
    }
  }
  return data;
}

function detectorClass(
  handler: (source: unknown, options: unknown) => Promise<Array<{ boundingBox?: Box }>>,
) {
  const state = { options: [] as unknown[], calls: 0 };
  class Detector {
    constructor(options?: unknown) {
      state.options.push(options);
    }
    detect(source: unknown) {
      state.calls += 1;
      return handler(source, state.options[0]);
    }
  }
  return { Detector, state };
}

test("native detector runs at 4fps and normalizes gaze and face box", async () => {
  let now = 1000;
  const timer = new FakeTimer();
  const { Detector, state } = detectorClass(async () => [
    { boundingBox: { x: 400, y: 240, width: 160, height: 120 } },
  ]);
  const updates: FaceTrackingSnapshot[] = [];
  const tracker = new LocalFaceTracker({
    faceDetector: Detector,
    timer,
    now: () => now,
    createCanvas: () => {
      throw new Error("fallback canvas must not be used");
    },
  });
  tracker.setUpdateListener((snapshot) => updates.push(snapshot));
  tracker.start({ videoWidth: 640, videoHeight: 480 });

  assert.equal(timer.intervals.length, 1);
  assert.equal(timer.intervals[0].ms, TRACK_INTERVAL_MS);
  assert.equal(TRACK_INTERVAL_MS, 250);
  assert.deepEqual(state.options, [{ fastMode: true, maxDetectedFaces: 1 }]);

  timer.tick();
  await flush();

  const snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.ok(snapshot.gaze);
  assert.ok(Math.abs(snapshot.gaze.x - 0.5) < 1e-9);
  assert.ok(Math.abs(snapshot.gaze.y - -0.25) < 1e-9);
  assert.deepEqual(snapshot.faceBox, { x: 0.625, y: 0.5, width: 0.25, height: 0.25 });
  assert.equal(snapshot.updatedAt, 1000);
  assert.equal(updates.length, 1);
  assert.deepEqual(tracker.getFaceBox(1000), {
    box: { x: 0.625, y: 0.5, width: 0.25, height: 0.25 },
    updatedAt: 1000,
  });

  now = 1500;
  timer.tick();
  await flush();
  assert.equal(tracker.latest().updatedAt, 1500);
  tracker.stop();
  assert.equal(timer.activeCount(), 0);
});

test("native detector clamps out-of-frame gaze and face box", async () => {
  const timer = new FakeTimer();
  const { Detector } = detectorClass(async () => [
    { boundingBox: { x: -200, y: -100, width: 100, height: 100 } },
  ]);
  const tracker = new LocalFaceTracker({ faceDetector: Detector, timer });
  tracker.start({ videoWidth: 640, videoHeight: 480 });
  timer.tick();
  await flush();
  const snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.equal(snapshot.gaze?.x, -1);
  assert.equal(snapshot.gaze?.y, 1);
  assert.equal(snapshot.faceBox?.x, 0);
  assert.equal(snapshot.faceBox?.y, 0);
});

test("empty detector result clears presence, gaze and face box", async () => {
  const timer = new FakeTimer();
  const { Detector } = detectorClass(async () => []);
  const tracker = new LocalFaceTracker({ faceDetector: Detector, timer });
  tracker.start({ videoWidth: 640, videoHeight: 480 });
  timer.tick();
  await flush();
  const snapshot = tracker.latest();
  assert.equal(snapshot.present, false);
  assert.equal(snapshot.gaze, null);
  assert.equal(snapshot.faceBox, null);
  assert.equal(tracker.getFaceBox(1000), null);
});

test("stop discards late detector results from the previous generation", async () => {
  const timer = new FakeTimer();
  let resolveDetect: (value: Array<{ boundingBox?: Box }>) => void = () => {};
  class Detector {
    detect() {
      return new Promise<Array<{ boundingBox?: Box }>>((resolve) => {
        resolveDetect = resolve;
      });
    }
  }
  const updates: FaceTrackingSnapshot[] = [];
  const tracker = new LocalFaceTracker({ faceDetector: Detector, timer });
  tracker.setUpdateListener((snapshot) => updates.push(snapshot));
  tracker.start({ videoWidth: 640, videoHeight: 480 });
  timer.tick();
  tracker.stop();
  resolveDetect([{ boundingBox: { x: 0, y: 0, width: 320, height: 240 } }]);
  await flush();
  assert.equal(updates.length, 0);
  const snapshot = tracker.latest();
  assert.equal(snapshot.present, false);
  assert.equal(snapshot.gaze, null);
  assert.equal(snapshot.faceBox, null);
  assert.equal(timer.activeCount(), 0);
});

test("reduced motion suppresses gaze while keeping presence detection", async () => {
  const timer = new FakeTimer();
  const { Detector } = detectorClass(async () => [
    { boundingBox: { x: 400, y: 240, width: 160, height: 120 } },
  ]);
  const tracker = new LocalFaceTracker({ faceDetector: Detector, timer, reducedMotion: true });
  tracker.start({ videoWidth: 640, videoHeight: 480 });
  timer.tick();
  await flush();
  let snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.equal(snapshot.gaze, null);
  assert.ok(snapshot.faceBox);

  tracker.setReducedMotion(false);
  timer.tick();
  await flush();
  snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.ok(snapshot.gaze);
});

test("fallback luminance diff detects motion, smooths gaze and applies deadzone", async () => {
  const timer = new FakeTimer();
  const baseline = makeFrame([]);
  const left = makeFrame([{ x0: 12, x1: 23, y0: 0, y1: 2 }]);
  const right = makeFrame([
    { x0: 12, x1: 23, y0: 0, y1: 2 },
    { x0: 36, x1: 47, y0: 0, y1: 2 },
  ]);
  const harness = makeCanvasHarness(baseline);
  const tracker = new LocalFaceTracker({
    faceDetector: undefined,
    timer,
    createCanvas: harness.factory,
  });
  tracker.start({ videoWidth: 640, videoHeight: 480 });

  timer.tick();
  await flush();
  assert.equal(tracker.latest().present, false);
  assert.equal(harness.canvases.length, 1);
  assert.equal(harness.canvases[0].width, FALLBACK_WIDTH);
  assert.equal(harness.canvases[0].height, FALLBACK_HEIGHT);

  harness.setFrame(left);
  timer.tick();
  await flush();
  let snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.ok(snapshot.gaze);
  assert.ok(Math.abs(snapshot.gaze.x - -0.25) < 1e-9);
  assert.ok(Math.abs(snapshot.gaze.y - 0.9166666667) < 1e-6);
  assert.ok(Math.abs((snapshot.faceBox?.x ?? 0) - 0.25) < 1e-9);
  assert.ok(Math.abs((snapshot.faceBox?.width ?? 0) - 0.25) < 1e-9);

  harness.setFrame(right);
  timer.tick();
  await flush();
  snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.ok(snapshot.gaze);
  // Average of -0.25 and 0.75 from two samples.
  assert.ok(Math.abs(snapshot.gaze.x - 0.25) < 1e-9);
  assert.ok(Math.abs(snapshot.gaze.y - 0.9166666667) < 1e-6);
  tracker.stop();
});

test("fallback deadzone snaps tiny gaze offsets to center and ignores tiny changes", async () => {
  const timer = new FakeTimer();
  const baseline = makeFrame([]);
  const centered = makeFrame([{ x0: 22, x1: 27, y0: 16, y1: 21 }]);
  const tiny = makeFrame([{ x0: 0, x1: 4, y0: 0, y1: 5 }]);
  const harness = makeCanvasHarness(baseline);
  const tracker = new LocalFaceTracker({
    faceDetector: undefined,
    timer,
    createCanvas: harness.factory,
  });
  tracker.start({ videoWidth: 640, videoHeight: 480 });
  timer.tick();
  await flush();

  harness.setFrame(centered);
  timer.tick();
  await flush();
  const snapshot = tracker.latest();
  assert.equal(snapshot.present, true);
  assert.deepEqual(snapshot.gaze, { x: 0, y: 0 });

  tracker.stop();

  // Only 30 of 1728 pixels changed (below the motion threshold).
  const tinyTimer = new FakeTimer();
  const tinyHarness = makeCanvasHarness(baseline);
  const tracker2 = new LocalFaceTracker({
    faceDetector: undefined,
    timer: tinyTimer,
    createCanvas: tinyHarness.factory,
  });
  tracker2.start({ videoWidth: 640, videoHeight: 480 });
  tinyTimer.tick();
  await flush();
  tinyHarness.setFrame(tiny);
  tinyTimer.tick();
  await flush();
  assert.equal(tracker2.latest().present, false);
  tracker2.stop();
});

test("detector errors switch to the local fallback without logging or network access", async () => {
  const timer = new FakeTimer();
  const baseline = makeFrame([]);
  const moving = makeFrame([{ x0: 12, x1: 23, y0: 0, y1: 2 }]);
  const harness = makeCanvasHarness(baseline);
  let detectCalls = 0;
  class ThrowingDetector {
    detect() {
      detectCalls += 1;
      return Promise.reject(new Error("private frame bytes"));
    }
  }
  const logged: unknown[][] = [];
  const original = {
    error: console.error,
    warn: console.warn,
    log: console.log,
    info: console.info,
    debug: console.debug,
  };
  const originalFetch = globalThis.fetch;
  let fetchCalls = 0;
  console.error = (...args: unknown[]) => logged.push(args);
  console.warn = (...args: unknown[]) => logged.push(args);
  console.log = (...args: unknown[]) => logged.push(args);
  console.info = (...args: unknown[]) => logged.push(args);
  console.debug = (...args: unknown[]) => logged.push(args);
  globalThis.fetch = (async () => {
    fetchCalls += 1;
    throw new Error("network must not be used");
  }) as typeof fetch;
  try {
    const tracker = new LocalFaceTracker({
      faceDetector: ThrowingDetector,
      timer,
      createCanvas: harness.factory,
    });
    tracker.start({ videoWidth: 640, videoHeight: 480 });
    timer.tick();
    await flush();
    assert.equal(tracker.latest().present, false);
    harness.setFrame(moving);
    timer.tick();
    await flush();
    assert.equal(tracker.latest().present, true);
    assert.equal(detectCalls, 1);
    tracker.stop();
  } finally {
    console.error = original.error;
    console.warn = original.warn;
    console.log = original.log;
    console.info = original.info;
    console.debug = original.debug;
    globalThis.fetch = originalFetch;
  }
  assert.equal(logged.length, 0);
  assert.equal(fetchCalls, 0);
});
