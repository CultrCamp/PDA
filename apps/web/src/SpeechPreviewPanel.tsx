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
  lossOutcomeLabel,
  previewSpeech,
  splitPcmChunks,
} from "./characterSpeech";
import type {
  FeatureStatus,
  IntentLabel,
  SituationLabel,
  SpeechPreviewResponse,
} from "./characterSpeech";
import { VoicePlayer } from "./voicePlayer";

function formatNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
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
    return () => {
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
      });
      setResult(response);
    } catch (reason) {
      if (
        reason instanceof ChatRequestError &&
        reason.status === 409 &&
        reason.code === "preview_in_progress"
      ) {
        setError("미리 듣기가 이미 진행 중입니다. 잠시 후 다시 시도해 주세요.");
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
        <button type="submit" disabled={disabled || loading || !text.trim()}>
          {loading ? "미리 듣는 중…" : "미리 듣기"}
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {result && (
        <div className="speech-preview-result">
          <div className="speech-preview-controls">
            {result.audio && (
              <button
                type="button"
                disabled={disabled || loading}
                onClick={playing ? stopPlayback : play}
              >
                {playing ? "중지" : "재생"}
              </button>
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
                    <span>{lossOutcomeLabel(outcome)}</span> · {feature}
                    {reason ? ` · 요청됨 · 사유 ${reason}` : ""}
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
                  <li key={warning}>
                    <code>{warning}</code>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
