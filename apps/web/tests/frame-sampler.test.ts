import assert from "node:assert/strict";
import test from "node:test";
import {
  FACE_BOX_TTL_MS,
  FrameSampleError,
  FrameSampler,
  MAX_CAMERA_EDGE,
  MAX_FRAME_BYTES,
  MAX_SCREEN_EDGE,
  cameraSourceRect,
  fitWithinEdge,
  type FaceBox,
  type SamplerCanvas,
  type SamplerCanvasFactory,
} from "../src/capture/sampler.ts";

type EncodeOptions = { type?: string; quality?: number };

type EncodeCall = {
  width: number;
  height: number;
  type: string;
  quality: number | undefined;
};

type DrawCall = {
  sx: number;
  sy: number;
  sw: number;
  sh: number;
  dw: number;
  dh: number;
};

type FillCall = {
  x: number;
  y: number;
  width: number;
  height: number;
  fillStyle: string;
};

type HarnessOptions = {
  supportsWebp?: boolean;
  jpegSupported?: boolean;
  sizeFor?: (call: { width: number; height: number; type: string; quality: number }) => number;
  onEncode?: () => Promise<void> | void;
};

function makeHarness(options: HarnessOptions = {}) {
  const draws: DrawCall[] = [];
  const fills: FillCall[] = [];
  const encodes: EncodeCall[] = [];
  const canvases: Array<{ width: number; height: number }> = [];
  let fillStyle = "#ffffff";

  const createCanvas: SamplerCanvasFactory = (width, height) => {
    canvases.push({ width, height });
    const context = {
      get fillStyle() {
        return fillStyle;
      },
      set fillStyle(value: string) {
        fillStyle = value;
      },
      drawImage: (
        _image: unknown,
        sx: number,
        sy: number,
        sw: number,
        sh: number,
        _dx: number,
        _dy: number,
        dw: number,
        dh: number,
      ) => {
        draws.push({ sx, sy, sw, sh, dw, dh });
      },
      fillRect: (x: number, y: number, w: number, h: number) => {
        fills.push({ x, y, width: w, height: h, fillStyle });
      },
    };
    const canvas: SamplerCanvas = {
      width,
      height,
      getContext: () => context,
      convertToBlob: async (encode?: EncodeOptions) => {
        const type = encode?.type ?? "image/png";
        const quality = encode?.quality;
        encodes.push({ width, height, type, quality });
        if (options.onEncode) await options.onEncode();
        let actualType = type;
        if (type === "image/webp" && options.supportsWebp === false) actualType = "image/png";
        if (type === "image/jpeg" && options.jpegSupported === false) actualType = "image/png";
        const size = options.sizeFor
          ? options.sizeFor({ width, height, type: actualType, quality: quality ?? 0 })
          : 12;
        const bytes = new Uint8Array(size);
        bytes.fill(7);
        return new Blob([bytes], { type: actualType });
      },
    };
    return canvas;
  };

  return {
    createCanvas,
    draws,
    fills,
    encodes,
    canvases,
    sampler: new FrameSampler({ createCanvas }),
  };
}

function faceTracker(box: FaceBox, updatedAt: number) {
  return {
    getFaceBox: () => ({ box, updatedAt }),
  };
}

test("camera sampling uses the central 75% crop and caps the long edge at 640", async () => {
  const harness = makeHarness();
  const frame = await harness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 1280,
    videoHeight: 720,
    now: 10_000,
  });
  assert.ok(frame);
  assert.equal(frame.mime, "image/webp");
  assert.equal(frame.bytes, 12);
  assert.equal(frame.width, 640);
  assert.equal(frame.height, 360);
  assert.deepEqual(
    Array.from(Buffer.from(frame.imageBase64, "base64")),
    Array.from({ length: 12 }, () => 7),
  );
  assert.deepEqual(harness.draws, [
    { sx: 160, sy: 90, sw: 960, sh: 540, dw: 640, dh: 360 },
  ]);
  assert.deepEqual(harness.encodes, [
    { width: 640, height: 360, type: "image/webp", quality: 0.75 },
  ]);
  assert.equal(harness.fills.length, 0);
  assert.equal(MAX_CAMERA_EDGE, 640);
});

test("small camera frames keep the cropped size without upscaling", async () => {
  const harness = makeHarness();
  const frame = await harness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 320,
    videoHeight: 240,
    now: 0,
  });
  assert.ok(frame);
  assert.deepEqual(harness.draws, [
    { sx: 40, sy: 30, sw: 240, sh: 180, dw: 240, dh: 180 },
  ]);
  assert.equal(frame.width, 240);
  assert.equal(frame.height, 180);
});

