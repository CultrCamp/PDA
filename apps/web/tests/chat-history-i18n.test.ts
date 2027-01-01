import assert from "node:assert/strict";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// VoiceControls is localized separately (out of scope for this wave); isolate
// ChatComposer's own copy so the no-Korean checks cover this wave's scope.
function stubVoiceControls() {
  const virtualId = "\0virtual:voice-controls-stub";
  return {
    name: "stub-voice-controls",
    enforce: "pre" as const,
    resolveId(source: string, importer: string | undefined) {
      if (
        importer !== undefined &&
        importer.replaceAll("\\", "/").endsWith("/src/ChatComposer.tsx") &&
        (source === "./VoiceControls" || source.endsWith("/VoiceControls"))
      ) {
        return virtualId;
      }
      return null;
    },
    load(id: string) {
      if (id !== virtualId) return null;
      return [
        'import React from "react";',
        "export function VoiceControls() {",
        '  return React.createElement("div", { "data-test-stub": "voice-controls" });',
        "}",
      ].join("\n");
    },
  };
}

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
  plugins: [stubVoiceControls()],
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const INTL_LOCALES: Record<SupportedLocale, string> = {
  ko: "ko-KR",
  ja: "ja-JP",
  "zh-CN": "zh-CN",
  "zh-TW": "zh-TW",
  en: "en-US",
};
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const formatModule = await vite.ssrLoadModule("/src/serverTimezoneFormat.ts");
const dateGroupsModule = await vite.ssrLoadModule("/src/dateGroups.ts");
const chatTurnModule = await vite.ssrLoadModule("/src/chatTurn.ts");
const timezoneContextModule = await vite.ssrLoadModule("/src/ServerTimezoneContext.tsx");
const chatComposerModule = await vite.ssrLoadModule("/src/ChatComposer.tsx");
const chatSheetHandleModule = await vite.ssrLoadModule("/src/ChatSheetHandle.tsx");
const chatMessagesModule = await vite.ssrLoadModule("/src/ChatMessages.tsx");
const attachmentChipModule = await vite.ssrLoadModule("/src/ui/AttachmentChip.tsx");
const widgetFrameModule = await vite.ssrLoadModule("/src/WidgetFrame.tsx");
const historyViewModule = await vite.ssrLoadModule("/src/HistoryView.tsx");
const historyCatalogModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/history.ts",
);

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const { formatDateTimeInZone, formatTimeInZone, formatIsoDateInZone } = formatModule as {
  formatDateTimeInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
    locale?: SupportedLocale,
  ) => string;
  formatTimeInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
    locale?: SupportedLocale,
  ) => string;
  formatIsoDateInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
  ) => string | null;
};

const {
  dateGroupLabel,
  groupByDate,
  serverTimezoneLabel,
  unconfirmedDateGroupLabel,
} = dateGroupsModule as {
  dateGroupLabel: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
    now?: Date,
    unconfirmedTimezoneLabel?: string,
  ) => string;
  groupByDate: <T>(
    items: readonly T[],
    dateOf: (item: T) => string | null | undefined,
    timeZone: string | null | undefined,
    now?: Date,
    unconfirmedTimezoneLabel?: string,
  ) => Array<[string, T[]]>;
  serverTimezoneLabel: (
    timeZone: string | null | undefined,
    instant?: Date,
  ) => string;
  unconfirmedDateGroupLabel: (status: string) => string;
};

const { replyFailureMessage } = chatTurnModule as {
  replyFailureMessage: (code: string | null | undefined) => string;
};

const { ServerTimezoneProvider } = timezoneContextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    initialState?: {
      status: string;
      timezone: string | null;
      version: number | null;
      error: string | null;
    };
    children: React.ReactNode;
  }>;
};

const { ChatComposer } = chatComposerModule as {
  ChatComposer: React.ComponentType<Record<string, unknown>>;
};

