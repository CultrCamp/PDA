import assert from "node:assert/strict";
import test from "node:test";
import {
  CaptureController,
  DEFAULT_SCREEN_MASK_RECTS,
  type CaptureControllerOptions,
  type CaptureMediaDevices,
  type CaptureStatus,
  type CaptureStopReason,
  type CaptureStream,
  type CaptureTrack,
  type CaptureVideo,
  type FaceTrackerLike,
} from "../src/capture/controller.ts";
import {
  VisionRequestError,
  type AnalyzeFrameInput,
  type FrameAnalysisResult,
} from "../src/capture/api.ts";
import type {
  FaceBox,
  FaceTrackingSnapshot,
  GazePoint,
} from "../src/capture/faceTracker.ts";
import type {
  SampleFrameOptions,
  SampledFrame,
  MaskRect,
} from "../src/capture/sampler.ts";

class FakeTrack implements CaptureTrack {
  kind: string;
  readyState: "live" | "ended" = "live";
  stopCount = 0;
  listeners = new Map<string, Set<() => void>>();
  onStop: (() => void) | null = null;

  constructor(kind = "video") {
    this.kind = kind;
  }

  stop(): void {
    this.stopCount += 1;
    this.readyState = "ended";
    this.onStop?.();
  }

  addEventListener(type: string, listener: () => void): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: () => void): void {
    this.listeners.get(type)?.delete(listener);
  }

  emit(type: string): void {
    for (const listener of this.listeners.get(type) ?? []) listener();
  }

  listenerCount(): number {
    let count = 0;
    for (const set of this.listeners.values()) count += set.size;
    return count;
  }
}

class FakeStream implements CaptureStream {
  active = true;
  tracks: FakeTrack[];
  listeners = new Map<string, Set<() => void>>();
  onRemoveListener: (() => void) | null = null;

  constructor(tracks: FakeTrack[]) {
    this.tracks = tracks;
  }

  getTracks(): FakeTrack[] {
    return this.tracks;
  }

  addEventListener(type: string, listener: () => void): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: () => void): void {
    this.listeners.get(type)?.delete(listener);
    this.onRemoveListener?.();
  }

  emit(type: string): void {
    for (const listener of this.listeners.get(type) ?? []) listener();
  }

  listenerCount(): number {
    let count = 0;
    for (const set of this.listeners.values()) count += set.size;
    return count;
  }
}

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  let reject: (error: unknown) => void = () => {};
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function flush(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}

function sampleFrame(overrides: Partial<SampledFrame> = {}): SampledFrame {
  return {
    mime: "image/webp",
    imageBase64: "AQID",
    bytes: 3,
    width: 640,
    height: 360,
    ...overrides,
  };
}

function makeFaceTracker() {
  const state = { started: 0, stopped: 0, reducedMotion: [] as boolean[] };
  let listener: ((snapshot: FaceTrackingSnapshot) => void) | null = null;
  let box: { box: FaceBox; updatedAt: number } | null = null;
  const tracker: FaceTrackerLike = {
    start: () => {
      state.started += 1;
    },
    stop: () => {
      state.stopped += 1;
    },
    getFaceBox: () => box,
    setUpdateListener: (next) => {
      listener = next;
    },
    setReducedMotion: (value) => {
      state.reducedMotion.push(value);
    },
  };
  return {
    tracker,
    state,
    setBox: (next: { box: FaceBox; updatedAt: number } | null) => {
      box = next;
    },
    emit: (snapshot: FaceTrackingSnapshot) => listener?.(snapshot),
  };
}

function makeSampler(
  impl?: (options: SampleFrameOptions) => Promise<SampledFrame | null>,
) {
  const calls: SampleFrameOptions[] = [];
  const sampler = {
    sample: (options: SampleFrameOptions) => {
      calls.push(options);
      return impl ? impl(options) : Promise.resolve(sampleFrame());
    },
  };
  return { sampler, calls };
}

