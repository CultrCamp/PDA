import { useCallback, useMemo, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import { useAppearance } from "./useAppearance";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import { useModalFocusTrap } from "./useModalFocusTrap";
import {
  BUILTIN_THEME_LICENSE_NOTICES,
  DERIVED_COLOR_TOKEN_KEYS,
  LAYOUT_IDS,
  REQUIRED_TOKEN_KEYS,
  colorPickerValue,
  emptyThemeEditorInput,
  nonEmptyOverrides,
  normalizeThemeColor,
  resolveLayoutId,
  resolveSkinTheme,
  resolveThemeTokens,
  resolvedThemeCssVariables,
  skinSwatchColors,
  themeContrastWarnings,
  themeEditorInputFromBuiltin,
  themeEditorInputFromTheme,
  themeLicenseNoticeForScheme,
} from "./appearance";
import type {
  Brightness,
  LayoutId,
  OverridableTokenKey,
  RequiredTokenKey,
  ThemeDefinition,
  ThemeEditorErrors,
  ThemeEditorInput,
  ThemeSkin,
} from "./appearance";
import { Badge, Button } from "./ui/primitives";

const LAYOUT_OPTIONS: Record<LayoutId, { label: string; descriptionKey: MessageKey }> = {
  affection: {
    label: "Affection",
    descriptionKey: "appearance.layout.affection.description",
  },
};

// Required semantic tokens grouped by role (docs/COLOR_SCHEME.md §8).
const TOKEN_GROUPS: ReadonlyArray<{ legendKey: MessageKey; keys: readonly RequiredTokenKey[] }> = [
  { legendKey: "appearance.tokenGroup.background", keys: ["bg", "base", "surface", "surface-2"] },
  { legendKey: "appearance.tokenGroup.text", keys: ["text", "text-muted"] },
  { legendKey: "appearance.tokenGroup.accent", keys: ["primary", "on-primary", "focus"] },
  { legendKey: "appearance.tokenGroup.status", keys: ["danger", "warning", "success", "info"] },
  { legendKey: "appearance.tokenGroup.border", keys: ["border", "border-strong"] },
];

const EMPTY_FORM: ThemeEditorInput = emptyThemeEditorInput();

export function isThemeEditorDirty(form: ThemeEditorInput, baseline: ThemeEditorInput): boolean {
  if (
    form.scheme !== baseline.scheme ||
    form.palette !== baseline.palette ||
    form.brightness !== baseline.brightness
  ) {
    return true;
  }
  for (const key of REQUIRED_TOKEN_KEYS) {
    if ((form.tokens[key] ?? "") !== (baseline.tokens[key] ?? "")) return true;
  }
  for (const key of DERIVED_COLOR_TOKEN_KEYS) {
    if ((form.overrides[key] ?? "") !== (baseline.overrides[key] ?? "")) return true;
  }
  return false;
}

/** Backdrop clicks and Escape must not discard unsaved custom skin edits. */
export function shouldCloseCustomSkinModal(dirty: boolean): boolean {
  return !dirty;
}

function SkinOptionContent({ skin }: { skin: ThemeSkin }) {
  const { t } = useI18n();
  const swatch = skinSwatchColors(skin);
  return (
    <>
      <span className="appearance-skin-swatch" aria-hidden="true">
        <span style={{ background: swatch.base }} />
        <span style={{ background: swatch.text }} />
        <span style={{ background: swatch.primary }} />
      </span>
      <span className="appearance-option-text">
        <strong>{skin.id}</strong>
        <span>
          {t(
            skin.brightness === "dark"
              ? "appearance.brightness.dark"
              : "appearance.brightness.light",
          )}
        </span>
      </span>
    </>
  );
}

export function AppearanceSettings() {
  const { t, locale } = useI18n();
  const {
    layout,
    skinId,
    builtinSkins,
    customSkins,
    setLayout,
    setSkin,
    saveCustomTheme,
    deleteCustomTheme,
    resetAppearance,
  } = useAppearance();
  const current = resolveLayoutId(layout);

  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<ThemeEditorInput>(EMPTY_FORM);
  const [presetId, setPresetId] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [errors, setErrors] = useState<ThemeEditorErrors>({});
  const [feedback, setFeedback] = useState("");
  const dialogRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  // The preview resolves the current input before the theme is saved or applied.
  const previewResolution = useMemo(
    () =>
      resolveThemeTokens({
        tokens: form.tokens,
        overrides: nonEmptyOverrides(form.overrides),
      }),
    [form.tokens, form.overrides],
  );
  // Derived token values without overrides, shown next to each override input.
  const computedResolution = useMemo(
    () => resolveThemeTokens({ tokens: form.tokens }),
    [form.tokens],
  );
  const computedTheme = computedResolution.ok ? computedResolution.theme : null;
  // An in-progress invalid override must not blank the preview: fall back to
  // the computed theme (required tokens without overrides) while it is valid.
  const previewTheme = previewResolution.ok ? previewResolution.theme : computedTheme;
  const previewWarnings = useMemo(
    () => (previewTheme ? themeContrastWarnings(previewTheme) : []),
    // `themeContrastWarnings` formats messages with the active locale, so the
    // memo must re-run when the UI language switches.
    [previewTheme, locale],
  );

  const builtinGroups = useMemo(() => {
    const groups = new Map<string, ThemeSkin[]>();
    for (const skin of builtinSkins) {
      const list = groups.get(skin.scheme) ?? [];
      list.push(skin);
      groups.set(skin.scheme, list);
    }
    return [...groups.entries()];
  }, [builtinSkins]);

  const customGroups = useMemo(() => {
    const groups = new Map<string, ThemeDefinition[]>();
    for (const theme of customSkins) {
      const list = groups.get(theme.scheme) ?? [];
      list.push(theme);
      groups.set(theme.scheme, list);
    }
    return [...groups.entries()];
  }, [customSkins]);

  const customWarnings = useMemo(() => {
    const warnings = new Map<string, string[]>();
    for (const theme of customSkins) {
      warnings.set(theme.id, themeContrastWarnings(resolveSkinTheme(theme)));
    }
    return warnings;
    // Recompute when the active locale changes because warnings are localized.
  }, [customSkins, locale]);

  function updateNameField(field: "scheme" | "palette", value: string) {
    setForm((previous) =>
      field === "scheme" ? { ...previous, scheme: value } : { ...previous, palette: value },
    );
    setErrors((previous) => {
      const next: ThemeEditorErrors = { ...previous, form: undefined };
      if (field === "scheme") next.scheme = undefined;
      else next.palette = undefined;
      return next;
    });
    setFeedback("");
  }

  function updateBrightness(value: Brightness) {
    setForm((previous) => ({ ...previous, brightness: value }));
    setErrors((previous) => ({ ...previous, brightness: undefined, form: undefined }));
    setFeedback("");
  }

  function updateToken(key: RequiredTokenKey, value: string) {
    setForm((previous) => ({ ...previous, tokens: { ...previous.tokens, [key]: value } }));
    setErrors((previous) => {
      if (!previous.tokens) return { ...previous, form: undefined };
      const tokens = { ...previous.tokens };
      delete tokens[key];
      return {
        ...previous,
        tokens: Object.keys(tokens).length > 0 ? tokens : undefined,
        form: undefined,
      };
    });
    setFeedback("");
  }

  function updateOverride(key: OverridableTokenKey, value: string) {
    setForm((previous) => ({ ...previous, overrides: { ...previous.overrides, [key]: value } }));
    setErrors((previous) => {
      if (!previous.overrides) return { ...previous, form: undefined };
      const overrides = { ...previous.overrides };
      delete overrides[key];
      return {
        ...previous,
        overrides: Object.keys(overrides).length > 0 ? overrides : undefined,
        form: undefined,
      };
    });
    setFeedback("");
  }

  function resetOverride(key: OverridableTokenKey) {
    setForm((previous) => {
      const overrides = { ...previous.overrides };
      delete overrides[key];
      return { ...previous, overrides };
    });
    setErrors((previous) => {
      if (!previous.overrides) return { ...previous, form: undefined };
      const overrides = { ...previous.overrides };
      delete overrides[key];
      return {
        ...previous,
        overrides: Object.keys(overrides).length > 0 ? overrides : undefined,
        form: undefined,
      };
    });
  }

  function resetAllOverrides() {
    setForm((previous) => ({ ...previous, overrides: {} }));
    setErrors((previous) => ({ ...previous, overrides: undefined, form: undefined }));
  }

  function applyBuiltinPreset(builtinId: string) {
    // The selector is an action, not a value: it returns to "선택 안 함" so the
    // same preset can be applied again.
    setPresetId("");
    if (builtinId.length === 0) return;
    const preset = themeEditorInputFromBuiltin(builtinId);
    if (!preset) return;
    setForm((previous) => ({
      ...previous,
      brightness: preset.brightness,
      tokens: { ...preset.tokens },
      overrides: { ...preset.overrides },
    }));
    setErrors({});
    setFeedback("");
  }

  const baselineForm = useMemo<ThemeEditorInput>(() => {
    if (editingId) {
      const theme = customSkins.find((item) => item.id === editingId);
      if (theme) return themeEditorInputFromTheme(theme);
    }
    return EMPTY_FORM;
  }, [customSkins, editingId]);
  const dirty = isThemeEditorDirty(form, baselineForm);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;

  const closeForm = useCallback(() => {
    setFormOpen(false);
    setEditingId(null);
    setForm(EMPTY_FORM);
    setErrors({});
  }, []);

  const dismissIfClean = useCallback(() => {
    if (shouldCloseCustomSkinModal(dirtyRef.current)) closeForm();
  }, [closeForm]);

  useModalFocusTrap(formOpen, dialogRef, closeButtonRef, dismissIfClean);

  function openCreate() {
    setEditingId(null);
    setForm(EMPTY_FORM);
    setErrors({});
    setFeedback("");
    setFormOpen(true);
  }

  function startEdit(theme: ThemeDefinition) {
    setEditingId(theme.id);
    setForm(themeEditorInputFromTheme(theme));
    setErrors({});
    setFeedback("");
    setFormOpen(true);
  }

  function submitCustomSkin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = saveCustomTheme(form, editingId ?? undefined);
    if (!result.ok) {
      setErrors(result.errors);
      setFeedback("");
      return;
    }
    setFeedback(
      editingId
        ? t("appearance.feedback.edited", { id: result.theme.id })
        : t("appearance.feedback.added", { id: result.theme.id }),
    );
    closeForm();
  }

  function removeCustomSkin(theme: ThemeDefinition) {
    deleteCustomTheme(theme.id);
    if (editingId === theme.id) closeForm();
    setFeedback(t("appearance.feedback.deleted", { id: theme.id }));
  }

  const hasAnyOverride = DERIVED_COLOR_TOKEN_KEYS.some(
    (key) => (form.overrides[key] ?? "").trim().length > 0,
  );

  return (
    <div className="appearance-settings">
      <div className="settings-grid appearance-grid">
      <section
        className="ui-card settings-card appearance-section appearance-layout-section"
        aria-label={t("appearance.layout.title")}
      >
        <h2>{t("appearance.layout.title")}</h2>
        <fieldset className="appearance-layout-options">
          <legend className="sr-only">{t("appearance.layout.packLegend")}</legend>
          {LAYOUT_IDS.map((id) => (
            <label key={id} className="appearance-layout-option">
              <input
                type="radio"
                name="appearance-layout"
                value={id}
                checked={current === id}
                onChange={() => setLayout(id)}
              />
              <span className="appearance-option-text">
                <strong>{LAYOUT_OPTIONS[id].label}</strong>
                <span>{t(LAYOUT_OPTIONS[id].descriptionKey)}</span>
              </span>
              {current === id && (
                <Badge tone="success">{t("appearance.status.applied")}</Badge>
              )}
            </label>
          ))}
        </fieldset>
        <p className="provider-meta" role="status">
          {t("appearance.layout.current")} <strong>{current}</strong>
        </p>
      </section>

      <section
        className="ui-card settings-card appearance-section appearance-skin-section"
        aria-label={t("appearance.skin.title")}
      >
        <div className="settings-card-head">
          <h2>{t("appearance.skin.title")}</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={openCreate}
            aria-label={t("appearance.skin.addAria")}
            title={t("appearance.skin.addAria")}
          >
            +
          </Button>
        </div>
        {builtinGroups.map(([scheme, skins]) => {
          const notice = themeLicenseNoticeForScheme(scheme);
          return (
            <fieldset key={scheme} className="appearance-skin-options">
              <legend>
                {scheme} ({skins.length})
                {notice && (
                  <span className="appearance-scheme-tag">
                    {t("appearance.skin.licenseSource")} {notice.scheme} · {notice.license}
                  </span>
                )}
              </legend>
              {skins.map((skin) => (
                <label key={skin.id} className="appearance-skin-option">
                  <input
                    type="radio"
                    name="appearance-skin"
                    value={skin.id}
                    checked={skinId === skin.id}
                    onChange={() => setSkin(skin.id)}
                  />
                  <SkinOptionContent skin={skin} />
                  {skinId === skin.id && (
                    <Badge tone="success">{t("appearance.status.appliedCheck")}</Badge>
                  )}
                </label>
              ))}
            </fieldset>
          );
        })}
        {customGroups.map(([scheme, themes]) => (
          <fieldset key={scheme} className="appearance-skin-options">
            <legend>{t("appearance.skin.customLegend", { scheme })}</legend>
            {themes.map((theme) => {
              const warnings = customWarnings.get(theme.id) ?? [];
              return (
                <div key={theme.id} className="appearance-custom-skin-row">
                  <label className="appearance-skin-option">
                    <input
                      type="radio"
                      name="appearance-skin"
                      value={theme.id}
                      checked={skinId === theme.id}
                      onChange={() => setSkin(theme.id)}
                    />
                    <SkinOptionContent skin={theme} />
                    {skinId === theme.id && (
                      <Badge tone="success">{t("appearance.status.appliedCheck")}</Badge>
                    )}
                  </label>
                  <div className="appearance-custom-skin-actions">
                    <Button size="sm" variant="ghost" onClick={() => startEdit(theme)}>
                      {t("appearance.skin.edit", { id: theme.id })}
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => removeCustomSkin(theme)}>
                      {t("appearance.skin.delete", { id: theme.id })}
                    </Button>
                  </div>
                  {warnings.length > 0 && (
                    <p className="appearance-contrast-warning" role="note">
                      <span aria-hidden="true">⚠</span> {warnings[0]}
                      {warnings.length > 1 ? (
                        <>
                          {" "}
                          {t("appearance.contrast.moreWarnings", {
                            count: warnings.length - 1,
                          })}
                        </>
                      ) : (
                        ""
                      )}
                    </p>
                  )}
                </div>
              );
            })}
          </fieldset>
        ))}
        {feedback && <p role="status">{feedback}</p>}
        <p className="provider-meta" role="status">
          {t("appearance.skin.current")} <strong>{skinId}</strong>
        </p>
        {/* Default ko: aria-label="컬러 스킴 출처 및 라이선스" */}
        <div
          className="appearance-attribution"
          aria-label={t("appearance.license.aria")}
        >
          {BUILTIN_THEME_LICENSE_NOTICES.map((notice) => (
            <div key={notice.scheme} className="appearance-license-notice">
              <p>
                <a href={notice.sourceUrl} target="_blank" rel="noreferrer noopener">
                  {notice.scheme}
                </a>{" "}
                — {notice.notice}
              </p>
              {notice.licenseText && (
                <details className="appearance-license-text">
                  {/* Default ko: {notice.scheme} Apache-2.0 라이선스 전문 */}
                  <summary>
                    {t("appearance.license.apacheSummary", { scheme: notice.scheme })}
                  </summary>
                  <pre>{notice.licenseText}</pre>
                </details>
              )}
            </div>
          ))}
        </div>
      </section>

      </div>
      <div className="appearance-actions">
        <Button type="button" variant="ghost" size="sm" onClick={resetAppearance}>
          {t("appearance.reset.defaults")}
        </Button>
      </div>

      {formOpen && (
        <div
          className="provider-modal-backdrop"
          role="presentation"
          onClick={(event) => {
            if (event.target === event.currentTarget) dismissIfClean();
          }}
        >
          <section
            ref={dialogRef}
            className="provider-modal appearance-skin-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="custom-skin-title"
          >
            <div className="provider-modal-header">
              <h2 id="custom-skin-title">
                {editingId
                  ? t("appearance.dialog.editTitle")
                  : t("appearance.dialog.addTitle")}
              </h2>
              <Button
                ref={closeButtonRef}
                type="button"
                size="sm"
                className="chip"
                onClick={closeForm}
                aria-label={t("appearance.dialog.closeAria")}
              >
                {t("appearance.dialog.close")}
              </Button>
            </div>
            <form className="appearance-custom-form" onSubmit={submitCustomSkin} noValidate>
              <div className="appearance-form-grid">
                <div className="appearance-form-field">
                  <label htmlFor="custom-skin-scheme">{t("appearance.dialog.schemeLabel")}</label>
                  <input
                    id="custom-skin-scheme"
                    value={form.scheme}
                    aria-invalid={errors.scheme ? true : undefined}
                    aria-describedby={errors.scheme ? "custom-skin-scheme-error" : undefined}
                    onChange={(event) => updateNameField("scheme", event.target.value)}
                  />
                  {errors.scheme && (
                    <p id="custom-skin-scheme-error" className="appearance-field-error" role="alert">
                      {errors.scheme}
                    </p>
                  )}
                </div>
                <div className="appearance-form-field">
                  <label htmlFor="custom-skin-palette">{t("appearance.dialog.paletteLabel")}</label>
                  <input
                    id="custom-skin-palette"
                    value={form.palette}
                    aria-invalid={errors.palette ? true : undefined}
                    aria-describedby={errors.palette ? "custom-skin-palette-error" : undefined}
                    onChange={(event) => updateNameField("palette", event.target.value)}
                  />
                  {errors.palette && (
                    <p id="custom-skin-palette-error" className="appearance-field-error" role="alert">
                      {errors.palette}
                    </p>
                  )}
                </div>
                <div className="appearance-form-field">
                  <label htmlFor="custom-skin-brightness">
                    {t("appearance.dialog.brightnessLabel")}
                  </label>
                  <select
                    id="custom-skin-brightness"
                    value={form.brightness}
                    aria-invalid={errors.brightness ? true : undefined}
                    aria-describedby={errors.brightness ? "custom-skin-brightness-error" : undefined}
                    onChange={(event) =>
                      updateBrightness(event.target.value === "dark" ? "dark" : "light")
                    }
                  >
                    <option value="light">{t("appearance.dialog.brightnessLight")}</option>
                    <option value="dark">{t("appearance.dialog.brightnessDark")}</option>
                  </select>
                  {errors.brightness && (
                    <p
                      id="custom-skin-brightness-error"
                      className="appearance-field-error"
                      role="alert"
                    >
                      {errors.brightness}
                    </p>
                  )}
                </div>
                <div className="appearance-form-field">
                  <label htmlFor="theme-editor-preset">{t("appearance.dialog.presetLabel")}</label>
                  <select
                    id="theme-editor-preset"
                    value={presetId}
                    onChange={(event) => applyBuiltinPreset(event.target.value)}
                  >
                    <option value="">{t("appearance.dialog.presetNone")}</option>
                    {builtinSkins.map((skin) => (
                      <option key={skin.id} value={skin.id}>
                        {skin.id}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="appearance-token-groups">
                {TOKEN_GROUPS.map((group) => (
                  <fieldset key={group.legendKey} className="appearance-token-group">
                    <legend>{t(group.legendKey)}</legend>
                    <div className="appearance-token-grid">
                      {group.keys.map((key) => {
                        const error = errors.tokens?.[key];
                        return (
                          <div key={key} className="appearance-token-field">
                            <label htmlFor={`theme-token-${key}`}>{key}</label>
                            <input
                              type="color"
                              className="appearance-token-picker"
                              aria-label={t("appearance.token.pickerAria", { key })}
                              value={colorPickerValue(form.tokens[key])}
                              onChange={(event) => updateToken(key, event.target.value)}
                            />
                            <input
                              id={`theme-token-${key}`}
                              className="appearance-token-hex"
                              value={form.tokens[key]}
                              placeholder="#rrggbb"
                              spellCheck={false}
                              autoComplete="off"
                              aria-invalid={error ? true : undefined}
                              aria-describedby={error ? `theme-token-${key}-error` : undefined}
                              onChange={(event) => updateToken(key, event.target.value)}
                            />
                            {error && (
                              <p
                                id={`theme-token-${key}-error`}
                                className="appearance-field-error"
                                role="alert"
                              >
                                {error}
                              </p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </fieldset>
                ))}
              </div>

              <details className="appearance-advanced">
                <summary>{t("appearance.advanced.title")}</summary>
                <fieldset>
                  <legend>{t("appearance.advanced.derivedLegend")}</legend>
                  <div className="appearance-derived-list">
                    {DERIVED_COLOR_TOKEN_KEYS.map((key) => {
                      const overrideValue = form.overrides[key] ?? "";
                      const hasOverride = overrideValue.trim().length > 0;
                      const overrideError = errors.overrides?.[key];
                      const computedValue = computedTheme?.[key];
                      const normalizedOverride = hasOverride
                        ? normalizeThemeColor(overrideValue, true)
                        : null;
                      const overrideApplied =
                        normalizedOverride !== null &&
                        computedValue !== undefined &&
                        normalizedOverride !== computedValue;
                      return (
                        <div key={key} className="appearance-derived-row">
                          <label htmlFor={`theme-override-${key}`}>{key}</label>
                          <span id={`theme-derived-${key}`} className="appearance-derived-computed">
                            {computedTheme?.[key] ?? ""}
                          </span>
                          <input
                            id={`theme-override-${key}`}
                            className="appearance-token-hex"
                            value={overrideValue}
                            placeholder={t("appearance.token.overridePlaceholder")}
                            spellCheck={false}
                            autoComplete="off"
                            aria-invalid={overrideError ? true : undefined}
                            aria-describedby={`theme-derived-${key}${
                              overrideError ? ` theme-override-${key}-error` : ""
                            }`}
                            onChange={(event) => updateOverride(key, event.target.value)}
                          />
                          {overrideApplied && (
                            <span className="appearance-override-marker">
                              {t("appearance.advanced.overrideApplied")}
                            </span>
                          )}
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            aria-label={t("appearance.advanced.overrideResetAria", { key })}
                            disabled={!hasOverride}
                            onClick={() => resetOverride(key)}
                          >
                            {t("appearance.advanced.overrideReset")}
                          </Button>
                          {overrideError && (
                            <p
                              id={`theme-override-${key}-error`}
                              className="appearance-field-error"
                              role="alert"
                            >
                              {overrideError}
                            </p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  <div className="appearance-actions">
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={!hasAnyOverride}
                      onClick={resetAllOverrides}
                    >
                      {t("appearance.advanced.resetAllOverrides")}
                    </Button>
                  </div>
                </fieldset>
              </details>

              <section
                className="appearance-preview"
                aria-label={t("appearance.preview.title")}
              >
                <h3>{t("appearance.preview.title")}</h3>
                {previewTheme ? (
                  <div
                    className="theme-preview"
                    style={resolvedThemeCssVariables(previewTheme) as CSSProperties}
                  >
                    <div className="theme-preview-card">
                      <p>
                        <strong>{t("appearance.preview.cardTitle")}</strong>
                      </p>
                      <p>{t("appearance.preview.bodyText")}</p>
                      <p className="theme-preview-muted">{t("appearance.preview.mutedText")}</p>
                    </div>
                    <div className="theme-preview-row">
                      <span className="theme-preview-button primary">
                        {t("appearance.preview.primary")}
                      </span>
                      <span className="theme-preview-button secondary">
                        {t("appearance.preview.secondary")}
                      </span>
                      <span className="theme-preview-button ghost">
                        {t("appearance.preview.ghost")}
                      </span>
                    </div>
                    <div className="theme-preview-row">
                      <span className="theme-preview-badge danger">
                        {t("appearance.preview.danger")}
                      </span>
                      <span className="theme-preview-badge warning">
                        {t("appearance.preview.warning")}
                      </span>
                      <span className="theme-preview-badge success">
                        {t("appearance.preview.success")}
                      </span>
                      <span className="theme-preview-badge info">
                        {t("appearance.preview.info")}
                      </span>
                    </div>
                    <p className="theme-preview-input">{t("appearance.preview.input")}</p>
                    <div className="theme-preview-row">
                      <span className="theme-preview-button secondary theme-preview-focus">
                        {t("appearance.preview.focus")}
                      </span>
                    </div>
                  </div>
                ) : (
                  <p role="status">{t("appearance.preview.placeholder")}</p>
                )}
              </section>

              {previewWarnings.length > 0 && (
                <>
                  {/* Default ko: aria-label="대비 경고", 대비 기준 미달 {previewWarnings.length}건 */}
                  <div
                    className="appearance-contrast-warning"
                    role="note"
                    aria-label={t("appearance.contrast.warningAria")}
                  >
                    <p className="appearance-contrast-warning-head">
                      <span aria-hidden="true">⚠</span>{" "}
                      {t("appearance.contrast.warningCount", {
                        count: previewWarnings.length,
                      })}
                    </p>
                    {previewWarnings.map((warning) => (
                      <p key={warning}>{warning}</p>
                    ))}
                  </div>
                </>
              )}
              {errors.form && (
                <p className="appearance-field-error" role="alert">
                  {errors.form}
                </p>
              )}
              <div className="appearance-actions">
                <Button type="submit" variant="primary" size="sm">
                  {editingId
                    ? t("appearance.dialog.saveEdit")
                    : t("appearance.dialog.addTitle")}
                </Button>
                {editingId && (
                  <Button type="button" variant="ghost" size="sm" onClick={closeForm}>
                    {t("appearance.dialog.cancelEdit")}
                  </Button>
                )}
              </div>
            </form>
          </section>
        </div>
      )}
    </div>
  );
}
