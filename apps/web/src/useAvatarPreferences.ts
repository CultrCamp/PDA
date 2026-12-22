import { useCallback, useEffect, useState } from "react";
import {
  AVATAR_MODEL_STORAGE_KEY,
  AVATAR_PREF_EVENT,
  getAvatarModelById,
  readStoredAvatarModelId,
  readStoredReducedMotionOverride,
  readSystemReducedMotion,
  REDUCED_MOTION_STORAGE_KEY,
  resolveReducedMotion,
  writeStoredAvatarModelId,
  writeStoredReducedMotionOverride,
} from "./avatarPreferences";

export function useAvatarPreferences() {
  const [selectedModelId, setSelectedModelIdState] = useState<string>(readStoredAvatarModelId);
  const [reducedOverride, setReducedOverrideState] = useState<boolean | null>(
    readStoredReducedMotionOverride,
  );
  const [systemReduced, setSystemReduced] = useState<boolean>(readSystemReducedMotion);

  useEffect(() => {
    if (typeof window === "undefined") return;

    const syncFromStore = () => {
      setSelectedModelIdState(readStoredAvatarModelId());
      setReducedOverrideState(readStoredReducedMotionOverride());
    };
    const onStorage = (event: StorageEvent) => {
      if (
        event.key === null ||
        event.key === AVATAR_MODEL_STORAGE_KEY ||
        event.key === REDUCED_MOTION_STORAGE_KEY
      ) {
        syncFromStore();
      }
    };

    window.addEventListener(AVATAR_PREF_EVENT, syncFromStore);
    window.addEventListener("storage", onStorage);

    const media =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : null;
    const onMediaChange = (event: MediaQueryListEvent) => setSystemReduced(event.matches);
    media?.addEventListener("change", onMediaChange);

    return () => {
      window.removeEventListener(AVATAR_PREF_EVENT, syncFromStore);
      window.removeEventListener("storage", onStorage);
      media?.removeEventListener("change", onMediaChange);
    };
  }, []);

  const setSelectedModelId = useCallback((modelId: string) => {
    const resolved = writeStoredAvatarModelId(modelId);
    setSelectedModelIdState(resolved);
  }, []);

  const setReducedMotion = useCallback((next: boolean) => {
    writeStoredReducedMotionOverride(next);
    setReducedOverrideState(next);
  }, []);

  const selectedModel = getAvatarModelById(selectedModelId);
  const reducedMotion = resolveReducedMotion(reducedOverride, systemReduced);

  return {
    selectedModel,
    selectedModelId: selectedModel.id,
    setSelectedModelId,
    reducedMotion,
    setReducedMotion,
  };
}
