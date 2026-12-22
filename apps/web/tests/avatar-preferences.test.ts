import assert from "node:assert/strict";
import test from "node:test";
import {
  getAvatarModelById,
  parseReducedMotionOverride,
  resolveAvatarModelId,
  resolveReducedMotion,
} from "../src/avatarPreferences.ts";
import { USER_AVATAR_MODELS } from "../src/avatarModels.ts";

test("resolveAvatarModelId accepts registered models and falls back to the default model", () => {
  assert.equal(resolveAvatarModelId("hanaka-haru"), "hanaka-haru");
  assert.equal(resolveAvatarModelId("iruka"), "iruka");
  assert.equal(resolveAvatarModelId("baek-sundeok"), "baek-sundeok");
  assert.equal(resolveAvatarModelId("unknown-model"), USER_AVATAR_MODELS[0].id);
  assert.equal(resolveAvatarModelId(null), USER_AVATAR_MODELS[0].id);
  assert.equal(resolveAvatarModelId(undefined), USER_AVATAR_MODELS[0].id);
});

test("getAvatarModelById returns matching model metadata including attribution and license", () => {
  const iruka = getAvatarModelById("iruka");
  assert.equal(iruka.id, "iruka");
  assert.equal(iruka.name, "iRUKA(이루카)");
  assert.equal(iruka.attribution, "fregmented");
  assert.equal(iruka.license, "CC-BY-NC-ND-4.0");

  const baekSundeok = getAvatarModelById("baek-sundeok");
  assert.equal(baekSundeok.id, "baek-sundeok");
  assert.equal(baekSundeok.name, "백순덕");
  assert.equal(baekSundeok.attribution, "fregmented");
  assert.equal(baekSundeok.license, "CC-BY-NC-ND-4.0");

  const fallback = getAvatarModelById("missing");
  assert.equal(fallback.id, USER_AVATAR_MODELS[0].id);
});

test("reduced motion override takes precedence over system preference when explicitly set", () => {
  assert.equal(parseReducedMotionOverride("true"), true);
  assert.equal(parseReducedMotionOverride("false"), false);
  assert.equal(parseReducedMotionOverride("invalid"), null);
  assert.equal(parseReducedMotionOverride(null), null);

  assert.equal(resolveReducedMotion(null, false), false);
  assert.equal(resolveReducedMotion(null, true), true);
  assert.equal(resolveReducedMotion(true, false), true);
  assert.equal(resolveReducedMotion(false, true), false);
});
