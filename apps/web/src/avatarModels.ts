import type { AvatarModelSource } from "@pda/live2d-adapter";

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
  {
    id: "baek-sundeok",
    name: "백순덕",
    rigUrl: "/models/baek-sundeok/rig.json",
    avatarUrl: "/models/baek-sundeok/avatar.png",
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
] as const;
