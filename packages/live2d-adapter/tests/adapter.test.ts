import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  AvatarAdapterError,
  BASIC_EXPRESSION_IDS,
  createLive2DAvatarController,
  preloadAvatarModel,
} from "../src/index.ts";
import type {
  AvatarControllerState,
  AvatarLoadedRig,
  AvatarModelSource,
  AvatarParams,
  AvatarRenderConfig,
  AvatarRenderFrameOptions,
  AvatarRendererPort,
} from "../src/index.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SYNTHETIC_RIG_JSON = readFileSync(
  path.join(__dirname, "../fixtures/synthetic/rig.json"),
  "utf8",
);

const SYNTHETIC_SOURCE: AvatarModelSource = {
  id: "synthetic-fixture",
  name: "Synthetic Fixture",
  rigUrl: "https://fixture.local/synthetic/rig.json",
  license: "MIT-SYNTHETIC-TEST",
  attribution: "PDA Synthetic Test Fixture",
  origin: "synthetic-fixture",
};

class StubRenderer implements AvatarRendererPort {
  public loadedManifests: AvatarLoadedRig[] = [];
  public renderedFrames: Array<{ params: AvatarParams; options: AvatarRenderFrameOptions }> = [];
  public partUpdates: Array<Record<string, { visible: boolean; opacity: number }>> = [];
  public disposeCount = 0;
  public loadError: Error | null = null;
  public renderError: Error | null = null;
  public loadDelayMs = 0;

  public async loadRig(
    manifest: AvatarLoadedRig,
    _renderConfig?: AvatarRenderConfig,
    signal?: AbortSignal,
  ): Promise<void> {
    if (this.loadDelayMs > 0) {
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(resolve, this.loadDelayMs);
        signal?.addEventListener("abort", () => {
          clearTimeout(timer);
          reject(new DOMException("Aborted", "AbortError"));
        });
      });
    }
    if (signal?.aborted) {
      throw new DOMException("Aborted", "AbortError");
    }
    if (this.loadError) {
      throw this.loadError;
    }
    this.loadedManifests.push(manifest);
  }

  public updatePartState(partStates: Record<string, { visible: boolean; opacity: number }>): void {
    this.partUpdates.push(partStates);
  }

  public render(params: AvatarParams, options: AvatarRenderFrameOptions): void {
    if (this.renderError) {
      throw this.renderError;
    }
    this.renderedFrames.push({ params: { ...params }, options: { ...options } });
  }

  public dispose(): void {
    this.disposeCount += 1;
  }
}

function makeFixtureFetch(body: string | (() => Response) = SYNTHETIC_RIG_JSON): typeof fetch {
  return async () => {
    if (typeof body === "function") return body();
    return new Response(body, { status: 200, headers: { "Content-Type": "application/json" } });
  };
}

test("S1: loads synthetic fixture through adapter, transitions idle -> loading -> ready, and disposes cleanly", async () => {
  const renderer = new StubRenderer();
  const states: AvatarControllerState["status"][] = [];
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  const unsubscribe = controller.subscribe((state) => states.push(state.status));
  assert.equal(controller.getState().status, "idle");

  await controller.load(SYNTHETIC_SOURCE);

  const ready = controller.getState();
  assert.equal(ready.status, "ready");
  assert.equal(ready.modelId, "synthetic-fixture");
  assert.equal(ready.attribution, "PDA Synthetic Test Fixture");
  assert.equal(ready.errorCode, null);
  assert.equal(renderer.loadedManifests.length, 1);
  assert.equal(
    renderer.loadedManifests[0].parts[0].src,
    "https://fixture.local/synthetic/parts/face_base.png",
  );
  assert.deepEqual(states, ["loading", "ready"]);

  controller.dispose();
  controller.dispose();
  assert.equal(controller.getState().status, "disposed");
  assert.equal(renderer.disposeCount, 1);
  unsubscribe();
});

