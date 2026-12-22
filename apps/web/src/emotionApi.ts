import { chatRequest } from "./chat.ts";
import { parseExpressionIntensity } from "./emotion.ts";
import type { EmotionSnapshot } from "./emotion.ts";

export async function readEmotionState(signal?: AbortSignal): Promise<EmotionSnapshot> {
  const snapshot = await chatRequest<EmotionSnapshot>("/emotion/state", { signal });
  return {
    ...snapshot,
    expression_intensity: parseExpressionIntensity(snapshot.expression_intensity),
  };
}

export async function readExpressionIntensity(signal?: AbortSignal): Promise<number> {
  const result = await chatRequest<{ expression_intensity: number }>(
    "/settings/expression",
    { signal },
  );
  return parseExpressionIntensity(result.expression_intensity);
}

export async function writeExpressionIntensity(value: number): Promise<number> {
  const parsed = parseExpressionIntensity(value);
  const result = await chatRequest<{ expression_intensity: number }>(
    "/settings/expression",
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expression_intensity: parsed }),
    },
  );
  return parseExpressionIntensity(result.expression_intensity);
}
