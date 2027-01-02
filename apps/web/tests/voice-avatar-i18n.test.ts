import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const catalogModules = await Promise.all([
  vite.ssrLoadModule("/src/i18n/catalogs/ko.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/ja.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-CN.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-TW.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/en.ts"),
]);
const voiceAvatarModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/voiceAvatar.ts",
);
const speechModule = await vite.ssrLoadModule("/src/characterSpeech.ts");
const voiceModule = await vite.ssrLoadModule("/src/voice.ts");
const voicePlayerModule = await vite.ssrLoadModule("/src/voicePlayer.ts");
const speechPerformanceModule = await vite.ssrLoadModule(
  "/src/speechPerformance.ts",
);
const characterSpeechPanelModule = await vite.ssrLoadModule(
  "/src/CharacterSpeechPanel.tsx",
);
const speechPreviewPanelModule = await vite.ssrLoadModule(
  "/src/SpeechPreviewPanel.tsx",
);
const voiceControlsModule = await vite.ssrLoadModule("/src/VoiceControls.tsx");
const avatarStageModule = await vite.ssrLoadModule("/src/AvatarStage.tsx");

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const fullCatalogs: Record<SupportedLocale, Record<string, string>> = {
  ko: (catalogModules[0] as { ko: Record<string, string> }).ko,
  ja: (catalogModules[1] as { ja: Record<string, string> }).ja,
  "zh-CN": (catalogModules[2] as { zhCN: Record<string, string> }).zhCN,
  "zh-TW": (catalogModules[3] as { zhTW: Record<string, string> }).zhTW,
  en: (catalogModules[4] as { en: Record<string, string> }).en,
};