test("S1: rejects unpermitted model sources (including upstream vendor rigUrl or avatarUrl) before fetch or render", async () => {
  const renderer = new StubRenderer();
  let fetchCalled = false;
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: async () => {
      fetchCalled = true;
      return new Response(SYNTHETIC_RIG_JSON, { status: 200 });
    },
    autoPlay: false,
  });

  await assert.rejects(
    () =>
      controller.load({
        ...SYNTHETIC_SOURCE,
        id: "langcore",
        rigUrl: "/vendor/langcore-live2d-studio/public/model/rig.json",
        license: "",
        attribution: "",
      }),
    /LICENSE_NOT_PERMITTED/,
  );

  await assert.rejects(
    () =>
      controller.load({
        ...SYNTHETIC_SOURCE,
        avatarUrl: "/vendor/langcore-live2d-studio/public/model/avatar.png",
      }),
    /LICENSE_NOT_PERMITTED/,
  );

  assert.equal(fetchCalled, false);
  assert.equal(renderer.loadedManifests.length, 0);
  assert.equal(controller.getState().status, "error");
  assert.equal(controller.getState().errorCode, "LICENSE_NOT_PERMITTED");
  controller.dispose();
});

test("S1: reports WEBGL_UNAVAILABLE, MANIFEST_INVALID, and ASSET_LOAD_FAILED errors cleanly", async () => {
  const noWebgl = createLive2DAvatarController(null, {
    rendererFactory: () => {
      throw new Error("WebGL2 context is not supported");
    },
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });
  await assert.rejects(() => noWebgl.load(SYNTHETIC_SOURCE), /WEBGL_UNAVAILABLE/);
  assert.equal(noWebgl.getState().status, "error");
  assert.equal(noWebgl.getState().errorCode, "WEBGL_UNAVAILABLE");
  noWebgl.dispose();

  const badManifest = createLive2DAvatarController(null, {
    rendererFactory: () => new StubRenderer(),
    fetch: makeFixtureFetch('{"schema": 999, "parts": []}'),
    autoPlay: false,
  });
  await assert.rejects(() => badManifest.load(SYNTHETIC_SOURCE), /MANIFEST_INVALID/);
  assert.equal(badManifest.getState().status, "error");
  assert.equal(badManifest.getState().errorCode, "MANIFEST_INVALID");
  badManifest.dispose();

  const missingAsset = createLive2DAvatarController(null, {
    rendererFactory: () => new StubRenderer(),
    fetch: makeFixtureFetch(() => new Response("Not Found", { status: 404 })),
    autoPlay: false,
  });
  await assert.rejects(() => missingAsset.load(SYNTHETIC_SOURCE), /ASSET_LOAD_FAILED/);
  assert.equal(missingAsset.getState().status, "error");
  assert.equal(missingAsset.getState().errorCode, "ASSET_LOAD_FAILED");
  missingAsset.dispose();
});

test("S1: cancelling an in-flight load via AbortSignal does not corrupt state", async () => {
  const renderer = new StubRenderer();
  renderer.loadDelayMs = 40;
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  const abortController = new AbortController();
  const loadPromise = controller.load(SYNTHETIC_SOURCE, { signal: abortController.signal });
  abortController.abort();

  await loadPromise;
  assert.notEqual(controller.getState().status, "ready");
  assert.equal(renderer.loadedManifests.length, 0);
  controller.dispose();
});

test("S1: step() renders idle breathing and transitions to RENDER_FAILED if renderer throws", async () => {
  const renderer = new StubRenderer();
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  await controller.load(SYNTHETIC_SOURCE);

  const breaths: number[] = [];
  for (let i = 0; i < 30; i += 1) {
    const snap = controller.step(1 / 30, i / 30);
    assert.equal(snap.rendered, true);
    breaths.push(snap.params.ParamBreath);
  }
  assert.equal(renderer.renderedFrames.length, 30);
  const spread = Math.max(...breaths) - Math.min(...breaths);
  assert.ok(spread > 0.05, `idle breathing should vary ParamBreath, got spread=${spread}`);

  renderer.renderError = new Error("WebGL context lost during draw");
  const failed = controller.step(1 / 60, 2);
  assert.equal(failed.rendered, false);
  assert.equal(controller.getState().status, "error");
  assert.equal(controller.getState().errorCode, "RENDER_FAILED");
  controller.dispose();
});

