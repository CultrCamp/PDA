import type { CharacterBundle } from "./characters";

export type CharacterDraft = {
  tone: string;
  systemPrompt: string;
  modelId: string;
  rigPath: string;
};

export function characterDraft(character: CharacterBundle): CharacterDraft {
  return {
    tone: character.personality.tone,
    systemPrompt: character.personality.system_prompt ?? "",
    modelId: character.live2d.model_id,
    rigPath: character.live2d.rig_path,
  };
}

export function reconcileCharacterDraft(
  previous: CharacterBundle | undefined,
  latest: CharacterBundle,
  draft: CharacterDraft,
): CharacterDraft {
  const refreshed = characterDraft(latest);
  if (!previous || previous.id !== latest.id) return refreshed;
  const original = characterDraft(previous);
  for (const key of ["tone", "systemPrompt", "modelId", "rigPath"] as const) {
    if (draft[key] !== original[key]) refreshed[key] = draft[key];
  }
  return refreshed;
}
