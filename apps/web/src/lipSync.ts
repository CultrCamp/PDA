import type { LipSyncInput } from "@pda/live2d-adapter";

export type LipSyncListener = (input: LipSyncInput | null) => void;

const listeners = new Set<LipSyncListener>();

export function subscribeLipSync(listener: LipSyncListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function publishLipSync(input: LipSyncInput | null): void {
  for (const listener of listeners) {
    try {
      listener(input);
    } catch {
      // A broken listener must not stop audio playback or other subscribers.
    }
  }
}

export function sampleRms(samples: ArrayLike<number>): number {
  const count = samples.length;
  if (count <= 0) return 0;
  let sum = 0;
  for (let index = 0; index < count; index += 1) {
    const sample = samples[index] ?? 0;
    const value = Number.isFinite(sample) ? sample : 0;
    sum += value * value;
  }
  return Math.sqrt(sum / count);
}

export function rmsToLipSyncOpen(rms: number): number {
  if (!Number.isFinite(rms) || rms <= 0) return 0;
  return Math.min(1, Math.max(0, Math.sqrt(rms) * 1.8));
}
