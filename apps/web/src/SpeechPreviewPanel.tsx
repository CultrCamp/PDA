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

function formatNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

function providerSourceLabel(
  providerId: string | null,
  providerKey: string | null,
): string {
  if (providerId === null) {
    if (providerKey && providerKey !== "injected") return providerKey;
    if (providerKey === "injected") return "기본 소스";
    return "소스 없음";
  }
  return providerKey || "등록된 소스";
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
    if (player) player.stop("미리 듣기 중지됨");
    setPlaying(false);
  }

  function play() {
    const audio = result?.audio;
    if (!audio) return;
    const chunks = splitPcmChunks(audio.data, PREVIEW_CHUNK_BYTES);
    if (chunks.length === 0) {
      setError("미리 듣기 오디오 데이터를 재생할 수 없습니다.");
      return;
    }
    if (!playerRef.current) {
      playerRef.current = new VoicePlayer((nextStatus) => {
        setPlaybackStatus(nextStatus);
        if (
          nextStatus === "음성 재생 완료" ||
          nextStatus === "음성 합성 결과가 없습니다."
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
        setError("미리 듣기가 이미 진행 중입니다. 잠시 후 다시 시도해 주세요.");
      } else if (
        reason instanceof ChatRequestError &&
        reason.status === 409 &&
        reason.code === "speech_profile_version_conflict"
      ) {
        setError(
          "표현 프로파일이 변경되었습니다. 최신 버전을 불러왔습니다. 다시 미리 들어 주세요.",
        );
        try {
          const latest = await readSpeechProfile(characterId);
          setProfileVersion(latest.version);
        } catch {
          // Keep the previous version; the next request reports conflicts again.
        }
      } else if (reason instanceof ChatRequestError) {
        setError(`${reason.message} (${reason.code})`);
      } else {
        setError("미리 듣기를 요청하지 못했습니다.");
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
      return providerSourceLabel(null, injectedProviderKey);
    }
    return providerKeys.get(providerId) ?? "등록된 소스";
  };

  return (
    <section aria-label="발화 미리 듣기" className="speech-preview-panel">
      <h3>발화 미리 듣기</h3>
      <p className="provider-meta">
        저장된 표현 프로파일과 감정 엔진의 현재 상태로 같은 문장을 미리 듣습니다. 원문 문장은 추가·삭제·재작성되지 않으며 검증된 IR과 템플릿 결과만 표시합니다.
      </p>
      <form
        className="speech-preview-form"
        aria-label="미리 듣기 입력"
        onSubmit={(event) => void requestPreview(event)}
      >
        <label htmlFor="speech-preview-text">
          문장
          <input
            id="speech-preview-text"
            type="text"
            maxLength={4000}
            disabled={disabled || loading}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="미리 들을 문장을 입력하세요."
          />
        </label>
        <div className="speech-preview-row">
          <label htmlFor="speech-preview-intent">
            의도
            <select
              id="speech-preview-intent"
              disabled={disabled || loading}
              value={intent}
              onChange={(e) => setIntent(e.target.value as "" | IntentLabel)}
            >
              <option value="">자동</option>
              {INTENT_KEYS.map((key) => (
                <option key={key} value={key}>
                  {INTENT_LABELS[key]} ({key})
                </option>
              ))}
            </select>
          </label>
          <label htmlFor="speech-preview-situation">
            상황
            <select
              id="speech-preview-situation"
              disabled={disabled || loading}
              value={situation}
              onChange={(e) => setSituation(e.target.value as SituationLabel)}
            >
              {SITUATION_KEYS.map((key) => (
                <option key={key} value={key}>
                  {SITUATION_LABELS[key]} ({key})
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
          업무 맥락
        </label>
        <Button type="submit" variant="primary" size="sm" hug disabled={disabled || loading || !text.trim()}>
          {loading ? "미리 듣는 중…" : "미리 듣기"}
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
                {playing ? "중지" : "재생"}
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
              <p role="status">
                오디오를 생성하지 못해 텍스트 폴백으로 표시합니다.
              </p>
              <p className="speech-preview-fallback-text">
                {speechText(result)}
              </p>
            </div>
          )}

          <h4>검증된 IR</h4>
          <dl className="character-meta">
            <dt>감정</dt>
            <dd>
              {CANONICAL_EMOTION_LABELS[result.ir.emotion.primary]} (
              {result.ir.emotion.primary})
              {result.ir.emotion.secondary
                ? ` / ${CANONICAL_EMOTION_LABELS[result.ir.emotion.secondary]} (${result.ir.emotion.secondary})`
                : ""}
              {" · "}강도 {formatNumber(result.ir.emotion.intensity)}
              {" · "}V {formatNumber(result.ir.emotion.valence)} A{" "}
              {formatNumber(result.ir.emotion.arousal)} D{" "}
              {formatNumber(result.ir.emotion.dominance)}
            </dd>
            <dt>의도 / 상황</dt>
            <dd>
              {INTENT_LABELS[result.ir.intent]} ({result.ir.intent}) /{" "}
              {SITUATION_LABELS[result.ir.situation]} (
              {result.ir.situation})
            </dd>
            <dt>업무 맥락</dt>
            <dd>{result.ir.work_context ? "예" : "아니오"}</dd>
            <dt>전달값</dt>
            <dd>
              스타일{" "}
              {result.ir.delivery.style.length
                ? result.ir.delivery.style.join(", ")
                : "없음"}{" "}
              · 속도 {formatNumber(result.ir.delivery.rate)} · 피치{" "}
              {formatNumber(result.ir.delivery.pitch_semitones)}반음 · 볼륨{" "}
              {formatNumber(result.ir.delivery.gain_db)}dB · 숨결{" "}
              {formatNumber(result.ir.delivery.breathiness)} · 피치 변화{" "}
              {formatNumber(result.ir.delivery.pitch_variation)} · 전환 완화{" "}
              {formatNumber(result.ir.delivery.transition_smoothing)} · 음색 보존{" "}
              {result.ir.delivery.preserve_voice_identity ? "예" : "아니오"}
            </dd>
            <dt>프로필 / 매핑 버전</dt>
            <dd>
              프로필 v{result.profile_version} · 매핑 v{result.mapping_version} ·
              캐릭터 v{result.character_version}
            </dd>
          </dl>

          <h5>세그먼트</h5>
          <ol className="speech-segment-list">
            {result.ir.segments.map((segment) => {
              if (segment.type === "speech") {
                return (
                  <li key={segment.id}>
                    <span className="speech-segment-type">
                      말하기 ({segment.id})
                    </span>
                    {segment.text}
                    {segment.emotion && (
                      <span className="provider-meta">
                        {" "}·{" "}
                        {CANONICAL_EMOTION_LABELS[segment.emotion.primary]} 강도{" "}
                        {formatNumber(segment.emotion.intensity)}
                        {segment.emotion.secondary
                          ? ` · 보조 ${CANONICAL_EMOTION_LABELS[segment.emotion.secondary]}`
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
                      멈춤 ({segment.id})
                    </span>
                    {segment.duration_ms}ms
                  </li>
                );
              }
              return (
                <li key={segment.id}>
                  <span className="speech-segment-type">
                    비언어 ({segment.id})
                  </span>
                  {VOCALIZATION_LABELS[segment.event]} ({segment.event}) · 강도{" "}
                  {formatNumber(segment.intensity)}
                </li>
              );
            })}
          </ol>

          <h4>Compiler 결과 및 표현 손실</h4>
          <dl className="character-meta">
            <dt>템플릿 모드</dt>
            <dd>
              {result.compiled.template_family} (
              {result.compiled.template_id})
            </dd>
            <dt>매핑 버전</dt>
            <dd>v{result.mapping_version}</dd>
            <dt>대상 Provider / 모델</dt>
            <dd>
              {result.compiled.provider} / {result.compiled.model}
            </dd>
            <dt>음성 / 언어</dt>
            <dd>
              {result.compiled.voice ?? "지정 없음"} /{" "}
              {result.compiled.language}
            </dd>
            <dt>컴파일된 지시</dt>
            <dd>{result.compiled.instruction ?? "없음"}</dd>
            {result.compiled.preset_style && (
              <>
                <dt>프리셋 스타일</dt>
                <dd>{result.compiled.preset_style}</dd>
              </>
            )}
            {result.compiled.ir_digest && (
              <>
                <dt>IR 다이제스트</dt>
                <dd>
                  <code>{result.compiled.ir_digest}</code>
                </dd>
              </>
            )}
          </dl>

          <h5>표현 손실</h5>
          {featureEntries.length === 0 ? (
            <p className="provider-meta">보고된 손실이 없습니다.</p>
          ) : (
            <ul className="speech-loss-list">
              {featureEntries.map(([feature, outcome]) => {
                const reason = featureReason(
                  feature,
                  outcome,
                  result.loss_report.warnings,
                );
                return (
                  <li key={feature} data-outcome={outcome}>
                    <span>{lossOutcomeLabel(outcome)}</span> ·{" "}
                    {featureNameLabel(feature)}
                    {reason ? ` · 요청됨 · 사유 ${reasonCodeLabel(reason)}` : ""}
                  </li>
                );
              })}
            </ul>
          )}
          {result.loss_report.warnings.length > 0 && (
            <div>
              <h5>경고</h5>
              <ul className="speech-loss-list">
                {result.loss_report.warnings.map((warning) => (
                  <li key={warning}>{reasonCodeLabel(warning)}</li>
                ))}
              </ul>
            </div>
          )}

          {resolution && (
            <>
              <h4>바인딩 해석</h4>
              <dl className="character-meta">
                <dt>결과</dt>
                <dd>{resolutionOutcomeLabel(resolution)}</dd>
                {resolution.selected && selectedEvaluation && (
                  <>
                    <dt>선택 바인딩</dt>
                    <dd>
                      {bindingRoleLabel(resolution.selected.role)} ·{" "}
                      {bindingProviderLabel(resolution.selected.provider_id)} /{" "}
                      {resolution.selected.model_id || "없음"} · 음성{" "}
                      {resolution.selected.voice ?? "지정 없음"} · 언어{" "}
                      {resolution.selected.language ?? "지정 없음"} · 리전{" "}
                      {resolution.selected.region ?? "지정 없음"}
                    </dd>
                    {selectedEvaluation.combination && (
                      <>
                        <dt>조합 근거</dt>
                        <dd>
                          {evidenceLabel(
                            selectedEvaluation.combination.evidence,
                          )}
                        </dd>
                        <dt>조합 컴포넌트</dt>
                        <dd>
                          {selectedEvaluation.combination.components
                            .map(
                              (component) =>
                                `${componentNameLabel(component.component)} ${combinationStatusLabel(component.status)}${component.code ? ` (${reasonCodeLabel(component.code)})` : ""}`,
                            )
                            .join(" · ")}
                        </dd>
                      </>
                    )}
                    <dt>필수 표현</dt>
                    <dd>
                      {requiredFeatures.length === 0
                        ? "없음"
                        : requiredFeatures
                            .map(
                              (feature) =>
                                `${featureNameLabel(feature.feature)} ${feature.status === "applied" ? "충족" : "미충족"}`,
                            )
                            .join(" · ")}
                    </dd>
                  </>
                )}
                {resolution.text_fallback &&
                  resolution.text_fallback_reason && (
                    <>
                      <dt>대체 사유</dt>
                      <dd>
                        {reasonCodeLabel(resolution.text_fallback_reason)}
                      </dd>
                    </>
                  )}
              </dl>
              <h5>시도별 평가</h5>
              {resolution.bindings.length === 0 ? (
                <p className="provider-meta">평가된 바인딩이 없습니다.</p>
              ) : (
                <ul className="speech-loss-list">
                  {resolution.bindings.map((evaluation) => (
                    <li key={evaluation.index}>
                      #{evaluation.index} ·{" "}
                      {bindingRoleLabel(evaluation.binding.role)} ·{" "}
                      {bindingProviderLabel(evaluation.binding.provider_id)} /{" "}
                      {evaluation.binding.model_id || "없음"} · 음성{" "}
                      {evaluation.binding.voice ?? "지정 없음"} ·{" "}
                      {attemptStatusLabel(evaluation.status)}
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

              <h4>사용량</h4>
              <dl className="character-meta">
                <dt>Provider / 모델</dt>
                <dd>
                  {result.usage.attempts === 0
                    ? "없음"
                    : providerSourceLabel(
                        result.usage.provider_id,
                        result.usage.provider_key,
                      )}{" "}
                  / {result.usage.model || "없음"}
                </dd>
                <dt>결과</dt>
                <dd>
                  {usageOutcomeLabel(result.usage.outcome)}
                  {result.usage.error_code
                    ? ` · ${reasonCodeLabel(result.usage.error_code)}`
                    : ""}
                </dd>
                <dt>지연</dt>
                <dd>
                  {result.usage.latency_ms}ms ·{" "}
                  {result.usage.measured ? "실측" : "미실측"}
                </dd>
              </dl>

              {result.errors.length > 0 && (
                <>
                  <h4>오류</h4>
                  <ul className="speech-loss-list">
                    {result.errors.map((item, index) => (
                      <li
                        key={`${item.binding_index}-${item.stage}-${item.code}-${index}`}
                      >
                        #{item.binding_index} · {bindingRoleLabel(item.role)} ·{" "}
                        {providerSourceLabel(item.provider_id, item.provider_key)}{" "}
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
