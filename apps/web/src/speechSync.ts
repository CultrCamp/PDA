import type { AvatarMotionState } from "@pda/live2d-adapter";
import type { LossReport, SpeechTimingSource } from "./speechPlan.ts";

export type SpeechDirectionCue = {
  owner: string;
  generationId: string;
  segmentId: string;
  expression: string;
  intensity: number;
  motion: AvatarMotionState;
  lossReport: LossReport | null;
  timingSource: SpeechTimingSource;
};

type SpeechCueListener = (cue: SpeechDirectionCue | null) => void;

const listeners = new Set<SpeechCueListener>();
let activeOwner: string | null = null;

export function subscribeSpeechCue(listener: SpeechCueListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Publishes the active direction cue for an owner. A null cue only clears when
 * the publishing owner is still the active one, so a stopping text/voice
 * pipeline cannot erase the other owner's live cue.
 */
export function publishSpeechCue(owner: string, cue: SpeechDirectionCue | null): void {
  if (cue === null) {
    if (activeOwner !== owner) return;
    activeOwner = null;
  } else {
    activeOwner = owner;
  }
  for (const listener of listeners) {
    try {
      listener(cue);
    } catch {
      // A broken listener must not stop cue delivery to other subscribers.
    }
  }
}
