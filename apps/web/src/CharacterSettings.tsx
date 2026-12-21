import { USER_AVATAR_MODELS } from "./avatarModels";
import { useAvatarPreferences } from "./useAvatarPreferences";

export function CharacterSettings() {
  const { selectedModel, setSelectedModelId, reducedMotion, setReducedMotion } =
    useAvatarPreferences();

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
    </div>
  );
}
