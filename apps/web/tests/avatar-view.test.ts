import assert from "node:assert/strict";
import test from "node:test";
import { PORTRAIT_STAGE_VIEWPORT, resolveAvatarViewport } from "../src/avatarView.ts";

test("resolveAvatarViewport zooms tall desktop/fold stages", () => {
  assert.deepEqual(resolveAvatarViewport(344, 538), PORTRAIT_STAGE_VIEWPORT);
  assert.deepEqual(resolveAvatarViewport(280, 700), { zoom: 1.4, panY: 0.04 });
});

test("resolveAvatarViewport leaves landscape and square stages on vendor defaults", () => {
  assert.equal(resolveAvatarViewport(390, 272), undefined);
  assert.equal(resolveAvatarViewport(344, 344), undefined);
  assert.equal(resolveAvatarViewport(0, 500), undefined);
});
