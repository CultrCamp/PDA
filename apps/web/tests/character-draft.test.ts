import assert from "node:assert/strict";
import test from "node:test";
import { characterDraft, reconcileCharacterDraft } from "../src/characterDraft.ts";
import type { CharacterBundle } from "../src/characters.ts";

function savedCharacter(version = 1): CharacterBundle {
  return {
    id: "character-a", name: "A", version, persona_id: "persona-a",
    live2d: { character_id: "character-a", model_id: "iruka", rig_path: "/models/iruka/rig.json" },
    personality: { character_id: "character-a", core_version: 1, tone: "calm", system_prompt: "A librarian." },
    voice: { character_id: "character-a", provider_id: null, voice: null },
  };
}

test("refresh adopts another client's saved personality when the local form is clean", () => {
  const previous = savedCharacter();
  const latest = savedCharacter(2);
  latest.personality = { ...latest.personality, tone: "warm", system_prompt: "An archivist." };
  assert.deepEqual(reconcileCharacterDraft(previous, latest, characterDraft(previous)), {
    tone: "warm", systemPrompt: "An archivist.", modelId: "iruka", rigPath: "/models/iruka/rig.json",
  });
});

test("refresh keeps unsaved local fields while updating untouched fields from the server", () => {
  const previous = savedCharacter();
  const latest = savedCharacter(2);
  latest.personality = { ...latest.personality, tone: "warm", system_prompt: "An archivist." };
  const local = { ...characterDraft(previous), tone: "precise", rigPath: "/models/iruka/local.json" };
  assert.deepEqual(reconcileCharacterDraft(previous, latest, local), {
    tone: "precise", systemPrompt: "An archivist.", modelId: "iruka", rigPath: "/models/iruka/local.json",
  });
});

test("switching characters never transfers the previous character's unsaved background", () => {
  const previous = savedCharacter();
  const latest = { ...savedCharacter(), id: "character-b" };
  const local = { ...characterDraft(previous), systemPrompt: "Private draft for A." };
  assert.equal(reconcileCharacterDraft(previous, latest, local).systemPrompt, "A librarian.");
});
