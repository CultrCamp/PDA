import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { VoicePlayer } from "../src/voicePlayer.ts";
import type { ScheduledChunk, VoiceChunkMeta } from "../src/voicePlayer.ts";
import { parseSpeechPlan, speechChunkMeta } from "../src/speechPlan.ts";
import { publishSpeechCue, subscribeSpeechCue } from "../src/speechSync.ts";
import type { SpeechDirectionCue } from "../src/speechSync.ts";
import { SpeechPerformance } from "../src/speechPerformance.ts";
import {
  RealtimeEventTracker,
  chatEventFinalizesSpeech,
  connectRealtimeStream,
  parseRealtimeEvent,
  streamErrorFinalizesSpeech,
} from "../src/realtime.ts";
import { VoiceSession } from "../src/voice.ts";

class FakeBufferSource {
  buffer: unknown = null;
  onended: (() => void) | null = null;
  connected: unknown = null;
  startedAt: number | null = null;
  stopped = false;
  ended = false;
  connect(destination: unknown) {
    this.connected = destination;
    return destination;
  }
  start(at: number) {
    this.startedAt = at;
  }
  stop() {
    this.stopped = true;
  }
}

class FakeAudioContext {
  state: AudioContextState = "running";
  currentTime = 0;
  destination = { name: "destination" };
  sources: FakeBufferSource[] = [];
  async resume() {
    this.state = "running";
  }
  createBuffer(_channels: number, length: number, sampleRate: number) {
    const data = new Float32Array(length);
    return {
      duration: length / sampleRate,
      length,
      sampleRate,
      getChannelData: () => data,
    };
  }
  createBufferSource() {
    const source = new FakeBufferSource();
    this.sources.push(source);
    return source;
  }
}

function pcmChunk(samples: number, value: number): string {
  const bytes = Buffer.alloc(samples * 2);
  for (let index = 0; index < samples; index += 1) {
    bytes.writeInt16LE(value, index * 2);
  }
  return bytes.toString("base64");
}

function setupPlayer() {
  const context = new FakeAudioContext();
  const statuses: string[] = [];
  const scheduled: ScheduledChunk[] = [];
  const player = new VoicePlayer(
    status => statuses.push(status),
    context as unknown as AudioContext,
    info => scheduled.push(info),
  );
  player.prepare();
  return { player, context, statuses, scheduled };
}

function advance(context: FakeAudioContext, time: number): void {
  context.currentTime = time;
  const count = context.sources.length;
  for (let index = 0; index < count; index += 1) {
    const source = context.sources[index];
    if (!source || source.startedAt === null || source.stopped || source.ended) continue;
    const buffer = source.buffer as { duration?: number } | null;
    const end = source.startedAt + (buffer?.duration ?? 0);
    if (end <= time) {
      source.ended = true;
      source.onended?.();
    }
  }
}

function assertClose(actual: number, expected: number) {
  assert.ok(Math.abs(actual - expected) <= 1e-9, `expected ${actual} to be ${expected}`);
}

test("VoicePlayer reports scheduled chunks with metadata and playback clock bounds", () => {
  const { player, context, scheduled } = setupPlayer();
  assert.equal(player.currentTime, 0);
  assert.equal(player.scheduledEnd, 0);
  const meta: VoiceChunkMeta = {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-1",
    segmentIndex: 0,
    timingSource: "native",
  };
  player.play(pcmChunk(120, 1), 24000, meta);
  assert.equal(scheduled.length, 1);
  const first = scheduled[0]!;
  assert.deepEqual(first.meta, meta);
  assert.equal(first.sampleRate, 24000);
  assert.equal(first.startAt, 0);
  assertClose(first.endAt, 120 / 24000);
  assertClose(player.scheduledEnd, 120 / 24000);

  context.currentTime = 0.002;
  assert.equal(player.currentTime, 0.002);
  player.play(pcmChunk(240, 2), 32000, { ...meta, segmentId: "seg-2", segmentIndex: 1, timingSource: "estimated" });
  assert.equal(scheduled.length, 2);
  const second = scheduled[1]!;
  assert.equal(second.sampleRate, 32000);
  assertClose(second.startAt, 120 / 24000);
  assertClose(second.endAt, 120 / 24000 + 240 / 32000);
  assert.equal(second.meta?.segmentId, "seg-2");
  assert.equal(second.meta?.timingSource, "estimated");
});

test("VoicePlayer reports held chunks only when they are actually scheduled", () => {
  const { player, context, scheduled } = setupPlayer();
  const maxChunkSamples = 16384;
  const total = 45;
  for (let index = 0; index < total; index += 1) {
    player.play(pcmChunk(maxChunkSamples, index + 1), 24000, {
      generationId: "gen-1",
      utteranceId: "utt-1",
      segmentId: `seg-${index}`,
      segmentIndex: index,
      timingSource: "estimated",
    });
  }
  const initiallyScheduled = context.sources.length;
  assert.ok(initiallyScheduled < total);
  assert.equal(scheduled.length, initiallyScheduled);
  const fullDuration = maxChunkSamples / 24000;
  assertClose(scheduled[initiallyScheduled - 1]!.endAt, initiallyScheduled * fullDuration);

  advance(context, 10);
  assert.equal(context.sources.length, total);
  assert.equal(scheduled.length, total);
  for (let index = initiallyScheduled; index < total; index += 1) {
    const info = scheduled[index]!;
    assert.equal(info.meta?.segmentId, `seg-${index}`);
    assert.equal(info.meta?.segmentIndex, index);
    assertClose(info.startAt, index * fullDuration);
    assertClose(info.endAt, (index + 1) * fullDuration);
  }
});