test("S1: setExpression blends built-in and pack expressions with intensity and rejects unknown IDs", async () => {
  assert.ok(BASIC_EXPRESSION_IDS.includes("neutral"));
  assert.ok(BASIC_EXPRESSION_IDS.includes("happy"));

  const renderer = new StubRenderer();
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  await controller.load({
    ...SYNTHETIC_SOURCE,
    expressions: [{ id: "custom-wink", params: { ParamEyeLOpen: 0, ParamMouthForm: 0.9 } }],
  });

  assert.equal(controller.setExpression("nonexistent-expr"), false);
  assert.equal(controller.getState().expression, "neutral");

  assert.equal(controller.setExpression("happy", 0.5), true);
  assert.equal(controller.getState().expression, "happy");
  assert.equal(controller.getState().expressionIntensity, 0.5);

  let halfSmile = 0;
  for (let i = 0; i < 60; i += 1) {
    halfSmile = controller.step(1 / 30, i / 30).params.ParamEyeLSmile;
  }
  assert.ok(halfSmile > 0.35 && halfSmile < 0.7, `expected ~0.5 scaled smile, got ${halfSmile}`);

  assert.equal(controller.setExpression("custom-wink", 1), true);
  let customEye = 1;
  for (let i = 0; i < 60; i += 1) {
    customEye = controller.step(1 / 30, 2 + i / 30).params.ParamEyeLOpen;
  }
  assert.ok(customEye < 0.15, `expected custom-wink to close left eye, got ${customEye}`);

  assert.equal(controller.setExpression("neutral"), true);
  let maxResetEye = 0;
  for (let i = 0; i < 60; i += 1) {
    const eye = controller.step(1 / 30, 4 + i / 30).params.ParamEyeLOpen;
    if (i >= 30 && eye > maxResetEye) maxResetEye = eye;
  }
  assert.ok(maxResetEye > 0.85, `expected neutral to restore left eye open, got ${maxResetEye}`);
  controller.dispose();
});

test("S1: setGaze clamps targets to [-1, 1] and drives head/eye gaze parameters", async () => {
  const renderer = new StubRenderer();
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  await controller.load(SYNTHETIC_SOURCE);
  controller.setGaze({ x: 5, y: -4 });

  let params = controller.step(1 / 30, 0).params;
  for (let i = 1; i < 60; i += 1) {
    params = controller.step(1 / 30, i / 30).params;
  }

  assert.ok(params.ParamEyeBallX > 0.6 && params.ParamEyeBallX <= 1, `ParamEyeBallX=${params.ParamEyeBallX}`);
  assert.ok(params.ParamEyeBallY < -0.5 && params.ParamEyeBallY >= -1, `ParamEyeBallY=${params.ParamEyeBallY}`);
  assert.ok(params.ParamAngleX > 15 && params.ParamAngleX <= 30, `ParamAngleX=${params.ParamAngleX}`);
  assert.ok(params.ParamAngleY < -10 && params.ParamAngleY >= -30, `ParamAngleY=${params.ParamAngleY}`);
  controller.dispose();
});

test("S1: setMotion drives semantic motion profiles and returns to idle cleanly", async () => {
  const renderer = new StubRenderer();
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  await controller.load(SYNTHETIC_SOURCE);
  controller.setMotion("thinking");
  assert.equal(controller.getState().motion, "thinking");

  let thinkingParams = controller.step(1 / 30, 0.5).params;
  for (let i = 1; i < 45; i += 1) {
    thinkingParams = controller.step(1 / 30, 0.5 + i / 30).params;
  }
  assert.ok(thinkingParams.ParamAngleZ < -2, `expected thinking head tilt, got ${thinkingParams.ParamAngleZ}`);
  assert.ok(thinkingParams.ParamEyeBallY > 0.1, `expected thinking upward gaze, got ${thinkingParams.ParamEyeBallY}`);

  controller.setMotion("idle");
  let idleParams = controller.step(1 / 30, 3).params;
  for (let i = 1; i < 60; i += 1) {
    idleParams = controller.step(1 / 30, 3 + i / 30).params;
  }
  assert.ok(Math.abs(idleParams.ParamAngleZ) < 0.5, `expected idle to relax ParamAngleZ, got ${idleParams.ParamAngleZ}`);
  controller.dispose();
});

