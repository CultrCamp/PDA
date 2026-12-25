import type { AvatarViewport } from "@pda/live2d-adapter";

/** Tall desktop/fold stages are width-constrained, so zoom in to fill the stage height. */
export const PORTRAIT_STAGE_VIEWPORT: AvatarViewport = { zoom: 1.4, panY: 0.04 };

/** Landscape stages (mobile) already height-fit the model and keep vendor defaults. */
export function resolveAvatarViewport(width: number, height: number): AvatarViewport | undefined {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return undefined;
  }
  return height > width ? PORTRAIT_STAGE_VIEWPORT : undefined;
}
