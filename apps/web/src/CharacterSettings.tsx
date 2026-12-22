import { USER_AVATAR_MODELS } from "./avatarModels";
import { useAvatarPreferences } from "./useAvatarPreferences";
import { useExpressionIntensity } from "./useExpressionIntensity";

export function CharacterSettings() {
  const { selectedModel, setSelectedModelId, reducedMotion, setReducedMotion } =
    useAvatarPreferences();
  const { intensity, setIntensity, saving, error } = useExpressionIntensity();

  return (
    <div className="character-settings">
      <section className="provider-section" aria-label="캐릭터 선택">
        <h2>캐릭터 선택</h2>
        <div className="avatar-model-switcher" role="group" aria-label="허용된 아바타 모델">
          {USER_AVATAR_MODELS.map((model) => (
            <button
              key={model.id}
              type="button"
              className="chip"
              aria-pressed={selectedModel.id === model.id}
              onClick={() => setSelectedModelId(model.id)}
            >
              {model.name}
            </button>
          ))}
        </div>

        <div className="character-license-card">
          {selectedModel.avatarUrl && (
            <img
              className="character-preview-portrait"
              src={selectedModel.avatarUrl}
              alt={`${selectedModel.name} 미리보기`}
            />
          )}
          <div className="character-license-info">
            <h3>라이선스 및 출처</h3>
            <p className="avatar-attribution">
              {selectedModel.name} · {selectedModel.attribution} · {selectedModel.license}
            </p>
            <dl className="character-meta">
              <dt>원작자</dt>
              <dd>{selectedModel.attribution}</dd>
              <dt>라이선스</dt>
              <dd>{selectedModel.license}</dd>
            </dl>
          </div>
        </div>
      </section>

      <section className="provider-section" aria-label="모션 설정">
        <h2>모션 설정</h2>
        <div className="character-motion-row">
          <button
            type="button"
            className="chip"
            aria-pressed={reducedMotion}
            onClick={() => setReducedMotion(!reducedMotion)}
          >
            {reducedMotion ? "모션 감소 켜짐" : "모션 감소"}
          </button>
        </div>
        <p className="provider-meta">
          OS의 모션 감소 설정을 기본으로 따르며, 여기서 아바타 시선 추적과 애니메이션을 수동으로
          전환할 수 있습니다.
        </p>
      </section>

      <section className="provider-section" aria-label="표현 설정">
        <h2>표현 설정</h2>
        <label htmlFor="expression-intensity">표현 강도</label>
        <div className="character-motion-row">
          <input
            id="expression-intensity"
            type="range"
            min={0}
            max={100}
            step={5}
            value={Math.round(intensity * 100)}
            aria-valuetext={`${Math.round(intensity * 100)}%`}
            onChange={(event) => setIntensity(Number(event.target.value) / 100)}
          />
          <span>{Math.round(intensity * 100)}%</span>
        </div>
        <p className="provider-meta">
          대화 맥락에 따른 아바타 표정과 음성 스타일의 강도를 조절합니다.
          {saving ? " 저장 중…" : error ? " 서버에 저장하지 못했습니다. 로컬 설정을 유지합니다." : ""}
        </p>
      </section>
    </div>
  );
}