test("S1: setLipSync drives visemes/weights and REST/null releases mouth back to active expression", async () => {
  const renderer = new StubRenderer();
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
  });

  await controller.load(SYNTHETIC_SOURCE);

  controller.setLipSync({ viseme: "A", weight: 1 });
  const aFrame = controller.step(1 / 60, 0.1).params;
  assert.ok(aFrame.ParamMouthOpenY > 0.8, `expected viseme A open mouth, got ${aFrame.ParamMouthOpenY}`);

  controller.setLipSync({ viseme: "O", weight: 1 });
  const oFrame = controller.step(1 / 60, 0.2).params;
  assert.ok(oFrame.ParamMouthFunnel > 0.7, `expected viseme O funnel, got ${oFrame.ParamMouthFunnel}`);

  controller.setLipSync({ open: 2, pucker: 0.8 });
  const directFrame = controller.step(1 / 60, 0.3).params;
  assert.equal(directFrame.ParamMouthOpenY, 1);
  assert.equal(directFrame.ParamMouthPucker, 0.8);

  controller.setLipSync({ viseme: "REST" });
  const restFrame = controller.step(1 / 60, 0.4).params;
  assert.equal(restFrame.ParamMouthOpenY, 0);

  // REST / null must NOT overwrite expression mouth shapes (e.g. surprised open mouth)
  controller.setExpression("surprised", 1);
  let surprisedOpen = 0;
  for (let i = 0; i < 60; i += 1) {
    surprisedOpen = controller.step(1 / 30, 0.5 + i / 30).params.ParamMouthOpenY;
  }
  assert.ok(surprisedOpen > 0.7, `REST must preserve expression mouth shape, got ${surprisedOpen}`);

  controller.setLipSync(null);
  assert.ok(controller.step(1 / 60, 3).params.ParamMouthOpenY > 0.7);
  controller.dispose();
});

test("S1: reducedMotion freezes breathing, sway, physics, and shader timeSec while snapping expressions", async () => {
  const renderer = new StubRenderer();
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
    reducedMotion: true,
  });

  await controller.load(SYNTHETIC_SOURCE);
  controller.setMotion("speaking");
  controller.setGaze({ x: 1, y: 1 });
  controller.setExpression("happy", 1);

  const first = controller.step(1 / 60, 0.1).params;
  const second = controller.step(1 / 60, 1.5).params;

  assert.equal(first.ParamBreath, 0.5, "reducedMotion should keep breathing pinned at rest midpoint");
  assert.equal(second.ParamBreath, first.ParamBreath, "reducedMotion should keep ParamBreath steady across time");
  assert.equal(first.ParamAngleX, 0, "reducedMotion should suppress head rotation sway");
  assert.equal(second.ParamAngleX, 0, "reducedMotion should keep head angle steady across time");
  assert.ok(first.ParamEyeLSmile > 0.7, `reducedMotion should snap expression on first step, got ${first.ParamEyeLSmile}`);
  assert.equal(second.ParamEyeLSmile, first.ParamEyeLSmile, "reducedMotion expression should stay snapped");
  assert.equal(second.ParamHairFront, 0, "reducedMotion should disable secondary hair physics");
  assert.equal(renderer.renderedFrames[0].options.timeSec, 0, "reducedMotion should pin shader timeSec to 0");
  assert.equal(renderer.renderedFrames[1].options.timeSec, 0, "reducedMotion should keep shader timeSec pinned at 0");

  controller.setReducedMotion(false);
  assert.equal(controller.getState().reducedMotion, false);
  const breaths: number[] = [];
  for (let i = 0; i < 30; i += 1) {
    breaths.push(controller.step(1 / 30, 2 + i / 30).params.ParamBreath);
  }
  assert.ok(Math.max(...breaths) - Math.min(...breaths) > 0.05, "disabling reducedMotion resumes breathing");
  controller.dispose();
});

test("S1: user-provided model rigs (hanaka-haru, iruka, and baek-sundeok) load and render through the adapter", async () => {
  const modelsRoot = path.resolve(__dirname, "../../../apps/web/public/models");
  for (const id of ["hanaka-haru", "iruka", "baek-sundeok"] as const) {
    const rawRig = readFileSync(path.join(modelsRoot, id, "rig.json"), "utf8");
    const renderer = new StubRenderer();
    const controller = createLive2DAvatarController(null, {
      rendererFactory: () => renderer,
      fetch: makeFixtureFetch(rawRig),
      autoPlay: false,
    });
    await controller.load({
      id,
      name: id,
      rigUrl: `/models/${id}/rig.json`,
      license: "CC-BY-NC-ND-4.0",
      attribution: "fregmented",
      origin: "user-provided",
    });
    assert.equal(controller.getState().status, "ready");
    assert.equal(controller.step(1 / 60, 0.1).rendered, true);
    controller.dispose();
  }
});