function makeAnalyze(
  impl?: (input: AnalyzeFrameInput, signal?: AbortSignal) => Promise<FrameAnalysisResult>,
) {
  const calls: Array<{ input: AnalyzeFrameInput; signal?: AbortSignal }> = [];
  const analyzeFrame = (input: AnalyzeFrameInput, signal?: AbortSignal) => {
    calls.push({ input, signal });
    return impl
      ? impl(input, signal)
      : Promise.resolve({ schema_version: 1, summary: "ok" });
  };
  return { analyzeFrame, calls };
}

function setup(overrides: Partial<CaptureControllerOptions> = {}) {
  const tracks = [new FakeTrack("video")];
  const stream = new FakeStream(tracks);
  const video: CaptureVideo = { srcObject: null, videoWidth: 640, videoHeight: 480 };
  const face = makeFaceTracker();
  const sampler = makeSampler();
  const analyze = makeAnalyze();
  const cancelled: string[] = [];
  const statuses: CaptureStatus[] = [];
  const gazes: Array<GazePoint | null> = [];
  let sessionCounter = 0;
  const mediaDevices: CaptureMediaDevices = {
    getUserMedia: async () => stream,
    getDisplayMedia: async () => stream,
  };
  const controller = new CaptureController({
    mediaDevices,
    video,
    faceTracker: face.tracker,
    sampler: sampler.sampler,
    analyzeFrame: analyze.analyzeFrame,
    cancelSession: async (id) => {
      cancelled.push(id);
    },
    createSessionId: () => `session-${++sessionCounter}`,
    onStatusChange: (status) => statuses.push(status),
    onGazeChange: (gaze) => gazes.push(gaze),
    ...overrides,
  });
  return {
    controller,
    track: tracks[0],
    tracks,
    stream,
    video,
    face,
    sampler,
    analyze,
    cancelled,
    statuses,
    gazes,
  };
}

test("controller never starts automatically and starts only on explicit start(kind)", async () => {
  let getUserMediaCalls = 0;
  let displayMediaCalls = 0;
  const streamTrack = new FakeTrack("video");
  const stream = new FakeStream([streamTrack]);
  const harness = setup({
    mediaDevices: {
      getUserMedia: async () => {
        getUserMediaCalls += 1;
        return stream;
      },
      getDisplayMedia: async () => {
        displayMediaCalls += 1;
        return stream;
      },
    },
  });
  assert.equal(harness.controller.status, "idle");
  assert.equal(harness.controller.kind, null);
  assert.equal(harness.controller.sessionId, null);
  assert.equal(getUserMediaCalls, 0);
  assert.equal(displayMediaCalls, 0);
  assert.equal(harness.face.state.started, 0);
  assert.equal(harness.video.srcObject, null);

  const status = await harness.controller.start("camera");
  assert.equal(status, "active");
  assert.equal(harness.controller.status, "active");
  assert.equal(harness.controller.kind, "camera");
  assert.equal(harness.controller.sessionId, "session-1");
  assert.equal(getUserMediaCalls, 1);
  assert.equal(displayMediaCalls, 0);
  assert.equal(harness.video.srcObject, stream);
  assert.equal(harness.face.state.started, 1);
  assert.equal(streamTrack.listenerCount(), 2);
  assert.equal(stream.listenerCount(), 1);
  assert.deepEqual(harness.statuses, ["requesting", "active"]);

  harness.controller.stop("user");
  assert.equal(harness.controller.status, "idle");

  const screenHarness = setup();
  await screenHarness.controller.start("screen");
  assert.equal(screenHarness.controller.kind, "screen");
  assert.equal(screenHarness.controller.status, "active");
});