const { ChatSheetHandle } = chatSheetHandleModule as {
  ChatSheetHandle: React.ComponentType<{
    workspaceRef: React.RefObject<HTMLElement | null>;
    paneRef: React.RefObject<HTMLElement | null>;
    enabled: boolean;
  }>;
};

const { ChatMessages } = chatMessagesModule as {
  ChatMessages: React.ComponentType<Record<string, unknown>>;
};

const { AttachmentChip } = attachmentChipModule as {
  AttachmentChip: React.ComponentType<Record<string, unknown>>;
};

const { WidgetFrame } = widgetFrameModule as {
  WidgetFrame: React.ComponentType<Record<string, unknown>>;
};

const { HistoryView } = historyViewModule as {
  HistoryView: React.ComponentType<Record<string, unknown>>;
};

const { historyCatalogs } = historyCatalogModule as {
  historyCatalogs: Record<SupportedLocale, Record<string, string>>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertNoHangul(markup: string, label: string): void {
  const match = HANGUL.exec(markup);
  assert.equal(
    match,
    null,
    `${label} must not render hardcoded Korean: ${
      match ? markup.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function assertIncludes(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 400)}`,
  );
}

function withTimezone(element: React.ReactNode, timezone = "Asia/Seoul"): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: { status: "ready", timezone, version: 1, error: null },
      },
      element,
    ),
  );
}

function makeAttachment(overrides: Record<string, unknown> = {}) {
  return {
    id: "attachment-1",
    filename: "notes.txt",
    kind: "text",
    mime: "text/plain",
    size: 128,
    content_hash: "0".repeat(64),
    consent: true,
    persistence: true,
    status: "attached",
    expires_at: "2027-01-23T02:00:00Z",
    expired: false,
    created_at: "2026-12-26T00:00:00Z",
    ...overrides,
  };
}

function makeMessage(overrides: Record<string, unknown> = {}) {
  return {
    id: "message-1",
    turn_id: "turn-1",
    sequence: 1,
    role: "user",
    text: "User input stays verbatim 123",
    state: "succeeded",
    error_code: null,
    created_at: "2026-06-15T18:30:00Z",
    ...overrides,
  };
}

function renderComposer(): string {
  return withTimezone(
    React.createElement(ChatComposer, {
      notice: "",
      draft: "",
      onDraftChange: () => {},
      onSubmit: () => {},
      conversation: { id: "conversation-1", persona_name: "Main" },
      busy: false,
      chatMode: "normal",
      micCaption: "",
      retentionDays: 30,
      attachments: {
        items: [makeAttachment({ status: "uploaded", expires_at: null })],
        limits: {
          max_bytes: 1024,
          max_per_message: 2,
          upload_ttl_seconds: 3600,
          allowed: [],
        },
        attaching: false,
        onFiles: () => {},
        onRemove: () => {},
      },
      voice: {
        disabled: false,
        cancelSignal: 0,
        speechEnabled: false,
        mode: "normal",
        status: "",
        onStatus: () => {},
      },
      capture: {
        status: "idle",
        kind: null,
        capabilities: {
          camera: { supported: true },
          screen: { supported: true },
          faceDetector: "fallback",
        },
        maskSensitiveAreas: false,
        onMaskSensitiveAreasChange: () => {},
        onStart: () => {},
        onStop: () => {},
      },
    }),
  );
}

function renderChatSheetHandle(): string {
  return renderToStaticMarkup(
    React.createElement(ChatSheetHandle, {
      workspaceRef: React.createRef<HTMLElement>(),
      paneRef: React.createRef<HTMLElement>(),
      enabled: true,
    }),
  );
}

function renderChatMessages(
  userText: string,
  assistantText: string | undefined,
  failed = false,
): string {
  const latestTurn = makeMessage({
    text: userText,
    state: failed ? "failed" : "succeeded",
    error_code: failed ? "timeout" : null,
  });
  const reply = assistantText
    ? makeMessage({
        id: "message-2",
        sequence: 2,
        role: "assistant",
        text: assistantText,
      })
    : undefined;
  return withTimezone(
    React.createElement(ChatMessages, {
      latestTurn,
      reply,
      partial: undefined,
      inProgress: false,
      cancelling: [],
      onCancel: () => {},
      authDenied: false,
      loadError: false,
      conversation: { id: "conversation-1", persona_name: "Main" },
      onReconnect: () => {},
    }),
  );
}

