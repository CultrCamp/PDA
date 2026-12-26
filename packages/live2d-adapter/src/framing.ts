import type { RenderOptions } from "banana-live2d-player";
import type { AvatarViewport } from "./types.ts";

/** Merge host-supplied framing into the vendor render options. */
export function mergeRenderOptions(
  base: RenderOptions,
  viewport?: AvatarViewport,
  timeSec?: number,
): RenderOptions {
  const merged: RenderOptions = { ...base };
  if (viewport?.zoom !== undefined) merged.zoom = viewport.zoom;
  if (viewport?.panX !== undefined) merged.panX = viewport.panX;
  if (viewport?.panY !== undefined) merged.panY = viewport.panY;
  if (timeSec !== undefined) merged.timeSec = timeSec;
  return merged;
}