test("permission and support errors map to denied and unsupported states", async () => {
  const cases: Array<{ name: string; expected: CaptureStatus }> = [
    { name: "NotAllowedError", expected: "denied" },
    { name: "SecurityError", expected: "denied" },
    { name: "NotSupportedError", expected: "unsupported" },
    { name: "NotFoundError", expected: "unsupported" },
    { name: "AbortError", expected: "idle" },
  ];
  for (const entry of cases) {
    const harness = setup({
      mediaDevices: {
        getUserMedia: async () => {
          throw new DOMException("failed", entry.name);
        },
      },
    });
    const status = await harness.controller.start("camera");
    assert.equal(status, entry.expected);
    assert.equal(harness.controller.status, entry.expected);
    assert.equal(harness.controller.kind, null);
    assert.deepEqual(harness.statuses, ["requesting", entry.expected]);
    assert.equal(harness.face.state.started, 0);
  }

  const noDisplay = setup({ mediaDevices: {} });
  assert.equal(await noDisplay.controller.start("screen"), "unsupported");
  assert.equal(noDisplay.controller.status, "unsupported");

  const noCamera = setup({ mediaDevices: {} });
  assert.equal(await noCamera.controller.start("camera"), "unsupported");
});

test("stopping while permission is pending releases a late-resolved stream immediately", async () => {
  const pending = deferred<CaptureStream>();
  const videoTrack = new FakeTrack("video");
  const audioTrack = new FakeTrack("audio");
  const stream = new FakeStream([videoTrack, audioTrack]);
  const harness = setup({
    mediaDevices: {
      getUserMedia: () => pending.promise,
    },
  });
  const startPromise = harness.controller.start("camera");
  assert.equal(harness.controller.status, "requesting");
  harness.controller.stop("user");
  assert.equal(harness.controller.status, "idle");
  assert.equal(harness.controller.lastStopReason, "user");

  pending.resolve(stream);
  assert.equal(await startPromise, "idle");
  assert.equal(videoTrack.stopCount, 1);
  assert.equal(audioTrack.stopCount, 1);
  assert.equal(videoTrack.listenerCount(), 0);
  assert.equal(audioTrack.listenerCount(), 0);
  assert.equal(harness.video.srcObject, null);
  assert.equal(harness.face.state.started, 0);
  assert.equal(harness.controller.sessionId, null);
  assert.equal(harness.controller.status, "idle");
  assert.equal(harness.analyze.calls.length, 0);
  assert.deepEqual(harness.cancelled, []);

  const lateReject = deferred<CaptureStream>();
  const rejected = setup({
    mediaDevices: {
      getUserMedia: () => lateReject.promise,
    },
  });
  const rejectedStart = rejected.controller.start("camera");
  rejected.controller.stop("user");
  lateReject.reject(new DOMException("denied", "NotAllowedError"));
  assert.equal(await rejectedStart, "idle");
  assert.equal(rejected.controller.status, "idle");
});

test("track ended, track mute and stream inactive stop capture immediately without restarting", async () => {
  for (const trigger of ["ended", "mute", "inactive"] as const) {
    let getCalls = 0;
    const track = new FakeTrack("video");
    const stream = new FakeStream([track]);
    const harness = setup({
      mediaDevices: {
        getUserMedia: async () => {
          getCalls += 1;
          return stream;
        },
      },
    });
    await harness.controller.start("camera");
    harness.face.emit({
      present: true,
      gaze: { x: 0.4, y: -0.2 },
      faceBox: { x: 0.3, y: 0.3, width: 0.2, height: 0.2 },
      updatedAt: 1,
    });
    assert.deepEqual(harness.controller.gaze, { x: 0.4, y: -0.2 });

    if (trigger === "inactive") stream.emit("inactive");
    else track.emit(trigger);

    const expectedReason: CaptureStopReason =
      trigger === "ended"
        ? "track_ended"
        : trigger === "mute"
          ? "track_muted"
          : "stream_inactive";
    assert.equal(harness.controller.status, "idle");
    assert.equal(harness.controller.lastStopReason, expectedReason);
    assert.equal(harness.controller.kind, null);
    assert.equal(track.stopCount, 1);
    assert.equal(track.listenerCount(), 0);
    assert.equal(stream.listenerCount(), 0);
    assert.equal(harness.video.srcObject, null);
    assert.equal(harness.face.state.stopped, 1);
    assert.equal(harness.controller.gaze, null);
    assert.equal(harness.gazes.at(-1), null);
    assert.equal(getCalls, 1);
    assert.equal(harness.controller.status, "idle");
  }
});

