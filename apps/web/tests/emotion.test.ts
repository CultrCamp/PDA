import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_EMOTION_SNAPSHOT,
  DEFAULT_EXPRESSION_INTENSITY,
  DEFAULT_EXPRESSION_PLAN,
  effectiveExpressionIntensity,
  idleMotionFromPlan,
  mergeEmotionSnapshot,
  parseExpressionIntensity,
  reduceExpressionPlan,
} from "../src/emotion.ts";
import type { EmotionSnapshot } from "../src/emotion.ts";
import { publishLipSync, rmsToLipSyncOpen, sampleRms, subscribeLipSync } from "../src/lipSync.ts";
import { VoicePlayer } from "../src/voicePlayer.ts";

test("parseExpressionIntensity clamps valid values and falls back for invalid input", () => {
  assert.equal(parseExpressionIntensity(0.4), 0.4);
  assert.equal(parseExpressionIntensity(2), 1);
  assert.equal(parseExpressionIntensity(-1), 0);
  assert.equal(parseExpressionIntensity("high"), DEFAULT_EXPRESSION_INTENSITY);
  assert.equal(parseExpressionIntensity(Number.NaN), DEFAULT_EXPRESSION_INTENSITY);
  assert.equal(parseExpressionIntensity(null, 0.5), 0.5);
});

test("effectiveExpressionIntensity scales the validated plan by the user setting", () => {
  const plan = { ...DEFAULT_EXPRESSION_PLAN, expression: "happy", intensity: 0.5 };
  assert.equal(effectiveExpressionIntensity(plan, 0.6), 0.3);
  assert.equal(effectiveExpressionIntensity(plan, 0), 0);
  assert.equal(effectiveExpressionIntensity(plan, 2), 0.5);
});

test("reduceExpressionPlan lowers expression when voice or motion capability is missing", () => {
  const plan = {
    expression: "happy",
    intensity: 0.8,
    motion: "speaking" as const,
    gaze: { x: 0.4, y: -0.2 },
    idle: "attentive" as const,
    voice_style: "happy",
  };
  const full = reduceExpressionPlan(plan, { voiceAvailable: true, motionAvailable: true });
  assert.deepEqual(full, plan);

  const noVoice = reduceExpressionPlan(plan, { voiceAvailable: false, motionAvailable: true });
  assert.equal(noVoice.voice_style, "normal");
  assert.equal(noVoice.intensity, 0.64);
  assert.equal(noVoice.motion, "speaking");

  const noMotion = reduceExpressionPlan(plan, { voiceAvailable: true, motionAvailable: false });
  assert.equal(noMotion.motion, "idle");
  assert.deepEqual(noMotion.gaze, { x: 0, y: 0 });
  assert.equal(noMotion.idle, "calm");
  assert.equal(noMotion.intensity, 0.56);

  const neither = reduceExpressionPlan(plan, { voiceAvailable: false, motionAvailable: false });
  assert.equal(neither.voice_style, "normal");
  assert.equal(neither.motion, "idle");
  assert.equal(neither.intensity, 0.448);
});

test("idleMotionFromPlan maps attentive idle to listening and keeps active motion idle", () => {
  assert.equal(
    idleMotionFromPlan({ ...DEFAULT_EXPRESSION_PLAN, idle: "attentive" }),
    "listening",
  );
  assert.equal(
    idleMotionFromPlan({ ...DEFAULT_EXPRESSION_PLAN, motion: "thinking" }),
    "thinking",
  );
  assert.equal(idleMotionFromPlan(DEFAULT_EXPRESSION_PLAN), "idle");
});

test("mergeEmotionSnapshot returns previous unchanged for null or non-object payloads", () => {
  const previous: EmotionSnapshot = {
    ...DEFAULT_EMOTION_SNAPSHOT,
    persona_id: "p1",
    version: 3,
  };
  assert.equal(mergeEmotionSnapshot(null, null), null);
  assert.equal(mergeEmotionSnapshot(null, undefined), null);
  assert.equal(mergeEmotionSnapshot(previous, null), previous);
  assert.equal(mergeEmotionSnapshot(previous, undefined), previous);
  assert.equal(mergeEmotionSnapshot(previous, "bad" as unknown as Partial<EmotionSnapshot>), previous);
});

test("mergeEmotionSnapshot merges nested partial updates without mutating previous", () => {
  const previous: EmotionSnapshot = {
    ...DEFAULT_EMOTION_SNAPSHOT,
    persona_id: "p1",
    emotion: { valence: 0.1, arousal: 0.4, dominance: 0.5, energy: 0.6 },
    relationship: { affection: 0.4, familiarity: 0.25 },
    expression: { ...DEFAULT_EXPRESSION_PLAN, expression: "neutral", intensity: 0.2 },
    version: 3,
    updated_at: "2026-12-26T00:00:00Z",
  };
  const merged = mergeEmotionSnapshot(previous, {
    persona_id: "p1",
    emotion: { valence: 0.7, arousal: 0.4, dominance: 0.5, energy: 0.6 },
    expression: { ...previous.expression, expression: "happy", intensity: 0.8 },
    version: 4,
    updated_at: "2026-12-26T00:01:00Z",
  });
  assert.ok(merged);
  assert.notEqual(merged, previous);
  assert.equal(merged.version, 4);
  assert.equal(merged.emotion.valence, 0.7);
  assert.equal(merged.relationship.familiarity, 0.25);
  assert.equal(merged.expression.expression, "happy");
  assert.equal(merged.expression.intensity, 0.8);
  // Previous object is untouched.
  assert.equal(previous.version, 3);
  assert.equal(previous.emotion.valence, 0.1);
  assert.equal(previous.expression.expression, "neutral");
});

