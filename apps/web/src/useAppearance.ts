import { useCallback, useEffect, useState } from "react";
import {
  APPEARANCE_EVENT,
  APPEARANCE_STORAGE_KEY,
  DEFAULT_APPEARANCE,
  readStoredAppearance,
  resolveLayoutId,
  writeStoredAppearance,
} from "./appearance";
import type { AppearanceState, LayoutId } from "./appearance";

function applyLayoutToRoot(layout: LayoutId): void {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.layout = resolveLayoutId(layout);
}

export function useAppearance() {
  const [state, setState] = useState<AppearanceState>(readStoredAppearance);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const syncFromStore = () => setState(readStoredAppearance());
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === APPEARANCE_STORAGE_KEY) syncFromStore();
    };
    window.addEventListener(APPEARANCE_EVENT, syncFromStore);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(APPEARANCE_EVENT, syncFromStore);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const layout = resolveLayoutId(state.layout);

  useEffect(() => {
    applyLayoutToRoot(layout);
  }, [layout]);

  const setLayout = useCallback((next: LayoutId) => {
    const current = readStoredAppearance();
    const written = writeStoredAppearance({ ...current, layout: resolveLayoutId(next) });
    setState(written);
  }, []);

  const resetLayout = useCallback(() => {
    setLayout(DEFAULT_APPEARANCE.layout);
  }, [setLayout]);

  return { layout, setLayout, resetLayout };
}