function renderAttachmentChip(): string {
  return withTimezone(React.createElement(AttachmentChip, { attachment: makeAttachment() }));
}

function renderWidgetFrame(): string {
  return renderToStaticMarkup(
    React.createElement(WidgetFrame, {
      part: {
        type: "widget",
        widget_id: "card",
        mode: "template",
        html: "<p>ok</p>",
        template_hash: "a".repeat(64),
        widget_version: 1,
      },
    }),
  );
}

function renderHistoryView(backendMode: "normal" | "degraded" = "normal"): string {
  return withTimezone(
    React.createElement(HistoryView, {
      online: true,
      backendMode,
      onReturnToActive: () => {},
    }),
  );
}

test("chat, history, date and chatTurn UI renders localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const composer = renderComposer();
    for (const key of [
      "chat.composer.messageLabel",
      "chat.composer.placeholder",
      "chat.composer.attach",
      "chat.composer.send",
      "chat.capture.camera",
      "chat.capture.screen",
      "chat.composer.attachmentsLabel",
      "attachment.kind.text",
      "attachment.remove",
    ]) {
      assertIncludes(composer, translate(key), label(`ChatComposer ${key}`));
    }
    assert.ok(
      composer.includes('data-test-stub="voice-controls"'),
      `${locale} ChatComposer isolates the out-of-scope VoiceControls copy`,
    );

    const sheetHandle = renderChatSheetHandle();
    assertIncludes(
      sheetHandle,
      translate("chat.sheet.resizeHandle"),
      label("ChatSheetHandle resize handle"),
    );

    const messages = renderChatMessages(
      "User input stays verbatim 123",
      "Assistant reply stays verbatim 456",
    );
    for (const key of ["chat.messages.userCaption", "chat.messages.agentCaption"]) {
      assertIncludes(messages, translate(key), label(`ChatMessages ${key}`));
    }
    assertIncludes(
      messages,
      formatTimeInZone("2026-06-15T18:30:00Z", "Asia/Seoul"),
      label("ChatMessages time"),
    );

    const failedMessages = renderChatMessages("User input stays verbatim 123", undefined, true);
    assertIncludes(
      failedMessages,
      translate("chatTurn.timeout"),
      label("ChatMessages failure"),
    );

    const chip = renderAttachmentChip();
    for (const key of ["attachment.kind.text", "attachment.status.attached", "attachment.download"]) {
      assertIncludes(chip, translate(key), label(`AttachmentChip ${key}`));
    }
    assertIncludes(
      chip,
      translate("attachment.expiry", {
        date: formatIsoDateInZone("2027-01-23T02:00:00Z", "Asia/Seoul") ?? "-",
      }),
      label("AttachmentChip expiry"),
    );
    assertIncludes(chip, "notes.txt", label("AttachmentChip filename"));

    const widget = renderWidgetFrame();
    assertIncludes(
      widget,
      translate("widget.titleWithId", { id: "card" }),
      label("WidgetFrame title"),
    );

    const history = renderHistoryView();
    const timezoneLabel = serverTimezoneLabel("Asia/Seoul");
    for (const key of [
      "history.title",
      "history.refresh",
      "history.newChat",
      "history.search",
      "history.reset",
      "history.searchQueryLabel",
      "history.searchPlaceholder",
      "history.originalCharacter",
      "history.fromDateLabel",
      "history.toDateLabel",
      "history.ephemeralNote",
      "history.viewNote",
      "history.loadingMessages",
      "history.selectConversationHint",
      "history.filterLabel",
      "history.preset.all",
      "history.preset.7d",
      "history.preset.30d",
      "history.preset.custom",
    ]) {
      assertIncludes(history, translate(key), label(`HistoryView ${key}`));
    }
    assertIncludes(history, timezoneLabel, label("HistoryView server timezone"));
    assertIncludes(history, translate("history.retentionRetainedBadge", { days: 30 }), label("HistoryView retention"));
    assertIncludes(history, translate("history.retentionBadge", { days: 30 }), label("HistoryView mobile retention"));

    const degradedHistory = renderHistoryView("degraded");
    assertIncludes(
      degradedHistory,
      translate("history.degradedBanner"),
      label("HistoryView degraded banner"),
    );

    if (locale === "ko") {
      assert.ok(history.includes("대화 이력"));
      assert.ok(history.includes("새로고침"));
      assert.ok(composer.includes("첨부"));
      assert.ok(messages.includes("내 발화"));
      assert.ok(chip.includes("만료 2027-01-23"));
      assert.equal(
        translate("history.degradedBanner"),
        "응답이 지연될 수 있습니다. 이력 조회는 계속 사용할 수 있으며, 문제가 지속되면 새로고침해 주세요.",
      );
    } else {
      assertNoHangul(composer, label("ChatComposer"));
      assertNoHangul(sheetHandle, label("ChatSheetHandle"));
      assertNoHangul(messages, label("ChatMessages"));
      assertNoHangul(failedMessages, label("ChatMessages failure"));
      assertNoHangul(chip, label("AttachmentChip"));
      assertNoHangul(widget, label("WidgetFrame"));
      assertNoHangul(history, label("HistoryView"));
      assertNoHangul(degradedHistory, label("HistoryView degraded"));
      assert.equal(HANGUL.test(timezoneLabel), false, `${locale} timezone label: ${timezoneLabel}`);
    }
  }
});

