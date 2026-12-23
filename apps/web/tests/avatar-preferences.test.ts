import assert from "node:assert/strict";
import test from "node:test";
import {
  getAvatarModelById,
  parseReducedMotionOverride,
  resolveAvatarModelId,
  resolveCharacterAvatarModel,
  resolveReducedMotion,
} from "../src/avatarPreferences.ts";
import { USER_AVATAR_MODELS } from "../src/avatarModels.ts";
import type { CharacterBundle } from "../src/characters.ts";

function bundle(overrides: { modelId: string; rigPath?: string; name?: string }): CharacterBundle {
  const id = "11111111-1111-4111-8111-111111111111";
  return {
    id,
    name: overrides.name ?? "테스트 캐릭터",
    version: 1,
    persona_id: "22222222-2222-4222-8222-222222222222",
    live2d: {
      character_id: id,
      model_id: overrides.modelId,
      rig_path: overrides.rigPath ?? `/models/${overrides.modelId}/rig.json`,
    },
    personality: { character_id: id, core_version: 1, tone: "kind" },
    voice: { character_id: id, provider_id: null, voice: null, style: null },
  };
}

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

test("resolveCharacterAvatarModel keeps bundled metadata and applies the character rig_path", () => {
  for (const bundled of USER_AVATAR_MODELS) {
    const customRig = `/models/${bundled.id}/rig.json`;
    const resolved = resolveCharacterAvatarModel(
      bundle({ modelId: bundled.id, rigPath: customRig, name: "무시될 이름" }),
    );
    assert.equal(resolved.id, bundled.id);
    assert.equal(resolved.name, bundled.name);
    assert.equal(resolved.rigUrl, customRig);
    assert.equal(resolved.license, bundled.license);
    assert.equal(resolved.attribution, bundled.attribution);
    assert.equal(resolved.avatarUrl, bundled.avatarUrl);
    assert.deepEqual(resolved.renderConfig, bundled.renderConfig);
  }

  const movedRig = resolveCharacterAvatarModel(
    bundle({ modelId: "iruka", rigPath: "/models/iruka-custom/rig.json" }),
  );
  assert.equal(movedRig.id, "iruka");
  assert.equal(movedRig.rigUrl, "/models/iruka-custom/rig.json");
  assert.equal(movedRig.attribution, "fregmented");
});

test("resolveCharacterAvatarModel supports non-bundled character packs without hanaka-haru fallback", () => {
  const resolved = resolveCharacterAvatarModel(
    bundle({
      modelId: "custom-pack-01",
      rigPath: "/models/custom-pack-01/rig.json",
      name: "커스텀 캐릭터",
    }),
  );
  assert.equal(resolved.id, "custom-pack-01");
  assert.equal(resolved.name, "커스텀 캐릭터");
  assert.equal(resolved.rigUrl, "/models/custom-pack-01/rig.json");
  assert.equal(resolved.origin, "user-provided");
  assert.equal(resolved.license, "user-configured");
  assert.equal(resolved.attribution, "user-configured");
  assert.notEqual(resolved.id, USER_AVATAR_MODELS[0].id);
  assert.equal(resolved.avatarUrl, undefined);
  assert.equal(resolved.renderConfig, undefined);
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
