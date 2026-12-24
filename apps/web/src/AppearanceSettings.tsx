import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import { useAppearance } from "./useAppearance";
import {
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SCHEME,
  CATPPUCCIN_SOURCE_URL,
  LAYOUT_IDS,
  PALETTE_COLOR_KEYS,
  contrastWarnings,
  parsePaletteColors,
  resolveLayoutId,
} from "./appearance";
import type {
  ColorSkin,
  CustomSkinInput,
  LayoutId,
  SkinValidationErrors,
} from "./appearance";

const LAYOUT_OPTIONS: Record<LayoutId, { label: string; description: string }> = {
  default: {
    label: "default",
    description: "PC 좌측 세로 내비게이션과 Companion 오버레이(기본값)",
  },
  topbar: {
    label: "topbar",
    description: "PC 상단 가로 내비게이션과 전체 폭 패널",
  },
  split: {
    label: "split",
    description: "PC Companion 아바타와 대화를 좌우로 분할",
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
  return brightness === "dark" ? "어두운 팔레트 (dark)" : "밝은 팔레트 (light)";
}

function SkinOptionContent({ skin }: { skin: ColorSkin }) {
  return (
    <>
      <span className="appearance-skin-swatch" aria-hidden="true">
        <span style={{ background: skin.colors.base }} />
        <span style={{ background: skin.colors.text }} />
        <span style={{ background: skin.colors.mauve }} />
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

  const [form, setForm] = useState<CustomSkinInput>(EMPTY_FORM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [errors, setErrors] = useState<SkinValidationErrors>({});
  const [feedback, setFeedback] = useState("");

  const previewColors = useMemo(() => parsePaletteColors(form.colors), [form.colors]);
  const previewWarnings = useMemo(
    () => (previewColors ? contrastWarnings(previewColors) : []),
    [previewColors],
  );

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
  }

  function cancelEdit() {
    setEditingId(null);
    setForm(EMPTY_FORM);
    setErrors({});
    setFeedback("");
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
        ? `커스텀 스킨을 수정했습니다: ${result.skin.id}`
        : `커스텀 스킨을 추가하고 선택했습니다: ${result.skin.id}`,
    );
    setEditingId(null);
    setForm(EMPTY_FORM);
    setErrors({});
  }

  function removeCustomSkin(skin: ColorSkin) {
    deleteCustomSkin(skin.id);
    if (editingId === skin.id) cancelEdit();
    setFeedback(`커스텀 스킨을 삭제했습니다: ${skin.id}`);
  }

  return (
    <div className="appearance-settings">
      <section className="appearance-section" aria-label="레이아웃">
        <h2>레이아웃</h2>
        <p className="provider-meta">
          선택한 레이아웃은 이 기기에만 저장되며 즉시 적용됩니다. 모바일 폭에서는 하단
          내비게이션과 기본 세로 배치를 유지합니다.
        </p>
        <fieldset className="appearance-layout-options">
          <legend>내장 레이아웃 프리셋</legend>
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
            </label>
          ))}
        </fieldset>
        <p className="provider-meta" role="status">
          현재 레이아웃: <strong>{current}</strong>
        </p>
      </section>

      <section className="appearance-section" aria-label="컬러 스킨">
        <h2>컬러 스킨</h2>
        <p className="provider-meta">
          선택한 컬러 스킨은 이 기기에만 저장되며 앱 전체에 즉시 적용됩니다. 내장 팔레트는
          읽기 전용입니다.
        </p>
        <fieldset className="appearance-skin-options">
          <legend>{CATPPUCCIN_SCHEME}</legend>
          {builtinSkins.map((skin) => (
            <label key={skin.id} className="appearance-skin-option">
              <input
                type="radio"
                name="appearance-skin"
                value={skin.id}
                checked={skinId === skin.id}
                onChange={() => setSkin(skin.id)}
              />
              <SkinOptionContent skin={skin} />
            </label>
          ))}
        </fieldset>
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
                  </label>
                  <div className="appearance-custom-skin-actions">
                    <button type="button" onClick={() => startEdit(skin)}>
                      {skin.id} 수정
                    </button>
                    <button type="button" onClick={() => removeCustomSkin(skin)}>
                      {skin.id} 삭제
                    </button>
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
        <p className="provider-meta" role="status">
          현재 컬러 스킨: <strong>{skinId}</strong>
        </p>
        <p className="appearance-attribution">
          팔레트 출처:{" "}
          <a href={CATPPUCCIN_SOURCE_URL} target="_blank" rel="noreferrer noopener">
            catppuccin.com/palette
          </a>{" "}
          · {CATPPUCCIN_LICENSE_NOTICE}
        </p>
      </section>

      <section className="appearance-section" aria-label="커스텀 스킨">
        <h2>{editingId ? "커스텀 스킨 수정" : "커스텀 스킨 추가"}</h2>
        <p className="provider-meta">
          스킴 이름과 팔레트 이름, 밝기 구분, Catppuccin 26색 값을 입력합니다. 정규 이름은
          {" "}
          <code>{"{SCHEME_NAME}/{PALETTE_NAME}"}</code> 형식이며 같은 스킴 아래 여러 팔레트를 둘
          수 있습니다.
        </p>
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
            <legend>Catppuccin 26색 값 (6자리 16진수)</legend>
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
          {feedback && <p role="status">{feedback}</p>}
          <div className="appearance-actions">
            <button type="submit">{editingId ? "변경 저장" : "커스텀 스킨 추가"}</button>
            {editingId && (
              <button type="button" onClick={cancelEdit}>
                수정 취소
              </button>
            )}
          </div>
        </form>
      </section>

      <div className="appearance-actions">
        <button type="button" onClick={resetAppearance}>
          기본값으로 되돌리기
        </button>
      </div>
    </div>
  );
}