test("mergeEmotionSnapshot ignores stale versions and unwraps snapshot payloads", () => {
  const previous: EmotionSnapshot = {
    ...DEFAULT_EMOTION_SNAPSHOT,
    version: 5,
    expression: { ...DEFAULT_EXPRESSION_PLAN, expression: "calm" },
  };
  const stale = mergeEmotionSnapshot(previous, { version: 4, expression: { ...DEFAULT_EXPRESSION_PLAN, expression: "angry" } });
  assert.equal(stale, previous);

  const wrapped = mergeEmotionSnapshot(previous, {
    snapshot: {
      version: 6,
      expression: { ...DEFAULT_EXPRESSION_PLAN, expression: "happy", intensity: 0.9 },
      expression_intensity: 0.4,
    },
  });
  assert.ok(wrapped);
  assert.equal(wrapped.version, 6);
  assert.equal(wrapped.expression.expression, "happy");
  assert.equal(wrapped.expression_intensity, 0.4);

  const fromNull = mergeEmotionSnapshot(null, {
    snapshot: {
      version: 2,
      persona_id: "p2",
      expression: { ...DEFAULT_EXPRESSION_PLAN, expression: "sad" },
    },
  });
  assert.ok(fromNull);
  assert.equal(fromNull.persona_id, "p2");
  assert.equal(fromNull.expression.expression, "sad");
  assert.equal(fromNull.emotion.arousal, DEFAULT_EMOTION_SNAPSHOT.emotion.arousal);
});

test("mergeEmotionSnapshot prioritizes the intensity argument and clamps values", () => {
  const previous: EmotionSnapshot = {
    ...DEFAULT_EMOTION_SNAPSHOT,
    version: 1,
    expression_intensity: 0.7,
  };
  const overridden = mergeEmotionSnapshot(previous, { version: 2, expression_intensity: 0.2 }, 0.35);
  assert.ok(overridden);
  assert.equal(overridden.expression_intensity, 0.35);

  const clampedHigh = mergeEmotionSnapshot(previous, { version: 3 }, 5);
  assert.equal(clampedHigh?.expression_intensity, 1);

  const clampedLow = mergeEmotionSnapshot(previous, { version: 4 }, -2);
  assert.equal(clampedLow?.expression_intensity, 0);

  const fallback = mergeEmotionSnapshot(previous, { version: 5, expression_intensity: 2 });
  assert.equal(fallback?.expression_intensity, 1);
});

test("lip sync RMS mapping and subscriber bus handle values and null release", () => {
  assert.equal(sampleRms([0, 0, 0]), 0);
  assert.equal(sampleRms([0.5, -0.5, 0.5, -0.5]), 0.5);
  assert.equal(sampleRms([]), 0);
  assert.equal(rmsToLipSyncOpen(0), 0);
  assert.equal(rmsToLipSyncOpen(Number.NaN), 0);
  assert.ok(rmsToLipSyncOpen(0.5) > 0.9);
  assert.equal(rmsToLipSyncOpen(10), 1);

  const received: Array<unknown> = [];
  const unsubscribe = subscribeLipSync((input) => received.push(input));
  publishLipSync({ open: 0.4, form: 0.25, funnel: 0, pucker: 0 });
  publishLipSync(null);
  unsubscribe();
  publishLipSync({ open: 1 });
  assert.deepEqual(received, [
    { open: 0.4, form: 0.25, funnel: 0, pucker: 0 },
    null,
  ]);
});

class FakeSource {
  buffer: unknown = null;
  onended: (() => void) | null = null;
  connected: unknown = null;
  startedAt: number | null = null;
  connect(destination: unknown) {
    this.connected = destination;
    return destination;
  }
  start(at: number) {
    this.startedAt = at;
  }
  stop() {}
}

class FakeAnalyser {
  fftSize = 0;
  smoothingTimeConstant = 0;
  connected: unknown = null;
  connect(destination: unknown) {
    this.connected = destination;
  }
  getFloatTimeDomainData(samples: Float32Array) {
    for (let index = 0; index < samples.length; index += 1) {
      samples[index] = index % 2 === 0 ? 0.5 : -0.5;
    }
  }
}

class FakeLipSyncContext {
  state: AudioContextState = "running";
  currentTime = 0;
  destination = { name: "destination" };
  analyser = new FakeAnalyser();
  createAnalyser() {
    return this.analyser;
  }
  async resume() {}
  createBuffer(_channels: number, length: number, sampleRate: number) {
    const data = new Float32Array(length);
    return { duration: length / sampleRate, getChannelData: () => data };
  }
  createBufferSource() {
    return new FakeSource();
  }
}

test("VoicePlayer drives lip sync from WebAudio analysis and releases on stop", () => {
  const context = new FakeLipSyncContext();
  const received: Array<unknown> = [];
  const unsubscribe = subscribeLipSync((input) => received.push(input));
  try {
    const player = new VoicePlayer(() => {}, context as unknown as AudioContext);
    player.prepare();
    assert.equal(context.analyser.connected, context.destination);
    player.play(Buffer.from([1, 0, 2, 0]).toString("base64"));
    (player as unknown as { sampleLipSync: () => void }).sampleLipSync();
    const active = received.at(-1) as { open: number } | null;
    assert.ok(active !== null && active.open > 0);
    player.stop("음성 재생 중지됨");
    assert.equal(received.at(-1), null);
  } finally {
    unsubscribe();
  }
});