test("stop performs cleanup in the required synchronous order and cancels the session once", async () => {
  const order: string[] = [];
  const track = new FakeTrack("video");
  track.onStop = () => order.push("track-stop");
  const stream = new FakeStream([track]);
  stream.onRemoveListener = () => order.push("listener-remove");
  const face = makeFaceTracker();
  const originalFaceStop = face.tracker.stop;
  face.tracker.stop = () => {
    order.push("face-stop");
    originalFaceStop?.();
  };
  const pendingAnalysis = deferred<FrameAnalysisResult>();
  let captureSignal: AbortSignal | undefined;
  const analysis = makeAnalyze((_input, signal) => {
    captureSignal = signal;
    signal?.addEventListener("abort", () => order.push("abort"));
    return pendingAnalysis.promise;
  });
  const harness = setup({
    mediaDevices: { getUserMedia: async () => stream },
    faceTracker: face.tracker,
    analyzeFrame: analysis.analyzeFrame,
    cancelSession: async (id) => {
      order.push(`cancel:${id}`);
      harness.cancelled.push(id);
    },
    onStatusChange: (status) => {
      order.push(`status:${status}`);
      harness.statuses.push(status);
    },
    onGazeChange: (gaze) => {
      order.push(`gaze:${gaze === null ? "null" : "value"}`);
      harness.gazes.push(gaze);
    },
  });
  await harness.controller.start("camera");
  face.emit({
    present: true,
    gaze: { x: 0.2, y: 0.1 },
    faceBox: null,
    updatedAt: 1,
  });
  const capture = harness.controller.captureFrameForTurn({
    conversationId: "conv-1",
    turnIdempotencyKey: "turn-1",
  });
  await flush();
  assert.equal(analysis.calls.length, 1);
  assert.ok(captureSignal);
  order.length = 0;

  harness.controller.stop("user");
  pendingAnalysis.resolve({ schema_version: 1, summary: "late" });
  const outcome = await capture;

  assert.deepEqual(outcome, { ok: false, reason: "stale" });
  assert.equal(captureSignal.aborted, true);
  const indexOf = (prefix: string) => order.findIndex((entry) => entry.startsWith(prefix));
  assert.ok(indexOf("status:idle") >= 0);
  assert.ok(indexOf("abort") > indexOf("status:idle"));
  assert.ok(indexOf("track-stop") > indexOf("abort"));
  assert.ok(indexOf("listener-remove") > indexOf("track-stop"));
  assert.ok(indexOf("face-stop") > indexOf("listener-remove"));
  assert.ok(indexOf("gaze:null") > indexOf("face-stop"));
  assert.ok(indexOf("cancel:session-1") > indexOf("gaze:null"));
  assert.equal(harness.cancelled.length, 1);

  harness.controller.stop("user");
  assert.equal(harness.cancelled.length, 1);
});

test("stop without any transmitted frame does not cancel a capture session", async () => {
  const harness = setup();
  await harness.controller.start("camera");
  harness.controller.stop("user");
  assert.deepEqual(harness.cancelled, []);
  assert.equal(harness.track.stopCount, 1);
  assert.equal(harness.face.state.stopped, 1);
});