test("VoicePlayer stop, begin, and reset prevent late schedule callbacks from stale sources", () => {
  const { player, context, scheduled } = setupPlayer();
  const chunk = pcmChunk(16384, 1);
  for (let index = 0; index < 45; index += 1) {
    player.play(chunk, 24000, { generationId: "gen-old", segmentId: `seg-${index}` });
  }
  const initiallyScheduled = context.sources.length;
  const staleHandlers = context.sources.map(source => source.onended);
  const scheduledBeforeStop = scheduled.length;
  player.stop("음성 재생 중지됨");
  assert.equal(scheduled.length, scheduledBeforeStop);
  assert.ok(context.sources.every(source => source.stopped));
  assert.ok(context.sources.every(source => source.onended === null));
  for (const handler of staleHandlers) handler?.();
  assert.equal(scheduled.length, scheduledBeforeStop);
  assert.equal(context.sources.length, initiallyScheduled);

  player.begin();
  player.play(chunk, 24000, { generationId: "gen-new", segmentId: "seg-new" });
  assert.equal(scheduled.length, scheduledBeforeStop + 1);
  assert.equal(scheduled.at(-1)?.meta?.generationId, "gen-new");
  const sourcesBeforeReset = context.sources.length;
  for (let index = 0; index < 45; index += 1) {
    player.play(chunk, 24000, { generationId: "gen-new", segmentId: `held-${index}` });
  }
  const scheduledBeforeReset = scheduled.length;
  assert.ok(context.sources.length > sourcesBeforeReset);
  player.reset();
  assert.equal(scheduled.length, scheduledBeforeReset);
  assert.ok(context.sources.every(source => source.onended === null));
  player.play(chunk, 24000, { generationId: "gen-reset", segmentId: "seg-reset" });
  assert.equal(scheduled.at(-1)?.meta?.generationId, "gen-reset");
});

function planPayload(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    character_id: "char-1",
    character_version: 1,
    speech_config_id: "cfg-1",
    profile_version: 1,
    mapping_version: 2,
    voice_profile_id: "voice-profile-1",
    generation_id: "gen-1",
    utterance_id: "utt-1",
    segment_id: "seg-1",
    segment_index: 0,
    plan: {
      expression: "happy",
      motion: "speaking",
      intensity: 0.8,
      emotion: "joy",
      duration_ms: 1200,
    },
    loss_report: { features: { style: "approximate", pitch: "omitted" }, warnings: ["style_approx"] },
    timing_source: "native",
    audio: { encoding: "pcm_s16le", format: "pcm_s16le", sample_rate: 24000, channels: 1 },
    ...overrides,
  };
}

function chunkPayload(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    audio: "AAA=",
    format: "pcm_s16le",
    sample_rate: 24000,
    generation_id: "gen-1",
    utterance_id: "utt-1",
    segment_id: "seg-1",
    segment_index: 0,
    timing_source: "native",
    ...overrides,
  };
}

test("parseSpeechPlan validates server plan fields and falls back invalid expression/motion safely", () => {
  const valid = parseSpeechPlan(planPayload());
  assert.ok(valid);
  assert.equal(valid.character_id, "char-1");
  assert.equal(valid.character_version, 1);
  assert.equal(valid.speech_config_id, "cfg-1");
  assert.equal(valid.profile_version, 1);
  assert.equal(valid.mapping_version, 2);
  assert.equal(valid.voice_profile_id, "voice-profile-1");
  assert.equal(valid.generation_id, "gen-1");
  assert.equal(valid.utterance_id, "utt-1");
  assert.equal(valid.segment_id, "seg-1");
  assert.equal(valid.segment_index, 0);
  assert.deepEqual(valid.plan, {
    expression: "happy",
    motion: "speaking",
    intensity: 0.8,
    emotion: "joy",
    duration_ms: 1200,
  });
  assert.deepEqual(valid.loss_report, {
    features: { style: "approximate", pitch: "omitted" },
    warnings: ["style_approx"],
  });
  assert.equal(valid.timing_source, "native");
  assert.equal(valid.audio.encoding, "pcm_s16le");
  assert.equal(valid.audio.sample_rate, 24000);
  assert.equal(valid.audio.channels, 1);

  const fallback = parseSpeechPlan(planPayload({
    plan: { expression: "not-a-live2d-expression", motion: "moonwalk", intensity: 3, emotion: "joy", duration_ms: 900 },
    audio: { format: "pcm_s16le", sample_rate: 32000, channels: 1 },
  }));
  assert.ok(fallback);
  assert.equal(fallback.plan.expression, "happy");
  assert.equal(fallback.plan.motion, "idle");
  assert.equal(fallback.plan.intensity, 1);
  assert.equal(fallback.audio.encoding, "pcm_s16le");

  const unknownEmotion = parseSpeechPlan(planPayload({
    plan: { expression: "mystery", motion: "idle", intensity: -1, emotion: "unknown", duration_ms: 0 },
  }));
  assert.ok(unknownEmotion);
  assert.equal(unknownEmotion.plan.expression, "neutral");
  assert.equal(unknownEmotion.plan.emotion, "neutral");
  assert.equal(unknownEmotion.plan.intensity, 0);

  const defaultIdentity = parseSpeechPlan(planPayload({
    character_id: "pda.default",
    character_version: 0,
  }));
  assert.ok(defaultIdentity);
  assert.equal(defaultIdentity.character_id, "pda.default");
  assert.equal(defaultIdentity.character_version, 0);

  assert.equal(parseSpeechPlan(planPayload({ generation_id: "" })), null);
  assert.equal(parseSpeechPlan(planPayload({ timing_source: "realtime" })), null);
  assert.equal(parseSpeechPlan(planPayload({ audio: { encoding: "pcm_s16le", sample_rate: 0, channels: 1 } })), null);
  assert.equal(parseSpeechPlan(planPayload({ plan: null })), null);
  assert.equal(parseSpeechPlan(null), null);
});