test("S1: forwards host-supplied viewport framing to renderer frames", async () => {
  const renderer = new StubRenderer();
  let resolvedCanvas: HTMLCanvasElement | null | undefined;
  const controller = createLive2DAvatarController(null, {
    rendererFactory: () => renderer,
    fetch: makeFixtureFetch(),
    autoPlay: false,
    resolveViewport: (canvas) => {
      resolvedCanvas = canvas;
      return { zoom: 1.4, panY: 0.04 };
    },
  });
  await controller.load(SYNTHETIC_SOURCE);
  assert.equal(controller.step(1 / 60, 0.5).rendered, true);
  assert.equal(resolvedCanvas, null);
  assert.deepEqual(renderer.renderedFrames.at(-1)?.options.viewport, {
    zoom: 1.4,
    panY: 0.04,
  });
  controller.dispose();
});

type FakeCanvas = HTMLCanvasElement & { readonly removed: number };

function makeFakeCanvas(): FakeCanvas {
  let removed = 0;
  const canvas = {
    width: 300,
    height: 150,
    hidden: false,
    remove() {
      removed += 1;
    },
    get removed() {
      return removed;
    },
  };
  return canvas as unknown as FakeCanvas;
}

function withFakeDocument(createCanvas: () => HTMLCanvasElement) {
  const globals = globalThis as Record<string, unknown>;
  const previousDocument = globals.document;
  const created: string[] = [];
  globals.document = {
    createElement(tag: string) {
      created.push(tag);
      return createCanvas();
    },
  };
  return {
    created,
    restore: () => {
      if (previousDocument === undefined) delete globals.document;
      else globals.document = previousDocument;
    },
  };
}

test("preloadAvatarModel creates a hidden 1x1 canvas, loads with autoPlay off, disposes and removes it", async () => {
  const canvas = makeFakeCanvas();
  const renderer = new StubRenderer();
  const documentStub = withFakeDocument(() => canvas);
  let fetchCalls = 0;
  try {
    await preloadAvatarModel(SYNTHETIC_SOURCE, {
      rendererFactory: () => renderer,
      fetch: async () => {
        fetchCalls += 1;
        return new Response(SYNTHETIC_RIG_JSON, { status: 200 });
      },
    });
  } finally {
    documentStub.restore();
  }
  assert.deepEqual(documentStub.created, ["canvas"]);
  assert.equal(canvas.width, 1);
  assert.equal(canvas.height, 1);
  assert.equal(canvas.hidden, true);
  assert.equal(fetchCalls, 1);
  assert.equal(renderer.loadedManifests.length, 1);
  assert.equal(renderer.disposeCount, 1);
  assert.equal(canvas.removed, 1);
});

test("preloadAvatarModel cleans up on manifest invalid, 404, WebGL unavailable and loadRig failure", async () => {
  const cases: Array<{
    name: string;
    source?: AvatarModelSource;
    rendererFactory?: (canvas: HTMLCanvasElement | null) => AvatarRendererPort;
    fetch?: typeof fetch;
    expected: RegExp;
  }> = [
    {
      name: "manifest invalid",
      fetch: makeFixtureFetch('{"schema": 999, "parts": []}'),
      expected: /MANIFEST_INVALID/,
    },
    {
      name: "404",
      fetch: makeFixtureFetch(() => new Response("Not Found", { status: 404 })),
      expected: /ASSET_LOAD_FAILED/,
    },
    {
      name: "WebGL unavailable",
      rendererFactory: () => {
        throw new Error("WebGL2 context is not supported");
      },
      fetch: makeFixtureFetch(),
      expected: /WEBGL_UNAVAILABLE/,
    },
    {
      name: "loadRig throw",
      rendererFactory: () => {
        const renderer = new StubRenderer();
        renderer.loadError = new Error("texture upload failed");
        return renderer;
      },
      fetch: makeFixtureFetch(),
      expected: /ASSET_LOAD_FAILED/,
    },
  ];

  for (const testCase of cases) {
    const canvas = makeFakeCanvas();
    const renderers: StubRenderer[] = [];
    const documentStub = withFakeDocument(() => canvas);
    try {
      await assert.rejects(
        () =>
          preloadAvatarModel(testCase.source ?? SYNTHETIC_SOURCE, {
            rendererFactory:
              testCase.rendererFactory ??
              (() => {
                const renderer = new StubRenderer();
                renderers.push(renderer);
                return renderer;
              }),
            fetch: testCase.fetch ?? makeFixtureFetch(),
          }),
        testCase.expected,
        testCase.name,
      );
    } finally {
      documentStub.restore();
    }
    assert.equal(canvas.removed, 1, `${testCase.name}: adapter canvas should be removed`);
    for (const renderer of renderers) {
      assert.equal(renderer.disposeCount, 1, `${testCase.name}: renderer should be disposed`);
    }
  }

  // Verify the renderer instance is disposed for the loadRig failure case.
  const renderer = new StubRenderer();
  renderer.loadError = new Error("texture upload failed");
  const canvas = makeFakeCanvas();
  const documentStub = withFakeDocument(() => canvas);
  try {
    await assert.rejects(
      () =>
        preloadAvatarModel(SYNTHETIC_SOURCE, {
          rendererFactory: () => renderer,
          fetch: makeFixtureFetch(),
        }),
      /ASSET_LOAD_FAILED/,
    );
  } finally {
    documentStub.restore();
  }
  assert.equal(renderer.disposeCount, 1);
  assert.equal(canvas.removed, 1);
});