test("captureFrameForTurn only runs while active with a live track and sends one frame", async () => {
  const maskRects: MaskRect[] = [{ x: 0.1, y: 0.2, width: 0.3, height: 0.4 }];
  const face = makeFaceTracker();
  face.setBox({ box: { x: 0.4, y: 0.4, width: 0.2, height: 0.2 }, updatedAt: 5 });
  const harness = setup({
    faceTracker: face.tracker,
    maskRects,
  });

  const before = await harness.controller.captureFrameForTurn({
    conversationId: "conv-1",
    turnIdempotencyKey: "turn-0",
  });
  assert.deepEqual(before, { ok: false, reason: "inactive" });
  assert.equal(harness.sampler.calls.length, 0);
  assert.equal(harness.analyze.calls.length, 0);

  await harness.controller.start("screen");
  assert.equal(harness.analyze.calls.length, 0);

  const first = await harness.controller.captureFrameForTurn({
    conversationId: "conv-1",
    turnIdempotencyKey: "turn-1",
  });
  assert.deepEqual(first, { ok: true, analysis: { schema_version: 1, summary: "ok" } });
  assert.equal(harness.sampler.calls.length, 1);
  assert.equal(harness.sampler.calls[0].source, "screen");
  assert.equal(harness.sampler.calls[0].video, harness.video);
  assert.equal(harness.sampler.calls[0].videoWidth, 640);
  assert.equal(harness.sampler.calls[0].videoHeight, 480);
  assert.deepEqual(harness.sampler.calls[0].maskRects, [
    ...DEFAULT_SCREEN_MASK_RECTS,
    ...maskRects,
  ]);
  assert.equal(typeof harness.sampler.calls[0].isStale, "function");
  assert.equal(harness.sampler.calls[0].isStale?.(), false);
  assert.equal(harness.analyze.calls.length, 1);
  assert.deepEqual(harness.analyze.calls[0].input, {
    schema_version: 1,
    capture_session_id: "session-1",
    frame_seq: 1,
    source: "screen",
    conversation_id: "conv-1",
    turn_idempotency_key: "turn-1",
    mime: "image/webp",
    image_base64: "AQID",
  });
  assert.ok(harness.analyze.calls[0].signal instanceof AbortSignal);

  const second = await harness.controller.captureFrameForTurn({
    conversationId: "conv-1",
    turnIdempotencyKey: "turn-2",
  });
  assert.equal(second.ok, true);
  assert.equal(harness.analyze.calls[1].input.frame_seq, 2);
  assert.equal(harness.analyze.calls[1].input.turn_idempotency_key, "turn-2");
  assert.equal(harness.analyze.calls.length, 2);

  harness.track.readyState = "ended";
  const ended = await harness.controller.captureFrameForTurn({
    conversationId: "conv-1",
    turnIdempotencyKey: "turn-3",
  });
  assert.deepEqual(ended, { ok: false, reason: "inactive" });
  assert.equal(harness.sampler.calls.length, 2);
  assert.equal(harness.analyze.calls.length, 2);
});

test("captureFrameForTurn reports sampler and analysis failures without retrying", async () => {
  const nullSampler = setup({ sampler: makeSampler(async () => null).sampler });
  await nullSampler.controller.start("camera");
  const noFrame = await nullSampler.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t",
  });
  assert.deepEqual(noFrame, { ok: false, reason: "no_frame" });
  assert.equal(nullSampler.analyze.calls.length, 0);

  const failingSampler = setup({
    sampler: makeSampler(async () => {
      throw new Error("frame_too_large");
    }).sampler,
  });
  await failingSampler.controller.start("camera");
  const sampleFailed = await failingSampler.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t",
  });
  assert.equal(sampleFailed.ok, false);
  if (!sampleFailed.ok) {
    assert.equal(sampleFailed.reason, "sample_failed");
    assert.equal(sampleFailed.message, "frame_too_large");
  }
  assert.equal(failingSampler.analyze.calls.length, 0);

  const failingAnalysis = makeAnalyze(async () => {
    throw new Error("Vision 미설정 · 텍스트만 전송");
  });
  const failingAnalyze = setup({
    analyzeFrame: failingAnalysis.analyzeFrame,
  });
  await failingAnalyze.controller.start("camera");
  const failed = await failingAnalyze.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t",
  });
  assert.deepEqual(failed, {
    ok: false,
    reason: "analysis_failed",
    message: "Vision 미설정 · 텍스트만 전송",
  });
  assert.equal(failingAnalysis.calls.length, 1);
  failingAnalyze.controller.stop("user");
  assert.deepEqual(failingAnalyze.cancelled, ["session-1"]);
});

