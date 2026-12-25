import assert from "node:assert/strict";
import test from "node:test";
import { createDefaultRenderOptions } from "banana-live2d-player";
import { mergeRenderOptions } from "../src/framing.ts";

test("mergeRenderOptions applies viewport framing and timeSec without mutating base options", () => {
  const base = createDefaultRenderOptions();
  const merged = mergeRenderOptions(base, { zoom: 1.4, panX: 0.02, panY: 0.04 }, 2);
  assert.equal(merged.zoom, 1.4);
  assert.equal(merged.panX, 0.02);
  assert.equal(merged.panY, 0.04);
  assert.equal(merged.timeSec, 2);
  assert.equal(base.zoom, 1);
  assert.equal(base.panX, 0);
  assert.equal(base.panY, -0.04);
  assert.equal(base.timeSec, undefined);
});

test("mergeRenderOptions keeps vendor defaults when viewport is absent", () => {
  const base = createDefaultRenderOptions();
  const merged = mergeRenderOptions(base);
  assert.deepEqual(merged, base);
});
