import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChatRequestError } from "./chat";
import {
  CANONICAL_EMOTION_KEYS,
  CANONICAL_EMOTION_LABELS,
  DISABLED_VOCALIZATIONS,
  REQUIRED_FEATURES,
  REQUIRED_FEATURE_LABELS,
  VOCALIZATION_LABELS,
  readSpeechProfile,
  saveSpeechProfile,
  speechProfileUpdate,
} from "./characterSpeech";
import type {
  BaselineProsody,
  CanonicalEmotionLabel,
  CharacterSpeechProfile,
  EmotionOverride,
  EmotionOverrides,
  ExpressionPolicy,
  ExpressionProfile,
  RequiredFeature,
  SpeechBinding,
  VocalHabits,
  VocalizationEvent,
} from "./characterSpeech";
import { Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";

const MAX_FALLBACK_BINDINGS = 4;

export type SpeechSourceOption = {
  id: string;
  provider_key: string;
  enabled: boolean;
  tts_model: string;
  voices: string[];
};

type Draft = {
  expression: ExpressionProfile;
  baseline: BaselineProsody;
  habits: VocalHabits;
  expression_policy: ExpressionPolicy;
  emotion_overrides: EmotionOverrides;
  disabled_vocalizations: VocalizationEvent[];
  dsp_allowed: boolean;
  required_features: RequiredFeature[];
  fallback_bindings: SpeechBinding[];
};

function cloneOverrides(overrides: EmotionOverrides): EmotionOverrides {
  const copy: EmotionOverrides = {};
  for (const key of CANONICAL_EMOTION_KEYS) {
    const value = overrides[key];
    if (value) copy[key] = { ...value };
  }
  return copy;
}

function draftFromProfile(profile: CharacterSpeechProfile): Draft {
  return {
    expression: { ...profile.expression },
    baseline: { ...profile.baseline },
    habits: { ...profile.habits },
    expression_policy: { ...profile.expression_policy },
    emotion_overrides: cloneOverrides(profile.emotion_overrides),
    disabled_vocalizations: [...profile.disabled_vocalizations],
    dsp_allowed: profile.dsp_allowed,
    required_features: [...profile.required_features],
    fallback_bindings: profile.fallback_bindings.map((binding) => ({
      ...binding,
    })),
  };
}

function errorMessage(reason: unknown, fallback: string): string {
  if (reason instanceof ChatRequestError) {
    return reason.message || fallback;
  }
  return fallback;
}

function numeric(value: string, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

export function CharacterSpeechPanel({
  characterId,
  disabled = false,
  sources = [],
}: {
  characterId: string;
  disabled?: boolean;
  sources?: SpeechSourceOption[];
}) {
  const { t } = useI18n();
  const [profile, setProfile] = useState<CharacterSpeechProfile | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [conflict, setConflict] = useState(false);
  const [newEmotion, setNewEmotion] = useState<CanonicalEmotionLabel>("joy");
  const requestRef = useRef(0);

  async function load() {
    const requestId = ++requestRef.current;
    setLoading(true);
    setError("");
    setStatus("");
    setConflict(false);
    try {
      const next = await readSpeechProfile(characterId);
      if (requestId !== requestRef.current) return;
      setProfile(next);
      setDraft(draftFromProfile(next));
    } catch (reason) {
      if (requestId !== requestRef.current) return;
      setError(errorMessage(reason, t("speech.profile.loadError")));
    } finally {
      if (requestId === requestRef.current) setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    return () => {
      requestRef.current += 1;
    };
  }, [characterId]);

  function updateExpression<K extends keyof ExpressionProfile>(
    key: K,
    value: ExpressionProfile[K],
  ) {
    setDraft((current) => {
      if (!current) return current;
      const expression: ExpressionProfile = { ...current.expression };
      expression[key] = value;
      return { ...current, expression };
    });
  }

  function updateBaseline<K extends keyof BaselineProsody>(
    key: K,
    value: BaselineProsody[K],
  ) {
    setDraft((current) => {
      if (!current) return current;
      const baseline: BaselineProsody = { ...current.baseline };
      baseline[key] = value;
      return { ...current, baseline };
    });
  }

  function updateHabits<K extends keyof VocalHabits>(
    key: K,
    value: VocalHabits[K],
  ) {
    setDraft((current) => {
      if (!current) return current;
      const habits: VocalHabits = { ...current.habits };
      habits[key] = value;
      return { ...current, habits };
    });
  }

  function updatePolicy<K extends keyof ExpressionPolicy>(
    key: K,
    value: ExpressionPolicy[K],
  ) {
    setDraft((current) => {
      if (!current) return current;
      const expression_policy: ExpressionPolicy = { ...current.expression_policy };
      expression_policy[key] = value;
      return { ...current, expression_policy };
    });
  }

  function toggleVocalization(event: VocalizationEvent, checked: boolean) {
    setDraft((current) => {
      if (!current) return current;
      const disabledSet = new Set(current.disabled_vocalizations);
      if (checked) disabledSet.add(event);
      else disabledSet.delete(event);
      return {
        ...current,
        disabled_vocalizations: DISABLED_VOCALIZATIONS.filter((item) =>
          disabledSet.has(item),
        ),
      };
    });
  }

  function toggleRequiredFeature(feature: RequiredFeature, checked: boolean) {
    setDraft((current) => {
      if (!current) return current;
      const requiredSet = new Set(current.required_features);
      if (checked) requiredSet.add(feature);
      else requiredSet.delete(feature);
      return {
        ...current,
        required_features: REQUIRED_FEATURES.filter((item) =>
          requiredSet.has(item),
        ),
      };
    });
  }

  function updateFallbackBinding(
    index: number,
    patch: Partial<SpeechBinding>,
  ) {
    setDraft((current) => {
      if (!current) return current;
      const fallback_bindings = current.fallback_bindings.map((binding, at) =>
        at === index ? { ...binding, ...patch } : binding,
      );
      return { ...current, fallback_bindings };
    });
  }

  function addFallbackBinding() {
    setDraft((current) => {
      if (!current) return current;
      if (
        current.fallback_bindings.length >= MAX_FALLBACK_BINDINGS ||
        fallbackSources.length === 0
      ) {
        return current;
      }
      const used = new Set(
        current.fallback_bindings.map((binding) => binding.provider_id),
      );
      const source =
        fallbackSources.find((item) => !used.has(item.id)) ??
        fallbackSources[0];
      if (!source) return current;
      return {
        ...current,
        fallback_bindings: [
          ...current.fallback_bindings,
          {
            role: "fallback",
            provider_id: source.id,
            model_id: source.tts_model,
            voice: null,
            language: null,
            region: null,
            configuration_version: profile?.version ?? 0,
          },
        ],
      };
    });
  }

  function removeFallbackBinding(index: number) {
    setDraft((current) => {
      if (!current) return current;
      return {
        ...current,
        fallback_bindings: current.fallback_bindings.filter(
          (_, at) => at !== index,
        ),
      };
    });
  }

  function updateOverride<K extends keyof EmotionOverride>(
    label: CanonicalEmotionLabel,
    key: K,
    value: EmotionOverride[K],
  ) {
    setDraft((current) => {
      if (!current) return current;
      const existing = current.emotion_overrides[label];
      if (!existing) return current;
      const override: EmotionOverride = { ...existing };
      override[key] = value;
      const emotion_overrides: EmotionOverrides = { ...current.emotion_overrides };
      emotion_overrides[label] = override;
      return { ...current, emotion_overrides };
    });
  }

  function addOverride(label: CanonicalEmotionLabel) {
    setDraft((current) => {
      if (!current || current.emotion_overrides[label]) return current;
      const emotion_overrides: EmotionOverrides = { ...current.emotion_overrides };
      emotion_overrides[label] = {
        intensity_multiplier: 1,
        speaking_rate_multiplier: 1,
      };
      return { ...current, emotion_overrides };
    });
  }

  function removeOverride(label: CanonicalEmotionLabel) {
    setDraft((current) => {
      if (!current) return current;
      const emotion_overrides: EmotionOverrides = { ...current.emotion_overrides };
      delete emotion_overrides[label];
      return { ...current, emotion_overrides };
    });
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!profile || !draft || saving || disabled) return;
    setSaving(true);
    setError("");
    setStatus("");
    setConflict(false);
    try {
      const updated = await saveSpeechProfile(
        characterId,
        speechProfileUpdate({ ...profile, ...draft }),
      );
      setProfile(updated);
      setDraft(draftFromProfile(updated));
      setStatus(t("speech.profile.saved"));
    } catch (reason) {
      if (
        reason instanceof ChatRequestError &&
        reason.status === 409 &&
        reason.code === "speech_profile_version_conflict"
      ) {
        setConflict(true);
        setError(t("speech.profile.conflict"));
      } else {
        setError(errorMessage(reason, t("speech.profile.saveError")));
      }
    } finally {
      setSaving(false);
    }
  }

  const fallbackSources = sources.filter(
    (source) => source.enabled && source.tts_model.trim().length > 0,
  );
  const overrideKeys = draft
    ? CANONICAL_EMOTION_KEYS.filter((key) => Boolean(draft.emotion_overrides[key]))
    : [];
  const availableEmotions = CANONICAL_EMOTION_KEYS.filter(
    (key) => !overrideKeys.includes(key),
  );
  const selectedNewEmotion = availableEmotions.includes(newEmotion)
    ? newEmotion
    : (availableEmotions[0] ?? "");

  return (
    <section aria-label={t("speech.profile.aria")} className="speech-profile-panel">
      <h3>
        {t("speech.profile.title")}{" "}
        {profile && <span className="speech-version">v{profile.version}</span>}
      </h3>
      <p className="provider-meta">{t("speech.profile.note")}</p>
      {loading && !draft && <p role="status">{t("speech.profile.loading")}</p>}
      {error && <p role="alert">{error}</p>}
      {conflict && (
        <Button
          type="button"
          size="sm"
          hug
          disabled={disabled || loading}
          onClick={() => void load()}
        >
          {t("speech.profile.reloadLatest")}
        </Button>
      )}
      {status && <p role="status">{status}</p>}
      {draft && (
        <form aria-label={t("speech.profile.editAria")} onSubmit={(event) => void save(event)}>
          <fieldset className="speech-fieldset">
            <legend>{t("speech.expression.title")}</legend>
            <div className="speech-grid">
              <label htmlFor="speech-expression-expressiveness">
                {t("speech.expression.expressiveness")}
                <input
                  id="speech-expression-expressiveness"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression.expressiveness}
                  onChange={(e) =>
                    updateExpression(
                      "expressiveness",
                      numeric(e.target.value, draft.expression.expressiveness),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-expression-warmth">
                {t("speech.expression.warmth")}
                <input
                  id="speech-expression-warmth"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression.warmth}
                  onChange={(e) =>
                    updateExpression(
                      "warmth",
                      numeric(e.target.value, draft.expression.warmth),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-expression-playfulness">
                {t("speech.expression.playfulness")}
                <input
                  id="speech-expression-playfulness"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression.playfulness}
                  onChange={(e) =>
                    updateExpression(
                      "playfulness",
                      numeric(e.target.value, draft.expression.playfulness),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-expression-assertiveness">
                {t("speech.expression.assertiveness")}
                <input
                  id="speech-expression-assertiveness"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression.assertiveness}
                  onChange={(e) =>
                    updateExpression(
                      "assertiveness",
                      numeric(e.target.value, draft.expression.assertiveness),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-expression-formality">
                {t("speech.expression.formality")}
                <input
                  id="speech-expression-formality"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression.formality}
                  onChange={(e) =>
                    updateExpression(
                      "formality",
                      numeric(e.target.value, draft.expression.formality),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-expression-restraint">
                {t("speech.expression.restraint")}
                <input
                  id="speech-expression-restraint"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression.emotional_restraint}
                  onChange={(e) =>
                    updateExpression(
                      "emotional_restraint",
                      numeric(e.target.value, draft.expression.emotional_restraint),
                    )
                  }
                />
              </label>
            </div>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.baseline.title")}</legend>
            <div className="speech-grid">
              <label htmlFor="speech-baseline-language">
                {t("speech.baseline.language")}
                <input
                  id="speech-baseline-language"
                  type="text"
                  maxLength={35}
                  disabled={disabled || saving}
                  value={draft.baseline.language}
                  onChange={(e) => updateBaseline("language", e.target.value)}
                />
              </label>
              <label htmlFor="speech-baseline-rate">
                {t("speech.baseline.rate")}
                <input
                  id="speech-baseline-rate"
                  type="number"
                  min={0.5}
                  max={2}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.baseline.speaking_rate}
                  onChange={(e) =>
                    updateBaseline(
                      "speaking_rate",
                      numeric(e.target.value, draft.baseline.speaking_rate),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-baseline-pitch-offset">
                {t("speech.baseline.pitchOffset")}
                <input
                  id="speech-baseline-pitch-offset"
                  type="number"
                  min={-12}
                  max={12}
                  step={0.5}
                  disabled={disabled || saving}
                  value={draft.baseline.pitch_offset_semitones}
                  onChange={(e) =>
                    updateBaseline(
                      "pitch_offset_semitones",
                      numeric(
                        e.target.value,
                        draft.baseline.pitch_offset_semitones,
                      ),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-baseline-pitch-variation">
                {t("speech.baseline.pitchVariation")}
                <input
                  id="speech-baseline-pitch-variation"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.baseline.pitch_variation}
                  onChange={(e) =>
                    updateBaseline(
                      "pitch_variation",
                      numeric(e.target.value, draft.baseline.pitch_variation),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-baseline-volume">
                {t("speech.baseline.volume")}
                <input
                  id="speech-baseline-volume"
                  type="number"
                  min={-24}
                  max={12}
                  step={0.5}
                  disabled={disabled || saving}
                  value={draft.baseline.volume_gain_db}
                  onChange={(e) =>
                    updateBaseline(
                      "volume_gain_db",
                      numeric(e.target.value, draft.baseline.volume_gain_db),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-baseline-breathiness">
                {t("speech.baseline.breathiness")}
                <input
                  id="speech-baseline-breathiness"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.baseline.breathiness}
                  onChange={(e) =>
                    updateBaseline(
                      "breathiness",
                      numeric(e.target.value, draft.baseline.breathiness),
                    )
                  }
                />
              </label>
            </div>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.habits.title")}</legend>
            <div className="speech-grid">
              <label htmlFor="speech-habit-hesitation">
                {t("speech.habits.hesitation")}
                <input
                  id="speech-habit-hesitation"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.habits.nonverbal_hesitation}
                  onChange={(e) =>
                    updateHabits(
                      "nonverbal_hesitation",
                      numeric(e.target.value, draft.habits.nonverbal_hesitation),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-habit-laughter">
                {t("speech.habits.laughter")}
                <input
                  id="speech-habit-laughter"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.habits.laughter}
                  onChange={(e) =>
                    updateHabits(
                      "laughter",
                      numeric(e.target.value, draft.habits.laughter),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-habit-sigh">
                {t("speech.habits.sigh")}
                <input
                  id="speech-habit-sigh"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.habits.sigh}
                  onChange={(e) =>
                    updateHabits("sigh", numeric(e.target.value, draft.habits.sigh))
                  }
                />
              </label>
              <label htmlFor="speech-habit-dramatic-pauses">
                {t("speech.habits.dramaticPauses")}
                <input
                  id="speech-habit-dramatic-pauses"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.habits.dramatic_pauses}
                  onChange={(e) =>
                    updateHabits(
                      "dramatic_pauses",
                      numeric(e.target.value, draft.habits.dramatic_pauses),
                    )
                  }
                />
              </label>
            </div>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.policy.title")}</legend>
            <div className="speech-grid">
              <label htmlFor="speech-policy-max-intensity">
                {t("speech.policy.maxIntensity")}
                <input
                  id="speech-policy-max-intensity"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression_policy.max_intensity}
                  onChange={(e) =>
                    updatePolicy(
                      "max_intensity",
                      numeric(e.target.value, draft.expression_policy.max_intensity),
                    )
                  }
                />
              </label>
              <label htmlFor="speech-policy-transition-smoothing">
                {t("speech.policy.transitionSmoothing")}
                <input
                  id="speech-policy-transition-smoothing"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  disabled={disabled || saving}
                  value={draft.expression_policy.transition_smoothing}
                  onChange={(e) =>
                    updatePolicy(
                      "transition_smoothing",
                      numeric(
                        e.target.value,
                        draft.expression_policy.transition_smoothing,
                      ),
                    )
                  }
                />
              </label>
            </div>
            <label className="speech-checkbox" htmlFor="speech-policy-preserve-voice">
              <input
                id="speech-policy-preserve-voice"
                type="checkbox"
                disabled={disabled || saving}
                checked={draft.expression_policy.preserve_voice_identity}
                onChange={(e) =>
                  updatePolicy("preserve_voice_identity", e.target.checked)
                }
              />
              {t("speech.policy.preserveVoiceIdentity")}
            </label>
            <label className="speech-checkbox" htmlFor="speech-dsp-allowed">
              <input
                id="speech-dsp-allowed"
                type="checkbox"
                disabled={disabled || saving}
                checked={draft.dsp_allowed}
                onChange={(e) =>
                  setDraft((current) =>
                    current ? { ...current, dsp_allowed: e.target.checked } : current,
                  )
                }
              />
              {t("speech.policy.dsp")}
            </label>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.disabledVocalizations.title")}</legend>
            <div className="speech-checkbox-grid">
              {DISABLED_VOCALIZATIONS.map((event) => (
                <label
                  key={event}
                  className="speech-checkbox"
                  htmlFor={`speech-disabled-${event}`}
                >
                  <input
                    id={`speech-disabled-${event}`}
                    type="checkbox"
                    disabled={disabled || saving}
                    checked={draft.disabled_vocalizations.includes(event)}
                    onChange={(e) => toggleVocalization(event, e.target.checked)}
                  />
                  {VOCALIZATION_LABELS[event]}
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.requiredFeatures.title")}</legend>
            <div className="speech-checkbox-grid">
              {REQUIRED_FEATURES.map((feature) => (
                <label
                  key={feature}
                  className="speech-checkbox"
                  htmlFor={`speech-required-${feature}`}
                >
                  <input
                    id={`speech-required-${feature}`}
                    type="checkbox"
                    disabled={disabled || saving}
                    checked={draft.required_features.includes(feature)}
                    onChange={(e) =>
                      toggleRequiredFeature(feature, e.target.checked)
                    }
                  />
                  {REQUIRED_FEATURE_LABELS[feature]}
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.fallback.title")}</legend>
            <ul className="speech-override-list">
              {draft.fallback_bindings.map((binding, index) => {
                const currentId = binding.provider_id ?? "";
                const known = fallbackSources.some(
                  (source) => source.id === currentId,
                );
                const currentSource = sources.find(
                  (source) => source.id === currentId,
                );
                const selectedSource = fallbackSources.find(
                  (source) => source.id === currentId,
                );
                return (
                  <li key={index} className="speech-override-row">
                    <label htmlFor={`speech-fallback-provider-${index}`}>
                      {t("speech.fallback.provider")}
                      <select
                        id={`speech-fallback-provider-${index}`}
                        disabled={disabled || saving}
                        value={currentId}
                        onChange={(e) => {
                          const next = e.target.value;
                          const source = fallbackSources.find(
                            (item) => item.id === next,
                          );
                          updateFallbackBinding(index, {
                            provider_id: next,
                            model_id: source?.tts_model ?? binding.model_id,
                            voice: null,
                          });
                        }}
                      >
                        {!known && (
                          <option value={currentId}>
                            {currentSource?.provider_key ?? currentId}
                          </option>
                        )}
                        {fallbackSources.map((source) => (
                          <option key={source.id} value={source.id}>
                            {source.provider_key}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label htmlFor={`speech-fallback-model-${index}`}>
                      {t("speech.fallback.model")}
                      <input
                        id={`speech-fallback-model-${index}`}
                        type="text"
                        readOnly
                        value={binding.model_id}
                      />
                    </label>
                    <label htmlFor={`speech-fallback-voice-${index}`}>
                      {t("speech.fallback.voice")}
                      <input
                        id={`speech-fallback-voice-${index}`}
                        type="text"
                        maxLength={200}
                        list={`speech-fallback-voices-${index}`}
                        disabled={disabled || saving}
                        value={binding.voice ?? ""}
                        onChange={(e) =>
                          updateFallbackBinding(index, {
                            voice: e.target.value || null,
                          })
                        }
                      />
                    </label>
                    <datalist id={`speech-fallback-voices-${index}`}>
                      {selectedSource?.voices.map((voice) => (
                        <option key={voice} value={voice} />
                      ))}
                    </datalist>
                    <label htmlFor={`speech-fallback-language-${index}`}>
                      {t("speech.fallback.language")}
                      <input
                        id={`speech-fallback-language-${index}`}
                        type="text"
                        maxLength={35}
                        disabled={disabled || saving}
                        value={binding.language ?? ""}
                        onChange={(e) =>
                          updateFallbackBinding(index, {
                            language: e.target.value || null,
                          })
                        }
                      />
                    </label>
                    <label htmlFor={`speech-fallback-region-${index}`}>
                      {t("speech.fallback.region")}
                      <input
                        id={`speech-fallback-region-${index}`}
                        type="text"
                        maxLength={64}
                        disabled={disabled || saving}
                        value={binding.region ?? ""}
                        onChange={(e) =>
                          updateFallbackBinding(index, {
                            region: e.target.value || null,
                          })
                        }
                      />
                    </label>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={disabled || saving}
                      onClick={() => removeFallbackBinding(index)}
                      aria-label={t("speech.fallback.removeAria", {
                        index: index + 1,
                      })}
                    >
                      {t("speech.remove")}
                    </Button>
                  </li>
                );
              })}
            </ul>
            <Button
              type="button"
              size="sm"
              hug
              disabled={
                disabled ||
                saving ||
                draft.fallback_bindings.length >= MAX_FALLBACK_BINDINGS ||
                fallbackSources.length === 0
              }
              onClick={() => addFallbackBinding()}
            >
              {t("speech.fallback.add")}
            </Button>
          </fieldset>

          <fieldset className="speech-fieldset">
            <legend>{t("speech.overrides.title")}</legend>
            {overrideKeys.length === 0 && (
              <p className="provider-meta">{t("speech.overrides.empty")}</p>
            )}
            <ul className="speech-override-list">
              {overrideKeys.map((key) => {
                const override = draft.emotion_overrides[key];
                if (!override) return null;
                return (
                  <li key={key} className="speech-override-row">
                    <strong>
                      {CANONICAL_EMOTION_LABELS[key]}
                    </strong>
                    <label htmlFor={`speech-override-intensity-${key}`}>
                      {t("speech.overrides.intensityMultiplier")}
                      <input
                        id={`speech-override-intensity-${key}`}
                        type="number"
                        min={0}
                        max={2}
                        step={0.05}
                        disabled={disabled || saving}
                        value={override.intensity_multiplier}
                        onChange={(e) =>
                          updateOverride(
                            key,
                            "intensity_multiplier",
                            numeric(
                              e.target.value,
                              override.intensity_multiplier,
                            ),
                          )
                        }
                      />
                    </label>
                    <label htmlFor={`speech-override-rate-${key}`}>
                      {t("speech.overrides.rateMultiplier")}
                      <input
                        id={`speech-override-rate-${key}`}
                        type="number"
                        min={0.5}
                        max={2}
                        step={0.05}
                        disabled={disabled || saving}
                        value={override.speaking_rate_multiplier}
                        onChange={(e) =>
                          updateOverride(
                            key,
                            "speaking_rate_multiplier",
                            numeric(
                              e.target.value,
                              override.speaking_rate_multiplier,
                            ),
                          )
                        }
                      />
                    </label>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={disabled || saving}
                      onClick={() => removeOverride(key)}
                      aria-label={t("speech.removeOverrideAria", {
                        emotion: CANONICAL_EMOTION_LABELS[key],
                      })}
                    >
                      {t("speech.remove")}
                    </Button>
                  </li>
                );
              })}
            </ul>
            {availableEmotions.length > 0 && (
              <div className="character-motion-row">
                <label htmlFor="speech-override-add">
                  {t("speech.overrides.addLabel")}
                  <select
                    id="speech-override-add"
                    disabled={disabled || saving}
                    value={selectedNewEmotion}
                    onChange={(e) =>
                      setNewEmotion(e.target.value as CanonicalEmotionLabel)
                    }
                  >
                    {availableEmotions.map((key) => (
                      <option key={key} value={key}>
                        {CANONICAL_EMOTION_LABELS[key]}
                      </option>
                    ))}
                  </select>
                </label>
                <Button
                  type="button"
                  size="sm"
                  disabled={disabled || saving || !selectedNewEmotion}
                  onClick={() => {
                    if (selectedNewEmotion) addOverride(selectedNewEmotion);
                  }}
                >
                  {t("speech.overrides.add")}
                </Button>
              </div>
            )}
          </fieldset>

          <Button type="submit" variant="primary" size="sm" disabled={disabled || saving || loading}>
            {saving
              ? t("speech.profile.saving")
              : profile
                ? t("speech.profile.saveVersion", { version: profile.version })
                : t("speech.profile.save")}
          </Button>
        </form>
      )}
    </section>
  );
}