test("speechChunkMeta extracts optional metadata from top-level or nested meta fields", () => {
  assert.deepEqual(speechChunkMeta(chunkPayload()), {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-1",
    segmentIndex: 0,
    timingSource: "native",
  });
  assert.deepEqual(speechChunkMeta({
    audio: "AAA=",
    meta: { generation_id: "gen-2", segment_id: "seg-2", segment_index: 3, timing_source: "estimated" },
  }), {
    generationId: "gen-2",
    segmentId: "seg-2",
    segmentIndex: 3,
    timingSource: "estimated",
  });
  assert.deepEqual(speechChunkMeta({
    generation_id: "gen-3",
    segment_index: -1,
    timing_source: "unknown",
  }), { generationId: "gen-3" });
  assert.equal(speechChunkMeta({ audio: "AAA=", format: "pcm_s16le", sample_rate: 24000 }), null);
});

test("speech cue bus lets only the active owner clear the published cue", () => {
  const seen: (SpeechDirectionCue | null)[] = [];
  const unsubscribe = subscribeSpeechCue(cue => seen.push(cue));
  const cue: SpeechDirectionCue = {
    owner: "text",
    generationId: "gen-1",
    segmentId: "seg-1",
    expression: "happy",
    intensity: 0.7,
    motion: "speaking",
    lossReport: null,
    timingSource: "native",
  };
  try {
    publishSpeechCue("text", cue);
    publishSpeechCue("voice", null);
    assert.equal(seen.length, 1);
    assert.equal(seen[0]?.segmentId, "seg-1");
    publishSpeechCue("voice", { ...cue, owner: "voice", segmentId: "seg-v" });
    publishSpeechCue("text", null);
    assert.equal(seen.length, 2);
    assert.equal(seen[1]?.segmentId, "seg-v");
    publishSpeechCue("voice", null);
    assert.equal(seen.length, 3);
    assert.equal(seen[2], null);
  } finally {
    unsubscribe();
  }
  publishSpeechCue("text", cue);
  assert.equal(seen.length, 3);
});

class FakePlayer {
  currentTime = 0;
  scheduledEnd = 0;
  isStopped = false;
  hasPlayed = false;
  plays: { audio: string; sampleRate: number; meta: VoiceChunkMeta | undefined }[] = [];
  stops: (string | undefined)[] = [];
  completes = 0;
  begins = 0;
  private scheduleListener: ((info: ScheduledChunk) => void) | null = null;
  begin(): void {
    this.begins += 1;
    this.isStopped = false;
    this.hasPlayed = false;
  }
  setOnSchedule(listener?: ((info: ScheduledChunk) => void) | null): void {
    this.scheduleListener = listener ?? null;
  }
  play(audio: string, sampleRate = 24000, meta?: VoiceChunkMeta): void {
    this.plays.push({ audio, sampleRate, meta });
    this.hasPlayed = true;
  }
  complete(): void {
    this.completes += 1;
  }
  stop(status?: string): boolean {
    const hadPlayback = this.hasPlayed && !this.isStopped;
    this.isStopped = true;
    this.stops.push(status);
    return hadPlayback;
  }
  emitSchedule(info: ScheduledChunk): void {
    this.scheduleListener?.(info);
  }
}

function createFrames() {
  let nextId = 1;
  const pending = new Map<number, () => void>();
  return {
    scheduleFrame: (callback: () => void) => {
      const id = nextId++;
      pending.set(id, callback);
      return id;
    },
    cancelFrame: (id: number) => {
      pending.delete(id);
    },
    flush: () => {
      const callbacks = [...pending.values()];
      pending.clear();
      for (const callback of callbacks) callback();
    },
    get pending() {
      return pending.size;
    },
  };
}

function createPerformance() {
  const player = new FakePlayer();
  const frames = createFrames();
  const published: { owner: string; cue: SpeechDirectionCue | null }[] = [];
  const statuses: string[] = [];
  const performance = new SpeechPerformance({
    player,
    owner: "text",
    onStatus: status => statuses.push(status),
    publishCue: (owner, cue) => published.push({ owner, cue }),
    scheduleFrame: frames.scheduleFrame,
    cancelFrame: frames.cancelFrame,
  });
  return { player, frames, published, statuses, performance };
}

