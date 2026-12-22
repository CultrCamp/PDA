import { useCallback, useEffect, useRef, useState } from "react";
import {
  EXPRESSION_INTENSITY_STORAGE_KEY,
  EXPRESSION_PREF_EVENT,
  parseExpressionIntensity,
  readStoredExpressionIntensity,
  writeStoredExpressionIntensity,
} from "./emotion.ts";
import {
  readExpressionIntensity,
  writeExpressionIntensity,
} from "./emotionApi.ts";

const SAVE_DEBOUNCE_MS = 250;

export function useExpressionIntensity() {
  const [intensity, setIntensityState] = useState<number>(readStoredExpressionIntensity);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);
  const pendingRef = useRef<number | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const syncFromStore = () => setIntensityState(readStoredExpressionIntensity());
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === EXPRESSION_INTENSITY_STORAGE_KEY) {
        syncFromStore();
      }
    };
    window.addEventListener(EXPRESSION_PREF_EVENT, syncFromStore);
    window.addEventListener("storage", onStorage);
    const controller = new AbortController();
    void readExpressionIntensity(controller.signal)
      .then((value) => {
        if (controller.signal.aborted) return;
        writeStoredExpressionIntensity(value);
        setIntensityState(value);
        setError(false);
      })
      .catch(() => {
        // Offline or preview fixtures keep the locally stored setting.
      });
    return () => {
      controller.abort();
      window.removeEventListener(EXPRESSION_PREF_EVENT, syncFromStore);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
    };
  }, []);

  const setIntensity = useCallback((next: number) => {
    const parsed = parseExpressionIntensity(next);
    pendingRef.current = parsed;
    writeStoredExpressionIntensity(parsed);
    setIntensityState(parsed);
    setError(false);
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      const value = pendingRef.current;
      timerRef.current = null;
      if (value === null) return;
      setSaving(true);
      void writeExpressionIntensity(value)
        .then((saved) => {
          pendingRef.current = null;
          writeStoredExpressionIntensity(saved);
          setIntensityState(saved);
          setError(false);
        })
        .catch(() => {
          setError(true);
        })
        .finally(() => setSaving(false));
    }, SAVE_DEBOUNCE_MS);
  }, []);

  return { intensity, setIntensity, saving, error };
}
