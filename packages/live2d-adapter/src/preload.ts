import { createLive2DAvatarController } from "./controller.ts";
import { assertPermittedModelSource } from "./policy.ts";
import { AvatarAdapterError } from "./types.ts";
import type {
  AvatarModelSource,
  AvatarRendererPort,
  Live2DAvatarController,
} from "./types.ts";

export interface PreloadAvatarModelOptions {
  readonly fetch?: typeof globalThis.fetch;
  readonly rendererFactory?: (canvas: HTMLCanvasElement | null) => AvatarRendererPort;
  readonly createCanvas?: () => HTMLCanvasElement;
  readonly signal?: AbortSignal;
}

function createHiddenCanvas(): HTMLCanvasElement {
  if (typeof document === "undefined" || typeof document.createElement !== "function") {
    throw new AvatarAdapterError(
      "WEBGL_UNAVAILABLE",
      "Canvas element cannot be created without a document.",
    );
  }
  const canvas = document.createElement("canvas");
  canvas.width = 1;
  canvas.height = 1;
  canvas.hidden = true;
  if (typeof canvas.setAttribute === "function") {
    canvas.setAttribute("aria-hidden", "true");
  }
  return canvas;
}

function removeCanvas(canvas: HTMLCanvasElement): void {
  if (typeof canvas.remove === "function") {
    canvas.remove();
    return;
  }
  canvas.parentNode?.removeChild(canvas);
}

/**
 * Validates and loads a permitted avatar model on a hidden offscreen canvas so
 * a caller can pre-flight a character bundle switch before committing it.
 * The temporary controller and adapter-owned canvas are always disposed/cleaned.
 */
export async function preloadAvatarModel(
  source: AvatarModelSource,
  options: PreloadAvatarModelOptions = {},
): Promise<void> {
  assertPermittedModelSource(source);

  const ownsCanvas = options.createCanvas === undefined;
  let canvas: HTMLCanvasElement | null = null;
  let controller: Live2DAvatarController | null = null;
  try {
    canvas = ownsCanvas ? createHiddenCanvas() : options.createCanvas!();
    controller = createLive2DAvatarController(canvas, {
      fetch: options.fetch,
      rendererFactory: options.rendererFactory,
      autoPlay: false,
    });
    await controller.load(source, options.signal ? { signal: options.signal } : undefined);
    const state = controller.getState();
    if (state.status !== "ready") {
      throw new AvatarAdapterError(
        state.errorCode ?? "ASSET_LOAD_FAILED",
        state.errorMessage ?? "Avatar preload did not reach ready state.",
      );
    }
  } finally {
    controller?.dispose();
    if (ownsCanvas && canvas) {
      removeCanvas(canvas);
    }
  }
}
