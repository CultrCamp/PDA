// Device-local UI preferences (never synced across devices).

export type ChatMode = "normal" | "sfw" | "voice";
export type ServerChatMode = "normal" | "sfw";

export function isSpeechEnabledMode(mode: ChatMode): boolean {
  return mode !== "sfw";
}

export function isVoiceMode(mode: ChatMode): boolean {
  return mode === "voice";
}

export function toServerChatMode(mode: ChatMode): ServerChatMode {
  return mode === "sfw" ? "sfw" : "normal";
}

const CHAT_MODE_KEY = "pda:chat-mode";
const SIDEBAR_COLLAPSED_KEY = "pda:sidebar-collapsed";
const CHAT_SHEET_RATIO_KEY = "pda:chat-sheet-ratio";

function readItem(key: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeItem(key: string, value: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Device-local preference; ignore storage failures.
  }
}

export function readChatMode(): ChatMode {
  const stored = readItem(CHAT_MODE_KEY);
  return stored === "sfw" || stored === "voice" ? stored : "normal";
}

export function writeChatMode(mode: ChatMode): void {
  writeItem(CHAT_MODE_KEY, mode);
}

export function readSidebarCollapsed(): boolean {
  return readItem(SIDEBAR_COLLAPSED_KEY) === "true";
}

export function writeSidebarCollapsed(collapsed: boolean): void {
  writeItem(SIDEBAR_COLLAPSED_KEY, collapsed ? "true" : "false");
}

/** Mobile conversation-sheet height as a fraction of the chat workspace (0–1). */
export function readChatSheetRatio(): number | null {
  const stored = readItem(CHAT_SHEET_RATIO_KEY);
  if (stored === null) return null;
  const value = Number(stored);
  if (!Number.isFinite(value) || value <= 0 || value > 1) return null;
  return value;
}

export function writeChatSheetRatio(ratio: number | null): void {
  if (ratio === null) {
    if (typeof window === "undefined") return;
    try {
      window.localStorage.removeItem(CHAT_SHEET_RATIO_KEY);
    } catch {
      // Device-local preference; ignore storage failures.
    }
    return;
  }
  if (!Number.isFinite(ratio) || ratio <= 0 || ratio > 1) return;
  writeItem(CHAT_SHEET_RATIO_KEY, String(ratio));
}
