import assert from "node:assert/strict";
import test from "node:test";
import {
  CHARACTER_CHANGED_EVENT,
  MAX_STALE_STREAM_IDS,
  characterChangedPayloadFromBundle,
  characterGenerationChanged,
  characterIdentityFromBundle,
  characterIdentityFromPayload,
  collectStaleStreamIds,
  lastCharacterChangedIndex,
  notifyCharacterChanged,
  parseCharacterChangedPayload,
  readActiveCharacter,
  subscribeCharacterChanged,
} from "../src/activeCharacter.ts";
import type {
  ActiveCharacterBundle,
  CharacterIdentity,
} from "../src/activeCharacter.ts";
import { emotionMatchesPersona, emotionPersonaId } from "../src/emotion.ts";
import { SpeechPerformance } from "../src/speechPerformance.ts";
import type { ScheduledChunk, VoiceChunkMeta } from "../src/voicePlayer.ts";

const ACTIVE_META = {
  character_id: "char-a",
  bundle_version: 2,
  generation_id: "gen-char-1",
  epoch: 3,
  version: 7,
  updated_at: "2026-12-26T00:00:00Z",
};

const ACTIVE_BUNDLE: ActiveCharacterBundle = {
  id: "char-a",
  name: "Character A",
  version: 2,
  persona_id: "persona-a",
  live2d: {
    character_id: "char-a",
    model_id: "hanaka-haru",
    rig_path: "/models/hanaka-haru/rig.json",
  },
  personality: {
    character_id: "char-a",
    core_version: 1,
    tone: "calm",
    system_prompt: "A test character.",
  },
  voice: {
    character_id: "char-a",
    provider_id: null,
    voice: null,
    style: null,
  },
  active: ACTIVE_META,
};

const CHARACTER_CHANGED_PAYLOAD = {
  character_id: "char-b",
  bundle_version: 3,
  persona_id: "persona-b",
  generation_id: "gen-char-2",
  epoch: 4,
  active_version: 8,
  conversation_id: "conv-b",
  event_seq: 12,
  previous: {
    character_id: "char-a",
    bundle_version: 2,
    generation_id: "gen-char-1",
    epoch: 3,
  },
};

function withFetch(handler: (url: string) => unknown) {
  const calls: string[] = [];
  const globals = globalThis as Record<string, unknown>;
  const previousFetch = globals.fetch;
  const previousDocument = globals.document;
  globals.document = { cookie: "__Host-pda-csrf=csrf-token" };
  globals.fetch = async (input: unknown) => {
    const url = String(input);
    calls.push(url);
    return {
      ok: true,
      status: 200,
      json: async () => handler(url),
    };
  };
  return {
    calls,
    restore: () => {
      if (previousFetch === undefined) delete globals.fetch;
      else globals.fetch = previousFetch;
      if (previousDocument === undefined) delete globals.document;
      else globals.document = previousDocument;
    },
  };
}

test("readActiveCharacter reads the durable active bundle and accepts flattened or nested responses", async () => {
  const flattened = withFetch(() => ACTIVE_BUNDLE);
  try {
    const result = await readActiveCharacter();
    assert.deepEqual(result, ACTIVE_BUNDLE);
    assert.deepEqual(flattened.calls, ["/api/v1/characters/active"]);
  } finally {
    flattened.restore();
  }

  const nested = withFetch(() => ({
    character: { ...ACTIVE_BUNDLE, active: undefined },
    active: ACTIVE_META,
  }));
  try {
    const result = await readActiveCharacter();
    assert.equal(result.id, "char-a");
    assert.deepEqual(result.active, ACTIVE_META);
  } finally {
    nested.restore();
  }
});

test("readActiveCharacter synthesizes active metadata for legacy bundle responses", async () => {
  const legacy = { ...ACTIVE_BUNDLE, active: undefined };
  const harness = withFetch(() => legacy);
  try {
    const result = await readActiveCharacter();
    assert.equal(result.active.character_id, "char-a");
    assert.equal(result.active.bundle_version, 2);
    assert.equal(result.active.generation_id, "char-a:2");
    assert.equal(result.active.epoch, 0);
    assert.equal(result.active.version, 2);
  } finally {
    harness.restore();
  }
});

