import type { FaceBox } from "./faceTracker.ts";

export type { FaceBox } from "./faceTracker.ts";

export const MAX_FRAME_BYTES = 1_572_864;
export const MAX_SCREEN_EDGE = 1280;
export const MAX_CAMERA_EDGE = 640;
export const FACE_BOX_TTL_MS = 2000;
export const CAMERA_CROP_PADDING = 1.5;
export const CENTER_CROP_RATIO = 0.75;
export const WEBP_QUALITY = 0.75;

const SIZE_RETRY_SCALES = [1, 0.75, 0.6, 0.5] as const;
const SIZE_RETRY_QUALITIES = [WEBP_QUALITY, 0.65, 0.55, 0.45] as const;

export type FrameSource = "camera" | "screen";

export type MaskRect = { x: number; y: number; width: number; height: number };

export type SampledFrame = {
  mime: "image/webp" | "image/jpeg";
  imageBase64: string;
  bytes: number;
  width: number;
  height: number;
};

export type FrameSampleErrorReason = "empty_source" | "encode_failed" | "frame_too_large";

export class FrameSampleError extends Error {
  readonly reason: FrameSampleErrorReason;

  constructor(reason: FrameSampleErrorReason) {
    super(reason);
    this.name = "FrameSampleError";
    this.reason = reason;
  }
}

export type FaceBoxSource = {
  getFaceBox(): { box: FaceBox; updatedAt: number } | null;
};

export type SamplerCanvasContext = {
  fillStyle: string;
  drawImage(
    image: unknown,
    sx: number,
    sy: number,
    sw: number,
    sh: number,
    dx: number,
    dy: number,
    dw: number,
    dh: number,
  ): void;
  fillRect(x: number, y: number, width: number, height: number): void;
};

export type SamplerCanvas = {
  width: number;
  height: number;
  getContext(contextId: "2d"): SamplerCanvasContext | null;
  convertToBlob?(options?: { type?: string; quality?: number }): Promise<Blob>;
  toBlob?(callback: (blob: Blob | null) => void, type?: string, quality?: number): void;
};

export type SamplerCanvasFactory = (width: number, height: number) => SamplerCanvas;

export type FrameSamplerOptions = {
  createCanvas?: SamplerCanvasFactory;
  now?: () => number;
  maxBytes?: number;
};

export type SampleFrameOptions = {
  source: FrameSource;
  video: unknown;
  videoWidth: number;
  videoHeight: number;
  faceTracker?: FaceBoxSource | null;
  maskRects?: readonly MaskRect[];
  isStale?: () => boolean;
  now?: number;
};

export type SourceRect = { x: number; y: number; width: number; height: number };

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function defaultCanvasFactory(width: number, height: number): SamplerCanvas {
  if (typeof OffscreenCanvas !== "undefined") {
    return new OffscreenCanvas(width, height) as unknown as SamplerCanvas;
  }
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  return canvas as unknown as SamplerCanvas;
}