test("SpeechPerformance publishes expression/motion on the playback clock and clears at segment end", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  const afterBegin = published.length;
  assert.equal(published.at(-1)?.cue, null);
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  assert.equal(player.plays[0]?.audio, "AAA=");
  assert.equal(player.plays[0]?.sampleRate, 24000);
  assert.deepEqual(player.plays[0]?.meta, {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-1",
    segmentIndex: 0,
    timingSource: "native",
  });

  player.currentTime = 4.5;
  player.emitSchedule({
    meta: player.plays[0]!.meta ?? null,
    startAt: 5,
    endAt: 6,
    sampleRate: 24000,
  });
  // Not started yet on the playback clock: arrival time must not publish the cue.
  assert.equal(published.length, afterBegin);
  player.currentTime = 4.99;
  frames.flush();
  assert.equal(published.length, afterBegin);

  player.currentTime = 5;
  frames.flush();
  assert.equal(published.length, afterBegin + 1);
  const cue = published[afterBegin]!.cue;
  assert.equal(published[afterBegin]!.owner, "text");
  assert.ok(cue);
  assert.equal(cue.generationId, "gen-1");
  assert.equal(cue.segmentId, "seg-1");
  assert.equal(cue.expression, "happy");
  assert.equal(cue.intensity, 0.8);
  assert.equal(cue.motion, "speaking");
  assert.deepEqual(cue.lossReport, {
    features: { style: "approximate", pitch: "omitted" },
    warnings: ["style_approx"],
  });
  assert.equal(cue.timingSource, "native");

  player.currentTime = 5.99;
  frames.flush();
  assert.equal(published.length, afterBegin + 1);
  player.currentTime = 6;
  frames.flush();
  assert.equal(published.length, afterBegin + 2);
  assert.equal(published[afterBegin + 1]?.cue, null);
  assert.equal(frames.pending, 0);
});

test("SpeechPerformance filters mismatched and ended generations and adopts the next turn generation", () => {
  const { player, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-2" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-2" }) });
  assert.equal(player.plays.length, 0);

  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  const meta = player.plays[0]!.meta ?? null;
  player.currentTime = 0;
  player.emitSchedule({ meta, startAt: 0, endAt: 1, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-1");
  performance.handleEvent({ type: "speech.completed", payload: { generation_id: "gen-1" } });
  assert.equal(player.completes, 1);
  // Late events from the completed generation are discarded.
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  // A new turn invalidates the old generation and adopts the first new event's generation.
  performance.beginTurn();
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-2" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-2" }) });
  assert.equal(player.plays.length, 2);
  assert.equal(player.plays[1]?.meta?.generationId, "gen-2");
});

test("SpeechPerformance handles stopped and failed audio without retrying and clears the cue", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  const meta = player.plays[0]!.meta ?? null;
  player.emitSchedule({ meta, startAt: 0, endAt: 10, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.segmentId, "seg-1");

  performance.handleEvent({ type: "speech.stopped", payload: { generation_id: "gen-1" } });
  assert.equal(player.stops.at(-1), "음성 재생 중지됨");
  assert.equal(published.at(-1)?.cue, null);
  assert.equal(frames.pending, 0);
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  performance.beginGeneration("gen-2");
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-2" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-2" }) });
  const meta2 = player.plays[1]!.meta ?? null;
  player.emitSchedule({ meta: meta2, startAt: 0, endAt: 10, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-2");
  performance.handleEvent({
    type: "voice.failed",
    payload: { generation_id: "gen-2", stage: "tts", code: "timeout" },
  });
  assert.match(player.stops.at(-1) ?? "", /음성 합성에 실패했습니다/);
  assert.equal(published.at(-1)?.cue, null);
  assert.equal(frames.pending, 0);
  // No automatic re-synthesis/retry: the next event must be a new generation.
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-2" }) });
  assert.equal(player.plays.length, 2);
});

test("SpeechPerformance uses voice assistant failure guidance for voice failures", () => {
  const player = new FakePlayer();
  const performance = new SpeechPerformance({
    player,
    owner: "voice",
    failureMode: "voice",
  });
  performance.beginGeneration("gen-1");
  performance.handleEvent({
    type: "voice.failed",
    payload: { generation_id: "gen-1", stage: "stt", code: "timeout" },
  });
  assert.equal(player.stops.at(-1), "음성 처리에 실패했습니다. Normal 모드에서 텍스트를 사용하세요.");
});

test("SpeechPerformance treats skipped and text_fallback completion distinctly as terminal", () => {
  const { player, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "speech.completed", payload: { generation_id: "gen-1", skipped: true } });
  assert.equal(player.completes, 0);
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 0);

  performance.beginGeneration("gen-2");
  performance.handleEvent({ type: "speech.completed", payload: { generation_id: "gen-2", text_fallback: true } });
  assert.equal(player.completes, 1);
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-2" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-2" }) });
  assert.equal(player.plays.length, 0);
});

test("SpeechPerformance stop suppresses late events and resume accepts only a new generation", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  const meta = player.plays[0]!.meta ?? null;
  player.emitSchedule({ meta, startAt: 0, endAt: 10, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-1");

  const hadPlayback = performance.stop("sfw");
  assert.equal(hadPlayback, true);
  assert.equal(player.stops.at(-1), undefined);
  assert.equal(published.at(-1)?.cue, null);
  assert.equal(frames.pending, 0);
  const lengthAfterStop = published.length;

  // Late events and schedule callbacks while suppressed must be discarded.
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  player.emitSchedule({ meta, startAt: 0, endAt: 10, sampleRate: 24000 });
  assert.equal(published.length, lengthAfterStop);

  performance.resume();
  // The generation discarded during SFW is still terminal after resuming.
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-new", segment_id: "seg-new" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-new", segment_id: "seg-new" }) });
  assert.equal(player.plays.length, 2);
  const newMeta = player.plays[1]!.meta ?? null;
  player.currentTime = 0;
  player.emitSchedule({ meta: newMeta, startAt: 0, endAt: 2, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-new");
});

