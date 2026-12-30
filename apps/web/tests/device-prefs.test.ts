import assert from "node:assert/strict";
import test from "node:test";
import {
  isSpeechEnabledMode,
  isVoiceMode,
  readChatMode,
  readChatSheetRatio,
  readSidebarCollapsed,
  toServerChatMode,
  writeChatMode,
  writeChatSheetRatio,
  writeSidebarCollapsed,
} from "../src/devicePrefs.ts";

function createMemoryStorage() {
  const values = new Map<string, string>();
  return {
    getItem(key: string) {
      return values.has(key) ? (values.get(key) as string) : null;
    },
    setItem(key: string, value: string) {
      values.set(key, value);
    },
    removeItem(key: string) {
      values.delete(key);
    },
  };
}

function withWindow<T>(windowValue: unknown, run: () => T): T {
  const globals = globalThis as { window?: unknown };
  const previous = globals.window;
  globals.window = windowValue;
  try {
    return run();
  } finally {
    if (previous === undefined) {
      delete globals.window;
    } else {
      globals.window = previous;
    }
  }
}

function withoutWindow<T>(run: () => T): T {
  const globals = globalThis as { window?: unknown };
  const previous = globals.window;
  delete globals.window;
  try {
    return run();
  } finally {
    if (previous !== undefined) {
      globals.window = previous;
    }
  }
}

test("chat mode defaults to normal without stored preferences or window", () => {
  const storage = createMemoryStorage();
  withWindow({ localStorage: storage }, () => {
    assert.equal(readChatMode(), "normal");
  });
  withoutWindow(() => {
    assert.equal(readChatMode(), "normal");
    assert.doesNotThrow(() => writeChatMode("sfw"));
    assert.equal(readChatMode(), "normal");
  });
});

test("chat mode sfw, voice and normal round-trip through device-local storage", () => {
  const storage = createMemoryStorage();
  withWindow({ localStorage: storage }, () => {
    writeChatMode("sfw");
    assert.equal(readChatMode(), "sfw");
    writeChatMode("voice");
    assert.equal(readChatMode(), "voice");
    writeChatMode("normal");
    assert.equal(readChatMode(), "normal");
  });
});

test("chat mode helpers keep speech enabled for voice and map voice to normal server mode", () => {
  assert.equal(isSpeechEnabledMode("normal"), true);
  assert.equal(isSpeechEnabledMode("voice"), true);
  assert.equal(isSpeechEnabledMode("sfw"), false);
  assert.equal(isVoiceMode("normal"), false);
  assert.equal(isVoiceMode("sfw"), false);
  assert.equal(isVoiceMode("voice"), true);
  assert.equal(toServerChatMode("normal"), "normal");
  assert.equal(toServerChatMode("voice"), "normal");
  assert.equal(toServerChatMode("sfw"), "sfw");
});

test("unknown stored chat mode falls back to normal", () => {
  for (const stored of ["", "SFW", "unsupported", "null", "{}"]) {
    const storage = createMemoryStorage();
    storage.setItem("pda:chat-mode", stored);
    withWindow({ localStorage: storage }, () => {
      assert.equal(readChatMode(), "normal");
    });
  }
});

test("storage failures do not throw for chat mode or sidebar preferences", () => {
  const throwingStorage = {
    getItem() {
      throw new Error("storage blocked");
    },
    setItem() {
      throw new Error("storage blocked");
    },
    removeItem() {
      throw new Error("storage blocked");
    },
  };
  withWindow({ localStorage: throwingStorage }, () => {
    assert.equal(readChatMode(), "normal");
    assert.doesNotThrow(() => writeChatMode("sfw"));
    assert.equal(readChatMode(), "normal");
    assert.equal(readSidebarCollapsed(), false);
    assert.doesNotThrow(() => writeSidebarCollapsed(true));
    assert.equal(readSidebarCollapsed(), false);
    assert.equal(readChatSheetRatio(), null);
    assert.doesNotThrow(() => writeChatSheetRatio(0.6));
    assert.doesNotThrow(() => writeChatSheetRatio(null));
    assert.equal(readChatSheetRatio(), null);
  });
});

test("chat sheet ratio round-trips and rejects invalid stored values", () => {
  const storage = createMemoryStorage();
  withWindow({ localStorage: storage }, () => {
    assert.equal(readChatSheetRatio(), null);
    writeChatSheetRatio(0.625);
    assert.equal(readChatSheetRatio(), 0.625);
    writeChatSheetRatio(1);
    assert.equal(readChatSheetRatio(), 1);
    writeChatSheetRatio(null);
    assert.equal(readChatSheetRatio(), null);
  });
  for (const stored of ["", "0", "-0.5", "1.5", "abc", "NaN", "Infinity"]) {
    const invalidStorage = createMemoryStorage();
    invalidStorage.setItem("pda:chat-sheet-ratio", stored);
    withWindow({ localStorage: invalidStorage }, () => {
      assert.equal(readChatSheetRatio(), null, stored);
    });
  }
  withWindow({ localStorage: createMemoryStorage() }, () => {
    writeChatSheetRatio(0);
    writeChatSheetRatio(-1);
    writeChatSheetRatio(2);
    writeChatSheetRatio(Number.NaN);
    assert.equal(readChatSheetRatio(), null);
  });
  withoutWindow(() => {
    assert.equal(readChatSheetRatio(), null);
    assert.doesNotThrow(() => writeChatSheetRatio(0.5));
    assert.doesNotThrow(() => writeChatSheetRatio(null));
  });
});

test("sidebar collapsed preference round-trips independently from chat mode", () => {
  const storage = createMemoryStorage();
  withWindow({ localStorage: storage }, () => {
    assert.equal(readSidebarCollapsed(), false);
    assert.equal(readChatMode(), "normal");

    writeSidebarCollapsed(true);
    assert.equal(readSidebarCollapsed(), true);
    assert.equal(readChatMode(), "normal");

    writeChatMode("sfw");
    assert.equal(readChatMode(), "sfw");
    writeChatMode("voice");
    assert.equal(readChatMode(), "voice");
    assert.equal(readSidebarCollapsed(), true);

    writeSidebarCollapsed(false);
    assert.equal(readSidebarCollapsed(), false);
    assert.equal(readChatMode(), "voice");
  });
});