export function fitWithinEdge(
  width: number,
  height: number,
  maxEdge: number,
): { width: number; height: number } {
  const longest = Math.max(width, height);
  if (!(longest > 0)) return { width: 0, height: 0 };
  const scale = longest > maxEdge ? maxEdge / longest : 1;
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

function validFaceBox(box: FaceBox | null | undefined): box is FaceBox {
  return (
    box !== null &&
    box !== undefined &&
    Number.isFinite(box.x) &&
    Number.isFinite(box.y) &&
    Number.isFinite(box.width) &&
    Number.isFinite(box.height) &&
    box.width > 0 &&
    box.height > 0 &&
    box.x >= 0 &&
    box.y >= 0 &&
    box.x <= 1 &&
    box.y <= 1
  );
}

export function cameraSourceRect(width: number, height: number, faceBox: FaceBox | null): SourceRect {
  if (validFaceBox(faceBox)) {
    const centerX = faceBox.x + faceBox.width / 2;
    const centerY = faceBox.y + faceBox.height / 2;
    const halfWidth = (faceBox.width * CAMERA_CROP_PADDING) / 2;
    const halfHeight = (faceBox.height * CAMERA_CROP_PADDING) / 2;
    const x0 = clamp(centerX - halfWidth, 0, 1);
    const x1 = clamp(centerX + halfWidth, 0, 1);
    const y0 = clamp(centerY - halfHeight, 0, 1);
    const y1 = clamp(centerY + halfHeight, 0, 1);
    const cropWidth = x1 - x0;
    const cropHeight = y1 - y0;
    if (cropWidth > 0 && cropHeight > 0) {
      return {
        x: x0 * width,
        y: y0 * height,
        width: cropWidth * width,
        height: cropHeight * height,
      };
    }
  }
  const marginX = (width * (1 - CENTER_CROP_RATIO)) / 2;
  const marginY = (height * (1 - CENTER_CROP_RATIO)) / 2;
  return {
    x: marginX,
    y: marginY,
    width: width * CENTER_CROP_RATIO,
    height: height * CENTER_CROP_RATIO,
  };
}

function freshFaceBox(
  faceTracker: FaceBoxSource | null | undefined,
  now: number,
): FaceBox | null {
  if (!faceTracker) return null;
  const latest = faceTracker.getFaceBox();
  if (!latest) return null;
  if (now - latest.updatedAt > FACE_BOX_TTL_MS) return null;
  return validFaceBox(latest.box) ? latest.box : null;
}

function applyMask(
  context: SamplerCanvasContext,
  maskRects: readonly MaskRect[] | undefined,
  width: number,
  height: number,
): void {
  if (!maskRects || maskRects.length === 0) return;
  context.fillStyle = "#000000";
  for (const rect of maskRects) {
    if (
      !rect ||
      !Number.isFinite(rect.x) ||
      !Number.isFinite(rect.y) ||
      !Number.isFinite(rect.width) ||
      !Number.isFinite(rect.height) ||
      rect.width <= 0 ||
      rect.height <= 0
    ) {
      continue;
    }
    const x0 = clamp(rect.x, 0, 1) * width;
    const y0 = clamp(rect.y, 0, 1) * height;
    const x1 = clamp(rect.x + rect.width, 0, 1) * width;
    const y1 = clamp(rect.y + rect.height, 0, 1) * height;
    if (x1 > x0 && y1 > y0) {
      context.fillRect(x0, y0, x1 - x0, y1 - y0);
    }
  }
}

async function encodeCanvas(
  canvas: SamplerCanvas,
  type: string,
  quality: number,
): Promise<Blob | null> {
  try {
    if (canvas.convertToBlob) {
      return await canvas.convertToBlob({ type, quality });
    }
    if (canvas.toBlob) {
      return await new Promise<Blob | null>((resolve) => {
        canvas.toBlob!((blob) => resolve(blob), type, quality);
      });
    }
  } catch {
    return null;
  }
  return null;
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}

/**
 * Samples a single transient frame from an active capture stream.
 * Keeps at most one sample in flight, never persists frame data and never
 * queues concurrent requests.
 */
export class FrameSampler {
  private readonly createCanvas: SamplerCanvasFactory;
  private readonly now: () => number;
  private readonly maxBytes: number;
  private busy = false;

  constructor(options: FrameSamplerOptions = {}) {
    this.createCanvas = options.createCanvas ?? defaultCanvasFactory;
    this.now = options.now ?? (() => Date.now());
    this.maxBytes = options.maxBytes ?? MAX_FRAME_BYTES;
  }

  get isBusy(): boolean {
    return this.busy;
  }

  async sample(options: SampleFrameOptions): Promise<SampledFrame | null> {
    const isStale = options.isStale ?? (() => false);
    if (isStale()) return null;
    if (this.busy) return null;
    this.busy = true;
    try {
      const { videoWidth, videoHeight, source, video } = options;
      if (!(videoWidth > 0) || !(videoHeight > 0)) {
        throw new FrameSampleError("empty_source");
      }

      const now = options.now ?? this.now();
      let sourceRect: SourceRect;
      let maxEdge: number;
      if (source === "camera") {
        const faceBox = freshFaceBox(options.faceTracker, now);
        sourceRect = cameraSourceRect(videoWidth, videoHeight, faceBox);
        maxEdge = MAX_CAMERA_EDGE;
      } else {
        sourceRect = { x: 0, y: 0, width: videoWidth, height: videoHeight };
        maxEdge = MAX_SCREEN_EDGE;
      }

      const base = fitWithinEdge(sourceRect.width, sourceRect.height, maxEdge);
      let webpUsable = true;

      for (let attempt = 0; attempt < SIZE_RETRY_SCALES.length; attempt += 1) {
        if (isStale()) return null;
        const scale = SIZE_RETRY_SCALES[attempt];
        const quality = SIZE_RETRY_QUALITIES[attempt];
        const outWidth = Math.max(1, Math.round(base.width * scale));
        const outHeight = Math.max(1, Math.round(base.height * scale));

        const canvas = this.createCanvas(outWidth, outHeight);
        const context = canvas.getContext("2d");
        if (!context) throw new FrameSampleError("encode_failed");
        context.drawImage(
          video,
          sourceRect.x,
          sourceRect.y,
          sourceRect.width,
          sourceRect.height,
          0,
          0,
          outWidth,
          outHeight,
        );
        if (source === "screen") {
          applyMask(context, options.maskRects, outWidth, outHeight);
        }
        if (isStale()) return null;

        let encoded: { blob: Blob; mime: "image/webp" | "image/jpeg" } | null = null;
        if (webpUsable) {
          const blob = await encodeCanvas(canvas, "image/webp", quality);
          if (isStale()) return null;
          if (blob && blob.type === "image/webp") {
            encoded = { blob, mime: "image/webp" };
          } else {
            webpUsable = false;
          }
        }
        if (!encoded) {
          const blob = await encodeCanvas(canvas, "image/jpeg", quality);
          if (isStale()) return null;
          if (!blob || blob.type !== "image/jpeg") {
            throw new FrameSampleError("encode_failed");
          }
          encoded = { blob, mime: "image/jpeg" };
        }

        if (encoded.blob.size > this.maxBytes) {
          if (attempt === SIZE_RETRY_SCALES.length - 1) {
            throw new FrameSampleError("frame_too_large");
          }
          continue;
        }

        const buffer = await encoded.blob.arrayBuffer();
        if (isStale()) return null;
        return {
          mime: encoded.mime,
          imageBase64: bytesToBase64(new Uint8Array(buffer)),
          bytes: encoded.blob.size,
          width: outWidth,
          height: outHeight,
        };
      }
      throw new FrameSampleError("frame_too_large");
    } finally {
      this.busy = false;
    }
  }
}
