import test from "node:test";
import assert from "node:assert/strict";
import {
  SPEECH_OUTPUT_DISABLED_LABEL,
  SPEECH_OUTPUT_ENABLED_LABEL,
  speechOutputLabel,
  speechOutputState,
} from "../src/speechOutput.ts";
import {
  connectRealtimeStream,
  isSpeechEvent,
  parseRealtimeEvent,
} from "../src/realtime.ts";
import type { SpeechEvent } from "../src/realtime.ts";
import { VoiceSession, speechChunkAudio } from "../src/voice.ts";
import { VoicePlayer } from "../src/voicePlayer.ts";
import { subscribeLipSync } from "../src/lipSync.ts";

function speechEnvelope(overrides: Record<string, unknown> = {}) {
  return {
    event_id: "11111111-1111-4111-8111-111111111111",
    schema_version: 1,
    occurred_at: "2026-12-21T00:00:00Z",
    trace_id: "22222222-2222-4222-8222-222222222222",
    stream_id: "33333333-3333-4333-8333-333333333333",
    seq: 1,
    ...overrides,
  };
}

test("speech output toggle labels and state follow the on/off contract", () => {
  assert.equal(SPEECH_OUTPUT_ENABLED_LABEL, "보이스 재생");
  assert.equal(SPEECH_OUTPUT_DISABLED_LABEL, "보이스 생성하지 않음");
  assert.equal(speechOutputLabel(true), "보이스 재생");
  assert.equal(speechOutputLabel(false), "보이스 생성하지 않음");
  assert.equal(speechOutputState(true), "on");
  assert.equal(speechOutputState(false), "off");
});

test("parseRealtimeEvent routes speech events separately from durable chat events", () => {
  const speech = speechEnvelope({
    type: "speech.chunk",
    payload: { audio: "AAA=", sample_rate: 24000, format: "pcm_s16le" },
  });
  const chat = speechEnvelope({ type: "chat.delta", payload: { text: "안녕" } });
  const parsedSpeech = parseRealtimeEvent(speech);
  const parsedChat = parseRealtimeEvent(chat);
  assert.equal(parsedSpeech?.kind, "speech");
  assert.equal(parsedChat?.kind, "chat");
  assert.equal(parseRealtimeEvent({ type: "keepalive" }), null);
  assert.equal(parseRealtimeEvent(speechEnvelope({ type: "speech.unknown", payload: {} })), null);
  assert.equal(isSpeechEvent(speech), true);
  assert.equal(isSpeechEvent(chat), false);
  assert.equal(isSpeechEvent(speechEnvelope({ type: "speech.chunk" })), false);
});

test("speech chunk payload validation is shared by voice and realtime speech", () => {
  const valid = { audio: "AAA=", format: "pcm_s16le", sample_rate: 24000 };
  assert.deepEqual(speechChunkAudio(valid), { audio: "AAA=", sampleRate: 24000 });
  assert.deepEqual(
    speechChunkAudio({ ...valid, sample_rate: 32000 }),
    { audio: "AAA=", sampleRate: 32000 },
  );
  assert.equal(speechChunkAudio({ ...valid, format: "mp3" }), null);
  assert.equal(speechChunkAudio({ ...valid, sample_rate: 48000 }), null);
  assert.equal(speechChunkAudio({ ...valid, audio: "!!!" }), null);
  assert.equal(speechChunkAudio({ ...valid, audio: "A".repeat(43693) }), null);
  const invalid = speechEnvelope({ type: "speech.chunk", payload: {} });
  assert.equal(parseRealtimeEvent(invalid)?.kind, "speech");
});

