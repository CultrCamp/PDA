import type { CharacterBundle, CharacterCardFill } from "./characters";

export type CharacterDraft = {
  tone: string;
  systemPrompt: string;
  modelId: string;
  rigPath: string;
  providerId: string;
  voice: string;
  style: string;
  voiceStyleDescription: string;
};

export function characterDraft(character: CharacterBundle): CharacterDraft {
  return {
    tone: character.personality.tone,
    systemPrompt: character.personality.system_prompt ?? "",
    modelId: character.live2d.model_id,
    rigPath: character.live2d.rig_path,
    providerId: character.voice.provider_id ?? "",
    voice: character.voice.voice ?? "",
    style: character.voice.style ?? "",
    voiceStyleDescription: character.voice.voice_style_description ?? "",
  };
}

export function applyCardFillDraft(
  current: { tone: string; voiceStyleDescription: string },
  fill: CharacterCardFill,
): { tone: string; voiceStyleDescription: string } {
  return {
    ...current,
    tone: fill.tone,
    voiceStyleDescription: fill.voice_style_description ?? "",
  };
}

export type CopyTextResult = "empty" | "copied" | "failed";

function defaultClipboard(): Pick<Clipboard, "writeText"> | null {
  if (typeof navigator === "undefined") return null;
  return navigator.clipboard ?? null;
}

export async function copyTextToClipboard(
  value: string,
  clipboard?: Pick<Clipboard, "writeText"> | null,
): Promise<CopyTextResult> {
  if (!value.trim()) return "empty";
  const target = clipboard === undefined ? defaultClipboard() : clipboard;
  if (!target?.writeText) return "failed";
  try {
    await target.writeText(value);
    return "copied";
  } catch {
    return "failed";
  }
}

export function reconcileCharacterDraft(
  previous: CharacterBundle | undefined,
  latest: CharacterBundle,
  draft: CharacterDraft,
): CharacterDraft {
  const refreshed = characterDraft(latest);
  if (!previous || previous.id !== latest.id) return refreshed;
  const original = characterDraft(previous);
  for (const key of [
    "tone",
    "systemPrompt",
    "modelId",
    "rigPath",
    "providerId",
    "voice",
    "style",
    "voiceStyleDescription",
  ] as const) {
    if (draft[key] !== original[key]) refreshed[key] = draft[key];
  }
  return refreshed;
}
