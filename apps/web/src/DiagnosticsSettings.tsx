import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { formatLocalDateTime } from "./dateGroups";
import {
  captureKindLabel,
  captureOutcomeLabel,
  componentBodyText,
  downloadCaptureExport,
  groupStepsByTurn,
  readCaptureStep,
  readCaptureSteps,
  readCaptureStreams,
} from "./diagnostics";
import type {
  CaptureStep,
  CaptureStreamSummary,
  CaptureSteps,
} from "./diagnostics";
import { Button } from "./ui/primitives";

export function DiagnosticsSettings() {
  const [streams, setStreams] = useState<CaptureStreamSummary[] | null>(null);
  const [streamsError, setStreamsError] = useState<string | null>(null);
  const [selectedStream, setSelectedStream] = useState<CaptureStreamSummary | null>(null);
  const [steps, setSteps] = useState<CaptureSteps | null>(null);
  const [stepsError, setStepsError] = useState<string | null>(null);
  const [selectedStep, setSelectedStep] = useState<CaptureStep | null>(null);
  const [stepError, setStepError] = useState<string | null>(null);
  const [stepLoading, setStepLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [redacted, setRedacted] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const stepRequest = useRef<AbortController | null>(null);

  const loadStreams = useCallback(async (signal?: AbortSignal) => {
    const controller = new AbortController();
    const combined = signal
      ? AbortSignal.any([signal, controller.signal])
      : controller.signal;
    setStreamsError(null);
    try {
      const items = await readCaptureStreams(combined);
      setStreams(items);
      setSelectedStream((current) => {
        if (!current) return null;
        return (
          items.find(
            (item) =>
              item.kind === current.kind && item.stream_id === current.stream_id,
          ) ?? null
        );
      });
    } catch (failure) {
      if (combined.aborted) return;
      setStreams(null);
      setStreamsError(
        failure instanceof Error ? failure.message : "스트림을 불러올 수 없습니다.",
      );
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadStreams(controller.signal);
    return () => controller.abort();
  }, [loadStreams]);

  useEffect(() => {
    stepRequest.current?.abort();
    stepRequest.current = null;
    setStepLoading(false);
    if (!selectedStream) {
      setSteps(null);
      setStepsError(null);
      setSelectedStep(null);
      setStepError(null);
      return;
    }
    const controller = new AbortController();
    setSteps(null);
    setStepsError(null);
    setSelectedStep(null);
    setStepError(null);
    void readCaptureSteps(
      selectedStream.kind,
      selectedStream.stream_id,
      controller.signal,
    ).then(
      (value) => {
        if (!controller.signal.aborted) setSteps(value);
      },
      (failure: unknown) => {
        if (controller.signal.aborted) return;
        setStepsError(
          failure instanceof Error ? failure.message : "단계를 불러올 수 없습니다.",
        );
      },
    );
    return () => {
      controller.abort();
      stepRequest.current?.abort();
    };
  }, [selectedStream]);

  const turns = useMemo(() => groupStepsByTurn(steps?.steps ?? []), [steps]);

  async function openStep(step: CaptureStep) {
    if (!selectedStream) return;
    stepRequest.current?.abort();
    const controller = new AbortController();
    stepRequest.current = controller;
    setStepError(null);
    setSelectedStep(step);
    setStepLoading(true);
    try {
      const detail = await readCaptureStep(
        selectedStream.kind,
        selectedStream.stream_id,
        step.id,
        controller.signal,
      );
      if (!controller.signal.aborted) setSelectedStep(detail);
    } catch (failure) {
      if (controller.signal.aborted) return;
      setStepError(
        failure instanceof Error ? failure.message : "단계 본문을 불러올 수 없습니다.",
      );
    } finally {
      if (!controller.signal.aborted) setStepLoading(false);
    }
  }

  async function exportStream() {
    if (!selectedStream) return;
    setExportError(null);
    setExporting(true);
    try {
      await downloadCaptureExport(selectedStream.kind, selectedStream.stream_id, {
        redacted,
      });
    } catch (failure) {
      setExportError(
        failure instanceof Error ? failure.message : "내보내기에 실패했습니다.",
      );
    } finally {
      setExporting(false);
    }
  }

  return (
    <div className="settings-grid diagnostics-settings">
      <section className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>스트림</h2>
          <Button size="sm" variant="ghost" onClick={() => void loadStreams()}>
            새로고침
          </Button>
        </div>
        {streamsError && (
          <p role="alert" className="notice">
            {streamsError}
          </p>
        )}
        {streams === null && !streamsError && <p role="status">스트림 불러오는 중</p>}
        {streams !== null && streams.length === 0 && (
          <p role="status">캡처된 스트림이 없습니다.</p>
        )}
        {streams !== null && streams.length > 0 && (
          <ul className="diagnostics-stream-list">
            {streams.map((stream) => (
              <li key={`${stream.kind}:${stream.stream_id}`}>
                <button
                  type="button"
                  className="diagnostics-stream-item"
                  aria-pressed={
                    selectedStream?.kind === stream.kind &&
                    selectedStream?.stream_id === stream.stream_id
                  }
                  onClick={() => setSelectedStream(stream)}
                >
                  <strong>{stream.character?.name ?? "캐릭터 없음"}</strong>
                  <span className="diagnostics-meta">
                    {formatLocalDateTime(stream.first_captured_at)} –{" "}
                    {formatLocalDateTime(stream.last_captured_at)}
                  </span>
                  <span className="diagnostics-meta">
                    {stream.step_count}단계 · 마지막 {formatLocalDateTime(stream.last_captured_at)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {selectedStream && (
        <section className="ui-card settings-card diagnostics-steps-card">
          <div className="settings-card-head">
            <h2>단계</h2>
            <div className="diagnostics-export-controls">
              <fieldset className="diagnostics-export-mode">
                <legend className="sr-only">내보내기 모드</legend>
                <label className="diagnostics-export-option">
                  <input
                    type="radio"
                    name="diagnostics-export-mode"
                    value="raw"
                    checked={!redacted}
                    disabled={exporting}
                    onChange={() => setRedacted(false)}
                  />
                  원본
                </label>
                <label className="diagnostics-export-option">
                  <input
                    type="radio"
                    name="diagnostics-export-mode"
                    value="redacted"
                    checked={redacted}
                    disabled={exporting}
                    onChange={() => setRedacted(true)}
                  />
                  본문 가림
                </label>
              </fieldset>
              <Button
                size="sm"
                variant="primary"
                disabled={exporting || !steps || steps.steps.length === 0}
                onClick={() => void exportStream()}
              >
                {exporting ? "내보내는 중" : "JSON 내보내기"}
              </Button>
            </div>
          </div>
          {exportError && (
            <p role="alert" className="notice">
              {exportError}
            </p>
          )}
          {stepsError && (
            <p role="alert" className="notice">
              {stepsError}
            </p>
          )}
          {steps === null && !stepsError && <p role="status">단계 불러오는 중</p>}
          {steps !== null && steps.steps.length === 0 && (
            <p role="status">캡처된 단계가 없습니다.</p>
          )}
          {steps !== null && steps.steps.length > 0 && (
            <div className="diagnostics-turns">
              {turns.map((turn, index) => (
                <section
                  key={turn.turnId}
                  className="diagnostics-turn"
                  aria-label={`턴 ${index + 1}`}
                >
                  <h3 className="diagnostics-turn-title">턴 {index + 1}</h3>
                  <ol className="diagnostics-step-list">
                    {turn.steps.map((step) => (
                      <li key={step.id}>
                        <button
                          type="button"
                          className="diagnostics-step-item"
                          aria-pressed={selectedStep?.id === step.id}
                          onClick={() => void openStep(step)}
                        >
                          <strong>
                            {captureOutcomeLabel(step.outcome)}
                            {step.error_code ? ` · ${step.error_code}` : ""}
                          </strong>
                          <span className="diagnostics-meta">
                            {formatLocalDateTime(step.started_at)} ·{" "}
                            {step.usage.total_tokens} tokens ·{" "}
                            {step.components.length}개 구성 요소
                          </span>
                        </button>
                      </li>
                    ))}
                  </ol>
                </section>
              ))}
            </div>
          )}
        </section>
      )}

      {selectedStream && selectedStep && (
        <section className="ui-card settings-card settings-grid-span diagnostics-detail-card">
          <div className="settings-card-head">
            <h2>구성 요소</h2>
            {stepLoading && <span role="status">본문 불러오는 중</span>}
          </div>
          {stepError && (
            <p role="alert" className="notice">
              {stepError}
            </p>
          )}
          <dl className="diagnostics-definition">
            <div>
              <dt>요청 ID</dt>
              <dd>
                <code>{selectedStep.request_id}</code>
              </dd>
            </div>
            <div>
              <dt>추적 ID</dt>
              <dd>
                <code>{selectedStep.trace_id}</code>
              </dd>
            </div>
            <div>
              <dt>턴</dt>
              <dd>
                <code>{selectedStep.turn_id}</code>
              </dd>
            </div>
            <div>
              <dt>모델</dt>
              <dd>{selectedStep.model}</dd>
            </div>
            <div>
              <dt>결과</dt>
              <dd>
                {captureOutcomeLabel(selectedStep.outcome)}
                {selectedStep.error_code ? ` · ${selectedStep.error_code}` : ""}
              </dd>
            </div>
            <div>
              <dt>사용량</dt>
              <dd>
                입력 {selectedStep.usage.input_tokens} · 출력{" "}
                {selectedStep.usage.output_tokens} ·{" "}
                {selectedStep.usage.measured ? "실측" : "추정"}
              </dd>
            </div>
            <div>
              <dt>설정 버전</dt>
              <dd>
                core v{selectedStep.settings.core_prompt_version} ·{" "}
                {selectedStep.settings.bundle_version
                  ? `bundle v${selectedStep.settings.bundle_version}`
                  : "bundle 없음"}{" "}
                · {selectedStep.settings.model}
              </dd>
            </div>
          </dl>
          <ol className="diagnostics-component-list">
            {selectedStep.components.map((component, index) => (
              <li key={`${selectedStep.id}:${index}`} className="diagnostics-component">
                <div className="diagnostics-component-head">
                  <strong>{index + 1}</strong>
                  <span>{captureKindLabel(component.kind)}</span>
                  <code>{component.location}</code>
                  <span>{component.chars}자</span>
                  <span>{component.tokens} tokens</span>
                  <span>offset {component.token_offset}</span>
                  {component.ref?.tool_call_id ? (
                    <code>{String(component.ref.tool_call_id)}</code>
                  ) : null}
                </div>
                <pre className="diagnostics-component-body">
                  {componentBodyText(component.body)}
                </pre>
              </li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}
