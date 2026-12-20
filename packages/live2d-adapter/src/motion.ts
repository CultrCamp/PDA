import type { ParamId } from "banana-live2d-player";
import type { AvatarMotionState, AvatarViseme, LipSyncInput } from "./types.ts";

export interface ResolvedLipSync {
  readonly open: number;
  readonly form: number;
  readonly funnel: number;
  readonly pucker: number;
}

const VISEME_SHAPES: Record<AvatarViseme, ResolvedLipSync> = {
  REST: { open: 0, form: 0.25, funnel: 0, pucker: 0 },
  A: { open: 0.95, form: 0.45, funnel: 0.15, pucker: 0 },
  I: { open: 0.34, form: 1.0, funnel: 0, pucker: 0 },
  U: { open: 0.42, form: -0.45, funnel: 0.55, pucker: 0.92 },
  E: { open: 0.62, form: 0.65, funnel: 0.05, pucker: 0 },
  O: { open: 0.82, form: -0.35, funnel: 0.95, pucker: 0.48 },
};

export function clamp(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return value < min ? min : value > max ? max : value;
}

export function resolveLipSync(input: LipSyncInput | null): ResolvedLipSync | null {
  if (!input) return null;
  if ("viseme" in input) {
    const shape = VISEME_SHAPES[input.viseme] ?? VISEME_SHAPES.REST;
    const weight = input.weight === undefined ? 1 : clamp(input.weight, 0, 1);
    if (input.viseme === "REST" || weight === 0) {
      return VISEME_SHAPES.REST;
    }
    return {
      open: shape.open * weight,
      form: VISEME_SHAPES.REST.form + (shape.form - VISEME_SHAPES.REST.form) * weight,
      funnel: shape.funnel * weight,
      pucker: shape.pucker * weight,
    };
  }
  return {
    open: clamp(input.open, 0, 1),
    form: input.form === undefined ? VISEME_SHAPES.REST.form : clamp(input.form, -1, 1),
    funnel: input.funnel === undefined ? 0 : clamp(input.funnel, 0, 1),
    pucker: input.pucker === undefined ? 0 : clamp(input.pucker, 0, 1),
  };
}

export function sampleMotionState(
  motion: AvatarMotionState,
  tSec: number,
): Partial<Record<ParamId, number>> {
  const t = Number.isFinite(tSec) ? tSec : 0;
  switch (motion) {
    case "idle":
      return {};
    case "listening":
      return {
        ParamAngleX: Math.sin(t * 0.85) * 3.5,
        ParamAngleY: 2.5 + Math.sin(t * 1.1) * 2.2,
        ParamAngleZ: 3.2 + Math.sin(t * 0.65) * 1.8,
        ParamBodyAngleX: Math.sin(t * 0.85 - 0.25) * 1.8,
        ParamEyeBallX: Math.sin(t * 0.7) * 0.12,
        ParamEyeBallY: 0.08 + Math.sin(t * 0.9) * 0.06,
      };
    case "thinking":
      return {
        ParamAngleX: -6.5 + Math.sin(t * 0.55) * 4.5,
        ParamAngleY: 5.0 + Math.sin(t * 0.75) * 2.5,
        ParamAngleZ: -7.5 + Math.cos(t * 0.6) * 2.8,
        ParamBodyAngleX: -2.5 + Math.sin(t * 0.55) * 1.8,
        ParamBodyAngleZ: -2.2 + Math.cos(t * 0.6) * 1.2,
        ParamEyeBallX: -0.35 + Math.sin(t * 0.45) * 0.22,
        ParamEyeBallY: 0.32 + Math.cos(t * 0.65) * 0.12,
        ParamBrowLY: 0.12,
        ParamBrowRY: -0.08,
      };
    case "speaking":
      return {
        ParamAngleX: Math.sin(t * 1.55) * 5.2,
        ParamAngleY: Math.sin(t * 2.3) * 3.2,
        ParamAngleZ: Math.cos(t * 1.15) * 3.4,
        ParamBodyAngleX: Math.sin(t * 1.55 - 0.3) * 2.6,
        ParamBodyAngleZ: Math.cos(t * 1.15 - 0.25) * 1.8,
        ParamArmL: Math.sin(t * 1.8) * 0.12,
        ParamArmR: Math.sin(t * 1.8 + 0.7) * 0.12,
      };
    case "working":
      return {
        ParamAngleX: 5.5 + Math.sin(t * 0.95) * 3.0,
        ParamAngleY: -6.5 + Math.sin(t * 2.4) * 1.8,
        ParamAngleZ: 2.5 + Math.cos(t * 0.8) * 1.6,
        ParamBodyAngleX: 2.2 + Math.sin(t * 0.95) * 1.2,
        ParamEyeBallX: 0.22 + Math.sin(t * 1.6) * 0.18,
        ParamEyeBallY: -0.28 + Math.sin(t * 1.1) * 0.08,
      };
    case "error":
      return {
        ParamAngleX: Math.sin(t * 4.2) * 3.2,
        ParamAngleY: -3.5,
        ParamAngleZ: -6.5 + Math.sin(t * 2.1) * 1.5,
        ParamBrowLY: -0.25,
        ParamBrowRY: -0.25,
        ParamBrowLAngle: -0.35,
        ParamBrowRAngle: -0.35,
        ParamEyeBallY: -0.1,
      };
  }
}
