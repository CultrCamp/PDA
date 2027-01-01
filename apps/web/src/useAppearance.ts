import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ALL_BUILTIN_SKINS,
  APPEARANCE_EVENT,
  APPEARANCE_STORAGE_KEY,
  DEFAULT_APPEARANCE_V2,
  colorSchemeFor,
  getSkinForId,
  initializeStoredAppearanceV2,
  readStoredAppearanceV2,
  resolveLayoutId,
  resolveSkinIdV2,
  resolveSkinTheme,
  resolvedThemeCssVariables,
  themeColorFor,
  withCustomTheme,
  withoutCustomTheme,
  writeStoredAppearanceV2,
} from "./appearance";
import type {
  AppearanceStateV2,
  LayoutId,
  ResolvedTheme,
  SaveCustomThemeResult,
  ThemeEditorInput,
  ThemeSkin,
} from "./appearance";

function applyAppearanceToRoot(layout: LayoutId, skin: ThemeSkin): void {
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

export function useAppearance() {
  const [state, setState] = useState<AppearanceStateV2>(() => initializeStoredAppearanceV2());

  useEffect(() => {
    if (typeof window === "undefined") return;
    const syncFromStore = () => setState(readStoredAppearanceV2());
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
  const skinId = resolveSkinIdV2(state.skinId, customSkins);
  const skin = getSkinForId(skinId, customSkins);
  const resolvedTheme = useMemo<ResolvedTheme>(() => resolveSkinTheme(skin), [skin]);
  const skins = useMemo<readonly ThemeSkin[]>(
    () => [...ALL_BUILTIN_SKINS, ...customSkins],
    [customSkins],
  );

  useEffect(() => {
    applyAppearanceToRoot(layout, skin);
  }, [layout, skin]);

  const setLayout = useCallback((nextLayout: LayoutId) => {
    const current = readStoredAppearanceV2();
    const written = writeStoredAppearanceV2({
      ...current,
      layout: resolveLayoutId(nextLayout),
    });
    setState(written);
  }, []);

  const setSkin = useCallback((nextSkinId: string) => {
    const current = readStoredAppearanceV2();
    const written = writeStoredAppearanceV2({
      ...current,
      skinId: resolveSkinIdV2(nextSkinId, current.customSkins),
    });
    setState(written);
  }, []);

  const saveCustomTheme = useCallback(
    (input: ThemeEditorInput, editingId?: string): SaveCustomThemeResult => {
      const current = readStoredAppearanceV2();
      const result = withCustomTheme(current, input, editingId);
      if (!result.ok) return result;
      const written = writeStoredAppearanceV2(result.state);
      setState(written);
      return result;
    },
    [],
  );

  const deleteCustomTheme = useCallback((themeId: string) => {
    const current = readStoredAppearanceV2();
    const written = writeStoredAppearanceV2(withoutCustomTheme(current, themeId));
    setState(written);
  }, []);

  const resetAppearance = useCallback(() => {
    const current = readStoredAppearanceV2();
    const written = writeStoredAppearanceV2({
      layout: DEFAULT_APPEARANCE_V2.layout,
      skinId: DEFAULT_APPEARANCE_V2.skinId,
      customSkins: current.customSkins,
    });
    setState(written);
  }, []);

  return {
    layout,
    skin,
    resolvedTheme,
    skinId,
    skins,
    customSkins,
    builtinSkins: ALL_BUILTIN_SKINS,
    setLayout,
    setSkin,
    saveCustomTheme,
    deleteCustomTheme,
    resetAppearance,
  };
}
