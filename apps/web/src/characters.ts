export type CharacterBundle = {
  id: string;
  name: string;
  version: number;
  persona_id: string;
  live2d: { character_id: string; model_id: string; rig_path: string };
  personality: { character_id: string; core_version: number; tone: string; system_prompt?: string };
  voice: {
    character_id: string;
    provider_id: string | null;
    voice: string | null;
    style: string | null;
    voice_style_description?: string | null;
  };
};

export type CharacterCardFill = {
  tone: string;
  voice_style_description: string;
};