test("preloadAvatarModel rejects unpermitted sources before creating canvas, controller or fetch", async () => {
  const globals = globalThis as Record<string, unknown>;
  const previousDocument = globals.document;
  let documentCalls = 0;
  globals.document = {
    createElement() {
      documentCalls += 1;
      return makeFakeCanvas();
    },
  };
  let createCanvasCalls = 0;
  let rendererCalls = 0;
  let fetchCalls = 0;
  try {
    await assert.rejects(
      () =>
        preloadAvatarModel(
          {
            ...SYNTHETIC_SOURCE,
            id: "langcore",
            rigUrl: "/vendor/langcore-live2d-studio/public/model/rig.json",
            license: "",
            attribution: "",
          },
          {
            createCanvas: () => {
              createCanvasCalls += 1;
              return makeFakeCanvas();
            },
            rendererFactory: () => {
              rendererCalls += 1;
              return new StubRenderer();
            },
            fetch: async () => {
              fetchCalls += 1;
              return new Response(SYNTHETIC_RIG_JSON, { status: 200 });
            },
          },
        ),
      /LICENSE_NOT_PERMITTED/,
    );
  } finally {
    if (previousDocument === undefined) delete globals.document;
    else globals.document = previousDocument;
  }
  assert.equal(documentCalls, 0);
  assert.equal(createCanvasCalls, 0);
  assert.equal(rendererCalls, 0);
  assert.equal(fetchCalls, 0);
});

test("preloadAvatarModel disposes but does not remove a caller-supplied canvas", async () => {
  const canvas = makeFakeCanvas();
  const renderer = new StubRenderer();
  let documentCalls = 0;
  const globals = globalThis as Record<string, unknown>;
  const previousDocument = globals.document;
  globals.document = {
    createElement() {
      documentCalls += 1;
      return makeFakeCanvas();
    },
  };
  try {
    await preloadAvatarModel(SYNTHETIC_SOURCE, {
      createCanvas: () => canvas,
      rendererFactory: () => renderer,
      fetch: makeFixtureFetch(),
    });
  } finally {
    if (previousDocument === undefined) delete globals.document;
    else globals.document = previousDocument;
  }
  assert.equal(documentCalls, 0);
  assert.equal(canvas.removed, 0);
  assert.equal(renderer.loadedManifests.length, 1);
  assert.equal(renderer.disposeCount, 1);
});

test("preloadAvatarModel rejects and cleans up when aborted", async () => {
  const canvas = makeFakeCanvas();
  const renderer = new StubRenderer();
  const documentStub = withFakeDocument(() => canvas);
  const abortController = new AbortController();
  const fetchImpl: typeof fetch = (_input, init) =>
    new Promise((_resolve, reject) => {
      const signal = init?.signal;
      const abort = () => reject(new DOMException("Aborted", "AbortError"));
      if (signal?.aborted) {
        abort();
        return;
      }
      signal?.addEventListener("abort", abort, { once: true });
    });
  const pending = preloadAvatarModel(SYNTHETIC_SOURCE, {
    rendererFactory: () => renderer,
    fetch: fetchImpl,
    signal: abortController.signal,
  });
  abortController.abort();
  try {
    await assert.rejects(
      pending,
      (error: unknown) => error instanceof AvatarAdapterError && error.code === "ASSET_LOAD_FAILED",
    );
  } finally {
    documentStub.restore();
  }
  assert.equal(renderer.disposeCount, 1);
  assert.equal(canvas.removed, 1);
});
