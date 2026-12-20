import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import type {
  CharacterRenderConfig,
  ParamValues,
  PlayerRendererLike,
  RenderOptions,
  RigManifest,
} from "banana-live2d-player";
import {
  BASIC_EXPRESSION_OPTIONS,
  PERMITTED_USER_MODELS,
  createLive2DAvatarController,
  parseCharacterPackSource,
} from "../src/index.ts";
import type { AvatarControllerState, AvatarModelSource } from "../src/index.ts";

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

class StubRenderer implements PlayerRendererLike {
  public loadedManifests: RigManifest[] = [];
  public renderedFrames: Array<{ params: ParamValues; options: RenderOptions }> = [];
  public partUpdates: Array<Record<string, { visible: boolean; opacity: number }>> = [];
  public disposeCount = 0;
  public loadError: Error | null = null;
  public renderError: Error | null = null;
  public loadDelayMs = 0;

  public async loadRig(
    manifest: RigManifest,
    _renderConfig?: CharacterRenderConfig,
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

  public render(params: ParamValues, options: RenderOptions): void {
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
  assert.equal(renderer.loadedManifests[0].parts[0].src, "https://fixture.local/synthetic/parts/face_base.png");
  assert.deepEqual(states, ["loading", "ready"]);

  controller.dispose();
  controller.dispose(); // idempotent
  assert.equal(controller.getState().status, "disposed");
  assert.equal(renderer.disposeCount, 1);
  unsubscribe();
});

test("S1: rejects unpermitted model sources before touching fetch or renderer", async () => {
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

test("S1: cancelling an in-flight load via AbortSignal or dispose does not corrupt state", async () => {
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

test("S1: step() renders idle breathing/blink and transitions to RENDER_FAILED if renderer throws", async () => {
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

test("S1: setLipSync supports viseme and direct mouth weights and resets cleanly on REST/null", async () => {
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

  controller.setLipSync(null);
  const clearedFrame = controller.step(1 / 60, 0.5).params;
  assert.equal(clearedFrame.ParamMouthOpenY, 0);
  controller.dispose();
});

test("S1: reducedMotion disables breathing, procedural sway, and physics oscillation while snapping expressions", async () => {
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

  controller.setReducedMotion(false);
  assert.equal(controller.getState().reducedMotion, false);
  const breaths: number[] = [];
  for (let i = 0; i < 30; i += 1) {
    breaths.push(controller.step(1 / 30, 2 + i / 30).params.ParamBreath);
  }
  assert.ok(Math.max(...breaths) - Math.min(...breaths) > 0.05, "disabling reducedMotion resumes breathing");
  controller.dispose();
});

test("S1: PERMITTED_USER_MODELS exposes only user-provided models and parseCharacterPackSource parses real packs", async () => {
  assert.deepEqual(
    PERMITTED_USER_MODELS.map((model) => model.id),
    ["hanaka-haru", "iruka"],
  );
  assert.ok(BASIC_EXPRESSION_OPTIONS.some((option) => option.id === "neutral"));
  assert.ok(BASIC_EXPRESSION_OPTIONS.some((option) => option.id === "happy"));

  const modelsRoot = path.resolve(__dirname, "../../../apps/web/public/models");
  for (const model of PERMITTED_USER_MODELS) {
    const rawPack = JSON.parse(
      readFileSync(path.join(modelsRoot, model.id, "pack.json"), "utf8"),
    ) as unknown;
    const parsed = parseCharacterPackSource(rawPack, `/models/${model.id}`, {
      origin: "user-provided",
      fallbackAttribution: "fregmented",
    });

    assert.equal(parsed.id, model.id);
    assert.equal(parsed.rigUrl, `/models/${model.id}/rig.json`);
    assert.equal(parsed.license, "CC-BY-NC-ND-4.0");
    assert.equal(parsed.attribution, "fregmented");
    assert.ok(parsed.renderConfig?.bangsShadow, `${model.id} should preserve bangsShadow render config`);

    const rawRig = readFileSync(path.join(modelsRoot, model.id, "rig.json"), "utf8");
    const renderer = new StubRenderer();
    const controller = createLive2DAvatarController(null, {
      rendererFactory: () => renderer,
      fetch: makeFixtureFetch(rawRig),
      autoPlay: false,
    });
    await controller.load(parsed);
    assert.equal(controller.getState().status, "ready");
    assert.equal(controller.step(1 / 60, 0.1).rendered, true);
    controller.dispose();
  }
});