test("captureFrameForTurn rejects concurrent calls and discards stale results after stop", async () => {
  const gate = deferred<SampledFrame | null>();
  const harness = setup({ sampler: makeSampler(() => gate.promise).sampler });
  await harness.controller.start("camera");
  const first = harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t1",
  });
  await flush();
  const second = await harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t2",
  });
  assert.deepEqual(second, { ok: false, reason: "busy" });
  gate.resolve(sampleFrame());
  const firstResult = await first;
  assert.equal(firstResult.ok, true);
  assert.equal(harness.analyze.calls.length, 1);
  assert.equal(harness.analyze.calls[0].input.frame_seq, 1);

  // Stop while sampling: the late sample must never be posted.
  const sampleGate = deferred<SampledFrame | null>();
  const stoppingSampler = makeSampler(() => sampleGate.promise);
  const stopping = setup({ sampler: stoppingSampler.sampler });
  await stopping.controller.start("camera");
  const pending = stopping.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t1",
  });
  await flush();
  stopping.controller.stop("user");
  assert.equal(stoppingSampler.calls[0].isStale?.(), true);
  sampleGate.resolve(sampleFrame());
  assert.deepEqual(await pending, { ok: false, reason: "stale" });
  assert.equal(stopping.analyze.calls.length, 0);
  assert.deepEqual(stopping.cancelled, []);

  const afterStop = await stopping.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t2",
  });
  assert.deepEqual(afterStop, { ok: false, reason: "inactive" });
  assert.equal(stopping.analyze.calls.length, 0);

  // Stop while the frame POST is in flight: abort, discard late response, cancel session.
  const analysisGate = deferred<FrameAnalysisResult>();
  let aborted = false;
  const inFlight = setup({
    analyzeFrame: (_input, signal) => {
      signal?.addEventListener("abort", () => {
        aborted = true;
      });
      return analysisGate.promise;
    },
  });
  await inFlight.controller.start("camera");
  const inFlightCapture = inFlight.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t1",
  });
  await flush();
  inFlight.controller.stop("user");
  assert.equal(aborted, true);
  assert.deepEqual(inFlight.cancelled, ["session-1"]);
  analysisGate.resolve({ schema_version: 1, summary: "late" });
  assert.deepEqual(await inFlightCapture, { ok: false, reason: "stale" });
});

test("captureFrameForTurn skips the POST if the track ends before transmission", async () => {
  const gate = deferred<SampledFrame | null>();
  const harness = setup({ sampler: makeSampler(() => gate.promise).sampler });
  await harness.controller.start("camera");
  const pending = harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t",
  });
  await flush();
  harness.track.readyState = "ended";
  gate.resolve(sampleFrame());
  const outcome = await pending;
  assert.equal(outcome.ok, false);
  if (!outcome.ok) assert.equal(outcome.reason, "inactive");
  assert.equal(harness.analyze.calls.length, 0);
});

test("late analysis rejection after stop is reported as stale and a new session restarts frame_seq", async () => {
  const rejection = deferred<FrameAnalysisResult>();
  const harness = setup({
    analyzeFrame: () => rejection.promise,
  });
  await harness.controller.start("camera");
  const pending = harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t",
  });
  await flush();
  harness.controller.stop("user");
  rejection.reject(new Error("Vision 미설정 · 텍스트만 전송"));
  assert.deepEqual(await pending, { ok: false, reason: "stale" });

  const restarted = setup({
    mediaDevices: {
      getUserMedia: async () => new FakeStream([new FakeTrack("video")]),
    },
  });
  await restarted.controller.start("camera");
  await restarted.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t1",
  });
  assert.equal(restarted.analyze.calls[0].input.capture_session_id, "session-1");
  assert.equal(restarted.analyze.calls[0].input.frame_seq, 1);
  restarted.controller.stop("user");
  await restarted.controller.start("camera");
  assert.equal(restarted.controller.sessionId, "session-2");
  await restarted.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t2",
  });
  assert.equal(restarted.analyze.calls[1].input.capture_session_id, "session-2");
  assert.equal(restarted.analyze.calls[1].input.frame_seq, 1);
});