test("camera sampling uses a fresh face box with 1.5x padding and clamps to frame edges", async () => {
  const box = { x: 0.4, y: 0.4, width: 0.2, height: 0.2 };
  const harness = makeHarness();
  await harness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 1000,
    videoHeight: 800,
    faceTracker: faceTracker(box, 10_000 - 1_000),
    now: 10_000,
  });
  assert.ok(Math.abs(harness.draws[0].sx - 350) < 1e-9);
  assert.ok(Math.abs(harness.draws[0].sy - 280) < 1e-9);
  assert.ok(Math.abs(harness.draws[0].sw - 300) < 1e-9);
  assert.ok(Math.abs(harness.draws[0].sh - 240) < 1e-9);
  assert.equal(harness.draws[0].dw, 300);
  assert.equal(harness.draws[0].dh, 240);

  const edgeHarness = makeHarness();
  await edgeHarness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 1000,
    videoHeight: 800,
    faceTracker: faceTracker({ x: 0, y: 0, width: 0.2, height: 0.2 }, 10_000),
    now: 10_000,
  });
  assert.ok(Math.abs(edgeHarness.draws[0].sx) < 1e-9);
  assert.ok(Math.abs(edgeHarness.draws[0].sy) < 1e-9);
  assert.ok(Math.abs(edgeHarness.draws[0].sw - 250) < 1e-9);
  assert.ok(Math.abs(edgeHarness.draws[0].sh - 200) < 1e-9);
});

test("camera sampling ignores a face box older than the freshness TTL", async () => {
  assert.equal(FACE_BOX_TTL_MS, 2000);
  const stale = makeHarness();
  await stale.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 1000,
    videoHeight: 800,
    faceTracker: faceTracker({ x: 0.4, y: 0.4, width: 0.2, height: 0.2 }, 10_000 - 2001),
    now: 10_000,
  });
  assert.deepEqual(stale.draws[0], {
    sx: 125,
    sy: 100,
    sw: 750,
    sh: 600,
    dw: 640,
    dh: 512,
  });

  const boundary = makeHarness();
  await boundary.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 1000,
    videoHeight: 800,
    faceTracker: faceTracker({ x: 0.4, y: 0.4, width: 0.2, height: 0.2 }, 10_000 - 2000),
    now: 10_000,
  });
  assert.ok(boundary.draws[0].sw < 750);
});

test("screen sampling caps the edge at 1280 and masks normalized rects with black", async () => {
  const harness = makeHarness();
  const frame = await harness.sampler.sample({
    source: "screen",
    video: {},
    videoWidth: 1920,
    videoHeight: 1080,
    maskRects: [
      { x: 0.1, y: 0.2, width: 0.3, height: 0.4 },
      { x: 0.9, y: 0.9, width: 0.5, height: 0.5 },
      { x: 0.5, y: 0.5, width: 0, height: 0.2 },
    ],
    now: 0,
  });
  assert.ok(frame);
  assert.equal(frame.width, 1280);
  assert.equal(frame.height, 720);
  assert.deepEqual(harness.draws, [
    { sx: 0, sy: 0, sw: 1920, sh: 1080, dw: 1280, dh: 720 },
  ]);
  assert.equal(harness.fills.length, 2);
  assert.equal(harness.fills[0].fillStyle, "#000000");
  assert.ok(Math.abs(harness.fills[0].x - 128) < 1e-9);
  assert.ok(Math.abs(harness.fills[0].y - 144) < 1e-9);
  assert.ok(Math.abs(harness.fills[0].width - 384) < 1e-9);
  assert.ok(Math.abs(harness.fills[0].height - 288) < 1e-9);
  assert.ok(Math.abs(harness.fills[1].x - 1152) < 1e-9);
  assert.ok(Math.abs(harness.fills[1].y - 648) < 1e-9);
  assert.ok(Math.abs(harness.fills[1].width - 128) < 1e-9);
  assert.ok(Math.abs(harness.fills[1].height - 72) < 1e-9);
  assert.equal(MAX_SCREEN_EDGE, 1280);

  const plain = makeHarness();
  await plain.sampler.sample({
    source: "screen",
    video: {},
    videoWidth: 800,
    videoHeight: 600,
    now: 0,
  });
  assert.equal(plain.fills.length, 0);
  assert.deepEqual(plain.draws[0], {
    sx: 0,
    sy: 0,
    sw: 800,
    sh: 600,
    dw: 800,
    dh: 600,
  });
});

test("webp mismatch falls back to jpeg and jpeg failure is reported", async () => {
  const harness = makeHarness({ supportsWebp: false });
  const frame = await harness.sampler.sample({
    source: "screen",
    video: {},
    videoWidth: 640,
    videoHeight: 360,
    now: 0,
  });
  assert.ok(frame);
  assert.equal(frame.mime, "image/jpeg");
  assert.deepEqual(
    harness.encodes.map((call) => [call.type, call.quality]),
    [
      ["image/webp", 0.75],
      ["image/jpeg", 0.75],
    ],
  );

  const broken = makeHarness({ supportsWebp: false, jpegSupported: false });
  await assert.rejects(
    () =>
      broken.sampler.sample({
        source: "screen",
        video: {},
        videoWidth: 640,
        videoHeight: 360,
        now: 0,
      }),
    (error: unknown) => error instanceof FrameSampleError && error.reason === "encode_failed",
  );
});

