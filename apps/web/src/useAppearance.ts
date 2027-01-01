import { useCallback, useEffect, useState } from "react";
import {
  APPEARANCE_EVENT,
  APPEARANCE_STORAGE_KEY,
  BUILTIN_SKINS,
  DEFAULT_APPEARANCE,
  allSkins,
  colorSchemeFor,
  getSkinById,
  readStoredAppearance,
  resolveLayoutId,
  resolveSkinId,
  resolveSkinTheme,
  resolvedThemeCssVariables,
  themeColorFor,
  withCustomSkin,
  withoutCustomSkin,
  writeStoredAppearance,
} from "./appearance";
import type {
  AppearanceState,
  ColorSkin,
  LayoutId,
  SkinValidationErrors,
} from "./appearance";

function applyAppearanceToRoot(layout: LayoutId, skin: ColorSkin): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.layout = resolveLayoutId(layout);
  root.style.colorScheme = colorSchemeFor(skin.brightness);
  const theme = resolveSkinTheme(skin);
  for (const [name, value] of Object.entries(resolvedThemeCssVariables(theme))) {
    root.style.setProperty(name, value);
  }
  const themeColorMeta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (themeColorMeta) {
    themeColorMeta.content = themeColorFor(theme);
  }
}

export type SaveCustomSkinResult =
  | { ok: true; skin: ColorSkin }
  | { ok: false; errors: SkinValidationErrors };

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
  const customSkins = state.customSkins;
  const skin = getSkinById(resolveSkinId(state.skinId, customSkins), customSkins);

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
    const written = writeStoredAppearance({
      ...current,
      skinId: resolveSkinId(skinId, current.customSkins),
    });
    setState(written);
  }, []);

  const saveCustomSkin = useCallback(
    (input: unknown, editingId?: string): SaveCustomSkinResult => {
      const current = readStoredAppearance();
      const result = withCustomSkin(current, input, editingId);
      if (!result.ok) return result;
      const written = writeStoredAppearance(result.state);
      setState(written);
      return { ok: true, skin: result.skin };
    },
    [],
  );

  const deleteCustomSkin = useCallback((skinId: string) => {
    const current = readStoredAppearance();
    const written = writeStoredAppearance(withoutCustomSkin(current, skinId));
    setState(written);
  }, []);

  const resetAppearance = useCallback(() => {
    const current = readStoredAppearance();
    const written = writeStoredAppearance({
      layout: DEFAULT_APPEARANCE.layout,
      skinId: DEFAULT_APPEARANCE.skinId,
      customSkins: current.customSkins,
    });
    setState(written);
  }, []);

  return {
    layout,
    skin,
    skinId: skin.id,
    skins: allSkins(customSkins),
    customSkins,
    builtinSkins: BUILTIN_SKINS,
    setLayout,
    setSkin,
    saveCustomSkin,
    deleteCustomSkin,
    resetAppearance,
  };
}
