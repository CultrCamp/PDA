import type {
  CharacterRenderConfig,
  Live2DPartMeta,
  ParamId,
  ParamValues,
  PlayerRendererLike,
} from "banana-live2d-player";

export type AvatarAssetOrigin = "user-provided" | "synthetic-fixture";

export type AvatarStatus = "idle" | "loading" | "ready" | "error" | "disposed";

export type AvatarErrorCode =
  | "LICENSE_NOT_PERMITTED"
  | "WEBGL_UNAVAILABLE"
  | "MANIFEST_INVALID"
  | "ASSET_LOAD_FAILED"
  | "RENDER_FAILED";

export type AvatarExpressionId =
  | "neutral"
  | "happy"
  | "focused"
  | "amused"
  | "sleepy"
  | "shy"
  | "surprised"
  | "smug"
  | (string & {});

export type AvatarMotionState =
  | "idle"
  | "listening"
  | "thinking"
  | "speaking"
  | "working"
  | "error";

export type AvatarViseme = "REST" | "A" | "I" | "U" | "E" | "O";

export type LipSyncInput =
  | { readonly viseme: AvatarViseme; readonly weight?: number }
  | {
      readonly open: number;
      readonly form?: number;
      readonly funnel?: number;
      readonly pucker?: number;
    };

export interface AvatarGazeTarget {
  readonly x: number;
  readonly y: number;
}

export interface AvatarExpressionOverride {
  readonly id: string;
  readonly params: Partial<Record<ParamId, number>>;
}

export interface AvatarModelSource {
  readonly id: string;
  readonly name: string;
  readonly rigUrl: string;
  readonly license: string;
  readonly attribution: string;
  readonly origin: AvatarAssetOrigin;
  readonly accent?: string;
  readonly avatarUrl?: string;
  readonly renderConfig?: CharacterRenderConfig;
  readonly expressions?: readonly AvatarExpressionOverride[];
  readonly resolveAssetUrl?: (src: string, rigUrl: string, part: Live2DPartMeta) => string;
}

export interface AvatarControllerState {
  readonly status: AvatarStatus;
  readonly modelId: string | null;
  readonly modelName: string | null;
  readonly attribution: string | null;
  readonly license: string | null;
  readonly expression: AvatarExpressionId;
  readonly expressionIntensity: number;
  readonly motion: AvatarMotionState;
  readonly reducedMotion: boolean;
  readonly playing: boolean;
  readonly errorCode: AvatarErrorCode | null;
  readonly errorMessage: string | null;
}

export interface AvatarFrameSnapshot {
  readonly rendered: boolean;
  readonly params: ParamValues;
  readonly reducedMotion: boolean;
  readonly expression: AvatarExpressionId;
  readonly motion: AvatarMotionState;
}

export interface Live2DAvatarControllerOptions {
  readonly reducedMotion?: boolean;
  readonly autoPlay?: boolean;
  readonly fetch?: typeof globalThis.fetch;
  readonly rendererFactory?: (canvas: HTMLCanvasElement | null) => PlayerRendererLike;
}

export interface Live2DAvatarController {
  load(source: AvatarModelSource, options?: { signal?: AbortSignal }): Promise<void>;
  step(dtSec: number, nowSec?: number): AvatarFrameSnapshot;
  play(): void;
  pause(): void;
  setExpression(expressionId: AvatarExpressionId, intensity?: number): boolean;
  setGaze(target: AvatarGazeTarget): void;
  setMotion(state: AvatarMotionState): void;
  setLipSync(input: LipSyncInput | null): void;
  setReducedMotion(enabled: boolean): void;
  getState(): AvatarControllerState;
  subscribe(listener: (state: AvatarControllerState) => void): () => void;
  dispose(): void;
}

export class AvatarAdapterError extends Error {
  public readonly code: AvatarErrorCode;
  public readonly cause?: unknown;

  constructor(code: AvatarErrorCode, message: string, cause?: unknown) {
    super(`${code}: ${message}`);
    this.name = "AvatarAdapterError";
    this.code = code;
    this.cause = cause;
  }
}