test("parseCharacterChangedPayload validates the character.changed contract", () => {
  assert.deepEqual(
    parseCharacterChangedPayload(CHARACTER_CHANGED_PAYLOAD),
    CHARACTER_CHANGED_PAYLOAD,
  );
  assert.deepEqual(
    parseCharacterChangedPayload({ ...CHARACTER_CHANGED_PAYLOAD, previous: null }),
    { ...CHARACTER_CHANGED_PAYLOAD, previous: null },
  );

  const invalid: unknown[] = [
    null,
    "payload",
    [],
    { ...CHARACTER_CHANGED_PAYLOAD, character_id: "" },
    { ...CHARACTER_CHANGED_PAYLOAD, character_id: 4 },
    { ...CHARACTER_CHANGED_PAYLOAD, bundle_version: Number.NaN },
    { ...CHARACTER_CHANGED_PAYLOAD, persona_id: undefined },
    { ...CHARACTER_CHANGED_PAYLOAD, generation_id: "" },
    { ...CHARACTER_CHANGED_PAYLOAD, epoch: "3" },
    { ...CHARACTER_CHANGED_PAYLOAD, active_version: null },
    { ...CHARACTER_CHANGED_PAYLOAD, conversation_id: 5 },
    { ...CHARACTER_CHANGED_PAYLOAD, event_seq: "12" },
    {
      ...CHARACTER_CHANGED_PAYLOAD,
      previous: { ...CHARACTER_CHANGED_PAYLOAD.previous, generation_id: "" },
    },
    { ...CHARACTER_CHANGED_PAYLOAD, previous: [] },
  ];
  for (const candidate of invalid) {
    assert.equal(parseCharacterChangedPayload(candidate), null, JSON.stringify(candidate));
  }
});

test("character identities derive from bundles and payloads and detect generation changes", () => {
  const fromBundle = characterIdentityFromBundle(ACTIVE_BUNDLE);
  assert.deepEqual(fromBundle, {
    characterId: "char-a",
    bundleVersion: 2,
    generationId: "gen-char-1",
    epoch: 3,
  });
  const fromPayload = characterIdentityFromPayload(
    parseCharacterChangedPayload(CHARACTER_CHANGED_PAYLOAD)!,
  );
  assert.deepEqual(fromPayload, {
    characterId: "char-b",
    bundleVersion: 3,
    generationId: "gen-char-2",
    epoch: 4,
  });

  assert.equal(characterGenerationChanged(fromBundle, fromBundle), false);
  assert.equal(characterGenerationChanged(fromBundle, fromPayload), true);
  assert.equal(
    characterGenerationChanged(fromBundle, { ...fromBundle, generationId: "gen-char-new" }),
    true,
  );
  assert.equal(
    characterGenerationChanged(fromBundle, { ...fromBundle, epoch: 9 }),
    true,
  );
  // Bundle metadata updates that keep the same generation/epoch do not trigger a switch.
  assert.equal(
    characterGenerationChanged(fromBundle, { ...fromBundle, bundleVersion: 5 }),
    false,
  );
  assert.equal(
    characterGenerationChanged(fromBundle, { ...fromBundle, characterId: "char-z" }),
    false,
  );
  // Legacy identities without a generation id fall back to comparing all fields.
  const legacyIdentity = { ...fromBundle, generationId: null };
  assert.equal(
    characterGenerationChanged(legacyIdentity, { ...legacyIdentity, bundleVersion: 5 }),
    true,
  );
  assert.equal(
    characterGenerationChanged(legacyIdentity, { ...legacyIdentity, characterId: "char-z" }),
    true,
  );
  assert.equal(characterGenerationChanged(null, fromPayload), false);
  assert.equal(characterGenerationChanged(fromBundle, null), false);
  assert.equal(characterGenerationChanged(undefined, undefined), false);
});

test("lastCharacterChangedIndex finds the last character.changed owner event", () => {
  const events = [
    { type: "emotion.updated" },
    { type: "character.changed" },
    { type: "conversation.changed" },
    { type: "character.changed" },
    { type: "notification.created" },
  ];
  assert.equal(lastCharacterChangedIndex(events), 3);
  assert.equal(lastCharacterChangedIndex([{ type: "emotion.updated" }]), -1);
  assert.equal(lastCharacterChangedIndex([]), -1);
});

