import { useCallback, useMemo, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import { useAppearance } from "./useAppearance";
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

const LAYOUT_OPTIONS: Record<LayoutId, { label: string; description: string }> = {
  affection: {
    label: "Affection",
    description: "Personal Digital Affection 공식 레이아웃",
  },
};

// Required semantic tokens grouped by role (docs/COLOR_SCHEME.md §8).
const TOKEN_GROUPS: ReadonlyArray<{ legend: string; keys: readonly RequiredTokenKey[] }> = [
  { legend: "배경 · 표면", keys: ["bg", "base", "surface", "surface-2"] },
  { legend: "텍스트", keys: ["text", "text-muted"] },
  { legend: "강조 · 포커스", keys: ["primary", "on-primary", "focus"] },
  { legend: "상태", keys: ["danger", "warning", "success", "info"] },
  { legend: "테두리", keys: ["border", "border-strong"] },
];

const EMPTY_FORM: ThemeEditorInput = emptyThemeEditorInput();

function brightnessLabel(brightness: Brightness): string {
  return brightness === "dark" ? "Dark" : "Light";
}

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
        <span>{brightnessLabel(skin.brightness)}</span>
      </span>
    </>
  );
}

export function AppearanceSettings() {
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
    [previewTheme],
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
  }, [customSkins]);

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
        ? `커스텀 컬러 스킴을 수정했습니다: ${result.theme.id}`
        : `커스텀 컬러 스킴을 추가하고 선택했습니다: ${result.theme.id}`,
    );
    closeForm();
  }

  function removeCustomSkin(theme: ThemeDefinition) {
    deleteCustomTheme(theme.id);
    if (editingId === theme.id) closeForm();
    setFeedback(`커스텀 컬러 스킴을 삭제했습니다: ${theme.id}`);
  }

  const hasAnyOverride = DERIVED_COLOR_TOKEN_KEYS.some(
    (key) => (form.overrides[key] ?? "").trim().length > 0,
  );

  return (
    <div className="appearance-settings">
      <div className="settings-grid appearance-grid">
      <section className="ui-card settings-card appearance-section appearance-layout-section" aria-label="레이아웃">
        <h2>레이아웃</h2>
        <fieldset className="appearance-layout-options">
          <legend className="sr-only">레이아웃 팩</legend>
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
                <span>{LAYOUT_OPTIONS[id].description}</span>
              </span>
              {current === id && <Badge tone="success">적용 중</Badge>}
            </label>
          ))}
        </fieldset>
        <p className="provider-meta" role="status">
          현재 레이아웃: <strong>{current}</strong>
        </p>
      </section>

      <section className="ui-card settings-card appearance-section appearance-skin-section" aria-label="컬러 스킴">
        <div className="settings-card-head">
          <h2>컬러 스킴</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={openCreate}
            aria-label="새 커스텀 컬러 스킴 추가"
            title="새 커스텀 컬러 스킴 추가"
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
                    출처·라이선스: {notice.scheme} · {notice.license}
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
                  {skinId === skin.id && <Badge tone="success">✓ 적용 중</Badge>}
                </label>
              ))}
            </fieldset>
          );
        })}
        {customGroups.map(([scheme, themes]) => (
          <fieldset key={scheme} className="appearance-skin-options">
            <legend>{scheme} (커스텀)</legend>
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
                    {skinId === theme.id && <Badge tone="success">✓ 적용 중</Badge>}
                  </label>
                  <div className="appearance-custom-skin-actions">
                    <Button size="sm" variant="ghost" onClick={() => startEdit(theme)}>
                      {theme.id} 수정
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => removeCustomSkin(theme)}>
                      {theme.id} 삭제
                    </Button>
                  </div>
                  {warnings.length > 0 && (
                    <p className="appearance-contrast-warning" role="note">
                      <span aria-hidden="true">⚠</span> {warnings[0]}
                      {warnings.length > 1 ? ` (외 ${warnings.length - 1}건)` : ""}
                    </p>
                  )}
                </div>
              );
            })}
          </fieldset>
        ))}
        {feedback && <p role="status">{feedback}</p>}
        <p className="provider-meta" role="status">
          현재 컬러 스킴: <strong>{skinId}</strong>
        </p>
        <div className="appearance-attribution" aria-label="컬러 스킴 출처 및 라이선스">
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
                  <summary>{notice.scheme} Apache-2.0 라이선스 전문</summary>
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
          기본값으로 되돌리기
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
                {editingId ? "커스텀 컬러 스킴 수정" : "커스텀 컬러 스킴 추가"}
              </h2>
              <Button
                ref={closeButtonRef}
                type="button"
                size="sm"
                className="chip"
                onClick={closeForm}
                aria-label="커스텀 컬러 스킴 닫기"
              >
                닫기
              </Button>
            </div>
            <form className="appearance-custom-form" onSubmit={submitCustomSkin} noValidate>
              <div className="appearance-form-grid">
                <div className="appearance-form-field">
                  <label htmlFor="custom-skin-scheme">스킴 이름</label>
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
                  <label htmlFor="custom-skin-palette">팔레트 이름</label>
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
                  <label htmlFor="custom-skin-brightness">밝기 구분</label>
                  <select
                    id="custom-skin-brightness"
                    value={form.brightness}
                    aria-invalid={errors.brightness ? true : undefined}
                    aria-describedby={errors.brightness ? "custom-skin-brightness-error" : undefined}
                    onChange={(event) =>
                      updateBrightness(event.target.value === "dark" ? "dark" : "light")
                    }
                  >
                    <option value="light">light (밝은 팔레트)</option>
                    <option value="dark">dark (어두운 팔레트)</option>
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
                  <label htmlFor="theme-editor-preset">내장 컬러 스킴에서 채우기</label>
                  <select
                    id="theme-editor-preset"
                    value={presetId}
                    onChange={(event) => applyBuiltinPreset(event.target.value)}
                  >
                    <option value="">선택 안 함</option>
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
                  <fieldset key={group.legend} className="appearance-token-group">
                    <legend>{group.legend}</legend>
                    <div className="appearance-token-grid">
                      {group.keys.map((key) => {
                        const error = errors.tokens?.[key];
                        return (
                          <div key={key} className="appearance-token-field">
                            <label htmlFor={`theme-token-${key}`}>{key}</label>
                            <input
                              type="color"
                              className="appearance-token-picker"
                              aria-label={`${key} 색상 선택기`}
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
                <summary>고급 설정</summary>
                <fieldset>
                  <legend>파생 토큰</legend>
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
                            placeholder="#rrggbb 또는 #rrggbbaa"
                            spellCheck={false}
                            autoComplete="off"
                            aria-invalid={overrideError ? true : undefined}
                            aria-describedby={`theme-derived-${key}${
                              overrideError ? ` theme-override-${key}-error` : ""
                            }`}
                            onChange={(event) => updateOverride(key, event.target.value)}
                          />
                          {overrideApplied && (
                            <span className="appearance-override-marker">오버라이드 적용됨</span>
                          )}
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            aria-label={`${key} 오버라이드 초기화`}
                            disabled={!hasOverride}
                            onClick={() => resetOverride(key)}
                          >
                            초기화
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
                      전체 오버라이드 초기화
                    </Button>
                  </div>
                </fieldset>
              </details>

              <section className="appearance-preview" aria-label="미리보기">
                <h3>미리보기</h3>
                {previewTheme ? (
                  <div
                    className="theme-preview"
                    style={resolvedThemeCssVariables(previewTheme) as CSSProperties}
                  >
                    <div className="theme-preview-card">
                      <p>
                        <strong>카드 제목</strong>
                      </p>
                      <p>본문 텍스트</p>
                      <p className="theme-preview-muted">보조 텍스트</p>
                    </div>
                    <div className="theme-preview-row">
                      <span className="theme-preview-button primary">주요</span>
                      <span className="theme-preview-button secondary">보조</span>
                      <span className="theme-preview-button ghost">고스트</span>
                    </div>
                    <div className="theme-preview-row">
                      <span className="theme-preview-badge danger">오류</span>
                      <span className="theme-preview-badge warning">경고</span>
                      <span className="theme-preview-badge success">성공</span>
                      <span className="theme-preview-badge info">정보</span>
                    </div>
                    <p className="theme-preview-input">입력 예시</p>
                    <div className="theme-preview-row">
                      <span className="theme-preview-button secondary theme-preview-focus">
                        포커스
                      </span>
                    </div>
                  </div>
                ) : (
                  <p role="status">
                    필수 토큰 15개를 올바른 색상 형식으로 입력하면 미리보기가 표시됩니다.
                  </p>
                )}
              </section>

              {previewWarnings.length > 0 && (
                <div
                  className="appearance-contrast-warning"
                  role="note"
                  aria-label="대비 경고"
                >
                  <p className="appearance-contrast-warning-head"><span aria-hidden="true">⚠</span> 대비 기준 미달 {previewWarnings.length}건</p>
                  {previewWarnings.map((warning) => (
                    <p key={warning}>{warning}</p>
                  ))}
                </div>
              )}
              {errors.form && (
                <p className="appearance-field-error" role="alert">
                  {errors.form}
                </p>
              )}
              <div className="appearance-actions">
                <Button type="submit" variant="primary" size="sm">
                  {editingId ? "변경 저장" : "커스텀 컬러 스킴 추가"}
                </Button>
                {editingId && (
                  <Button type="button" variant="ghost" size="sm" onClick={closeForm}>
                    수정 취소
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
