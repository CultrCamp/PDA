import type { AvatarModelSource } from "@pda/live2d-adapter";
import { getLocale } from "./i18n/store.ts";
import type { SupportedLocale } from "./i18n/types.ts";

export type CharacterPackI18n = Partial<Record<SupportedLocale, { name?: string }>>;

export type UserAvatarModel = AvatarModelSource & {
  readonly i18n?: CharacterPackI18n;
};

export type CharacterDisplayNameI18n = Partial<
  Record<string, { name?: string } | string>
>;

function localizedName(
  i18n: CharacterDisplayNameI18n | null | undefined,
  locale: SupportedLocale,
): string | undefined {
  const entry = i18n?.[locale];
  if (typeof entry === "string") {
    const value = entry.trim();
    return value.length > 0 ? value : undefined;
  }
  if (entry && typeof entry === "object") {
    const value = typeof entry.name === "string" ? entry.name.trim() : "";
    return value.length > 0 ? value : undefined;
  }
  return undefined;
}

/**
 * Resolve a character's display name for the current locale. Explicit i18n
 * metadata on the character takes precedence. Otherwise, a bundled pack's
 * localized name replaces the stored name only when the stored name is blank
 * or still matches the pack's default label or one of its i18n names, so a
 * custom user-entered name on a bundled avatar is preserved verbatim.
 */
export function resolveCharacterDisplayName(
  name: string,
  options: {
    modelId?: string | null;
    i18n?: CharacterDisplayNameI18n | null;
    locale?: SupportedLocale;
  } = {},
): string {
  const locale = options.locale ?? getLocale();
  const explicit = localizedName(options.i18n, locale);
  if (explicit) return explicit;
  const model = options.modelId
    ? USER_AVATAR_MODELS.find((item) => item.id === options.modelId)
    : undefined;
  if (!model) return name;
  const trimmed = name.trim();
  const packNames = [
    model.name.trim(),
    ...Object.values(model.i18n ?? {}).map((entry) => entry?.name?.trim() ?? ""),
  ].filter((value) => value.length > 0);
  const usesPackName = trimmed.length === 0 || packNames.includes(trimmed);
  if (!usesPackName) return name;
  return localizedName(model.i18n, locale) ?? name;
}

export const USER_AVATAR_MODELS: readonly UserAvatarModel[] = [
  {
    id: "hanaka-haru",
    name: "하나카 하루",
    i18n: {
      ko: { name: "하나카 하루" },
      ja: { name: "ハナカ ハル" },
      "zh-CN": { name: "花夏 春" },
      "zh-TW": { name: "花夏 春" },
      en: { name: "Hanaka Haru" },
    },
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
    i18n: {
      ko: { name: "iRUKA(이루카)" },
      ja: { name: "iRUKA（イルカ）" },
      "zh-CN": { name: "iRUKA（伊鲁卡）" },
      "zh-TW": { name: "iRUKA（伊魯卡）" },
      en: { name: "iRUKA (Iruka)" },
    },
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
    i18n: {
      ko: { name: "백순덕" },
      ja: { name: "ベク・スンドク" },
      "zh-CN": { name: "白顺德" },
      "zh-TW": { name: "白順德" },
      en: { name: "Baek Sundeok" },
    },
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
