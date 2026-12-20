import { AvatarAdapterError } from "./types.ts";
import type { AvatarModelSource } from "./types.ts";

const BLOCKED_UPSTREAM_PATH_RE = /(?:^|\/)vendor\/langcore-live2d-studio(?:\/|$)/i;

export function assertPermittedModelSource(source: AvatarModelSource): void {
  if (!source.id.trim()) {
    throw new AvatarAdapterError("LICENSE_NOT_PERMITTED", "Model source id is required.");
  }
  if (!source.rigUrl.trim()) {
    throw new AvatarAdapterError("LICENSE_NOT_PERMITTED", "Model rigUrl is required.");
  }
  if (
    BLOCKED_UPSTREAM_PATH_RE.test(source.rigUrl) ||
    (source.avatarUrl !== undefined && BLOCKED_UPSTREAM_PATH_RE.test(source.avatarUrl))
  ) {
    throw new AvatarAdapterError(
      "LICENSE_NOT_PERMITTED",
      "Bundled upstream LangCore assets are excluded; use only permitted user-provided or synthetic models.",
    );
  }
  if (source.origin !== "user-provided" && source.origin !== "synthetic-fixture") {
    throw new AvatarAdapterError(
      "LICENSE_NOT_PERMITTED",
      `Unsupported model asset origin: ${String(source.origin)}`,
    );
  }
  if (!source.license.trim() || !source.attribution.trim()) {
    throw new AvatarAdapterError(
      "LICENSE_NOT_PERMITTED",
      "Permitted model sources must declare both license and attribution.",
    );
  }
}
