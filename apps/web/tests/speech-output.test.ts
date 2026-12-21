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
  assert.equal(speechChunkAudio(valid), "AAA=");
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