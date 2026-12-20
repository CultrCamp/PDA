import type { CharacterRenderConfig } from "banana-live2d-player";
import { AvatarAdapterError } from "./types.ts";
import type { AvatarAssetOrigin, AvatarExpressionId, AvatarModelSource } from "./types.ts";

export interface AvatarExpressionOption {
  readonly id: AvatarExpressionId;
  readonly label: string;
}

export const BASIC_EXPRESSION_OPTIONS: readonly AvatarExpressionOption[] = [
  { id: "neutral", label: "기본" },
  { id: "happy", label: "기쁨" },
  { id: "focused", label: "집중" },
  { id: "amused", label: "장난" },
  { id: "sleepy", label: "졸림" },
  { id: "shy", label: "수줍음" },
  { id: "surprised", label: "놀람" },
  { id: "smug", label: "자신감" },
] as const;

export const PERMITTED_USER_MODELS: readonly AvatarModelSource[] = [
  {
    id: "hanaka-haru",
    name: "하나카 하루",
    rigUrl: "/models/hanaka-haru/rig.json",
    avatarUrl: "/models/hanaka-haru/avatar.png",
    accent: "#C97B48",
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
    accent: "#4ae0b1",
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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asNonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0 ? value.trim() : null;
}

function joinBase(baseUrl: string, relativePath: string): string {
  const cleanBase = baseUrl.replace(/\/+$/, "");
  const cleanRel = relativePath.replace(/^\.\//, "");
  return `${cleanBase}/${cleanRel}`;
}

export interface ParseCharacterPackOptions {
  readonly origin: AvatarAssetOrigin;
  readonly fallbackAttribution?: string;
}

export function parseCharacterPackSource(
  raw: unknown,
  baseUrl: string,
  options: ParseCharacterPackOptions,
): AvatarModelSource {
  if (!isRecord(raw) || raw.schema !== 1) {
    throw new AvatarAdapterError("MANIFEST_INVALID", "Character pack must be a schema 1 JSON object.");
  }

  const id = asNonEmptyString(raw.id);
  if (!id) {
    throw new AvatarAdapterError("MANIFEST_INVALID", "Character pack is missing a valid id.");
  }

  const rigFile = asNonEmptyString(raw.rig) ?? "rig.json";
  const license = asNonEmptyString(raw.license) ?? "";

  let attribution = options.fallbackAttribution?.trim() ?? "";
  if (isRecord(raw.creator)) {
    const creatorName = asNonEmptyString(raw.creator.name);
    if (creatorName) attribution = creatorName;
  }

  let name = id;
  if (isRecord(raw.i18n)) {
    const ko = isRecord(raw.i18n.ko) ? asNonEmptyString(raw.i18n.ko.name) : null;
    const en = isRecord(raw.i18n.en) ? asNonEmptyString(raw.i18n.en.name) : null;
    name = ko ?? en ?? id;
  }

  let avatarUrl: string | undefined;
  if (isRecord(raw.avatar) && Array.isArray(raw.avatar.candidates) && raw.avatar.candidates.length > 0) {
    const candidate = asNonEmptyString(raw.avatar.candidates[0]);
    if (candidate) avatarUrl = joinBase(baseUrl, candidate);
  }

  let renderConfig: CharacterRenderConfig | undefined;
  if (isRecord(raw.render) && isRecord(raw.render.bangsShadow)) {
    const alpha = raw.render.bangsShadow.alpha;
    const offsetY = raw.render.bangsShadow.offsetY;
    if (typeof alpha === "number" && Number.isFinite(alpha) && typeof offsetY === "number" && Number.isFinite(offsetY)) {
      renderConfig = {
        bangsShadow: { alpha, offsetY },
      };
    }
  }

  return {
    id,
    name,
    rigUrl: joinBase(baseUrl, rigFile),
    avatarUrl,
    accent: asNonEmptyString(raw.accent) ?? undefined,
    license,
    attribution,
    origin: options.origin,
    renderConfig,
  };
}
