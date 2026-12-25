import assert from "node:assert/strict";
import test from "node:test";
import {
  CANONICAL_EMOTION_LABELS,
  DISABLED_VOCALIZATIONS,
  EVIDENCE_STATUSES,
  INTENT_LABELS,
  PREVIEW_CHUNK_BYTES,
  REQUIRED_FEATURES,
  REQUIRED_FEATURE_LABELS,
  SITUATION_LABELS,
  VOCALIZATION_LABELS,
  attemptStatusLabel,
  bindingRoleLabel,
  combinationStatusLabel,
  evidenceLabel,
  lossOutcomeLabel,
  resolutionOutcomeLabel,
  speechProfileUpdate,
  splitPcmChunks,
} from "../src/characterSpeech.ts";
import type {
  CharacterSpeechProfile,
  ResolutionResult,
  SpeechBinding,
} from "../src/characterSpeech.ts";

function sampleBinding(): SpeechBinding {
  return {
    role: "fallback",
    provider_id: "provider-1",
    model_id: "tts-model",
    voice: "voice-a",
    language: "ko-KR",
    region: "ap-northeast-2",
    configuration_version: 3,
  };
}

function sampleProfile(): CharacterSpeechProfile {
  return {
    schema_version: "1.0",
    character_id: "character-a",
    speech_config_id: "pda.default.speech",
    voice_profile_id: "pda.default.voice",
    version: 3,
    expression: {
      expressiveness: 0.65,
      warmth: 0.85,
      playfulness: 0.4,
      assertiveness: 0.35,
      formality: 0.7,
      emotional_restraint: 0.45,
    },
    baseline: {
      language: "ko-KR",
      speaking_rate: 0.95,
      pitch_offset_semitones: 0,
      pitch_variation: 0.35,
      volume_gain_db: 0,
      breathiness: 0.2,
    },
    habits: {
      nonverbal_hesitation: 0.15,
      laughter: 0.25,
      sigh: 0.1,
      dramatic_pauses: 0.2,
    },
    expression_policy: {
      max_intensity: 0.85,
      transition_smoothing: 0.65,
      preserve_voice_identity: true,
    },
    emotion_overrides: {
      joy: { intensity_multiplier: 0.85, speaking_rate_multiplier: 1.08 },
    },
    disabled_vocalizations: ["sigh"],
    dsp_allowed: true,
    required_features: ["language", "emotion"],
    fallback_bindings: [sampleBinding()],
    updated_at: "2026-12-25T00:00:00Z",
  };
}

function resolution(
  overrides: Partial<ResolutionResult>,
): ResolutionResult {
  return {
    mapping_version: 1,
    profile_version: 3,
    character_id: "character-a",
    version_mismatch: false,
    selected_index: null,
    selected: null,
    compilation: null,
    text_fallback: false,
    text_fallback_reason: null,
    bindings: [],
    warnings: [],
    ...overrides,
  };
}

test("splitPcmChunks splits PCM into even-byte chunks and recombines losslessly", () => {
  const original = Buffer.alloc(10000);
  for (let index = 0; index < original.length; index += 1) {
    original[index] = index % 251;
  }
  const chunks = splitPcmChunks(original.toString("base64"));
  assert.equal(chunks.length, 2);
  const first = Buffer.from(chunks[0] ?? "", "base64");
  const second = Buffer.from(chunks[1] ?? "", "base64");
  assert.equal(first.length, 8192);
  assert.equal(second.length, 1808);
  for (const chunk of chunks) {
    const bytes = Buffer.from(chunk, "base64");
    assert.ok(bytes.length % 2 === 0);
    assert.ok(bytes.length <= PREVIEW_CHUNK_BYTES);
  }
  assert.deepEqual(Buffer.concat([first, second]), original);
});

test("splitPcmChunks rejects empty, malformed, and odd-byte PCM input", () => {
  assert.deepEqual(splitPcmChunks(""), []);
  assert.deepEqual(splitPcmChunks("!!!"), []);
  assert.deepEqual(splitPcmChunks("A"), []);
  assert.deepEqual(splitPcmChunks("AQID"), []);
  assert.deepEqual(splitPcmChunks(Buffer.from([1, 2, 3]).toString("base64")), []);
});

test("splitPcmChunks honors custom even chunk sizes", () => {
  const original = Buffer.alloc(10, 7);
  const chunks = splitPcmChunks(original.toString("base64"), 5);
  assert.deepEqual(
    chunks.map((chunk) => Buffer.from(chunk, "base64").length),
    [4, 4, 2],
  );
  assert.deepEqual(
    Buffer.concat(chunks.map((chunk) => Buffer.from(chunk, "base64"))),
    original,
  );
  assert.deepEqual(splitPcmChunks(original.toString("base64"), 1), []);
});

test("speechProfileUpdate maps version to expected_version and drops server-only fields", () => {
  const profile = sampleProfile();
  const update = speechProfileUpdate(profile);
  assert.equal(update.expected_version, 3);
  assert.deepEqual(update.expression, profile.expression);
  assert.deepEqual(update.baseline, profile.baseline);
  assert.deepEqual(update.habits, profile.habits);
  assert.deepEqual(update.expression_policy, profile.expression_policy);
  assert.deepEqual(update.emotion_overrides, profile.emotion_overrides);
  assert.deepEqual(update.disabled_vocalizations, profile.disabled_vocalizations);
  assert.equal(update.dsp_allowed, true);
  assert.deepEqual(update.required_features, ["language", "emotion"]);
  assert.deepEqual(update.fallback_bindings, [
    {
      provider_id: "provider-1",
      model_id: "tts-model",
      voice: "voice-a",
      language: "ko-KR",
      region: "ap-northeast-2",
    },
  ]);
  assert.deepEqual(Object.keys(update).sort(), [
    "baseline",
    "disabled_vocalizations",
    "dsp_allowed",
    "emotion_overrides",
    "expected_version",
    "expression",
    "expression_policy",
    "fallback_bindings",
    "habits",
    "required_features",
  ]);
  assert.equal("version" in update, false);
  assert.equal("character_id" in update, false);
  assert.equal("schema_version" in update, false);
  assert.equal("updated_at" in update, false);
});