test("SpeechPerformance abort ends the old generation without suppressing the next one", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-old");
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-old" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-old" }) });
  assert.equal(player.plays.length, 1);
  const oldMeta = player.plays[0]!.meta ?? null;
  player.emitSchedule({ meta: oldMeta, startAt: 0, endAt: 5, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-old");

  const hadPlayback = performance.abort("cancelled");
  assert.equal(hadPlayback, true);
  assert.equal(player.isStopped, true);
  assert.equal(published.at(-1)?.cue, null);
  assert.equal(frames.pending, 0);

  // Late chunks from the aborted generation stay discarded.
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-old" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-old" }) });
  assert.equal(player.plays.length, 1);

  // A new generation arriving without local beginTurn()/beginGeneration() plays normally.
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-new", segment_id: "seg-new" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-new", segment_id: "seg-new" }),
  });
  assert.equal(player.plays.length, 2);
  assert.equal(player.plays[1]?.meta?.generationId, "gen-new");
  assert.equal(player.isStopped, false);
  assert.ok(player.begins >= 1);
  const newMeta = player.plays[1]!.meta ?? null;
  player.currentTime = 0;
  player.emitSchedule({ meta: newMeta, startAt: 0, endAt: 1, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-new");
});

test("SpeechPerformance suppress keeps new generations blocked until resume", () => {
  const { player, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  performance.suppress("speech_disabled");
  assert.equal(player.isStopped, true);
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  assert.equal(player.plays.length, 1);

  performance.resume();
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  assert.equal(player.plays.length, 2);
  assert.equal(player.plays[1]?.meta?.generationId, "gen-2");
  assert.equal(player.isStopped, false);
});

test("SpeechPerformance keeps speech_disabled suppression across beginTurn and beginGeneration until resume", () => {
  const { player, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  performance.suppress("speech_disabled");
  performance.beginTurn();
  performance.beginGeneration("gen-2");
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  assert.equal(player.plays.length, 1, "speech_disabled suppression must survive beginTurn/beginGeneration");
  assert.equal(player.isStopped, true);

  performance.resume();
  performance.beginGeneration("gen-2");
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  assert.equal(player.plays.length, 2);
  assert.equal(player.plays[1]?.meta?.generationId, "gen-2");
  assert.equal(player.isStopped, false);
});

test("connectRealtimeStream reports transient WS drops as non-policy errors and 1008 as policy closure", () => {
  const sockets: FakeWebSocket[] = [];
  class FakeWebSocket {
    static readonly OPEN = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: { data: string }) => void) | null = null;
    onclose: ((event: { code: number }) => void) | null = null;
    onerror: (() => void) | null = null;
    readyState = 0;
    url: string;
    constructor(url: string) {
      this.url = url;
      sockets.push(this);
    }
    close() {
      this.readyState = 3;
    }
    send() {}
  }
  const globals = globalThis as Record<string, unknown>;
  const previousWebSocket = globals.WebSocket;
  const previousWindow = globals.window;
  globals.WebSocket = FakeWebSocket;
  globals.window = { location: { protocol: "https:", host: "testserver" } };
  try {
    const transientErrors: Array<{
      transport: string;
      policyClosed: boolean;
      closed?: boolean;
    }> = [];
    const handle = connectRealtimeStream({
      preference: "ws",
      getAfterSeq: () => 0,
      onOpen: () => {},
      onEvent: () => {},
      onError: (detail) => transientErrors.push(detail),
    });
    const first = sockets[0];
    assert.ok(first);
    assert.equal(first.url, "wss://testserver/api/v1/events/ws?after=0");
    first.readyState = 1;
    first.onopen?.();
    first.readyState = 3;
    first.onclose?.({ code: 1006 });
    assert.deepEqual(transientErrors.at(-1), {
      transport: "ws",
      policyClosed: false,
      closed: true,
    });
    assert.equal(streamErrorFinalizesSpeech(transientErrors.at(-1)!.policyClosed), false);
    handle.close();

    const policyErrors: Array<{
      transport: string;
      policyClosed: boolean;
      closed?: boolean;
    }> = [];
    const policyHandle = connectRealtimeStream({
      preference: "ws",
      getAfterSeq: () => 0,
      onOpen: () => {},
      onEvent: () => {},
      onError: (detail) => policyErrors.push(detail),
    });
    const second = sockets[1];
    assert.ok(second);
    second.readyState = 1;
    second.onopen?.();
    second.onclose?.({ code: 1008 });
    assert.deepEqual(policyErrors.at(-1), {
      transport: "ws",
      policyClosed: true,
      closed: true,
    });
    assert.equal(streamErrorFinalizesSpeech(policyErrors.at(-1)!.policyClosed), true);
    policyHandle.close();
  } finally {
    if (previousWebSocket === undefined) delete globals.WebSocket;
    else globals.WebSocket = previousWebSocket;
    if (previousWindow === undefined) delete globals.window;
    else globals.window = previousWindow;
  }
});

test("SpeechPerformance completeGeneration finalizes when speech.completed is missed", () => {
  const { player, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  performance.completeGeneration("gen-1");
  assert.equal(player.completes, 1);
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1, "late chunks after turn end are discarded");

  performance.beginGeneration("gen-2");
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  performance.completeGeneration();
  assert.equal(player.completes, 2);
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", segment_id: "seg-2" }),
  });
  assert.equal(player.plays.length, 2);
});