test("collectStaleStreamIds deduplicates, includes extras, and stays bounded", () => {
  const ids = collectStaleStreamIds(
    {
      states: { "turn-1": "running", "turn-2": "succeeded" },
      partials: { "turn-1": "partial", "turn-3": "partial" },
      parts: { "turn-4": [] },
    },
    ["turn-2", null, undefined, "turn-5"],
  );
  assert.deepEqual(ids, ["turn-1", "turn-2", "turn-3", "turn-4", "turn-5"]);

  const states: Record<string, string> = {};
  for (let index = 0; index < MAX_STALE_STREAM_IDS + 20; index += 1) {
    states[`turn-${index}`] = "succeeded";
  }
  const bounded = collectStaleStreamIds({ states });
  assert.equal(bounded.length, MAX_STALE_STREAM_IDS);
  assert.equal(bounded[0], "turn-20");
  assert.equal(bounded.at(-1), `turn-${MAX_STALE_STREAM_IDS + 19}`);
  assert.deepEqual(collectStaleStreamIds(null, []), []);
});

test("characterChangedPayloadFromBundle mirrors the server payload contract", () => {
  const previous: CharacterIdentity = {
    characterId: "char-old",
    bundleVersion: 1,
    generationId: "gen-old",
    epoch: 1,
  };
  const payload = characterChangedPayloadFromBundle(ACTIVE_BUNDLE, previous, 9, "conv-a");
  assert.deepEqual(payload, {
    character_id: "char-a",
    bundle_version: 2,
    persona_id: "persona-a",
    generation_id: "gen-char-1",
    epoch: 3,
    active_version: 7,
    conversation_id: "conv-a",
    event_seq: 9,
    previous: {
      character_id: "char-old",
      bundle_version: 1,
      generation_id: "gen-old",
      epoch: 1,
    },
  });
  const withoutPrevious = characterChangedPayloadFromBundle(ACTIVE_BUNDLE);
  assert.equal(withoutPrevious.previous, null);
  assert.equal(withoutPrevious.event_seq, 0);
  assert.equal(withoutPrevious.conversation_id, "");
});

test("character changed bus notifies subscribers and unsubscribes cleanly", () => {
  assert.equal(CHARACTER_CHANGED_EVENT, "pda:character-changed");
  const received: unknown[] = [];
  const unsubscribe = subscribeCharacterChanged((payload) => received.push(payload));
  try {
    notifyCharacterChanged(CHARACTER_CHANGED_PAYLOAD as never);
    assert.deepEqual(received, [CHARACTER_CHANGED_PAYLOAD]);
  } finally {
    unsubscribe();
  }
  notifyCharacterChanged(CHARACTER_CHANGED_PAYLOAD as never);
  assert.equal(received.length, 1);
});

test("emotion persona helpers unwrap snapshots and only reject mismatched known personas", () => {
  assert.equal(emotionPersonaId({ persona_id: "persona-a" }), "persona-a");
  assert.equal(emotionPersonaId({ snapshot: { persona_id: "persona-b" } }), "persona-b");
  assert.equal(emotionPersonaId({}), null);
  assert.equal(emotionPersonaId({ persona_id: "" }), null);
  assert.equal(emotionPersonaId({ persona_id: 3 }), null);
  assert.equal(emotionPersonaId(null), null);

  assert.equal(emotionMatchesPersona("persona-a", { persona_id: "persona-a" }), true);
  assert.equal(
    emotionMatchesPersona("persona-a", { snapshot: { persona_id: "persona-a" } }),
    true,
  );
  assert.equal(emotionMatchesPersona("persona-a", { persona_id: "persona-b" }), false);
  assert.equal(emotionMatchesPersona("persona-a", {}), true);
  assert.equal(emotionMatchesPersona("persona-a", null), true);
  assert.equal(emotionMatchesPersona(null, { persona_id: "persona-b" }), true);
  assert.equal(emotionMatchesPersona("", { persona_id: "persona-b" }), true);
  assert.equal(emotionMatchesPersona(undefined, { snapshot: { persona_id: "x" } }), true);
});