test("dateGroups localize today/yesterday, formatted dates and timezone labels without changing service-timezone grouping", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const now = new Date("2026-12-27T15:30:00Z");
    // Seoul is already 2026-12-28 00:30; New York is still 2026-12-27 10:30.
    assert.equal(
      dateGroupLabel("2026-12-27T14:50:00Z", "Asia/Seoul", now),
      translate("date.yesterday"),
      `${locale} Seoul yesterday`,
    );
    assert.equal(
      dateGroupLabel("2026-12-27T14:50:00Z", "America/New_York", now),
      translate("date.today"),
      `${locale} New York today`,
    );
    assert.equal(
      dateGroupLabel("2026-12-27T15:10:00Z", "Asia/Seoul", now),
      translate("date.today"),
      `${locale} Seoul today`,
    );
    assert.equal(dateGroupLabel(null, "Asia/Seoul", now), translate("date.none"));
    assert.equal(
      dateGroupLabel("2026-12-27T14:50:00Z", null, now, translate("date.unconfirmedLoading")),
      translate("date.unconfirmedLoading"),
    );
    assert.equal(unconfirmedDateGroupLabel("loading"), translate("date.unconfirmedLoading"));
    assert.equal(unconfirmedDateGroupLabel("error"), translate("date.unconfirmedError"));

    const later = new Date("2026-12-30T12:00:00Z");
    const seoulDate = dateGroupLabel("2026-12-27T16:30:00Z", "Asia/Seoul", later);
    const newYorkDate = dateGroupLabel("2026-12-27T16:30:00Z", "America/New_York", later);
    const expected = (year: number, month: number, day: number) =>
      new Intl.DateTimeFormat(locale, {
        year: "numeric",
        month: "long",
        day: "numeric",
        timeZone: "UTC",
      }).format(new Date(Date.UTC(year, month - 1, day)));
    assert.equal(seoulDate, expected(2026, 12, 28), `${locale} Seoul date`);
    assert.equal(newYorkDate, expected(2026, 12, 27), `${locale} New York date`);
    assert.notEqual(seoulDate, newYorkDate, `${locale} must keep the service timezone`);

    const grouped = groupByDate(
      [
        { id: "a", at: "2026-12-27T14:50:00Z" },
        { id: "b", at: "2026-12-27T16:30:00Z" },
      ],
      (item) => item.at,
      "Asia/Seoul",
      later,
    ).map(([groupLabel, group]) => [groupLabel, group.map((item) => item.id)]);
    assert.deepEqual(
      grouped,
      [
        [expected(2026, 12, 27), ["a"]],
        [expected(2026, 12, 28), ["b"]],
      ],
      `${locale} groupByDate`,
    );

    const winter = new Date("2026-01-15T12:00:00Z");
    assert.equal(
      serverTimezoneLabel("Asia/Seoul", winter),
      translate("date.timezoneWithOffset", { timezone: "Asia/Seoul", offset: "UTC+9" }),
      `${locale} timezone with offset`,
    );
    assert.equal(
      serverTimezoneLabel("Asia/Seoul", new Date("invalid")),
      translate("date.timezone", { timezone: "Asia/Seoul" }),
      `${locale} timezone without offset`,
    );
    assert.equal(
      serverTimezoneLabel(null, winter),
      translate("server.timezone.unavailable"),
      `${locale} timezone unavailable`,
    );

    if (locale === "ko") {
      assert.equal(seoulDate, "2026년 12월 28일");
      assert.equal(newYorkDate, "2026년 12월 27일");
      assert.equal(translate("date.today"), "오늘");
      assert.equal(translate("date.yesterday"), "어제");
      assert.equal(
        serverTimezoneLabel("Asia/Seoul", winter),
        "Asia/Seoul (UTC+9) 기준",
      );
    } else {
      for (const value of [
        seoulDate,
        newYorkDate,
        translate("date.today"),
        translate("date.yesterday"),
        translate("date.none"),
        translate("date.unconfirmedLoading"),
        translate("date.unconfirmedError"),
        translate("date.timezoneWithOffset", { timezone: "Asia/Seoul", offset: "UTC+9" }),
        translate("date.timezone", { timezone: "Asia/Seoul" }),
        serverTimezoneLabel(null, winter),
      ]) {
        assert.equal(HANGUL.test(value), false, `${locale} must not contain Korean: ${value}`);
      }
    }
  }
});