test("speech chunks arriving after chat.completed are not dropped before speech.completed", () => {
  assert.equal(chatEventFinalizesSpeech("chat.completed"), false);
  assert.equal(chatEventFinalizesSpeech("chat.cancelled"), true);
  assert.equal(chatEventFinalizesSpeech("chat.failed"), true);
  assert.equal(chatEventFinalizesSpeech("chat.delta"), false);

  const tracker = new RealtimeEventTracker();
  const { player, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  const result = tracker.apply({
    event_id: "44444444-4444-4444-8444-444444444444",
    schema_version: 1,
    occurred_at: "2026-12-26T00:00:00Z",
    trace_id: "22222222-2222-4222-8222-222222222222",
    stream_id: "33333333-3333-4333-8333-333333333333",
    seq: 1,
    type: "chat.completed",
    payload: {},
  });
  assert.equal(result.terminal, true);
  assert.equal(chatEventFinalizesSpeech("chat.completed"), false);

  // Server emits speech.chunk/speech.completed after chat.completed; the
  // speech generation must remain open until speech.completed arrives.
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  assert.equal(player.completes, 0);
  performance.handleEvent({
    type: "speech.completed",
    payload: { generation_id: "gen-1" },
  });
  assert.equal(player.completes, 1);
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
});

test("SpeechPerformance completeGeneration finalizes with no scheduled audio", () => {
  const { player, performance } = createPerformance();
  performance.beginGeneration("gen-empty");
  assert.equal(player.plays.length, 0);
  performance.completeGeneration("gen-empty");
  assert.equal(player.completes, 1);
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-empty" }),
  });
  assert.equal(player.plays.length, 0, "late chunks stay discarded after completion");
});

test("SpeechPerformance bounds pending plans and discards the oldest unused plan", () => {
  const { player, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  for (let index = 0; index < 17; index += 1) {
    performance.handleEvent({
      type: "voice.plan",
      payload: planPayload({
        segment_id: `seg-${index}`,
        segment_index: index,
        plan: { expression: "happy", motion: "speaking", intensity: 0.5, emotion: "joy", duration_ms: 100 },
      }),
    });
  }
  const lengthAfterBegin = published.length;
  const firstMeta: VoiceChunkMeta = {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-0",
    segmentIndex: 0,
    timingSource: "native",
  };
  player.emitSchedule({ meta: firstMeta, startAt: 0, endAt: 1, sampleRate: 24000 });
  assert.equal(published.length, lengthAfterBegin);
  const lastMeta: VoiceChunkMeta = {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-16",
    segmentIndex: 16,
    timingSource: "native",
  };
  player.currentTime = 0;
  player.emitSchedule({ meta: lastMeta, startAt: 0, endAt: 1, sampleRate: 24000 });
  assert.equal(published.length, lengthAfterBegin + 1);
  assert.equal(published[lengthAfterBegin]?.cue?.segmentId, "seg-16");
});

test("realtime speech events accept voice.plan and voice start includes mode only when given", () => {
  const envelope = {
    event_id: "11111111-1111-4111-8111-111111111111",
    schema_version: 1,
    occurred_at: "2026-12-26T00:00:00Z",
    trace_id: "22222222-2222-4222-8222-222222222222",
    stream_id: "33333333-3333-4333-8333-333333333333",
    seq: 1,
    type: "voice.plan",
    payload: planPayload(),
  };
  const parsed = parseRealtimeEvent(envelope);
  assert.equal(parsed?.kind, "speech");
  assert.equal(parsed?.event.type, "voice.plan");

  const frames: string[] = [];
  const voice = new VoiceSession(frame => frames.push(frame), () => {});
  voice.start();
  assert.deepEqual(JSON.parse(frames[0]!).payload, { sample_rate: 24000 });
  voice.start({ sample_rate: 24000, speech: true });
  assert.deepEqual(JSON.parse(frames[2]!).payload, { sample_rate: 24000, speech: true });
  voice.start({ sample_rate: 24000, speech: false, mode: "sfw" });
  assert.deepEqual(JSON.parse(frames[4]!).payload, {
    sample_rate: 24000,
    speech: false,
    mode: "sfw",
  });
});

test("SpeechPerformance schedules multiple segments in order on the playback clock", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({
      segment_id: "seg-1",
      segment_index: 1,
      plan: { expression: "shy", motion: "speaking", intensity: 0.4, emotion: "shyness", duration_ms: 500 },
      timing_source: "estimated",
    }),
  });
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({
      segment_id: "seg-2",
      segment_index: 2,
      plan: { expression: "amused", motion: "idle", intensity: 0.9, emotion: "amusement", duration_ms: 500 },
      timing_source: "native",
    }),
  });
  const meta1: VoiceChunkMeta = {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-1",
    segmentIndex: 1,
    timingSource: "estimated",
  };
  const meta2: VoiceChunkMeta = {
    generationId: "gen-1",
    utteranceId: "utt-1",
    segmentId: "seg-2",
    segmentIndex: 2,
    timingSource: "native",
  };
  player.emitSchedule({ meta: meta1, startAt: 1, endAt: 2, sampleRate: 24000 });
  player.emitSchedule({ meta: meta2, startAt: 2, endAt: 3, sampleRate: 24000 });
  player.currentTime = 1;
  frames.flush();
  assert.equal(published.at(-1)?.cue?.segmentId, "seg-1");
  assert.equal(published.at(-1)?.cue?.timingSource, "estimated");
  player.currentTime = 2;
  frames.flush();
  assert.equal(published.at(-1)?.cue?.segmentId, "seg-2");
  assert.equal(published.at(-1)?.cue?.timingSource, "native");
  player.currentTime = 3;
  frames.flush();
  assert.equal(published.at(-1)?.cue, null);
});