test("screen capture masks sensitive bars by default and never starts face tracking", async () => {
  const harness = setup();
  await harness.controller.start("screen");
  assert.equal(harness.controller.status, "active");
  assert.equal(harness.face.state.started, 0);
  assert.equal(harness.controller.gaze, null);

  harness.face.emit({
    present: true,
    gaze: { x: 0.5, y: 0.5 },
    faceBox: null,
    updatedAt: 1,
  });
  assert.equal(harness.controller.gaze, null);
  assert.deepEqual(harness.gazes, []);

  await harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t1",
  });
  assert.deepEqual(harness.sampler.calls[0].maskRects, DEFAULT_SCREEN_MASK_RECTS);

  harness.controller.setMaskSensitiveBars(false);
  await harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t2",
  });
  assert.deepEqual(harness.sampler.calls[1].maskRects, []);

  const custom: MaskRect[] = [{ x: 0.1, y: 0.1, width: 0.2, height: 0.2 }];
  harness.controller.setMaskRects(custom);
  harness.controller.setMaskSensitiveBars(true);
  await harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t3",
  });
  assert.deepEqual(harness.sampler.calls[2].maskRects, [
    ...DEFAULT_SCREEN_MASK_RECTS,
    ...custom,
  ]);

  harness.controller.stop("user");

  const cameraHarness = setup();
  await cameraHarness.controller.start("camera");
  assert.equal(cameraHarness.face.state.started, 1);
  await cameraHarness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t4",
  });
  assert.deepEqual(cameraHarness.sampler.calls[0].maskRects, []);
  cameraHarness.face.emit({
    present: true,
    gaze: { x: 0.2, y: -0.4 },
    faceBox: null,
    updatedAt: 2,
  });
  assert.deepEqual(cameraHarness.controller.gaze, { x: 0.2, y: -0.4 });
});

test("analysis failures expose structured error codes such as vision_unavailable", async () => {
  const harness = setup({
    analyzeFrame: async () => {
      throw new VisionRequestError(
        503,
        "Vision 미설정 · 텍스트만 전송",
        "vision_unavailable",
      );
    },
  });
  await harness.controller.start("camera");
  const outcome = await harness.controller.captureFrameForTurn({
    conversationId: "c",
    turnIdempotencyKey: "t1",
  });
  assert.deepEqual(outcome, {
    ok: false,
    reason: "analysis_failed",
    errorCode: "vision_unavailable",
    message: "Vision 미설정 · 텍스트만 전송",
  });
});

test("gaze updates follow the tracker while active and reset on stop; reduced motion forwards", async () => {
  const harness = setup();
  await harness.controller.start("camera");
  harness.face.emit({
    present: true,
    gaze: { x: 0.6, y: -0.3 },
    faceBox: null,
    updatedAt: 1,
  });
  assert.deepEqual(harness.controller.gaze, { x: 0.6, y: -0.3 });
  assert.deepEqual(harness.gazes, [{ x: 0.6, y: -0.3 }]);

  harness.controller.setReducedMotion(true);
  assert.deepEqual(harness.face.state.reducedMotion, [false, true]);
  assert.equal(harness.controller.gaze, null);

  harness.controller.stop("user");
  harness.face.emit({
    present: true,
    gaze: { x: 0.9, y: 0.9 },
    faceBox: null,
    updatedAt: 2,
  });
  assert.equal(harness.controller.gaze, null);
});
