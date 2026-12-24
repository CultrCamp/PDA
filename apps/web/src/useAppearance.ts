import { useCallback, useEffect, useState } from "react";
import {
  APPEARANCE_EVENT,
  APPEARANCE_STORAGE_KEY,
  BUILTIN_SKINS,
  DEFAULT_APPEARANCE,
  colorSchemeFor,
  deriveColorTokens,
  getSkinById,
  readStoredAppearance,
  resolveLayoutId,
  resolveSkinId,
  writeStoredAppearance,
} from "./appearance";
import type { AppearanceState, ColorSkin, LayoutId } from "./appearance";

function applyAppearanceToRoot(layout: LayoutId, skin: ColorSkin): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.layout = resolveLayoutId(layout);
  root.style.colorScheme = colorSchemeFor(skin.brightness);
  const tokens = deriveColorTokens(skin.colors);
  for (const [name, value] of Object.entries(tokens)) {
    root.style.setProperty(name, value);
  }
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
  const skin = getSkinById(resolveSkinId(state.skinId));

  useEffect(() => {
    applyAppearanceToRoot(layout, skin);
  }, [layout, skin]);

  const setLayout = useCallback((next: LayoutId) => {
    const current = readStoredAppearance();
    const written = writeStoredAppearance({ ...current, layout: resolveLayoutId(next) });
    setState(written);
  }, []);

  const setSkin = useCallback((skinId: string) => {
    const current = readStoredAppearance();
    const written = writeStoredAppearance({ ...current, skinId: resolveSkinId(skinId) });
    setState(written);
  }, []);

  const resetAppearance = useCallback(() => {
    const written = writeStoredAppearance(DEFAULT_APPEARANCE);
    setState(written);
  }, []);

  return {
    layout,
    skin,
    skinId: skin.id,
    skins: BUILTIN_SKINS,
    setLayout,
    setSkin,
    resetAppearance,
  };
}