test("oversized frames retry up to three times and then fail without returning a frame", async () => {
  assert.equal(MAX_FRAME_BYTES, 1_572_864);
  const always = makeHarness({
    sizeFor: () => MAX_FRAME_BYTES + 1,
  });
  await assert.rejects(
    () =>
      always.sampler.sample({
        source: "screen",
        video: {},
        videoWidth: 1920,
        videoHeight: 1080,
        now: 0,
      }),
    (error: unknown) => error instanceof FrameSampleError && error.reason === "frame_too_large",
  );
  assert.equal(always.canvases.length, 4);
  assert.deepEqual(
    always.canvases.map((canvas) => [canvas.width, canvas.height]),
    [
      [1280, 720],
      [960, 540],
      [768, 432],
      [640, 360],
    ],
  );

  let calls = 0;
  const recovers = makeHarness({
    sizeFor: () => {
      calls += 1;
      return calls === 1 ? MAX_FRAME_BYTES + 1 : 100;
    },
  });
  const frame = await recovers.sampler.sample({
    source: "screen",
    video: {},
    videoWidth: 1920,
    videoHeight: 1080,
    now: 0,
  });
  assert.ok(frame);
  assert.equal(frame.bytes, 100);
  assert.equal(frame.width, 960);
  assert.equal(frame.height, 540);
  assert.equal(recovers.canvases.length, 2);
});

test("concurrent sampling returns null instead of queueing", async () => {
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let encoded = 0;
  const harness = makeHarness({
    onEncode: async () => {
      encoded += 1;
      if (encoded === 1) await gate;
    },
  });
  const first = harness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 640,
    videoHeight: 480,
    now: 0,
  });
  const second = await harness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 640,
    videoHeight: 480,
    now: 0,
  });
  assert.equal(second, null);
  assert.equal(harness.sampler.isBusy, true);
  release();
  const frame = await first;
  assert.ok(frame);
  assert.equal(harness.sampler.isBusy, false);
  assert.equal(harness.encodes.length, 1);
});

test("stale sampling results are discarded after awaits and release the busy flag", async () => {
  let stale = true;
  const skipped = makeHarness();
  const skippedFrame = await skipped.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 640,
    videoHeight: 480,
    isStale: () => stale,
  });
  assert.equal(skippedFrame, null);
  assert.equal(skipped.encodes.length, 0);

  stale = false;
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const harness = makeHarness({ onEncode: () => gate });
  const pending = harness.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 640,
    videoHeight: 480,
    isStale: () => stale,
  });
  stale = true;
  release();
  assert.equal(await pending, null);
  assert.equal(harness.sampler.isBusy, false);

  stale = false;
  const next = makeHarness();
  const frame = await next.sampler.sample({
    source: "camera",
    video: {},
    videoWidth: 640,
    videoHeight: 480,
    isStale: () => stale,
  });
  assert.ok(frame);
});

test("sampling never creates blob URLs or writes browser storage", async () => {
  const originalCreate = URL.createObjectURL;
  const originalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const originalIndexed = Object.getOwnPropertyDescriptor(globalThis, "indexedDB");
  let blobUrls = 0;
  let storageWrites = 0;
  let indexedOpens = 0;
  URL.createObjectURL = (() => {
    blobUrls += 1;
    return "blob:forbidden";
  }) as typeof URL.createObjectURL;
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      setItem: () => {
        storageWrites += 1;
      },
    },
  });
  Object.defineProperty(globalThis, "indexedDB", {
    configurable: true,
    value: {
      open: () => {
        indexedOpens += 1;
        return {};
      },
    },
  });
  try {
    const harness = makeHarness();
    const frame = await harness.sampler.sample({
      source: "screen",
      video: {},
      videoWidth: 640,
      videoHeight: 360,
      now: 0,
    });
    assert.ok(frame);
  } finally {
    URL.createObjectURL = originalCreate;
    if (originalStorage) Object.defineProperty(globalThis, "localStorage", originalStorage);
    else delete (globalThis as { localStorage?: unknown }).localStorage;
    if (originalIndexed) Object.defineProperty(globalThis, "indexedDB", originalIndexed);
    else delete (globalThis as { indexedDB?: unknown }).indexedDB;
  }
  assert.equal(blobUrls, 0);
  assert.equal(storageWrites, 0);
  assert.equal(indexedOpens, 0);
});

test("invalid sources raise an empty_source error and helpers stay pure", async () => {
  const harness = makeHarness();
  await assert.rejects(
    () =>
      harness.sampler.sample({
        source: "camera",
        video: {},
        videoWidth: 0,
        videoHeight: 480,
        now: 0,
      }),
    (error: unknown) => error instanceof FrameSampleError && error.reason === "empty_source",
  );
  assert.deepEqual(fitWithinEdge(2560, 1440, 1280), { width: 1280, height: 720 });
  assert.deepEqual(fitWithinEdge(640, 480, 640), { width: 640, height: 480 });
  assert.deepEqual(cameraSourceRect(1000, 800, null), {
    x: 125,
    y: 100,
    width: 750,
    height: 600,
  });
});
