import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChatRequestError } from "./chat";
import {
  CANONICAL_EMOTION_LABELS,
  INTENT_KEYS,
  INTENT_LABELS,
  PREVIEW_CHUNK_BYTES,
  SITUATION_KEYS,
  SITUATION_LABELS,
  VOCALIZATION_LABELS,
  attemptStatusLabel,
  bindingRoleLabel,
  combinationStatusLabel,
  componentNameLabel,
  errorStageLabel,
  evidenceLabel,
  featureNameLabel,
  lossOutcomeLabel,
  previewSpeech,
  readSpeechProfile,
  reasonCodeLabel,
  resolutionOutcomeLabel,
  splitPcmChunks,
  usageOutcomeLabel,
} from "./characterSpeech";
import type {
  FeatureStatus,
  IntentLabel,
  SituationLabel,
  SpeechPreviewResponse,
} from "./characterSpeech";
import { VoicePlayer } from "./voicePlayer";
import { Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";

function formatNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

function providerSourceLabel(
  providerId: string | null,
  providerKey: string | null,
  t: I18n["t"],
): string {
  if (providerId === null) {
    if (providerKey && providerKey !== "injected") return providerKey;
    if (providerKey === "injected") return t("speech.preview.providerDefault");
    return t("speech.preview.providerNone");
  }
  return providerKey || t("speech.preview.providerRegistered");
}

function speechText(result: SpeechPreviewResponse): string {
  return result.ir.segments
    .map((segment) => (segment.type === "speech" ? segment.text : ""))
    .filter(Boolean)
    .join("");
}

function featureReason(
  feature: string,
  outcome: FeatureStatus,
  warnings: string[],
): string | null {
  if (outcome === "applied") return null;
  const code = `feature_${outcome}:${feature}`;
  return warnings.includes(code) ? code : null;
}

export function SpeechPreviewPanel({
  characterId,
  disabled = false,
}: {
  characterId: string;
  disabled?: boolean;
}) {
  const { t } = useI18n();
  const [text, setText] = useState("");
  const [intent, setIntent] = useState<"" | IntentLabel>("");
  const [situation, setSituation] = useState<SituationLabel>("normal");
  const [workContext, setWorkContext] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<SpeechPreviewResponse | null>(null);
  const [playing, setPlaying] = useState(false);
  const [playbackStatus, setPlaybackStatus] = useState("");
  const [profileVersion, setProfileVersion] = useState<number | null>(null);
  const playerRef = useRef<VoicePlayer | null>(null);

  useEffect(() => {
    setText("");
    setIntent("");
    setSituation("normal");
    setWorkContext(false);
    setResult(null);
    setError("");
    setPlaybackStatus("");
    setPlaying(false);
    setProfileVersion(null);
    let active = true;
    void readSpeechProfile(characterId).then(
      (profile) => {
        if (active) setProfileVersion(profile.version);
      },
      () => {
        // Preview still works without an expected profile version.
      },
    );
    return () => {
      active = false;
      playerRef.current?.stop();
      playerRef.current = null;
    };
  }, [characterId]);

  function stopPlayback() {
    const player = playerRef.current;
    if (player) player.stop(t("speech.preview.stopped"));
    setPlaying(false);
  }

  function play() {
    const audio = result?.audio;
    if (!audio) return;
    const chunks = splitPcmChunks(audio.data, PREVIEW_CHUNK_BYTES);
    if (chunks.length === 0) {
      setError(t("speech.preview.audioError"));
      return;
    }
    if (!playerRef.current) {
      playerRef.current = new VoicePlayer((nextStatus) => {
        setPlaybackStatus(nextStatus);
        if (
          nextStatus === t("speech.performance.complete") ||
          nextStatus === t("speech.performance.noResult")
        ) {
          setPlaying(false);
        }
      });
    }
    const player = playerRef.current;
    player.begin();
    player.prepare();
    for (const chunk of chunks) {
      player.play(chunk, audio.sample_rate);
    }
    player.complete();
    setPlaying(true);
    setError("");
  }

  async function requestPreview(event: FormEvent) {
    event.preventDefault();
    const trimmed = text.trim();
    if (!trimmed || loading || disabled) return;
    const player = playerRef.current;
    if (player) player.stop();
    setPlaying(false);
    setPlaybackStatus("");
    setLoading(true);
    setError("");
    setResult(null);
    try {
      const response = await previewSpeech(characterId, {
        text: trimmed,
        intent: intent === "" ? null : intent,
        situation,
        work_context: workContext,
        ...(profileVersion !== null
          ? { expected_profile_version: profileVersion }
          : {}),
      });
      setResult(response);
      setProfileVersion(response.profile_version);
    } catch (reason) {
      if (
        reason instanceof ChatRequestError &&
        reason.status === 409 &&
        reason.code === "preview_in_progress"
      ) {
        setError(t("speech.preview.inProgress"));
      } else if (
        reason instanceof ChatRequestError &&
        reason.status === 409 &&
        reason.code === "speech_profile_version_conflict"
      ) {
        setError(t("speech.preview.versionConflict"));
        try {
          const latest = await readSpeechProfile(characterId);
          setProfileVersion(latest.version);
        } catch {
          // Keep the previous version; the next request reports conflicts again.
        }
      } else if (reason instanceof ChatRequestError) {
        setError(reason.message || t("speech.preview.requestError"));
      } else {
        setError(t("speech.preview.requestError"));
      }
    } finally {
      setLoading(false);
    }
  }

  const featureEntries = result
    ? Object.entries(result.loss_report.features)
    : [];
  const resolution = result?.resolution;
  const selectedEvaluation =
    resolution && resolution.selected_index !== null
      ? resolution.bindings.find(
          (evaluation) => evaluation.index === resolution.selected_index,
        )
      : undefined;
  const requiredFeatures = selectedEvaluation
    ? selectedEvaluation.features.filter((feature) => feature.required)
    : [];
  const providerKeys = new Map<string, string>();
  let injectedProviderKey: string | null = null;
  if (result?.usage.provider_id && result.usage.provider_key) {
    providerKeys.set(result.usage.provider_id, result.usage.provider_key);
  } else if (result?.usage.provider_id === null && result.usage.provider_key) {
    injectedProviderKey = result.usage.provider_key;
  }
  for (const item of result?.errors ?? []) {
    if (item.provider_id && item.provider_key) {
      providerKeys.set(item.provider_id, item.provider_key);
    } else if (item.provider_id === null && item.provider_key) {
      injectedProviderKey = item.provider_key;
    }
  }
  const bindingProviderLabel = (providerId: string | null): string => {
    if (providerId === null) {
      return providerSourceLabel(null, injectedProviderKey, t);
    }
    return providerKeys.get(providerId) ?? t("speech.preview.providerRegistered");
  };

  return (
    <section aria-label={t("speech.preview.aria")} className="speech-preview-panel">
      <h3>{t("speech.preview.title")}</h3>
      <p className="provider-meta">{t("speech.preview.note")}</p>
      <form
        className="speech-preview-form"
        aria-label={t("speech.preview.formAria")}
        onSubmit={(event) => void requestPreview(event)}
      >
        <label htmlFor="speech-preview-text">
          {t("speech.preview.text")}
          <input
            id="speech-preview-text"
            type="text"
            maxLength={4000}
            disabled={disabled || loading}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={t("speech.preview.textPlaceholder")}
          />
        </label>
        <div className="speech-preview-row">
          <label htmlFor="speech-preview-intent">
            {t("speech.preview.intent")}
            <select
              id="speech-preview-intent"
              disabled={disabled || loading}
              value={intent}
              onChange={(e) => setIntent(e.target.value as "" | IntentLabel)}
            >
              <option value="">{t("speech.preview.intentAuto")}</option>
              {INTENT_KEYS.map((key) => (
                <option key={key} value={key}>
                  {INTENT_LABELS[key]}
                </option>
              ))}
            </select>
          </label>
          <label htmlFor="speech-preview-situation">
            {t("speech.preview.situation")}
            <select
              id="speech-preview-situation"
              disabled={disabled || loading}
              value={situation}
              onChange={(e) => setSituation(e.target.value as SituationLabel)}
            >
              {SITUATION_KEYS.map((key) => (
                <option key={key} value={key}>
                  {SITUATION_LABELS[key]}
                </option>
              ))}
            </select>
          </label>
        </div>
        <label className="speech-checkbox" htmlFor="speech-preview-work-context">
          <input
            id="speech-preview-work-context"
            type="checkbox"
            disabled={disabled || loading}
            checked={workContext}
            onChange={(e) => setWorkContext(e.target.checked)}
          />
          {t("speech.preview.workContext")}
        </label>
        <Button type="submit" variant="primary" size="sm" hug disabled={disabled || loading || !text.trim()}>
          {loading ? t("speech.preview.loading") : t("speech.preview.submit")}
        </Button>
      </form>
      {error && <p role="alert">{error}</p>}
      {result && (
        <div className="speech-preview-result">
          <div className="speech-preview-controls">
            {result.audio && (
              <Button
                type="button"
                size="sm"
                disabled={disabled || loading}
                onClick={playing ? stopPlayback : play}
              >
                {playing ? t("speech.preview.stop") : t("speech.preview.play")}
              </Button>
            )}
            {playbackStatus && (
              <span className="provider-meta" role="status">
                {playbackStatus}
              </span>
            )}
          </div>
          {(!result.audio || result.text_fallback) && (
            <div className="speech-preview-fallback">
              <p role="status">{t("speech.preview.textFallback")}</p>
              <p className="speech-preview-fallback-text">
                {speechText(result)}
              </p>
            </div>
          )}

          <h4>{t("speech.preview.utteranceTitle")}</h4>
          <dl className="character-meta">
            <dt>{t("speech.preview.emotion")}</dt>
            <dd>
              {CANONICAL_EMOTION_LABELS[result.ir.emotion.primary]}
              {result.ir.emotion.secondary
                ? ` / ${CANONICAL_EMOTION_LABELS[result.ir.emotion.secondary]}`
                : ""}
              {" · "}
              {t("speech.preview.intensity")}{" "}
              {formatNumber(result.ir.emotion.intensity)}
            </dd>
            <dt>{t("speech.preview.intentSituation")}</dt>
            <dd>
              {INTENT_LABELS[result.ir.intent]} /{" "}
              {SITUATION_LABELS[result.ir.situation]}
            </dd>
            <dt>{t("speech.preview.workContext")}</dt>
            <dd>
              {result.ir.work_context
                ? t("speech.preview.yes")
                : t("speech.preview.no")}
            </dd>
            <dt>{t("speech.preview.delivery")}</dt>
            <dd>
              {[
                `${t("speech.preview.style")} ${
                  result.ir.delivery.style.length
                    ? result.ir.delivery.style.join(", ")
                    : t("speech.preview.none")
                }`,
                t("speech.preview.rate", {
                  value: formatNumber(result.ir.delivery.rate),
                }),
                t("speech.preview.pitchSemitones", {
                  value: formatNumber(result.ir.delivery.pitch_semitones),
                }),
                t("speech.preview.volumeDb", {
                  value: formatNumber(result.ir.delivery.gain_db),
                }),
                t("speech.preview.breathiness", {
                  value: formatNumber(result.ir.delivery.breathiness),
                }),
                t("speech.preview.pitchVariation", {
                  value: formatNumber(result.ir.delivery.pitch_variation),
                }),
                t("speech.preview.transitionSmoothing", {
                  value: formatNumber(
                    result.ir.delivery.transition_smoothing,
                  ),
                }),
                t("speech.preview.preserveVoiceIdentity", {
                  yes: result.ir.delivery.preserve_voice_identity
                    ? t("speech.preview.yes")
                    : t("speech.preview.no"),
                }),
              ].join(" · ")}
            </dd>
            <dt>{t("speech.preview.versions")}</dt>
            <dd>
              {t("speech.preview.versionsValue", {
                profile: result.profile_version,
                mapping: result.mapping_version,
                character: result.character_version,
              })}
            </dd>
          </dl>

          <h5>{t("speech.preview.segmentsTitle")}</h5>
          <ol className="speech-segment-list">
            {result.ir.segments.map((segment) => {
              if (segment.type === "speech") {
                return (
                  <li key={segment.id}>
                    <span className="speech-segment-type">
                      {t("speech.preview.segmentSpeech")}
                    </span>
                    {segment.text}
                    {segment.emotion && (
                      <span className="provider-meta">
                        {" "}·{" "}
                        {CANONICAL_EMOTION_LABELS[segment.emotion.primary]}{" "}
                        {t("speech.preview.intensity")}{" "}
                        {formatNumber(segment.emotion.intensity)}
                        {segment.emotion.secondary
                          ? ` · ${t("speech.preview.secondaryEmotion", {
                              emotion:
                                CANONICAL_EMOTION_LABELS[
                                  segment.emotion.secondary
                                ],
                            })}`
                          : ""}
                      </span>
                    )}
                  </li>
                );
              }
              if (segment.type === "pause") {
                return (
                  <li key={segment.id}>
                    <span className="speech-segment-type">
                      {t("speech.preview.segmentPause")}
                    </span>
                    {segment.duration_ms}ms
                  </li>
                );
              }
              return (
                <li key={segment.id}>
                  <span className="speech-segment-type">
                    {t("speech.preview.segmentVocalization")}
                  </span>
                  {VOCALIZATION_LABELS[segment.event]} ·{" "}
                  {t("speech.preview.intensity")}{" "}
                  {formatNumber(segment.intensity)}
                </li>
              );
            })}
          </ol>

          <h4>{t("speech.preview.resultTitle")}</h4>
          <dl className="character-meta">
            <dt>{t("speech.preview.template")}</dt>
            <dd>{result.compiled.template_family}</dd>
            <dt>{t("speech.preview.mappingVersion")}</dt>
            <dd>v{result.mapping_version}</dd>
            <dt>{t("speech.preview.voiceModel")}</dt>
            <dd>
              {result.compiled.provider} · {result.compiled.model}
            </dd>
            <dt>{t("speech.preview.voiceLanguage")}</dt>
            <dd>
              {result.compiled.voice ?? t("speech.preview.unspecified")} /{" "}
              {result.compiled.language}
            </dd>
            <dt>{t("speech.preview.compiledInstruction")}</dt>
            <dd>{result.compiled.instruction ?? t("speech.preview.none")}</dd>
            {result.compiled.preset_style && (
              <>
                <dt>{t("speech.preview.presetStyle")}</dt>
                <dd>{result.compiled.preset_style}</dd>
              </>
            )}
          </dl>

          <h5>{t("speech.preview.lossTitle")}</h5>
          {featureEntries.length === 0 ? (
            <p className="provider-meta">{t("speech.preview.noLoss")}</p>
          ) : (
            <ul className="speech-loss-list">
              {featureEntries.map(([feature, outcome]) => {
                const reason = featureReason(
                  feature,
                  outcome,
                  result.loss_report.warnings,
                );
                const outcomeLabel = lossOutcomeLabel(outcome);
                const featureLabel = featureNameLabel(feature);
                return (
                  <li key={feature} data-outcome={outcome}>
                    <span>{outcomeLabel}</span> · {featureLabel}
                    {reason
                      ? ` · ${t("speech.preview.requestedReason", {
                          reason: reasonCodeLabel(reason),
                        })}`
                      : ""}
                  </li>
                );
              })}
            </ul>
          )}
          {result.loss_report.warnings.length > 0 && (
            <div>
              <h5>{t("speech.preview.warningsTitle")}</h5>
              <ul className="speech-loss-list">
                {result.loss_report.warnings.map((warning) => (
                  <li key={warning}>{reasonCodeLabel(warning)}</li>
                ))}
              </ul>
            </div>
          )}

          {resolution && (
            <>
              <h4>{t("speech.preview.selectionTitle")}</h4>
              <dl className="character-meta">
                <dt>{t("speech.preview.outcome")}</dt>
                <dd>{resolutionOutcomeLabel(resolution)}</dd>
                {resolution.selected && selectedEvaluation && (
                  <>
                    <dt>{t("speech.preview.selectedVoice")}</dt>
                    <dd>
                      {bindingRoleLabel(resolution.selected.role)} ·{" "}
                      {bindingProviderLabel(resolution.selected.provider_id)} /{" "}
                      {resolution.selected.model_id || t("speech.preview.none")}{" "}
                      · {t("speech.preview.voice")}{" "}
                      {resolution.selected.voice ??
                        t("speech.preview.unspecified")}{" "}
                      · {t("speech.preview.language")}{" "}
                      {resolution.selected.language ??
                        t("speech.preview.unspecified")}{" "}
                      · {t("speech.preview.region")}{" "}
                      {resolution.selected.region ??
                        t("speech.preview.unspecified")}
                    </dd>
                    {selectedEvaluation.combination && (
                      <>
                        <dt>{t("speech.preview.combinationEvidence")}</dt>
                        <dd>
                          {evidenceLabel(
                            selectedEvaluation.combination.evidence,
                          )}
                        </dd>
                        <dt>{t("speech.preview.combinationComponents")}</dt>
                        <dd>
                          {selectedEvaluation.combination.components
                            .map((component) => {
                              const label = `${componentNameLabel(component.component)} ${combinationStatusLabel(component.status)}`;
                              return component.code
                                ? `${label} (${reasonCodeLabel(component.code)})`
                                : label;
                            })
                            .join(" · ")}
                        </dd>
                      </>
                    )}
                    <dt>{t("speech.preview.requiredFeatures")}</dt>
                    <dd>
                      {requiredFeatures.length === 0
                        ? t("speech.preview.none")
                        : requiredFeatures
                            .map((feature) => {
                              const name = featureNameLabel(feature.feature);
                              return feature.status === "applied"
                                ? `${name} ${t("speech.preview.satisfied")}`
                                : `${name} ${t("speech.preview.unsatisfied")}`;
                            })
                            .join(" · ")}
                    </dd>
                  </>
                )}
                {resolution.text_fallback &&
                  resolution.text_fallback_reason && (
                    <>
                      <dt>{t("speech.preview.fallbackReason")}</dt>
                      <dd>
                        {reasonCodeLabel(resolution.text_fallback_reason)}
                      </dd>
                    </>
                  )}
              </dl>
              <h5>{t("speech.preview.attemptsTitle")}</h5>
              {resolution.bindings.length === 0 ? (
                <p className="provider-meta">
                  {t("speech.preview.noAttempts")}
                </p>
              ) : (
                <ul className="speech-loss-list">
                  {resolution.bindings.map((evaluation) => (
                    <li key={evaluation.index}>
                      {t("speech.preview.attempt", {
                        index: evaluation.index + 1,
                      })}{" "}
                      · {bindingRoleLabel(evaluation.binding.role)} ·{" "}
                      {bindingProviderLabel(evaluation.binding.provider_id)} /{" "}
                      {evaluation.binding.model_id || t("speech.preview.none")}{" "}
                      · {t("speech.preview.voice")}{" "}
                      {evaluation.binding.voice ??
                        t("speech.preview.unspecified")}{" "}
                      · {attemptStatusLabel(evaluation.status)}
                      {evaluation.failure
                        ? ` · ${reasonCodeLabel(evaluation.failure)}`
                        : ""}
                      {evaluation.combination
                        ? ` · ${evaluation.combination.components
                            .map(
                              (component) =>
                                `${componentNameLabel(component.component)} ${combinationStatusLabel(component.status)}`,
                            )
                            .join(" · ")} · ${evidenceLabel(evaluation.combination.evidence)}`
                        : ""}
                    </li>
                  ))}
                </ul>
              )}

              <h4>{t("speech.preview.usageTitle")}</h4>
              <dl className="character-meta">
                <dt>{t("speech.preview.usageSourceModel")}</dt>
                <dd>
                  {result.usage.attempts === 0
                    ? t("speech.preview.none")
                    : providerSourceLabel(
                        result.usage.provider_id,
                        result.usage.provider_key,
                        t,
                      )}{" "}
                  / {result.usage.model || t("speech.preview.none")}
                </dd>
                <dt>{t("speech.preview.outcome")}</dt>
                <dd>
                  {usageOutcomeLabel(result.usage.outcome)}
                  {result.usage.error_code
                    ? ` · ${reasonCodeLabel(result.usage.error_code)}`
                    : ""}
                </dd>
                <dt>{t("speech.preview.latency")}</dt>
                <dd>
                  {result.usage.latency_ms}ms ·{" "}
                  {result.usage.measured
                    ? t("speech.preview.measured")
                    : t("speech.preview.unmeasured")}
                </dd>
              </dl>

              {result.errors.length > 0 && (
                <>
                  <h4>{t("speech.preview.errorsTitle")}</h4>
                  <ul className="speech-loss-list">
                    {result.errors.map((item, index) => (
                      <li
                        key={`${item.binding_index}-${item.stage}-${item.code}-${index}`}
                      >
                        {t("speech.preview.attempt", {
                          index: item.binding_index + 1,
                        })}{" "}
                        · {bindingRoleLabel(item.role)} ·{" "}
                        {providerSourceLabel(
                          item.provider_id,
                          item.provider_key,
                          t,
                        )}{" "}
                        · {errorStageLabel(item.stage)} ·{" "}
                        {reasonCodeLabel(item.code)}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
