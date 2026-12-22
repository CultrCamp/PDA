export type SpeechOutputState = "on" | "off";

export const SPEECH_OUTPUT_ENABLED_LABEL = "보이스 재생";
export const SPEECH_OUTPUT_DISABLED_LABEL = "보이스 생성하지 않음";

export function speechOutputLabel(enabled: boolean): string {
  return enabled ? SPEECH_OUTPUT_ENABLED_LABEL : SPEECH_OUTPUT_DISABLED_LABEL;
}

export function speechOutputState(enabled: boolean): SpeechOutputState {
  return enabled ? "on" : "off";
}