test("SSE and WS realtime streams deliver speech events without passing them to chat tracking", () => {
  type Listener = ((event: { data: string }) => void) | null;
  const sources: FakeEventSource[] = [];
  class FakeEventSource {
    static readonly CLOSED = 2;
    onopen: (() => void) | null = null;
    onmessage: Listener = null;
    onerror: (() => void) | null = null;
    readyState = 0;
    closed = false;
    url: string;
    constructor(url: string) {
      this.url = url;
      sources.push(this);
    }
    close() {
      this.closed = true;
    }
  }
  const sockets: FakeWebSocket[] = [];
  class FakeWebSocket {
    onopen: (() => void) | null = null;
    onmessage: Listener = null;
    onerror: (() => void) | null = null;
    onclose: ((event: { code: number }) => void) | null = null;
    url: string;
    constructor(url: string) {
      this.url = url;
      sockets.push(this);
    }
    close() {}
  }
  const globals = globalThis as Record<string, unknown>;
  const previousEventSource = globals.EventSource;
  const previousWebSocket = globals.WebSocket;
  const previousWindow = globals.window;
  globals.EventSource = FakeEventSource;
  globals.WebSocket = FakeWebSocket;
  globals.window = { location: { protocol: "https:", host: "testserver" } };
  const chatEvents: string[] = [];
  const speechEvents: SpeechEvent[] = [];
  try {
    const handle = connectForTest("sse", chatEvents, speechEvents);
    const source = sources[0];
    assert.ok(source);
    assert.match(source.url, /\/api\/v1\/events\/stream\?after=0$/);
    const speech = speechEnvelope({ type: "speech.chunk", payload: { audio: "AAA=" } });
    const chat = speechEnvelope({ type: "chat.delta", seq: 2, payload: { text: "hi" } });
    source.onmessage?.({ data: JSON.stringify(speech) });
    source.onmessage?.({ data: JSON.stringify(chat) });
    source.onmessage?.({ data: JSON.stringify({ type: "keepalive" }) });
    assert.deepEqual(speechEvents.map(event => event.type), ["speech.chunk"]);
    assert.deepEqual(chatEvents, ["chat.delta"]);
    handle.close();
    assert.equal(source.closed, true);

    speechEvents.length = 0;
    chatEvents.length = 0;
    const wsHandle = connectForTest("ws", chatEvents, speechEvents);
    const socket = sockets[0];
    assert.ok(socket);
    assert.match(socket.url, /^wss:\/\/testserver\/api\/v1\/events\/ws\?after=0$/);
    socket.onmessage?.({ data: JSON.stringify(speech) });
    socket.onmessage?.({ data: JSON.stringify(chat) });
    assert.deepEqual(speechEvents.map(event => event.type), ["speech.chunk"]);
    assert.deepEqual(chatEvents, ["chat.delta"]);
    wsHandle.close();
  } finally {
    restoreGlobal(globals, "EventSource", previousEventSource);
    restoreGlobal(globals, "WebSocket", previousWebSocket);
    restoreGlobal(globals, "window", previousWindow);
  }
});

function restoreGlobal(globals: Record<string, unknown>, key: string, previous: unknown) {
  if (previous === undefined) delete globals[key];
  else globals[key] = previous;
}

