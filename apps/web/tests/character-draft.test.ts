import assert from "node:assert/strict";
import test from "node:test";
import {
  applyCardFillDraft,
  characterDraft,
  copyTextToClipboard,
  reconcileCharacterDraft,
} from "../src/characterDraft.ts";
import type { CharacterBundle, CharacterCardFill } from "../src/characters.ts";

function savedCharacter(version = 1): CharacterBundle {
  return {
    id: "character-a", name: "A", version, persona_id: "persona-a",
    live2d: { character_id: "character-a", model_id: "iruka", rig_path: "/models/iruka/rig.json" },
    personality: { character_id: "character-a", core_version: 1, tone: "calm", system_prompt: "A librarian." },
    voice: { character_id: "character-a", provider_id: null, voice: null, style: null },
  };
}

test("refresh adopts another client's saved personality when the local form is clean", () => {
  const previous = savedCharacter();
  const latest = savedCharacter(2);
  latest.personality = { ...latest.personality, tone: "warm", system_prompt: "An archivist." };
  latest.voice = { ...latest.voice, voice_style_description: "Bright English voice" };
  assert.deepEqual(reconcileCharacterDraft(previous, latest, characterDraft(previous)), {
    tone: "warm", systemPrompt: "An archivist.", modelId: "iruka", rigPath: "/models/iruka/rig.json",
    providerId: "", voice: "", style: "", voiceStyleDescription: "Bright English voice",
  });
});

test("refresh keeps unsaved local fields while updating untouched fields from the server", () => {
  const previous = savedCharacter();
  const latest = savedCharacter(2);
  latest.personality = { ...latest.personality, tone: "warm", system_prompt: "An archivist." };
  latest.voice = { ...latest.voice, voice: "nova", style: "warm", voice_style_description: "Server voice description" };
  const local = {
    ...characterDraft(previous),
    tone: "precise",
    rigPath: "/models/iruka/local.json",
    style: "calm",
    voiceStyleDescription: "Local voice description",
  };
  assert.deepEqual(reconcileCharacterDraft(previous, latest, local), {
    tone: "precise", systemPrompt: "An archivist.", modelId: "iruka", rigPath: "/models/iruka/local.json",
    providerId: "", voice: "nova", style: "calm", voiceStyleDescription: "Local voice description",
  });
});

test("switching characters never transfers the previous character's unsaved background", () => {
  const previous = savedCharacter();
  const latest = { ...savedCharacter(), id: "character-b" };
  const local = { ...characterDraft(previous), systemPrompt: "Private draft for A.", voiceStyleDescription: "Draft for A." };
  assert.equal(reconcileCharacterDraft(previous, latest, local).systemPrompt, "A librarian.");
  assert.equal(reconcileCharacterDraft(previous, latest, local).style, "");
  assert.equal(reconcileCharacterDraft(previous, latest, local).voiceStyleDescription, "");
});

test("voice style description is backwards compatible when the server omits or nulls it", () => {
  const previous = savedCharacter();
  assert.equal(characterDraft(previous).voiceStyleDescription, "");

  const latest = savedCharacter(2);
  latest.voice = { ...latest.voice, voice_style_description: null };
  assert.equal(
    reconcileCharacterDraft(previous, latest, characterDraft(previous)).voiceStyleDescription,
    "",
  );

  latest.voice = { ...latest.voice, voice_style_description: "Soft English narration" };
  assert.equal(
    reconcileCharacterDraft(previous, latest, characterDraft(previous)).voiceStyleDescription,
    "Soft English narration",
  );
});

test("applyCardFillDraft fills both tone and voice style description without mutating the current draft", () => {
  const current = { tone: "calm", voiceStyleDescription: "Old description" };
  const fill: CharacterCardFill = {
    tone: "warm and playful",
    voice_style_description: "Bright English voice",
  };
  assert.deepEqual(applyCardFillDraft(current, fill), {
    tone: "warm and playful",
    voiceStyleDescription: "Bright English voice",
  });
  assert.deepEqual(current, { tone: "calm", voiceStyleDescription: "Old description" });
});

test("applyCardFillDraft falls back to an empty description when the card fill omits or nulls it", () => {
  const current = { tone: "calm", voiceStyleDescription: "Existing description" };
  assert.deepEqual(
    applyCardFillDraft(current, { tone: "warm", voice_style_description: null } as unknown as CharacterCardFill),
    { tone: "warm", voiceStyleDescription: "" },
  );
  assert.deepEqual(
    applyCardFillDraft(current, { tone: "warm" } as CharacterCardFill),
    { tone: "warm", voiceStyleDescription: "" },
  );
});

test("a failed card fill request leaves the existing tone and voice style description unchanged", async () => {
  const initial = { tone: "calm", voiceStyleDescription: "Original description" };
  const request = async (): Promise<CharacterCardFill> => {
    throw new Error("card fill failed");
  };
  let state = initial;
  try {
    state = applyCardFillDraft(state, await request());
  } catch {
    // A failed fill keeps the current form values.
  }
  assert.deepEqual(state, initial);
});

test("copyTextToClipboard returns empty for blank text without calling writeText", async () => {
  const calls: string[] = [];
  const clipboard = {
    writeText: async (text: string) => {
      calls.push(text);
    },
  };
  assert.equal(await copyTextToClipboard("", clipboard), "empty");
  assert.equal(await copyTextToClipboard("   \n\t", clipboard), "empty");
  assert.deepEqual(calls, []);
});

test("copyTextToClipboard returns copied and passes the exact text on success", async () => {
  const calls: string[] = [];
  const clipboard = {
    writeText: async (text: string) => {
      calls.push(text);
    },
  };
  const value = "  Bright English voice with a soft tone  ";
  assert.equal(await copyTextToClipboard(value, clipboard), "copied");
  assert.deepEqual(calls, [value]);
});

test("copyTextToClipboard returns failed when writeText rejects or the clipboard is unavailable", async () => {
  const rejecting = {
    writeText: async (): Promise<void> => {
      throw new Error("permission denied");
    },
  };
  assert.equal(await copyTextToClipboard("Bright English voice", rejecting), "failed");
  assert.equal(await copyTextToClipboard("Bright English voice", null), "failed");
  assert.equal(
    await copyTextToClipboard("Bright English voice", {} as Pick<Clipboard, "writeText">),
    "failed",
  );
});
