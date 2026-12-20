import { BASIC_EXPRESSION_IDS } from "@pda/live2d-adapter";
import type { AvatarModelSource, BasicAvatarExpressionId } from "@pda/live2d-adapter";

const EXPRESSION_LABELS: Record<BasicAvatarExpressionId, string> = {
  neutral: "기본",
  happy: "기쁨",
  focused: "집중",
  amused: "장난",
  sleepy: "졸림",
  shy: "수줍음",
  surprised: "놀람",
  smug: "자신감",
};

export const EXPRESSION_OPTIONS: ReadonlyArray<{
  readonly id: BasicAvatarExpressionId;
  readonly label: string;
}> = BASIC_EXPRESSION_IDS.map((id) => ({ id, label: EXPRESSION_LABELS[id] }));

export const USER_AVATAR_MODELS: readonly AvatarModelSource[] = [
  {
    id: "hanaka-haru",
    name: "하나카 하루",
    rigUrl: "/models/hanaka-haru/rig.json",
    avatarUrl: "/models/hanaka-haru/avatar.png",
    license: "CC-BY-NC-ND-4.0",
    attribution: "fregmented",
    origin: "user-provided",
    renderConfig: {
      bangsShadow: {
        alpha: 0.11,
        offsetY: 6,
      },
    },
  },
  {
    id: "iruka",
    name: "iRUKA(이루카)",
    rigUrl: "/models/iruka/rig.json",
    avatarUrl: "/models/iruka/avatar.png",
    license: "CC-BY-NC-ND-4.0",
    attribution: "fregmented",
    origin: "user-provided",
    renderConfig: {
      bangsShadow: {
        alpha: 0.1,
        offsetY: 6,
      },
    },
  },
] as const;