function connectForTest(
  preference: "sse" | "ws",
  chatTypes: string[],
  speechEvents: SpeechEvent[],
) {
  return connectRealtimeStream({
    preference,
    getAfterSeq: () => 0,
    onOpen: () => {},
    onEvent: event => chatTypes.push(event.type),
    onSpeech: event => speechEvents.push(event),
    onError: () => {},
  });
}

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
  static instances: FakeAudioContext[] = [];
  state: AudioContextState = "suspended";
  currentTime = 0;
  destination = { name: "destination" };
  resumeCalls = 0;
  sources: FakeBufferSource[] = [];
  options?: { sampleRate?: number };
  constructor(options?: { sampleRate?: number }) {
    this.options = options;
    FakeAudioContext.instances.push(this);
  }
  async resume() {
    this.resumeCalls += 1;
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

const FAKE_SAMPLE_RATE = 24000;
const MAX_CHUNK_SAMPLES = 16384;
const FULL_CHUNK_DURATION = MAX_CHUNK_SAMPLES / FAKE_SAMPLE_RATE;
const HOLD_LIMIT_MESSAGE =
  "응답이 매우 길어 음성 재생을 여기서 종료합니다. 텍스트 응답을 확인하세요.";

function pcmChunk(samples: number, value: number): string {
  const bytes = Buffer.alloc(samples * 2);
  for (let index = 0; index < samples; index += 1) {
    bytes.writeInt16LE(value, index * 2);
  }
  return bytes.toString("base64");
}

function setupPlayer() {
  const globals = globalThis as Record<string, unknown>;
  const previous = globals.AudioContext;
  FakeAudioContext.instances = [];
  globals.AudioContext = FakeAudioContext;
  const statuses: string[] = [];
  const player = new VoicePlayer(status => statuses.push(status));
  player.prepare();
  const context = FakeAudioContext.instances[0];
  if (!context) throw new Error("FakeAudioContext was not created");
  const restore = () => {
    if (previous === undefined) delete globals.AudioContext;
    else globals.AudioContext = previous;
  };
  return { player, context, statuses, restore };
}

function withPlayer(run: (env: ReturnType<typeof setupPlayer>) => void) {
  const env = setupPlayer();
  try {
    run(env);
  } finally {
    env.restore();
  }
}

function sourceEnd(source: FakeBufferSource): number {
  const buffer = source.buffer as { duration?: number } | null;
  return (source.startedAt ?? 0) + (buffer?.duration ?? 0);
}

function firstSample(source: FakeBufferSource): number {
  const buffer = source.buffer as {
    getChannelData: (channel: number) => Float32Array;
  } | null;
  if (!buffer) throw new Error("FakeBufferSource has no buffer");
  return Math.round(buffer.getChannelData(0)[0] * 32768);
}

function assertClose(actual: number | null, expected: number) {
  assert.ok(
    actual !== null && Math.abs(actual - expected) <= 1e-9,
    `expected ${String(actual)} to be within 1e-9 of ${expected}`,
  );
}

function advance(context: FakeAudioContext, time: number): void {
  context.currentTime = time;
  const count = context.sources.length;
  for (let index = 0; index < count; index += 1) {
    const source = context.sources[index];
    if (!source || source.startedAt === null || source.stopped || source.ended) continue;
    if (sourceEnd(source) <= time) {
      source.ended = true;
      source.onended?.();
    }
  }
}

function heldCount(player: VoicePlayer): number {
  return (player as unknown as { held: unknown[] }).held.length;
}

test("VoicePlayer creates or reuses an AudioContext and resumes it on prepare", () => {
  const globals = globalThis as Record<string, unknown>;
  const previous = globals.AudioContext;
  FakeAudioContext.instances = [];
  globals.AudioContext = FakeAudioContext;
  try {
    const statuses: string[] = [];
    const player = new VoicePlayer(status => statuses.push(status));
    assert.equal(FakeAudioContext.instances.length, 0);
    player.prepare();
    assert.equal(FakeAudioContext.instances.length, 1);
    const context = FakeAudioContext.instances[0];
    assert.equal(context.options?.sampleRate, 24000);
    assert.equal(context.resumeCalls, 1);
    player.prepare();
    assert.equal(FakeAudioContext.instances.length, 1);
    assert.equal(context.resumeCalls, 1);
    context.state = "suspended";
    player.prepare();
    assert.equal(FakeAudioContext.instances.length, 1);
    assert.equal(context.resumeCalls, 2);
    assert.deepEqual(statuses, []);

    const injected = new FakeAudioContext({ sampleRate: 24000 });
    FakeAudioContext.instances = [];
    const attached = new VoicePlayer(() => {}, injected as unknown as AudioContext);
    attached.prepare();
    assert.equal(FakeAudioContext.instances.length, 0);
    assert.equal(injected.resumeCalls, 1);
  } finally {
    if (previous === undefined) delete globals.AudioContext;
    else globals.AudioContext = previous;
  }
});

test("VoicePlayer plays PCM chunks, completes, stops, and resets for another turn", () => {
  const globals = globalThis as Record<string, unknown>;
  const previous = globals.AudioContext;
  FakeAudioContext.instances = [];
  globals.AudioContext = FakeAudioContext;
  try {
    const statuses: string[] = [];
    const player = new VoicePlayer(status => statuses.push(status));
    player.prepare();
    const context = FakeAudioContext.instances[0];
    const audio = Buffer.from([1, 0, 2, 0]).toString("base64");
    player.play(audio);
    assert.equal(context.sources.length, 1);
    const source = context.sources[0];
    assert.equal(source.startedAt, 0);
    assert.equal(source.connected, context.destination);
    assert.equal(source.buffer !== null, true);
    assert.deepEqual(statuses, ["AI 생성 음성 재생 중"]);

    player.complete();
    assert.equal(statuses.at(-1), "AI 생성 음성 재생 중");
    context.currentTime = 1;
    source.onended?.();
    assert.equal(statuses.at(-1), "음성 재생 완료");

    player.begin();
    player.play(audio);
    assert.equal(context.sources.length, 2);
    const second = context.sources[1];
    const hadPlayback = player.stop("음성 재생 중지됨");
    assert.equal(hadPlayback, true);
    assert.equal(second.stopped, true);
    assert.equal(statuses.at(-1), "음성 재생 중지됨");
    second.onended?.();
    assert.equal(statuses.at(-1), "음성 재생 중지됨");
    player.play(audio);
    assert.equal(context.sources.length, 2);

    player.begin();
    player.complete();
    assert.equal(statuses.at(-1), "음성 합성 결과가 없습니다.");

    player.begin();
    const beforeStop = statuses.length;
    assert.equal(player.stop(), false);
    assert.equal(statuses.length, beforeStop);
  } finally {
    if (previous === undefined) delete globals.AudioContext;
    else globals.AudioContext = previous;
  }
});

test("VoicePlayer holds chunks beyond the lookahead window and drains FIFO", () => {
  withPlayer(({ player, context, statuses }) => {
    const totalChunks = 45;
    for (let index = 0; index < totalChunks; index += 1) {
      player.play(pcmChunk(MAX_CHUNK_SAMPLES, index + 1));
    }
    assert.equal(player.isStopped, false);
    assert.equal(statuses.some(status => status === HOLD_LIMIT_MESSAGE), false);
    const initiallyScheduled = context.sources.length;
    assert.equal(initiallyScheduled, 43);
    assert.equal(heldCount(player), totalChunks - initiallyScheduled);
    assert.ok(initiallyScheduled * FULL_CHUNK_DURATION <= 30);
    assert.ok((initiallyScheduled + 1) * FULL_CHUNK_DURATION > 30);
    for (let index = 0; index < initiallyScheduled; index += 1) {
      const source = context.sources[index];
      assert.ok(source);
      assertClose(source.startedAt, index * FULL_CHUNK_DURATION);
      assert.equal(firstSample(source), index + 1);
    }

    advance(context, 10);
    assert.equal(heldCount(player), 0);
    assert.equal(context.sources.length, totalChunks);
    for (let index = 0; index < totalChunks; index += 1) {
      const source = context.sources[index];
      assert.ok(source);
      assertClose(source.startedAt, index * FULL_CHUNK_DURATION);
      assert.equal(firstSample(source), index + 1);
    }
    player.complete();
    assert.notEqual(statuses.at(-1), "음성 재생 완료");
    const finalEnd = totalChunks * FULL_CHUNK_DURATION;
    advance(context, finalEnd - 0.01);
    assert.notEqual(statuses.at(-1), "음성 재생 완료");
    advance(context, finalEnd + 0.01);
    assert.equal(statuses.at(-1), "음성 재생 완료");
    assert.ok(context.sources.every(source => source.ended));
  });
});

test("VoicePlayer stops gracefully when held audio exceeds the absolute cap", () => {
  withPlayer(({ player, context, statuses }) => {
    const chunk = pcmChunk(MAX_CHUNK_SAMPLES, 1);
    const capBytes = 600 * FAKE_SAMPLE_RATE * 2;
    const chunkBytes = MAX_CHUNK_SAMPLES * 2;
    const scheduled = Math.floor(30 / FULL_CHUNK_DURATION);
    const expectedPlays = scheduled + Math.floor(capBytes / chunkBytes) + 1;
    let plays = 0;
    while (!player.isStopped && plays <= expectedPlays + 5) {
      player.play(chunk);
      plays += 1;
    }
    assert.equal(player.isStopped, true);
    assert.equal(plays, expectedPlays);
    assert.equal(statuses.at(-1), HOLD_LIMIT_MESSAGE);
    assert.equal(heldCount(player), 0);
    assert.equal(context.sources.length, scheduled);
    assert.ok(context.sources.every(source => source.stopped));
    player.play(chunk);
    assert.equal(context.sources.length, scheduled);
  });
});

test("VoicePlayer stop, begin, and reset clear the hold queue", () => {
  withPlayer(({ player, context, statuses }) => {
    const chunk = pcmChunk(MAX_CHUNK_SAMPLES, 1);
    for (let index = 0; index < 45; index += 1) player.play(chunk);
    assert.ok(heldCount(player) > 0);
    assert.equal(player.stop("음성 재생 중지됨"), true);
    assert.equal(heldCount(player), 0);
    assert.equal(player.isStopped, true);
    assert.equal(statuses.at(-1), "음성 재생 중지됨");
    const sourcesAfterStop = context.sources.length;
    player.play(chunk);
    assert.equal(context.sources.length, sourcesAfterStop);

    player.begin();
    assert.equal(player.isStopped, false);
    for (let index = 0; index < 45; index += 1) player.play(chunk);
    assert.ok(heldCount(player) > 0);
    player.reset();
    assert.equal(heldCount(player), 0);
    assert.equal(player.isStopped, false);
    assert.equal(player.hasPlayed, false);
    const sourcesAfterReset = context.sources.length;
    player.play(chunk);
    assert.equal(context.sources.length, sourcesAfterReset + 1);
    assert.equal(statuses.at(-1), "AI 생성 음성 재생 중");
  });
});

test("VoicePlayer complete ignores elapsed scheduled time while held audio remains", () => {
  withPlayer(({ player, context, statuses }) => {
    for (let index = 0; index < 45; index += 1) {
      player.play(pcmChunk(MAX_CHUNK_SAMPLES, index + 1));
    }
    context.currentTime = 40;
    player.complete();
    assert.notEqual(statuses.at(-1), "음성 재생 완료");
    assert.ok(heldCount(player) > 0);
    advance(context, 40);
    assert.equal(context.sources.length, 45);
    assert.notEqual(statuses.at(-1), "음성 재생 완료");
    advance(context, 40 + 2 * FULL_CHUNK_DURATION + 0.01);
    assert.equal(statuses.at(-1), "음성 재생 완료");
  });
});

test("VoicePlayer keeps playback pending when audio drains before completion", () => {
  withPlayer(({ player, context, statuses }) => {
    const internals = player as unknown as {
      analyser: unknown;
      lipSamples: unknown;
      lipTimer: ReturnType<typeof setInterval> | null;
    };
    internals.analyser = {
      fftSize: 512,
      smoothingTimeConstant: 0.2,
      connect: () => {},
      getFloatTimeDomainData: () => {},
    };
    internals.lipSamples = new Float32Array(512);
    const lipEvents: unknown[] = [];
    const unsubscribe = subscribeLipSync(input => lipEvents.push(input));
    try {
      player.play(pcmChunk(240, 1));
      assert.notEqual(internals.lipTimer, null);
      assert.equal(statuses.at(-1), "AI 생성 음성 재생 중");

      // Queue empties before player.complete(): lipsync stops but no terminal
      // status is emitted because the generation may still receive chunks.
      advance(context, 0.02);
      assert.equal(internals.lipTimer, null);
      assert.equal(lipEvents.at(-1), null);
      assert.equal(statuses.includes("음성 재생 완료"), false);
      assert.equal(statuses.includes("음성 합성 결과가 없습니다."), false);

      // complete() arriving after the drain reports the played audio once.
      player.complete();
      assert.equal(statuses.filter(status => status === "음성 재생 완료").length, 1);
      assert.equal(statuses.includes("음성 합성 결과가 없습니다."), false);

      // A later chunk restarts lipsync and playing status cleanly.
      player.play(pcmChunk(240, 1));
      assert.notEqual(internals.lipTimer, null);
      assert.equal(statuses.at(-1), "AI 생성 음성 재생 중");
      advance(context, 0.03);
      assert.equal(internals.lipTimer, null);
    } finally {
      unsubscribe();
      player.stop();
    }
  });
});

test("VoicePlayer resumes across a temporary drain and reports completion once at the final drain", () => {
  withPlayer(({ player, context, statuses }) => {
    const chunkDuration = 240 / FAKE_SAMPLE_RATE;
    player.play(pcmChunk(240, 1));
    advance(context, chunkDuration + 0.001);
    assert.equal(statuses.includes("음성 재생 완료"), false);
    assert.equal(statuses.includes("음성 합성 결과가 없습니다."), false);

    player.play(pcmChunk(240, 2));
    assert.equal(statuses.at(-1), "AI 생성 음성 재생 중");
    const second = context.sources[1];
    assert.ok(second);
    assertClose(second.startedAt, chunkDuration + 0.001);

    player.complete();
    assert.equal(statuses.includes("음성 재생 완료"), false);
    advance(context, chunkDuration * 2 + 0.01);
    assert.equal(statuses.filter(status => status === "음성 재생 완료").length, 1);
    assert.equal(statuses.includes("음성 합성 결과가 없습니다."), false);
  });
});

test("VoicePlayer complete with no scheduled chunks reports no speech result", () => {
  withPlayer(({ player, statuses }) => {
    player.begin();
    player.complete();
    assert.deepEqual(statuses, ["음성 합성 결과가 없습니다."]);
  });
});

test("VoicePlayer complete stops lipsync and clears playing state with no scheduled sources", () => {
  withPlayer(({ player, statuses }) => {
    const internals = player as unknown as {
      analyser: unknown;
      lipSamples: unknown;
      lipTimer: ReturnType<typeof setInterval> | null;
      played: boolean;
      hadAudio: boolean;
      end: number;
    };
    internals.analyser = {
      fftSize: 512,
      smoothingTimeConstant: 0.2,
      connect: () => {},
      getFloatTimeDomainData: () => {},
    };
    internals.lipSamples = new Float32Array(512);
    const lipEvents: unknown[] = [];
    const unsubscribe = subscribeLipSync(input => lipEvents.push(input));
    try {
      // Stale future end and active lipsync timer with no scheduled sources.
      internals.lipTimer = setInterval(() => {}, 1000);
      internals.played = true;
      internals.hadAudio = true;
      internals.end = 10;
      player.complete();
      assert.equal(internals.lipTimer, null);
      assert.equal(internals.played, false);
      assert.equal(lipEvents.at(-1), null);
      assert.equal(statuses.at(-1), "음성 재생 완료");

      player.begin();
      internals.lipTimer = setInterval(() => {}, 1000);
      player.complete();
      assert.equal(internals.lipTimer, null);
      assert.equal(internals.played, false);
      assert.equal(statuses.at(-1), "음성 합성 결과가 없습니다.");
    } finally {
      unsubscribe();
      player.stop();
    }
  });
});

test("VoiceSession sends speech toggle frames and start speech option", () => {
  const frames: string[] = [];
  const voice = new VoiceSession(frame => frames.push(frame), () => {});
  voice.setSpeech(false);
  assert.equal(frames.length, 0);
  const id = voice.start({ sample_rate: 24000, speech: false });
  const start = JSON.parse(frames[0]);
  assert.equal(start.type, "voice.start");
  assert.equal(start.generation_id, id);
  assert.deepEqual(start.payload, { sample_rate: 24000, speech: false });
  voice.setSpeech(true);
  const output = JSON.parse(frames[1]);
  assert.equal(output.type, "voice.output");
  assert.equal(output.generation_id, id);
  assert.equal(output.seq, 1);
  assert.deepEqual(output.payload, { speech: true });
  voice.cancel();
  voice.setSpeech(false);
  assert.equal(frames.length, 3);
});