test("serverTimezoneFormat follows the UI locale while preserving the explicit service timezone", () => {
  const instant = "2026-06-15T18:30:00Z";
  const date = new Date(instant);
  const dateTimeOutputs = new Map<SupportedLocale, string>();

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const intlLocale = INTL_LOCALES[locale];
    const expectedSeoulDateTime = new Intl.DateTimeFormat(intlLocale, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Seoul",
    }).format(date);
    const expectedNewYorkDateTime = new Intl.DateTimeFormat(intlLocale, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "America/New_York",
    }).format(date);
    assert.equal(
      formatDateTimeInZone(instant, "Asia/Seoul"),
      expectedSeoulDateTime,
      `${locale} Seoul date-time`,
    );
    assert.equal(
      formatDateTimeInZone(instant, "America/New_York"),
      expectedNewYorkDateTime,
      `${locale} New York date-time`,
    );
    assert.notEqual(
      formatDateTimeInZone(instant, "Asia/Seoul"),
      formatDateTimeInZone(instant, "America/New_York"),
      `${locale} must keep the explicit service timezone`,
    );

    const expectedSeoulTime = new Intl.DateTimeFormat(intlLocale, {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "Asia/Seoul",
    }).format(date);
    const expectedNewYorkTime = new Intl.DateTimeFormat(intlLocale, {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "America/New_York",
    }).format(date);
    assert.equal(
      formatTimeInZone(instant, "Asia/Seoul"),
      expectedSeoulTime,
      `${locale} Seoul time`,
    );
    assert.equal(
      formatTimeInZone(instant, "America/New_York"),
      expectedNewYorkTime,
      `${locale} New York time`,
    );
    assert.notEqual(
      formatTimeInZone(instant, "Asia/Seoul"),
      formatTimeInZone(instant, "America/New_York"),
      `${locale} must keep the explicit service timezone for times`,
    );

    const output = formatDateTimeInZone(instant, "Asia/Seoul");
    dateTimeOutputs.set(locale, output);
    if (locale !== "ko") {
      assert.equal(HANGUL.test(output), false, `${locale} formatted date must not contain Korean: ${output}`);
      assert.equal(
        HANGUL.test(formatTimeInZone(instant, "Asia/Seoul")),
        false,
        `${locale} formatted time must not contain Korean`,
      );
    }
  }

  // Locale actually changes the formatting of the same instant and timezone.
  assert.notEqual(dateTimeOutputs.get("ko"), dateTimeOutputs.get("en"));
  assert.notEqual(dateTimeOutputs.get("ko"), dateTimeOutputs.get("ja"));
  assert.notEqual(dateTimeOutputs.get("en"), dateTimeOutputs.get("ja"));

  // Default ko output stays identical to the previous hardcoded ko-KR formatter.
  setLocale("ko", { persistCache: false });
  assert.equal(
    formatDateTimeInZone(instant, "Asia/Seoul"),
    new Intl.DateTimeFormat("ko-KR", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    formatTimeInZone(instant, "Asia/Seoul"),
    new Intl.DateTimeFormat("ko-KR", {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "Asia/Seoul",
    }).format(date),
  );

  // An explicit locale override still honors the explicit timezone.
  assert.equal(
    formatDateTimeInZone(instant, "Asia/Seoul", "ja"),
    new Intl.DateTimeFormat("ja-JP", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    formatDateTimeInZone(instant, "America/New_York", "ja"),
    new Intl.DateTimeFormat("ja-JP", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "America/New_York",
    }).format(date),
  );
});