test("speechProfileUpdate copies arrays and strips binding role/configuration_version", () => {
  const profile = sampleProfile();
  const update = speechProfileUpdate(profile);
  assert.notEqual(update.fallback_bindings, profile.fallback_bindings);
  assert.notEqual(update.required_features, profile.required_features);
  assert.notEqual(
    update.fallback_bindings[0],
    profile.fallback_bindings[0],
  );
  assert.equal("role" in (update.fallback_bindings[0] ?? {}), false);
  assert.equal(
    "configuration_version" in (update.fallback_bindings[0] ?? {}),
    false,
  );
  update.required_features.push("pitch");
  update.fallback_bindings[0] = {
    ...update.fallback_bindings[0],
    voice: "changed",
  };
  assert.deepEqual(profile.required_features, ["language", "emotion"]);
  assert.equal(profile.fallback_bindings[0]?.voice, "voice-a");
});

test("evidence and required feature constants mirror the backend contract", () => {
  assert.deepEqual(EVIDENCE_STATUSES, [
    "documented",
    "measured",
    "unverified",
  ]);
  assert.deepEqual(REQUIRED_FEATURES, [
    "language",
    "rate",
    "pitch",
    "volume",
    "breathiness",
    "pause",
    "vocalization",
    "emotion",
    "emotion_intensity",
    "style",
    "segment_emotion",
  ]);
  assert.deepEqual(
    Object.keys(REQUIRED_FEATURE_LABELS),
    [...REQUIRED_FEATURES],
  );
  for (const feature of REQUIRED_FEATURES) {
    assert.ok(REQUIRED_FEATURE_LABELS[feature].length > 0);
  }
});

test("resolutionOutcomeLabel distinguishes version mismatch, text fallback, and selection", () => {
  assert.equal(
    resolutionOutcomeLabel(
      resolution({
        version_mismatch: true,
        text_fallback: true,
        text_fallback_reason: "profile_version_mismatch",
      }),
    ),
    "프로필 버전 불일치 · 텍스트 대체",
  );
  assert.equal(
    resolutionOutcomeLabel(
      resolution({ text_fallback: true, text_fallback_reason: "no_bindings" }),
    ),
    "텍스트 대체",
  );
  assert.equal(
    resolutionOutcomeLabel(
      resolution({ selected_index: 0, selected: sampleBinding() }),
    ),
    "선택된 바인딩 사용",
  );
});

test("evidence, role, attempt, and combination labels use the Korean contract", () => {
  assert.equal(evidenceLabel("documented"), "문서 근거");
  assert.equal(evidenceLabel("measured"), "실측");
  assert.equal(evidenceLabel("unverified"), "미확인");

  assert.equal(bindingRoleLabel("primary"), "주 바인딩");
  assert.equal(bindingRoleLabel("fallback"), "대체 바인딩");

  assert.equal(attemptStatusLabel("eligible"), "사용 가능");
  assert.equal(attemptStatusLabel("failed"), "시도 실패");
  assert.equal(attemptStatusLabel("ineligible"), "제외");

  assert.equal(combinationStatusLabel("native"), "지원");
  assert.equal(combinationStatusLabel("approximate"), "근사");
  assert.equal(combinationStatusLabel("emulated"), "에뮬레이션");
  assert.equal(combinationStatusLabel("unsupported"), "미지원");
  assert.equal(combinationStatusLabel("unknown"), "미확인");
  assert.notEqual(combinationStatusLabel("unknown"), "지원");

  assert.equal(combinationStatusLabel("matched"), "일치");
  assert.equal(combinationStatusLabel("mismatch"), "불일치");
  assert.equal(combinationStatusLabel("unavailable"), "사용 불가");
});

test("lossOutcomeLabel maps feature outcomes to Korean labels", () => {
  assert.equal(lossOutcomeLabel("applied"), "적용");
  assert.equal(lossOutcomeLabel("approximate"), "근사");
  assert.equal(lossOutcomeLabel("omitted"), "생략");
});

test("disabled vocalization contract uses sigh and never sighing", () => {
  const events = DISABLED_VOCALIZATIONS as readonly string[];
  assert.equal(DISABLED_VOCALIZATIONS.length, 5);
  assert.equal(events.includes("sigh"), true);
  assert.equal(events.includes("sighing"), false);
  assert.equal("sigh" in VOCALIZATION_LABELS, true);
  assert.equal("sighing" in VOCALIZATION_LABELS, false);
});

test("speech labels and preview chunk size match the backend contract", () => {
  assert.equal(PREVIEW_CHUNK_BYTES, 8192);
  assert.equal(Object.keys(CANONICAL_EMOTION_LABELS).length, 20);
  assert.equal(Object.keys(INTENT_LABELS).length, 10);
  assert.equal(Object.keys(SITUATION_LABELS).length, 4);
});
