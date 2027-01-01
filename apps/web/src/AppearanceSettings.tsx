import { useCallback, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { useAppearance } from "./useAppearance";
import { useModalFocusTrap } from "./useModalFocusTrap";
import {
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SCHEME,
  CATPPUCCIN_SOURCE_URL,
  LAYOUT_IDS,
  PALETTE_COLOR_KEYS,
  contrastWarnings,
  parsePaletteColors,
  resolveLayoutId,
  skinSwatchColors,
} from "./appearance";
import type {
  ColorSkin,
  CustomSkinInput,
  LayoutId,
  SkinValidationErrors,
} from "./appearance";
import { Badge, Button } from "./ui/primitives";

const LAYOUT_OPTIONS: Record<LayoutId, { label: string; description: string }> = {
  affection: {
    label: "Affection",
    description: "Personal Digital Affection 공식 레이아웃",
  },
};

const EMPTY_COLORS = Object.fromEntries(
  PALETTE_COLOR_KEYS.map((key) => [key, ""]),
) as Record<string, string>;

const EMPTY_FORM: CustomSkinInput = {
  scheme: "",
  palette: "",
  brightness: "light",
  colors: EMPTY_COLORS,
};

function brightnessLabel(brightness: ColorSkin["brightness"]): string {
  return brightness === "dark" ? "Dark" : "Light";
}

export function isCustomSkinFormDirty(
  form: CustomSkinInput,
  baseline: CustomSkinInput,
): boolean {
  if (
    form.scheme !== baseline.scheme ||
    form.palette !== baseline.palette ||
    form.brightness !== baseline.brightness
  ) {
    return true;
  }
  for (const key of PALETTE_COLOR_KEYS) {
    if ((form.colors[key] ?? "") !== (baseline.colors[key] ?? "")) return true;
  }
  return false;
}

/** Backdrop clicks and Escape must not discard unsaved custom skin edits. */
export function shouldCloseCustomSkinModal(dirty: boolean): boolean {
  return !dirty;
}

function SkinOptionContent({ skin }: { skin: ColorSkin }) {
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
    saveCustomSkin,
    deleteCustomSkin,
    resetAppearance,
  } = useAppearance();
  const current = resolveLayoutId(layout);

  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<CustomSkinInput>(EMPTY_FORM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [errors, setErrors] = useState<SkinValidationErrors>({});
  const [feedback, setFeedback] = useState("");
  const dialogRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  const previewColors = useMemo(() => parsePaletteColors(form.colors), [form.colors]);
  const previewWarnings = useMemo(
    () => (previewColors ? contrastWarnings(previewColors) : []),
    [previewColors],
  );

  const builtinGroups = useMemo(() => {
    const groups = new Map<string, ColorSkin[]>();
    for (const skin of builtinSkins) {
      const list = groups.get(skin.scheme) ?? [];
      list.push(skin);
      groups.set(skin.scheme, list);
    }
    return [...groups.entries()];
  }, [builtinSkins]);

  const customGroups = useMemo(() => {
    const groups = new Map<string, ColorSkin[]>();
    for (const skin of customSkins) {
      const list = groups.get(skin.scheme) ?? [];
      list.push(skin);
      groups.set(skin.scheme, list);
    }
    return [...groups.entries()];
  }, [customSkins]);

  function updateField(field: "scheme" | "palette" | "brightness", value: string) {
    setForm((previous) => ({ ...previous, [field]: value }));
    setErrors((previous) => ({ ...previous, [field]: undefined, form: undefined }));
    setFeedback("");
  }

  function updateColor(key: string, value: string) {
    setForm((previous) => ({ ...previous, colors: { ...previous.colors, [key]: value } }));
    setErrors((previous) => {
      if (!previous.colors) return { ...previous, form: undefined };
      const colors = { ...previous.colors };
      delete colors[key];
      return { ...previous, colors: Object.keys(colors).length > 0 ? colors : undefined, form: undefined };
    });
    setFeedback("");
  }

  const baselineForm = useMemo<CustomSkinInput>(() => {
    if (editingId) {
      const skin = customSkins.find((item) => item.id === editingId);
      if (skin) {
        return {
          scheme: skin.scheme,
          palette: skin.palette,
          brightness: skin.brightness,
          colors: { ...skin.colors },
        };
      }
    }
    return EMPTY_FORM;
  }, [customSkins, editingId]);
  const dirty = isCustomSkinFormDirty(form, baselineForm);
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

  function startEdit(skin: ColorSkin) {
    setEditingId(skin.id);
    setForm({
      scheme: skin.scheme,
      palette: skin.palette,
      brightness: skin.brightness,
      colors: { ...skin.colors },
    });
    setErrors({});
    setFeedback("");
    setFormOpen(true);
  }

  function submitCustomSkin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = saveCustomSkin(form, editingId ?? undefined);
    if (!result.ok) {
      setErrors(result.errors);
      setFeedback("");
      return;
    }
    setFeedback(
      editingId
        ? `커스텀 컬러 스킴을 수정했습니다: ${result.skin.id}`
        : `커스텀 컬러 스킴을 추가하고 선택했습니다: ${result.skin.id}`,
    );
    closeForm();
  }

  function removeCustomSkin(skin: ColorSkin) {
    deleteCustomSkin(skin.id);
    if (editingId === skin.id) closeForm();
    setFeedback(`커스텀 컬러 스킴을 삭제했습니다: ${skin.id}`);
  }

  const totalBuiltin = builtinSkins.length;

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
          <h2>내장 · 커스텀 컬러 스킴 ({builtinGroups.length}개 스킴 · {totalBuiltin}개 내장)</h2>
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
        {builtinGroups.map(([scheme, skins]) => (
          <fieldset key={scheme} className="appearance-skin-options">
            <legend>
              {scheme} ({skins.length})
              {scheme === CATPPUCCIN_SCHEME && (
                <span className="appearance-scheme-tag">출처·라이선스: Catppuccin · MIT</span>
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
        ))}
        {customGroups.map(([scheme, skins]) => (
          <fieldset key={scheme} className="appearance-skin-options">
            <legend>{scheme} (커스텀)</legend>
            {skins.map((skin) => {
              const warnings = contrastWarnings(skin.colors);
              return (
                <div key={skin.id} className="appearance-custom-skin-row">
                  <label className="appearance-skin-option">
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
                  <div className="appearance-custom-skin-actions">
                    <Button size="sm" variant="ghost" onClick={() => startEdit(skin)}>
                      {skin.id} 수정
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => removeCustomSkin(skin)}>
                      {skin.id} 삭제
                    </Button>
                  </div>
                  {warnings.length > 0 && (
                    <p className="appearance-contrast-warning" role="note">
                      {warnings[0]}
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
        <p className="appearance-attribution">
          팔레트 출처:{" "}
          <a href={CATPPUCCIN_SOURCE_URL} target="_blank" rel="noreferrer noopener">
            catppuccin.com/palette
          </a>{" "}
          · {CATPPUCCIN_LICENSE_NOTICE}
        </p>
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
                    onChange={(event) => updateField("scheme", event.target.value)}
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
                    onChange={(event) => updateField("palette", event.target.value)}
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
                    onChange={(event) => updateField("brightness", event.target.value)}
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
              </div>

              <fieldset className="appearance-color-grid">
                <legend>팔레트 26색 값 (6자리 16진수)</legend>
                {PALETTE_COLOR_KEYS.map((key) => {
                  const error = errors.colors?.[key];
                  return (
                    <div key={key} className="appearance-color-field">
                      <label htmlFor={`custom-color-${key}`}>{key}</label>
                      <input
                        id={`custom-color-${key}`}
                        value={form.colors[key] ?? ""}
                        placeholder="#rrggbb"
                        aria-invalid={error ? true : undefined}
                        aria-describedby={error ? `custom-color-${key}-error` : undefined}
                        onChange={(event) => updateColor(key, event.target.value)}
                      />
                      {error && (
                        <p
                          id={`custom-color-${key}-error`}
                          className="appearance-field-error"
                          role="alert"
                        >
                          {error}
                        </p>
                      )}
                    </div>
                  );
                })}
              </fieldset>

              {previewWarnings.length > 0 && (
                <div className="appearance-contrast-warning" role="note">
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