test("chatTurn reply failure messages localize in all five languages", () => {
  const keyByCode: Record<string, string> = {
    rate_limited: "chatTurn.rate_limited",
    timeout: "chatTurn.timeout",
    unsupported_model: "chatTurn.unsupported_model",
    auth_failed: "chatTurn.auth_failed",
    endpoint_blocked: "chatTurn.endpoint_blocked",
    endpoint_unresolved: "chatTurn.endpoint_unresolved",
    provider_busy: "chatTurn.provider_busy",
    REQUEST_QUEUE_FULL: "chatTurn.queueFull",
  };
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const [code, key] of Object.entries(keyByCode)) {
      const message = replyFailureMessage(code);
      assert.equal(message, translate(key), `${locale} ${code}`);
      if (locale !== "ko") {
        assert.equal(HANGUL.test(message), false, `${locale} ${code}: ${message}`);
      }
    }
    assert.equal(replyFailureMessage("unknown_code"), translate("chatTurn.default"));
    assert.equal(replyFailureMessage(null), translate("chatTurn.default"));
    assert.equal(replyFailureMessage(undefined), translate("chatTurn.default"));
    if (locale === "ko") {
      assert.equal(
        replyFailureMessage("rate_limited"),
        "요청이 많아 응답을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.",
      );
      assert.equal(
        replyFailureMessage("timeout"),
        "응답 시간이 초과되었습니다. 다시 시도해 주세요.",
      );
      assert.equal(
        replyFailureMessage("provider_error"),
        "응답을 작성하지 못했습니다. 다시 메시지를 보내 주세요.",
      );
    } else {
      assert.equal(
        HANGUL.test(replyFailureMessage("provider_error")),
        false,
        `${locale} default failure message`,
      );
    }
  }
});