class FakeSpeechPlayer {
  currentTime = 0;
  scheduledEnd = 0;
  isStopped = false;
  hasPlayed = false;
  plays: { audio: string; sampleRate: number; meta: VoiceChunkMeta | undefined }[] = [];
  stops: (string | undefined)[] = [];
  completes = 0;

  setOnSchedule(_listener?: ((info: ScheduledChunk) => void) | null): void {}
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
}

function planPayload(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    character_id: "char-a",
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
    loss_report: null,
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

function createSpeechPerformance() {
  const player = new FakeSpeechPlayer();
  const published: Array<{ owner: string; cue: unknown }> = [];
  const performance = new SpeechPerformance({
    player,
    owner: "text",
    publishCue: (owner, cue) => published.push({ owner, cue }),
  });
  return { player, published, performance };
}

test("setCharacterGeneration is a no-op when unchanged and stops/clears when changed", () => {
  const { player, published, performance } = createSpeechPerformance();
  assert.equal(performance.characterGenerationId, null);
  assert.equal(performance.characterEpoch, null);

  performance.setCharacterGeneration("char-gen-1", 2);
  assert.equal(performance.characterGenerationId, "char-gen-1");
  assert.equal(performance.characterEpoch, 2);
  assert.equal(player.stops.length, 1);

  const stopsBeforeNoop = player.stops.length;
  const publishedBeforeNoop = published.length;
  performance.setCharacterGeneration("char-gen-1", 2);
  assert.equal(player.stops.length, stopsBeforeNoop);
  assert.equal(published.length, publishedBeforeNoop);

  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "voice.plan", payload: planPayload() });
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  performance.setCharacterGeneration("char-gen-2", 3);
  assert.equal(performance.characterGenerationId, "char-gen-2");
  assert.equal(performance.characterEpoch, 3);
  assert.equal(player.stops.length, stopsBeforeNoop + 1);
  assert.equal(player.stops.at(-1), undefined);
  assert.equal(published.at(-1)?.cue, null);
  // The previous speech generation is ended and its late events are discarded.
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);
  // The next generation is admitted under the new character generation.
  performance.handleEvent({
    type: "voice.plan",
    payload: planPayload({ generation_id: "gen-2", character_generation_id: "char-gen-2", character_epoch: 3 }),
  });
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", character_generation_id: "char-gen-2", character_epoch: 3 }),
  });
  assert.equal(player.plays.length, 2);
  assert.equal(player.plays[1]?.meta?.generationId, "gen-2");
});

test("handleEvent filters speech events with mismatched character generation or epoch", () => {
  const { player, performance } = createSpeechPerformance();
  performance.setCharacterGeneration("char-gen-1", 2);
  performance.beginGeneration("gen-1");

  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ character_generation_id: "char-gen-old" }),
  });
  assert.equal(player.plays.length, 0);

  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ character_epoch: 1 }),
  });
  assert.equal(player.plays.length, 0);

  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ character_generation_id: "char-gen-1", character_epoch: 2 }),
  });
  assert.equal(player.plays.length, 1);

  // Legacy payloads without character identity remain accepted.
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 2);

  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ character_generation_id: null, character_epoch: null }),
  });
  assert.equal(player.plays.length, 3);
});

test("setCharacterGeneration keeps suppression untouched", () => {
  const { player, performance } = createSpeechPerformance();
  performance.beginGeneration("gen-1");
  performance.handleEvent({ type: "speech.chunk", payload: chunkPayload() });
  assert.equal(player.plays.length, 1);

  performance.stop("sfw");
  assert.equal(player.stops.length, 1);
  performance.setCharacterGeneration("char-gen-2", 5);
  assert.equal(player.stops.length, 2);

  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", character_generation_id: "char-gen-2", character_epoch: 5 }),
  });
  assert.equal(player.plays.length, 1, "suppression must remain in effect");

  performance.resume();
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-1", character_generation_id: "char-gen-2", character_epoch: 5 }),
  });
  assert.equal(player.plays.length, 1, "old speech generation stays ended");
  performance.handleEvent({
    type: "speech.chunk",
    payload: chunkPayload({ generation_id: "gen-2", character_generation_id: "char-gen-2", character_epoch: 5 }),
  });
  assert.equal(player.plays.length, 2);
});