const { voiceAvatarCatalogs } = voiceAvatarModule as {
  voiceAvatarCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const speech = speechModule as {
  CANONICAL_EMOTION_LABELS: Record<string, string>;
  INTENT_LABELS: Record<string, string>;
  SITUATION_LABELS: Record<string, string>;
  REQUIRED_FEATURE_LABELS: Record<string, string>;
  VOCALIZATION_LABELS: Record<string, string>;
  featureNameLabel: (feature: string) => string;
  lossOutcomeLabel: (outcome: string) => string;
  resolutionOutcomeLabel: (result: {
    version_mismatch: boolean;
    text_fallback: boolean;
  }) => string;
  evidenceLabel: (evidence: string) => string;
  bindingRoleLabel: (role: string) => string;
  attemptStatusLabel: (status: string) => string;
  combinationStatusLabel: (status: string) => string;
  componentNameLabel: (name: string) => string;
  usageOutcomeLabel: (outcome: string) => string;
  errorStageLabel: (stage: string) => string;
  reasonCodeLabel: (code: string) => string;
  speechProfileUpdate: (profile: Record<string, unknown>) => Record<string, unknown>;
};

const { VoiceSession, voiceFailedMessage, voiceFallbackHint } = voiceModule as {
  VoiceSession: new (
    send: (frame: string) => void,
    onStatus: () => void,
    event?: (type: string, payload: Record<string, unknown>) => void,
  ) => {
    start: (options?: {
      sample_rate: 24000;
      speech?: boolean;
      mode?: "normal" | "sfw";
    }) => string;
    cancel: () => void;
  };
  voiceFailedMessage: (
    payload: Record<string, unknown>,
    mode?: "normal" | "sfw",
  ) => string;
  voiceFallbackHint: (mode: "normal" | "sfw") => string;
};

const { VoicePlayer } = voicePlayerModule as {
  VoicePlayer: new (
    onStatus: (status: string) => void,
    context?: unknown,
  ) => {
    prepare: () => void;
    play: (audio: string, sampleRate?: number) => void;
    complete: () => void;
    begin: () => void;
    stop: (status?: string) => boolean;
  };
};

const { SpeechPerformance } = speechPerformanceModule as {
  SpeechPerformance: new (options: {
    player: {
      currentTime: number;
      play: () => void;
      complete: () => void;
      stop: (status?: string) => boolean;
      begin: () => void;
    };
    owner: string;
    onStatus?: (status: string) => void;
  }) => {
    beginGeneration: (id: string) => void;
    handleEvent: (event: {
      type: string;
      payload: Record<string, unknown>;
    }) => void;
  };
};

const { CharacterSpeechPanel } = characterSpeechPanelModule as {
  CharacterSpeechPanel: React.ComponentType<{ characterId: string }>;
};
const { SpeechPreviewPanel } = speechPreviewPanelModule as {
  SpeechPreviewPanel: React.ComponentType<{ characterId: string }>;
};
const { VoiceControls } = voiceControlsModule as {
  VoiceControls: React.ComponentType<{
    disabled: boolean;
    speechEnabled: boolean;
    status: string;
    onStatus: (status: string) => void;
  }>;
};
const { AvatarStage } = avatarStageModule as {
  AvatarStage: React.ComponentType<{
    character: null;
    motionState: string;
    personaName: string;
  }>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function assertNoHangul(value: string, label: string): void {
  const match = HANGUL.exec(value);
  assert.equal(
    match,
    null,
    `${label} must not contain Korean: ${
      match ? value.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertRendered(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 1200)}`,
  );
}

function stripComments(source: string): string {
  return source
    .replace(/\{\/\*[\s\S]*?\*\/\}/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/[^\n]*/g, "$1");
}

function catalogKey(pattern: RegExp): string {
  const key = Object.keys(voiceAvatarCatalogs.ko).find((item) =>
    pattern.test(item),
  );
  assert.ok(key, `catalog must expose a key matching ${pattern}`);
  return key;
}

function renderCharacterSpeechPanel(): string {
  return renderToStaticMarkup(
    React.createElement(CharacterSpeechPanel, { characterId: "char-1" }),
  );
}

function renderSpeechPreviewPanel(): string {
  return renderToStaticMarkup(
    React.createElement(SpeechPreviewPanel, { characterId: "char-1" }),
  );
}

function renderVoiceControls(): string {
  return renderToStaticMarkup(
    React.createElement(VoiceControls, {
      disabled: false,
      speechEnabled: true,
      status: "",
      onStatus: () => {},
    }),
  );
}

function renderAvatarStage(): string {
  return renderToStaticMarkup(
    React.createElement(AvatarStage, {
      character: null,
      motionState: "idle",
      personaName: "Main",
    }),
  );
}

test("voice, speech, avatar and emotion catalogs share keys, placeholders and no Hangul outside ko", () => {
  const baseKeys = Object.keys(voiceAvatarCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(
      key.startsWith("speech.") ||
        key.startsWith("voice.") ||
        key.startsWith("avatar.") ||
        key.startsWith("emotion."),
      `key must be namespaced: ${key}`,
    );
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)]
      .map((match) => match[1])
      .sort();
  for (const locale of LOCALES) {
    const catalog = voiceAvatarCatalogs[locale];
    assert.deepEqual(Object.keys(catalog).sort(), baseKeys, `${locale} keys`);
    for (const key of baseKeys) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale}.${key} type`);
      assert.ok(value.trim().length > 0, `${locale}.${key} must not be empty`);
      assert.equal(value, value.trim(), `${locale}.${key} must be trimmed`);
      if (locale !== "ko") {
        assertNoHangul(value, `${locale}.${key}`);
      }
      assert.deepEqual(
        placeholderSets(value),
        placeholderSets(voiceAvatarCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("voice, speech, avatar and emotion keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(voiceAvatarCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = voiceAvatarCatalogs[locale][key];
      assert.equal(
        fullCatalogs[locale][key],
        expected,
        `${locale} full catalog ${key}`,
      );
      assert.equal(translate(key), expected, `${locale} t(${key})`);
      if (locale !== "ko") {
        assertNoHangul(translate(key), `${locale} t(${key})`);
      }
    }
  }
});

test("voice, speech, avatar and emotion UI sources contain no hardcoded Korean", () => {
  for (const file of [
    "characterSpeech.ts",
    "CharacterSpeechPanel.tsx",
    "SpeechPreviewPanel.tsx",
    "VoiceControls.tsx",
    "voice.ts",
    "voicePlayer.ts",
    "speechPerformance.ts",
    "AvatarStage.tsx",
  ]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(stripComments(source), file);
  }
});

test("voice recording indicator uses locale-independent state instead of parsing status text", () => {
  const appSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/App.tsx"),
    "utf8",
  );
  assert.equal(
    appSource.includes('includes("녹음")'),
    false,
    "App.tsx must not infer recording state from localized status strings",
  );
  assert.match(
    appSource,
    /\[voiceRecording,\s*setVoiceRecording\]\s*=\s*useState\(false\)/,
    "App.tsx must track recording with a dedicated boolean state",
  );
  assert.match(
    appSource,
    /onRecordingChange:\s*setVoiceRecording/,
    "App.tsx must pass setVoiceRecording to the voice controls",
  );
  assert.match(
    appSource,
    /voiceRecording\s*\?\s*t\("chat\.mic\.active"\)/,
    "App.tsx must derive the mic caption from the recording boolean",
  );

  const voiceControlsSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/VoiceControls.tsx"),
    "utf8",
  );
  assert.match(
    voiceControlsSource,
    /onRecordingChange\?:\s*\(recording:\s*boolean\)\s*=>\s*void/,
    "VoiceControls must expose an onRecordingChange callback",
  );
  assert.ok(
    voiceControlsSource.includes("onRecordingChangeRef.current?.(recording)"),
    "VoiceControls must report recording transitions to the callback",
  );
});

test("characterSpeech label getters and helpers localize at call time", () => {
  const labelMaps = [
    speech.VOCALIZATION_LABELS,
    speech.CANONICAL_EMOTION_LABELS,
    speech.INTENT_LABELS,
    speech.SITUATION_LABELS,
    speech.REQUIRED_FEATURE_LABELS,
  ];
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    for (const map of labelMaps) {
      const keys = Object.keys(map);
      assert.ok(keys.length > 0, label("label map"));
      for (const key of keys) {
        const value = map[key] ?? "";
        assert.ok(value.length > 0, label(`label ${key}`));
        if (locale !== "ko") assertNoHangul(value, label(`label ${key}`));
      }
    }

    const helpers: Array<[string, string]> = [
      ["feature", speech.featureNameLabel("language")],
      ["feature-unknown", speech.featureNameLabel("unknown_feature")],
      ["loss-applied", speech.lossOutcomeLabel("applied")],
      ["loss-approximate", speech.lossOutcomeLabel("approximate")],
      ["loss-omitted", speech.lossOutcomeLabel("omitted")],
      [
        "resolution-version",
        speech.resolutionOutcomeLabel({
          version_mismatch: true,
          text_fallback: true,
        }),
      ],
      [
        "resolution-fallback",
        speech.resolutionOutcomeLabel({
          version_mismatch: false,
          text_fallback: true,
        }),
      ],
      [
        "resolution-selected",
        speech.resolutionOutcomeLabel({
          version_mismatch: false,
          text_fallback: false,
        }),
      ],
      ["evidence-documented", speech.evidenceLabel("documented")],
      ["evidence-measured", speech.evidenceLabel("measured")],
      ["evidence-unverified", speech.evidenceLabel("unverified")],
      ["role-primary", speech.bindingRoleLabel("primary")],
      ["role-fallback", speech.bindingRoleLabel("fallback")],
      ["attempt-eligible", speech.attemptStatusLabel("eligible")],
      ["attempt-failed", speech.attemptStatusLabel("failed")],
      ["attempt-ineligible", speech.attemptStatusLabel("ineligible")],
      ["combination-native", speech.combinationStatusLabel("native")],
      ["combination-approximate", speech.combinationStatusLabel("approximate")],
      ["combination-emulated", speech.combinationStatusLabel("emulated")],
      ["combination-unsupported", speech.combinationStatusLabel("unsupported")],
      ["combination-matched", speech.combinationStatusLabel("matched")],
      ["combination-mismatch", speech.combinationStatusLabel("mismatch")],
      ["combination-unavailable", speech.combinationStatusLabel("unavailable")],
      ["combination-unknown", speech.combinationStatusLabel("unknown")],
      ["component-provider", speech.componentNameLabel("provider")],
      ["component-model", speech.componentNameLabel("model")],
      ["component-voice", speech.componentNameLabel("voice")],
      ["component-language", speech.componentNameLabel("language")],
      ["component-region", speech.componentNameLabel("region")],
      ["usage-succeeded", speech.usageOutcomeLabel("succeeded")],
      ["usage-failed", speech.usageOutcomeLabel("failed")],
      ["usage-text-fallback", speech.usageOutcomeLabel("text_fallback")],
      ["stage-resolve", speech.errorStageLabel("resolve")],
      ["stage-capabilities", speech.errorStageLabel("capabilities")],
      ["stage-synthesize", speech.errorStageLabel("synthesize")],
      ["reason-known", speech.reasonCodeLabel("tts_timeout")],
      ["reason-combination", speech.reasonCodeLabel("combination_unknown:voice")],
      [
        "reason-feature",
        speech.reasonCodeLabel("required_feature_unsatisfied:language"),
      ],
      ["reason-synthesis", speech.reasonCodeLabel("synthesis_failed:tts_failed")],
      ["reason-dsp", speech.reasonCodeLabel("dsp_disabled:rate")],
      ["reason-binding", speech.reasonCodeLabel("binding_failed:tts_failed")],
      ["reason-unknown", speech.reasonCodeLabel("unknown_internal_code")],
    ];
    for (const [name, value] of helpers) {
      assert.ok(value.length > 0, label(`helper ${name}`));
      if (locale !== "ko") assertNoHangul(value, label(`helper ${name}`));
    }
  }
});

test("voice API messages localize without leaking raw codes in all five languages", () => {
  const failureCodes = [
    "not_configured",
    "quota_unavailable",
    "quota_exhausted",
    "unsupported_model",
    "unsupported_option",
    "unsupported_format",
    "invalid_request",
    "invalid_response",
    "invalid_audio",
    "empty_audio",
    "authentication",
    "endpoint_blocked",
    "rate_limit",
    "timeout",
    "transport_error",
    "provider_error",
    "REQUEST_QUEUE_FULL",
    "provider_unavailable",
    "response_too_large",
    "audio_limit",
    "unexpected_code",
  ];
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    for (const mode of ["normal", "voice"] as const) {
      const hint = voiceFallbackHint(mode);
      assert.ok(hint.length > 0, label(`hint ${mode}`));
      if (locale !== "ko") assertNoHangul(hint, label(`hint ${mode}`));

      const stt = voiceFailedMessage(
        { stage: "stt", code: "empty_transcript" },
        mode,
      );
      assert.ok(stt.length > 0, label(`stt ${mode}`));
      if (locale !== "ko") assertNoHangul(stt, label(`stt ${mode}`));

      const generic = voiceFailedMessage({ stage: "stt", code: "timeout" }, mode);
      assert.ok(generic.length > 0, label(`generic ${mode}`));
      if (locale !== "ko") assertNoHangul(generic, label(`generic ${mode}`));
    }

    for (const code of failureCodes) {
      const message = voiceFailedMessage({ stage: "tts", code }, "normal");
      assert.ok(message.length > 0, label(`tts ${code}`));
      if (locale !== "ko") {
        assertNoHangul(message, label(`tts ${code}`));
      }
      assert.equal(
        message.includes("unexpected_code"),
        false,
        label(`tts raw code ${code}`),
      );
    }
  }
});

test("voice player and speech performance statuses localize in all five languages", () => {
  class FakeBufferSource {
    buffer: unknown = null;
    onended: (() => void) | null = null;
    connect(destination: unknown) {
      return destination;
    }
    start() {}
    stop() {}
  }
  class FakeAudioContext {
    state: AudioContextState = "running";
    currentTime = 0;
    destination = {};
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

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const context = new FakeAudioContext();
    const statuses: string[] = [];
    const player = new VoicePlayer(
      (status) => statuses.push(status),
      context as unknown as AudioContext,
    );
    player.prepare();
    player.begin();
    player.play(Buffer.from([1, 0, 2, 0]).toString("base64"));
    player.complete();
    context.currentTime = 1;
    for (const source of context.sources) source.onended?.();
    assert.ok(statuses.length > 0, label("player statuses"));
    for (const status of statuses) {
      assert.ok(status.length > 0, label("player status"));
      if (locale !== "ko") assertNoHangul(status, label("player status"));
    }

    const stops: (string | undefined)[] = [];
    const performanceStatuses: string[] = [];
    const fakePlayer = {
      currentTime: 0,
      play() {},
      complete() {},
      stop(status?: string) {
        stops.push(status);
        return false;
      },
      begin() {},
    };
    const performance = new SpeechPerformance({
      player: fakePlayer,
      owner: "text",
      onStatus: (status) => performanceStatuses.push(status),
    });
    performance.beginGeneration("gen-1");
    performance.handleEvent({
      type: "speech.completed",
      payload: { generation_id: "gen-1", text_fallback: true },
    });
    performance.beginGeneration("gen-2");
    performance.handleEvent({
      type: "speech.stopped",
      payload: { generation_id: "gen-2" },
    });
    for (const status of [...performanceStatuses, ...stops]) {
      assert.ok(status && status.length > 0, label("performance status"));
      if (locale !== "ko") assertNoHangul(status, label("performance status"));
    }
  }
});

test("speech, voice and avatar components render localized copy in all five languages", () => {
  const panelTitleKey = catalogKey(/^speech\.(panel|profile)\.title$/);
  const previewTitleKey = catalogKey(/^speech\.preview\.title$/);
  const voiceDockKey = catalogKey(/^voice\.dock\.aria$/);
  const avatarStageKey = catalogKey(/^avatar\.stage\.aria$/);

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const speechPanel = renderCharacterSpeechPanel();
    assertRendered(speechPanel, translate(panelTitleKey), label("CharacterSpeechPanel"));
    if (locale !== "ko") assertNoHangul(speechPanel, label("CharacterSpeechPanel"));

    const previewPanel = renderSpeechPreviewPanel();
    assertRendered(previewPanel, translate(previewTitleKey), label("SpeechPreviewPanel"));
    if (locale !== "ko") assertNoHangul(previewPanel, label("SpeechPreviewPanel"));

    const voiceControls = renderVoiceControls();
    assertRendered(voiceControls, translate(voiceDockKey), label("VoiceControls"));
    if (locale !== "ko") assertNoHangul(voiceControls, label("VoiceControls"));

    const avatarStage = renderAvatarStage();
    assertRendered(avatarStage, translate(avatarStageKey), label("AvatarStage"));
    if (locale !== "ko") assertNoHangul(avatarStage, label("AvatarStage"));
  }
});

test("changing UI locale does not mutate speech, STT or TTS language settings", () => {
  const profile = {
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
    fallback_bindings: [
      {
        role: "fallback",
        provider_id: "provider-1",
        model_id: "tts-model",
        voice: "voice-a",
        language: "ko-KR",
        region: "ap-northeast-2",
        configuration_version: 3,
      },
    ],
    updated_at: "2026-12-25T00:00:00Z",
  };
  const snapshot = structuredClone(profile);

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const update = speech.speechProfileUpdate(profile) as {
      baseline: { language: string };
      fallback_bindings: { language: string | null }[];
    };
    assert.equal(
      update.baseline.language,
      "ko-KR",
      `${locale} baseline language preserved`,
    );
    assert.equal(
      update.fallback_bindings[0]?.language,
      "ko-KR",
      `${locale} fallback binding language preserved`,
    );
    assert.deepEqual(profile, snapshot, `${locale} profile not mutated`);

    const frames: string[] = [];
    const voice = new VoiceSession(
      (frame) => frames.push(frame),
      () => {},
    );
    voice.start({ sample_rate: 24000, speech: true, mode: "sfw" });
    const start = JSON.parse(frames[0] ?? "{}") as {
      type: string;
      payload: Record<string, unknown>;
    };
    assert.equal(start.type, "voice.start", `${locale} voice.start type`);
    assert.deepEqual(
      start.payload,
      { sample_rate: 24000, speech: true, mode: "sfw" },
      `${locale} voice.start payload keeps voice settings independent of locale`,
    );
    assert.equal("language" in start.payload, false, `${locale} no language field`);
    assert.equal("locale" in start.payload, false, `${locale} no locale field`);
    voice.cancel();
  }

  const panelSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/CharacterSpeechPanel.tsx"),
    "utf8",
  );
  assert.ok(
    panelSource.includes("value={draft.baseline.language}"),
    "CharacterSpeechPanel keeps the baseline language input bound to stored data",
  );
  assert.ok(
    panelSource.includes('value={binding.language ?? ""}'),
    "CharacterSpeechPanel keeps the fallback binding language input bound to stored data",
  );
});
