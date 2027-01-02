import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChatRequestError } from "./chat";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import {
  captureKindLabel,
  captureOutcomeLabel,
  captureStepStatus,
  classifyDiagnosticsFailure,
  componentBodyText,
  deleteAllCaptures,
  downloadCaptureExport,
  formatByteSize,
  groupStepsByTurn,
  readCaptureConfig,
  readCaptureStep,
  readCaptureSteps,
  readCaptureStreams,
  readCaptureSummary,
  updateCaptureConfig,
} from "./diagnostics";
import type {
  CaptureConfig,
  CaptureStep,
  CaptureStorageSummary,
  CaptureStreamSummary,
  CaptureSteps,
  DiagnosticsFailure,
} from "./diagnostics";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";

function FailureNotice({ failure }: { failure: DiagnosticsFailure }) {
  const { t } = useI18n();
  if (failure.kind === "unavailable") {
    return (
      <p role="alert" className="notice diagnostics-unavailable" data-state="unavailable">
        <strong>{t("diagnostics.failure.unavailable")}</strong> · {failure.label}
      </p>
    );
  }
  return (
    <p role="alert" className="notice" data-state="error">
      {failure.message}
    </p>
  );
}

export function DiagnosticsSettings() {
  const { t } = useI18n();
  const timeZone = useDisplayTimezone();
  const [streams, setStreams] = useState<CaptureStreamSummary[] | null>(null);
  const [streamsError, setStreamsError] = useState<DiagnosticsFailure | null>(null);
  const [selectedStream, setSelectedStream] = useState<CaptureStreamSummary | null>(null);
  const [steps, setSteps] = useState<CaptureSteps | null>(null);
  const [stepsError, setStepsError] = useState<DiagnosticsFailure | null>(null);
  const [selectedStep, setSelectedStep] = useState<CaptureStep | null>(null);
  const [stepError, setStepError] = useState<DiagnosticsFailure | null>(null);
  const [stepLoading, setStepLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [redacted, setRedacted] = useState(false);
  const [exportError, setExportError] = useState<DiagnosticsFailure | null>(null);
  const [captureConfig, setCaptureConfig] = useState<CaptureConfig | null>(null);
  const [captureSummary, setCaptureSummary] = useState<CaptureStorageSummary | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [retentionDays, setRetentionDays] = useState("");
  const [captureError, setCaptureError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const stepRequest = useRef<AbortController | null>(null);

  const loadCaptureConfig = useCallback(async (signal?: AbortSignal) => {
    try {
      const config = await readCaptureConfig(signal);
      if (signal?.aborted) return;
      setCaptureConfig(config);
      setEnabled(config.enabled);
      setRetentionDays(String(config.retention_days));
    } catch (failure) {
      if (signal?.aborted) return;
      setCaptureConfig(null);
      setCaptureError(
        failure instanceof Error
          ? failure.message
          : t("diagnostics.error.loadConfig"),
      );
    }
  }, []);

  const loadCaptureSummary = useCallback(async (signal?: AbortSignal) => {
    try {
      const summary = await readCaptureSummary(signal);
      if (signal?.aborted) return;
      setCaptureSummary(summary);
    } catch (failure) {
      if (signal?.aborted) return;
      setCaptureError(
        failure instanceof Error
          ? failure.message
          : t("diagnostics.error.loadSummary"),
      );
    }
  }, []);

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
      setSelectedStream(null);
      setSteps(null);
      setSelectedStep(null);
      setStreamsError(
        classifyDiagnosticsFailure(failure, t("diagnostics.error.loadStreams")),
      );
    }
  }, []);

  const refreshStreams = useCallback(
    async (signal?: AbortSignal) => {
      await Promise.all([loadStreams(signal), loadCaptureSummary(signal)]);
    },
    [loadStreams, loadCaptureSummary],
  );

  useEffect(() => {
    const controller = new AbortController();
    void refreshStreams(controller.signal);
    void loadCaptureConfig(controller.signal);
    return () => controller.abort();
  }, [refreshStreams, loadCaptureConfig]);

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
          classifyDiagnosticsFailure(failure, t("diagnostics.error.loadSteps")),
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
        classifyDiagnosticsFailure(failure, t("diagnostics.error.loadStepBody")),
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
        classifyDiagnosticsFailure(failure, t("diagnostics.error.exportFailed")),
      );
    } finally {
      setExporting(false);
    }
  }

  const selectedStatus = selectedStep ? captureStepStatus(selectedStep) : null;

  async function saveCapture() {
    if (!captureConfig) return;
    const trimmed = retentionDays.trim();
    const parsed = /^\d+$/.test(trimmed) ? Number(trimmed) : Number.NaN;
    if (
      !/^\d+$/.test(trimmed) ||
      !Number.isInteger(parsed) ||
      parsed < captureConfig.min_retention_days ||
      parsed > captureConfig.max_retention_days
    ) {
      setCaptureError(
        t("diagnostics.error.retentionRange", {
          min: captureConfig.min_retention_days,
          max: captureConfig.max_retention_days,
        }),
      );
      return;
    }
    setSaving(true);
    setCaptureError(null);
    try {
      const saved = await updateCaptureConfig({
        enabled,
        retention_days: parsed,
        expected_version: captureConfig.version,
      });
      setCaptureConfig(saved);
      setEnabled(saved.enabled);
      setRetentionDays(String(saved.retention_days));
    } catch (failure) {
      if (
        failure instanceof ChatRequestError &&
        failure.status === 409 &&
        failure.code === "context_capture_version_conflict"
      ) {
        setCaptureError(failure.message);
        await Promise.all([loadCaptureConfig(), loadCaptureSummary()]);
      } else {
        setCaptureError(
          failure instanceof Error
            ? failure.message
            : t("diagnostics.error.saveConfig"),
        );
      }
    } finally {
      setSaving(false);
    }
  }

  async function deleteCaptures() {
    setDeleting(true);
    setCaptureError(null);
    try {
      await deleteAllCaptures();
      setConfirmingDelete(false);
      setSelectedStream(null);
      setSteps(null);
      setSelectedStep(null);
      setStepsError(null);
      setStepError(null);
      setExportError(null);
      await refreshStreams();
    } catch (failure) {
      setCaptureError(
        failure instanceof Error
          ? failure.message
          : t("diagnostics.error.deleteCaptures"),
      );
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="settings-grid diagnostics-settings">
      <section className="ui-card settings-card settings-grid-span diagnostics-capture-card">
        <div className="settings-card-head">
          <h2>{t("diagnostics.capture.title")}</h2>
        </div>
        <div className="diagnostics-capture-controls">
          <label className="diagnostics-capture-toggle">
            <input
              type="checkbox"
              role="switch"
              checked={enabled}
              disabled={saving || captureConfig === null}
              onChange={(event) => setEnabled(event.target.checked)}
            />
            {t("diagnostics.capture.enabled")}
          </label>
          <label className="diagnostics-capture-retention">
            {t("diagnostics.capture.retentionDays")}
            <input
              type="number"
              inputMode="numeric"
              step={1}
              min={captureConfig?.min_retention_days}
              max={captureConfig?.max_retention_days}
              value={retentionDays}
              disabled={saving || captureConfig === null}
              onChange={(event) => setRetentionDays(event.target.value)}
            />
          </label>
          <Button
            size="sm"
            variant="primary"
            disabled={saving || captureConfig === null}
            onClick={() => void saveCapture()}
          >
            {t("diagnostics.capture.save")}
          </Button>
        </div>
        {captureError && (
          <p role="alert" className="notice">
            {captureError}
          </p>
        )}
        {captureSummary && (
          <dl className="diagnostics-definition diagnostics-capture-summary">
            <div>
              <dt>{t("diagnostics.capture.count")}</dt>
              <dd>
                {t("diagnostics.capture.countValue", {
                  count: captureSummary.capture_count,
                })}
              </dd>
            </div>
            <div>
              <dt>{t("diagnostics.capture.storageSize")}</dt>
              <dd>{formatByteSize(captureSummary.total_bytes)}</dd>
            </div>
            <div>
              <dt>{t("diagnostics.capture.oldest")}</dt>
              <dd>
                {captureSummary.oldest_captured_at
                  ? formatDateTimeInZone(captureSummary.oldest_captured_at, timeZone)
                  : t("operations.common.none")}
              </dd>
            </div>
          </dl>
        )}
        <p className="diagnostics-capture-notice">
          {t("diagnostics.capture.ephemeralNotice")}
        </p>
        <div className="diagnostics-capture-actions">
          {confirmingDelete ? (
            <>
              <Button
                size="sm"
                variant="primary"
                disabled={deleting}
                onClick={() => void deleteCaptures()}
              >
                {t("diagnostics.capture.deleteConfirm")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={deleting}
                onClick={() => setConfirmingDelete(false)}
              >
                {t("diagnostics.capture.cancel")}
              </Button>
            </>
          ) : (
            <Button
              size="sm"
              variant="secondary"
              disabled={
                deleting || captureSummary === null || captureSummary.capture_count === 0
              }
              onClick={() => setConfirmingDelete(true)}
            >
              {t("diagnostics.capture.deleteAll")}
            </Button>
          )}
        </div>
      </section>

      <section className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>{t("diagnostics.streams.title")}</h2>
          <Button size="sm" variant="ghost" onClick={() => void refreshStreams()}>
            {t("diagnostics.streams.refresh")}
          </Button>
        </div>
        {streamsError && <FailureNotice failure={streamsError} />}
        {streams === null && !streamsError && (
          <p role="status" data-state="loading">
            {t("diagnostics.streams.loading")}
          </p>
        )}
        {streams !== null && streams.length === 0 && (
          <p role="status" data-state="empty">
            {t("diagnostics.streams.empty")}
          </p>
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
                  <strong>
                    {stream.character?.name ?? t("diagnostics.streams.noCharacter")}
                  </strong>
                  <span className="diagnostics-meta">
                    {formatDateTimeInZone(stream.first_captured_at, timeZone)} –{" "}
                    {formatDateTimeInZone(stream.last_captured_at, timeZone)}
                  </span>
                  <span className="diagnostics-meta">
                    {t("diagnostics.streams.meta", {
                      count: stream.step_count,
                      time: formatDateTimeInZone(stream.last_captured_at, timeZone),
                    })}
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
            <h2>{t("diagnostics.steps.title")}</h2>
            <div className="diagnostics-export-controls">
              <fieldset className="diagnostics-export-mode">
                <legend className="sr-only">{t("diagnostics.steps.exportMode")}</legend>
                <label className="diagnostics-export-option">
                  <input
                    type="radio"
                    name="diagnostics-export-mode"
                    value="raw"
                    checked={!redacted}
                    disabled={exporting}
                    onChange={() => setRedacted(false)}
                  />
                  {t("diagnostics.steps.raw")}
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
                  {t("diagnostics.steps.redacted")}
                </label>
              </fieldset>
              <Button
                size="sm"
                variant="primary"
                disabled={exporting || !steps || steps.steps.length === 0}
                onClick={() => void exportStream()}
              >
                {exporting
                  ? t("diagnostics.steps.exporting")
                  : t("diagnostics.steps.exportJson")}
              </Button>
            </div>
          </div>
          {exportError && <FailureNotice failure={exportError} />}
          {stepsError && <FailureNotice failure={stepsError} />}
          {steps === null && !stepsError && (
            <p role="status" data-state="loading">
              {t("diagnostics.steps.loading")}
            </p>
          )}
          {steps !== null && steps.steps.length === 0 && (
            <p role="status" data-state="empty">
              {t("diagnostics.steps.empty")}
            </p>
          )}
          {steps !== null && steps.steps.length > 0 && (
            <div className="diagnostics-turns">
              {turns.map((turn, index) => (
                <section
                  key={turn.turnId}
                  className="diagnostics-turn"
                  aria-label={t("diagnostics.steps.turn", { number: index + 1 })}
                >
                  <h3 className="diagnostics-turn-title">
                    {t("diagnostics.steps.turn", { number: index + 1 })}
                  </h3>
                  <ol className="diagnostics-step-list">
                    {turn.steps.map((step) => {
                      const status = captureStepStatus(step);
                      return (
                        <li key={step.id}>
                          <button
                            type="button"
                            className="diagnostics-step-item"
                            aria-pressed={selectedStep?.id === step.id}
                            onClick={() => void openStep(step)}
                          >
                            <strong>{status.primary}</strong>
                            <span className="diagnostics-meta">
                              {step.capture_status === "missing" ? (
                                <>
                                  {formatDateTimeInZone(step.started_at, timeZone)} ·{" "}
                                  {captureOutcomeLabel(step.outcome)}
                                  {step.error_code ? ` · ${step.error_code}` : ""} ·{" "}
                                  {step.usage.total_tokens} tokens
                                </>
                              ) : (
                                <>
                                  {formatDateTimeInZone(step.started_at, timeZone)} ·{" "}
                                  {step.usage.total_tokens} tokens ·{" "}
                                  {t("diagnostics.steps.componentsCount", {
                                    count: step.components.length,
                                  })}
                                </>
                              )}
                            </span>
                            {step.capture_status === "captured" && status.truncation ? (
                              <span className="diagnostics-badge" data-state="truncated">
                                {status.truncation}
                              </span>
                            ) : null}
                          </button>
                        </li>
                      );
                    })}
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
            <h2>{t("diagnostics.detail.title")}</h2>
            {stepLoading && (
              <span role="status" data-state="loading">
                {t("diagnostics.detail.loading")}
              </span>
            )}
          </div>
          {stepError && <FailureNotice failure={stepError} />}
          <dl className="diagnostics-definition">
            <div>
              <dt>{t("diagnostics.detail.requestId")}</dt>
              <dd>
                <code>{selectedStep.request_id}</code>
              </dd>
            </div>
            <div>
              <dt>{t("diagnostics.detail.traceId")}</dt>
              <dd>
                <code>{selectedStep.trace_id}</code>
              </dd>
            </div>
            <div>
              <dt>{t("diagnostics.detail.turn")}</dt>
              <dd>
                <code>{selectedStep.turn_id}</code>
              </dd>
            </div>
            <div>
              <dt>{t("diagnostics.detail.model")}</dt>
              <dd>{selectedStep.model}</dd>
            </div>
            <div>
              <dt>{t("diagnostics.detail.result")}</dt>
              <dd>
                {captureOutcomeLabel(selectedStep.outcome)}
                {selectedStep.error_code ? ` · ${selectedStep.error_code}` : ""}
              </dd>
            </div>
            <div>
              <dt>{t("diagnostics.detail.usage")}</dt>
              <dd>
                {t("diagnostics.detail.usageSummary", {
                  input: selectedStep.usage.input_tokens,
                  output: selectedStep.usage.output_tokens,
                  mode: selectedStep.usage.measured
                    ? t("diagnostics.detail.usageMeasured")
                    : t("diagnostics.detail.usageEstimated"),
                })}
              </dd>
            </div>
            <div>
              <dt>{t("diagnostics.detail.settingsVersion")}</dt>
              <dd>
                core v{selectedStep.settings.core_prompt_version} ·{" "}
                {selectedStep.settings.bundle_version
                  ? `bundle v${selectedStep.settings.bundle_version}`
                  : t("diagnostics.detail.bundleNone")}{" "}
                · {selectedStep.settings.model}
              </dd>
            </div>
          </dl>
          {selectedStep.capture_status === "missing" ? (
            <p className="diagnostics-status" data-state="missing">
              {selectedStatus?.primary}
            </p>
          ) : (
            <>
              {selectedStatus?.truncation ? (
                <p className="diagnostics-status" data-state="truncated">
                  {selectedStatus.truncation}
                </p>
              ) : null}
              <ol className="diagnostics-component-list">
                {selectedStep.components.map((component, index) => (
                  <li key={`${selectedStep.id}:${index}`} className="diagnostics-component">
                    <div className="diagnostics-component-head">
                      <strong>{index + 1}</strong>
                      <span>{captureKindLabel(component.kind)}</span>
                      <code>{component.location}</code>
                      <span>
                        {t("diagnostics.detail.chars", { count: component.chars })}
                      </span>
                      <span>{component.tokens} tokens</span>
                      <span>offset {component.token_offset}</span>
                      {component.ref?.tool_call_id ? (
                        <code>{String(component.ref.tool_call_id)}</code>
                      ) : null}
                      {component.truncated ? (
                        <span className="diagnostics-badge" data-state="truncated">
                          {t("diagnostics.detail.truncated")}
                        </span>
                      ) : null}
                    </div>
                    <pre className="diagnostics-component-body">
                      {componentBodyText(component.body)}
                    </pre>
                  </li>
                ))}
              </ol>
            </>
          )}
        </section>
      )}
    </div>
  );
}