test("SpeechPerformance extends the cue across chunks of the same segment until the last chunk ends", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  const metas: VoiceChunkMeta[] = [];
  for (let index = 0; index < 4; index += 1) {
    performance.handleEvent({
      type: "speech.chunk",
      payload: chunkPayload({ segment_id: "seg-1", segment_index: 0 }),
    });
    metas.push(player.plays[index]!.meta ?? null);
  }
  assert.equal(player.plays.length, 4);

  const chunkSeconds = 0.17;
  const start = 1;
  for (let index = 0; index < metas.length; index += 1) {
    const startAt = start + index * chunkSeconds;
    player.emitSchedule({
      meta: metas[index]!,
      startAt,
      endAt: startAt + chunkSeconds,
      sampleRate: 24000,
    });
  }
  const beforeCue = published.length;
  player.currentTime = start;
  frames.flush();
  assert.equal(published.length, beforeCue + 1);
  assert.equal(published.at(-1)?.cue?.segmentId, "seg-1");

  for (const time of [1.1, 1.17, 1.2, 1.34, 1.5, 1.67]) {
    player.currentTime = time;
    frames.flush();
    assert.equal(published.length, beforeCue + 1, `cue should stay active at ${time}`);
    assert.equal(published.at(-1)?.cue?.segmentId, "seg-1");
  }
  player.currentTime = start + 4 * chunkSeconds;
  frames.flush();
  assert.equal(published.length, beforeCue + 2);
  assert.equal(published.at(-1)?.cue, null);
  assert.equal(frames.pending, 0);
});

test("SpeechPerformance discards a cancelled turn's late events and accepts the replacement turn", () => {
  const { player, frames, published, performance } = createPerformance();
  performance.beginGeneration("gen-A");
  performance.handleEvent({ type: "voice.plan", payload: planPayload({ generation_id: "gen-A" }) });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload({ generation_id: "gen-A" }) });
  assert.equal(player.plays.length, 1);
  const metaA = player.plays[0]!.meta ?? null;
  player.emitSchedule({ meta: metaA, startAt: 0, endAt: 1, sampleRate: 24000 });
  assert.equal(published.at(-1)?.cue?.generationId, "gen-A");

  // Cancel turn A (discard + one-shot abort) and start the next turn before its POST response.
  performance.discardGeneration("gen-A");
  performance.abort("cancelled");
  assert.equal(published.at(-1)?.cue, null);
  performance.beginTurn();
  player.isStopped = false;

  // Late events from cancelled turn A arrive first and must be discarded.
  const playsBeforeLateA = player.plays.length;
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-A", segment_id: "seg-A" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-A", segment_id: "seg-A" }),
  });
  assert.equal(player.plays.length, playsBeforeLateA);

  // Turn B begins once its turn id is known; A's late events stay discarded.
  performance.beginGeneration("gen-B");
  const afterB = published.length;
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-A", segment_id: "seg-A" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-A", segment_id: "seg-A" }),
  });
  assert.equal(player.plays.length, playsBeforeLateA);

  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-B", segment_id: "seg-B" }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-B", segment_id: "seg-B" }),
  });
  assert.equal(player.plays.length, playsBeforeLateA + 1);
  assert.equal(player.plays.at(-1)?.meta?.generationId, "gen-B");
  const metaB = player.plays.at(-1)?.meta ?? null;
  player.currentTime = 0;
  player.emitSchedule({ meta: metaB, startAt: 0, endAt: 1, sampleRate: 24000 });
  frames.flush();
  assert.equal(published.length, afterB + 1);
  assert.equal(published.at(-1)?.cue?.generationId, "gen-B");
  assert.equal(published.at(-1)?.cue?.segmentId, "seg-B");
});

test("VoicePlayer reports AudioContext-clock playback feedback once per generation to the voice session", () => {
  const context = new FakeAudioContext();
  const frames: string[] = [];
  const session = new VoiceSession(frame => frames.push(frame), () => {});
  const player = new VoicePlayer(() => {}, context as unknown as AudioContext);
  player.prepare();
  const generationId = session.start({ sample_rate: 24000 });
  player.begin();
  context.currentTime = 0.25;
  player.play(pcmChunk(2400, 1), 24000, { generationId, segmentId: "seg-1" });
  // A chunk from a previous generation is dropped and counted as late.
  player.play(pcmChunk(240, 2), 24000, {
    generationId: "stale-generation",
    segmentId: "seg-old",
  });
  player.complete();
  advance(context, 0.35);

  const feedback = frames
    .map(frame => JSON.parse(frame) as { type: string; payload: Record<string, unknown> })
    .filter(frame => frame.type === "voice.playback_feedback");
  assert.equal(feedback.length, 1);
  assert.deepEqual(feedback[0]!.payload, {
    generation: 1,
    played_chunks: 1,
    playback_completed: true,
    playback_started_ms: 250,
    barge_in_stopped_ms: null,
    late_chunks_dropped: 1,
  });

  // Duplicate stop/complete calls must not resend feedback for the same generation.
  player.stop("음성 재생 중지됨");
  player.complete();
  const feedbackAfterDuplicates = frames.filter(
    frame => (JSON.parse(frame) as { type: string }).type === "voice.playback_feedback",
  );
  assert.equal(feedbackAfterDuplicates.length, 1);
  session.cancel();
});