test("chatTurn tool failure messages localize in all five languages", () => {
  const keyByCode: Record<string, string> = {
    immutable_deny: "chatTurn.tool.immutable_deny",
    tool_disabled: "chatTurn.tool.tool_disabled",
    tool_scope_denied: "chatTurn.tool.tool_scope_denied",
    resource_scope_denied: "chatTurn.tool.resource_scope_denied",
    tool_timeout: "chatTurn.tool.tool_timeout",
    tool_adapter_failed: "chatTurn.tool.tool_adapter_failed",
    tool_unavailable: "chatTurn.tool.tool_unavailable",
    transport_unavailable: "chatTurn.tool.transport_unavailable",
    tool_call_limit_exceeded: "chatTurn.tool.tool_call_limit_exceeded",
    model_step_limit_exceeded: "chatTurn.tool.model_step_limit_exceeded",
    invalid_arguments: "chatTurn.tool.invalid_arguments",
    tool_schema_invalid: "chatTurn.tool.tool_schema_invalid",
    tool_output_invalid: "chatTurn.tool.tool_output_invalid",
    tool_input_required: "chatTurn.tool.tool_input_required",
    unknown_tool: "chatTurn.tool.unknown_tool",
    mail_read_only: "chatTurn.tool.mail_read_only",
    permission_filter_denied: "chatTurn.tool.permission_filter_denied",
    malformed_tool_call: "chatTurn.tool.malformed_tool_call",
    tool_outcome_unknown: "chatTurn.tool.tool_outcome_unknown",
  };
  const prefixedByCode: Record<string, string> = {
    mail_account_access_denied: "chatTurn.tool.mail_read_only",
    mail_policy_write_not_allowed: "chatTurn.tool.mail_read_only",
    permission_filter_unavailable: "chatTurn.tool.permission_filter_denied",
    integration_changed: "chatTurn.tool.tool_unavailable",
    tool_call_expired: "chatTurn.tool.tool_unavailable",
  };
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const defaultMessage = translate("chatTurn.default");
    for (const [code, key] of [
      ...Object.entries(keyByCode),
      ...Object.entries(prefixedByCode),
    ]) {
      const message = replyFailureMessage(code);
      assert.equal(message, translate(key), `${locale} ${code}`);
      assert.notEqual(
        message,
        defaultMessage,
        `${locale} ${code} must not fall back to chatTurn.default`,
      );
      assert.ok(message.trim().length > 0, `${locale} ${code} must not be empty`);
      if (locale !== "ko") {
        assert.equal(HANGUL.test(message), false, `${locale} ${code}: ${message}`);
      }
    }
    assert.notEqual(
      replyFailureMessage("immutable_deny"),
      replyFailureMessage("tool_timeout"),
      `${locale} tool failure codes must map to distinct messages`,
    );
    assert.notEqual(
      replyFailureMessage("resource_scope_denied"),
      replyFailureMessage("tool_call_limit_exceeded"),
      `${locale} tool failure codes must map to distinct messages`,
    );
  }
});

test("user input and assistant replies stay verbatim in every locale", () => {
  const userText = "User input stays verbatim 123";
  const assistantText = "Assistant reply stays verbatim 456";
  const koreanUserText = "사용자 입력 원문 유지";
  const koreanAssistantText = "에이전트 응답 원문 유지";
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const html = renderChatMessages(userText, assistantText);
    assert.ok(html.includes(userText), `${locale} must keep user input verbatim`);
    assert.ok(html.includes(assistantText), `${locale} must keep the assistant reply verbatim`);

    const koreanHtml = renderChatMessages(koreanUserText, koreanAssistantText);
    assert.ok(koreanHtml.includes(koreanUserText), `${locale} must keep Korean user input verbatim`);
    assert.ok(
      koreanHtml.includes(koreanAssistantText),
      `${locale} must keep the Korean assistant reply verbatim`,
    );
  }
});

test("history, date and chatTurn catalogs contain no Hangul outside ko", () => {
  for (const locale of LOCALES) {
    if (locale === "ko") continue;
    const catalog = historyCatalogs[locale];
    assert.ok(Object.keys(catalog).length > 0, `${locale} catalog must not be empty`);
    for (const [key, value] of Object.entries(catalog)) {
      assert.equal(
        HANGUL.test(value),
        false,
        `${locale} ${key} must not contain Korean: ${value}`,
      );
    }
  }
});
