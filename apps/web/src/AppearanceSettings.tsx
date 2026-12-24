import { useAppearance } from "./useAppearance";
import {
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SCHEME,
  CATPPUCCIN_SOURCE_URL,
  LAYOUT_IDS,
  resolveLayoutId,
} from "./appearance";
import type { LayoutId } from "./appearance";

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

export function AppearanceSettings() {
  const { layout, skinId, skins, setLayout, setSkin, resetAppearance } = useAppearance();
  const current = resolveLayoutId(layout);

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
          {skins.map((skin) => (
            <label key={skin.id} className="appearance-skin-option">
              <input
                type="radio"
                name="appearance-skin"
                value={skin.id}
                checked={skinId === skin.id}
                onChange={() => setSkin(skin.id)}
              />
              <span className="appearance-skin-swatch" aria-hidden="true">
                <span style={{ background: skin.colors.base }} />
                <span style={{ background: skin.colors.text }} />
                <span style={{ background: skin.colors.mauve }} />
              </span>
              <span className="appearance-option-text">
                <strong>{skin.id}</strong>
                <span>{skin.brightness === "dark" ? "어두운 팔레트 (dark)" : "밝은 팔레트 (light)"}</span>
              </span>
            </label>
          ))}
        </fieldset>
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

      <div className="appearance-actions">
        <button type="button" onClick={resetAppearance}>
          기본값으로 되돌리기
        </button>
      </div>
    </div>
  );
}