test("VoicePlayer barge-in stop reports partial playback feedback once with stop progress", () => {
  const context = new FakeAudioContext();
  const frames: string[] = [];
  const session = new VoiceSession(frame => frames.push(frame), () => {});
  const player = new VoicePlayer(() => {}, context as unknown as AudioContext);
  player.prepare();
  const generationId = session.start({ sample_rate: 24000 });
  player.begin();
  player.play(pcmChunk(4800, 1), 24000, { generationId, segmentId: "seg-1" });
  context.currentTime = 0.08;
  player.stop("음성 재생 중지됨");
  player.stop("음성 재생 중지됨");

  const feedback = frames
    .map(frame => JSON.parse(frame) as { type: string; payload: Record<string, unknown> })
    .filter(frame => frame.type === "voice.playback_feedback");
  assert.equal(feedback.length, 1);
  assert.deepEqual(feedback[0]!.payload, {
    generation: 1,
    played_chunks: 1,
    playback_completed: false,
    playback_started_ms: 0,
    barge_in_stopped_ms: 80,
    late_chunks_dropped: 0,
  });
  session.cancel();
});

test("Voice stop aborts playback before cancelling the session so barge-in feedback is sent", () => {
  const context = new FakeAudioContext();
  const frames: string[] = [];
  const session = new VoiceSession(frame => frames.push(frame), () => {});
  const player = new VoicePlayer(() => {}, context as unknown as AudioContext);
  player.prepare();
  const performance = new SpeechPerformance({ player, owner: "voice" });
  const generationId = session.start({ sample_rate: 24000 });
  performance.beginGeneration(generationId);
  player.play(pcmChunk(4800, 1), 24000, { generationId, segmentId: "seg-1" });
  context.currentTime = 0.08;
  // Mirror VoiceControls.stop(): abort playback while the session listener is
  // still subscribed, then cancel the session.
  performance.abort("stopped");
  session.cancel();

  const parsed = frames.map(
    frame => JSON.parse(frame) as { type: string; payload?: Record<string, unknown> },
  );
  const feedbackIndex = parsed.findIndex(frame => frame.type === "voice.playback_feedback");
  const cancelIndex = parsed.findIndex(frame => frame.type === "voice.cancel");
  assert.ok(feedbackIndex >= 0, "barge-in feedback must be emitted");
  assert.ok(
    cancelIndex > feedbackIndex,
    "voice.playback_feedback must be sent before voice.cancel",
  );
  assert.deepEqual(parsed[feedbackIndex]!.payload, {
    generation: 1,
    played_chunks: 1,
    playback_completed: false,
    playback_started_ms: 0,
    barge_in_stopped_ms: 80,
    late_chunks_dropped: 0,
  });
});

test("VoiceControls.stop aborts performance before cancelling the session", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/VoiceControls.tsx"),
    "utf8",
  );
  const abortIndex = source.indexOf("active.performance.abort");
  const cancelIndex = source.indexOf("active.session.cancel");
  assert.ok(abortIndex >= 0, "stop() must abort the performance");
  assert.ok(cancelIndex >= 0, "stop() must cancel the session");
  assert.ok(
    abortIndex < cancelIndex,
    "performance.abort() must run before session.cancel()",
  );
});

test("VoicePlayer begin reports an interrupted generation before starting the next one", () => {
  const context = new FakeAudioContext();
  const frames: string[] = [];
  const session = new VoiceSession(frame => frames.push(frame), () => {});
  const player = new VoicePlayer(() => {}, context as unknown as AudioContext);
  player.prepare();
  const generationId = session.start({ sample_rate: 24000 });
  player.begin();
  player.play(pcmChunk(4800, 1), 24000, { generationId, segmentId: "seg-1" });
  context.currentTime = 0.08;
  // A new generation starts while the previous one is still in flight.
  player.begin();

  const feedback = () =>
    frames
      .map(frame => JSON.parse(frame) as { type: string; payload: Record<string, unknown> })
      .filter(frame => frame.type === "voice.playback_feedback");
  assert.equal(feedback().length, 1);
  assert.deepEqual(feedback()[0]!.payload, {
    generation: 1,
    played_chunks: 1,
    playback_completed: false,
    playback_started_ms: 0,
    barge_in_stopped_ms: 80,
    late_chunks_dropped: 0,
  });

  // Repeating begin() with no new generation must not resend feedback.
  player.begin();
  assert.equal(feedback().length, 1);
  player.play(pcmChunk(480, 2), 24000, {
    generationId: "next-generation",
    segmentId: "seg-2",
  });
  assert.equal(feedback().length, 1);
  session.cancel();
});

test("parseSpeechPlan fallback maps every canonical emotion to the server expression", () => {
  const expected: Record<string, string> = {
    neutral: "neutral",
    joy: "happy",
    sadness: "neutral",
    anger: "neutral",
    fear: "neutral",
    surprise: "surprised",
    disgust: "neutral",
    affection: "happy",
    relief: "happy",
    embarrassment: "shy",
    curiosity: "focused",
    amusement: "amused",
    gratitude: "happy",
    concern: "neutral",
    anticipation: "focused",
    calm: "neutral",
    pride: "smug",
    shyness: "shy",
    focus: "focused",
    sleepiness: "sleepy",
  };
  for (const [emotion, expression] of Object.entries(expected)) {
    const parsed = parseSpeechPlan(planPayload({
      plan: { expression: "invalid", motion: "idle", intensity: 0.5, emotion, duration_ms: 100 },
    }));
    assert.ok(parsed, emotion);
    assert.equal(parsed.plan.emotion, emotion, emotion);
    assert.equal(parsed.plan.expression, expression, emotion);
  }
});
