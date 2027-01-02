import { useRef } from "react";
import type { FormEvent } from "react";
import { attachmentAcceptValue, canAttachMore } from "./attachments";
import type { Attachment, AttachmentLimits, Conversation } from "./chat";
import type { ChatMode } from "./devicePrefs";
import type {
  CaptureCapabilities,
  CaptureKind,
  CaptureUnsupportedReason,
} from "./capture/capabilities";
import type { CaptureStatus } from "./capture/controller";
import { AttachmentChip } from "./ui/AttachmentChip";
import { Button } from "./ui/primitives";
import { CameraIcon, PaperclipIcon, ScreenShareIcon } from "./ui/icons";
import { VoiceControls } from "./VoiceControls";
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";

const CAPTURE_CAMERA_REASON_ID = "capture-camera-reason";
const CAPTURE_SCREEN_REASON_ID = "capture-screen-reason";

function unsupportedReasonText(reason: CaptureUnsupportedReason, t: I18n["t"]): string {
  switch (reason) {
    case "insecure_context":
      return t("chat.capture.reason.insecureContext");
    case "user_media_unavailable":
      return t("chat.capture.reason.userMediaUnavailable");
    case "display_media_unavailable":
      return t("chat.capture.reason.displayMediaUnavailable");
    case "mobile_screen_share_unsupported":
      return t("chat.capture.reason.mobileScreenShareUnsupported");
  }
}

export interface ComposerAttachmentState {
  readonly items: readonly Attachment[];
  readonly limits: AttachmentLimits | null;
  readonly attaching: boolean;
  readonly onFiles: (files: FileList | null) => void;
  readonly onRemove: (attachmentId: string) => void;
}

export interface ComposerVoiceState {
  readonly disabled: boolean;
  readonly cancelSignal: number;
  readonly speechEnabled: boolean;
  readonly mode?: ChatMode;
  readonly status: string;
  readonly onStatus: (status: string) => void;
  readonly onRecordingChange?: (recording: boolean) => void;
}

export interface ComposerCaptureState {
  readonly status: CaptureStatus;
  readonly kind: CaptureKind | null;
  readonly stoppedKind?: CaptureKind | null;
  readonly capabilities: CaptureCapabilities;
  readonly maskSensitiveAreas: boolean;
  readonly onMaskSensitiveAreasChange: (enabled: boolean) => void;
  readonly onStart: (kind: CaptureKind) => void;
  readonly onStop: () => void;
}

export interface ChatComposerProps {
  readonly notice: string;
  readonly draft: string;
  readonly onDraftChange: (value: string) => void;
  readonly onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  readonly conversation: Conversation | undefined;
  readonly busy: boolean;
  readonly chatMode: ChatMode;
  readonly micCaption: string;
  readonly retentionDays: number;
  readonly attachments: ComposerAttachmentState;
  readonly voice: ComposerVoiceState;
  readonly capture: ComposerCaptureState;
}

/** Chat input: textarea, pending attachments, toolbar actions and voice controls. */
export function ChatComposer({
  notice,
  draft,
  onDraftChange,
  onSubmit,
  conversation,
  busy,
  chatMode,
  micCaption,
  retentionDays,
  attachments,
  voice,
  capture,
}: ChatComposerProps) {
  const { t } = useI18n();
  const attachmentInputRef = useRef<HTMLInputElement>(null);
  const noticeElement = notice ? (
    <p className="notice" role="alert">
      {notice}
    </p>
  ) : null;

  if (chatMode === "voice") {
    return (
      <footer className="chat-composer chat-composer-voice" data-mode="voice">
        {noticeElement}
        <div className="composer-voice-only">
          <VoiceControls
            disabled={voice.disabled}
            cancelSignal={voice.cancelSignal}
            speechEnabled={voice.speechEnabled}
            mode="voice"
            status={voice.status}
            onStatus={voice.onStatus}
            onRecordingChange={voice.onRecordingChange}
          />
        </div>
      </footer>
    );
  }

  const attachmentPickerDisabled =
    !conversation ||
    busy ||
    attachments.attaching ||
    !canAttachMore(attachments.limits, attachments.items.length);

  const captureActive = capture.status === "active";
  const captureRequesting = capture.status === "requesting";
  const captureBusy = captureActive || captureRequesting;
  const activeKind = captureBusy ? capture.kind : null;
  const cameraActive = captureActive && activeKind === "camera";
  const screenActive = captureActive && activeKind === "screen";
  const cameraRequesting = captureRequesting && activeKind === "camera";
  const screenRequesting = captureRequesting && activeKind === "screen";
  const cameraSupport = capture.capabilities.camera;
  const screenSupport = capture.capabilities.screen;
  const cameraReason = cameraSupport.supported
    ? null
    : unsupportedReasonText(cameraSupport.reason, t);
  const screenReason = screenSupport.supported
    ? null
    : unsupportedReasonText(screenSupport.reason, t);
  const cameraDisabled = !cameraSupport.supported || (captureBusy && activeKind !== "camera");
  const screenDisabled = !screenSupport.supported || (captureBusy && activeKind !== "screen");
  const captureDenied = capture.status === "denied";
  const stoppedKind = capture.status === "idle" ? (capture.stoppedKind ?? null) : null;

  let captureCaption = "";
  if (captureRequesting) {
    if (activeKind === "camera") captureCaption = t("chat.capture.cameraRequesting");
    else if (activeKind === "screen") captureCaption = t("chat.capture.screenRequesting");
  } else if (captureActive) {
    if (activeKind === "camera") captureCaption = t("chat.capture.cameraActive");
    else if (activeKind === "screen") captureCaption = t("chat.capture.screenActive");
  } else if (capture.status === "idle" && stoppedKind) {
    captureCaption =
      stoppedKind === "camera"
        ? t("chat.capture.cameraStopped")
        : t("chat.capture.screenStopped");
  } else if (capture.status === "unsupported") {
    captureCaption = t("chat.capture.unsupported");
  }

  const cameraLabel = cameraActive
    ? t("chat.capture.stop")
    : cameraRequesting
      ? t("chat.capture.cancelRequest")
      : t("chat.capture.camera");
  const screenLabel = screenActive
    ? t("chat.capture.stop")
    : screenRequesting
      ? t("chat.capture.cancelRequest")
      : t("chat.capture.screen");
  const cameraAriaLabel = cameraActive
    ? t("chat.capture.cameraStop")
    : cameraRequesting
      ? t("chat.capture.cameraCancelRequest")
      : undefined;
  const screenAriaLabel = screenActive
    ? t("chat.capture.screenStop")
    : screenRequesting
      ? t("chat.capture.screenCancelRequest")
      : undefined;

  function toggleCapture(kind: CaptureKind) {
    const isActive = captureActive && activeKind === kind;
    const isRequesting = captureRequesting && activeKind === kind;
    if (isActive || isRequesting) capture.onStop();
    else capture.onStart(kind);
  }

  const hasCaptureCaption = captureCaption !== "" || captureDenied;

  return (
    <footer className="chat-composer">
      {noticeElement}
      <form onSubmit={onSubmit}>
        <label htmlFor="draft" className="sr-only">
          {t("chat.composer.messageLabel")}
        </label>
        <textarea
          id="draft"
          rows={1}
          maxLength={4000}
          placeholder={t("chat.composer.placeholder")}
          value={draft}
          onChange={(event) => onDraftChange(event.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              (event.ctrlKey || event.metaKey) &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }
          }}
          disabled={!conversation || busy}
        />
        {attachments.items.length > 0 && (
          <ul className="attachment-list" aria-label={t("chat.composer.attachmentsLabel")}>
            {attachments.items.map((item) => (
              <AttachmentChip
                key={item.id}
                attachment={item}
                mode="pending"
                onRemove={attachments.onRemove}
                removeDisabled={busy || attachments.attaching}
              />
            ))}
          </ul>
        )}
        <div className="composer-toolbar">
          <div
            className={`composer-caption${hasCaptureCaption ? " composer-caption-capture" : ""}`}
            aria-live="polite"
          >
            <span className="composer-mic-caption">
              {chatMode === "sfw" ? t("chat.composer.sfwCaption") : micCaption}
            </span>
            {captureCaption && (
              <>
                <span aria-hidden="true"> · </span>
                <span className="composer-capture-caption" data-active={captureActive}>
                  {captureCaption}
                </span>
              </>
            )}
            {captureDenied && (
              <>
                <span aria-hidden="true"> · </span>
                <span className="composer-capture-alert" role="alert">
                  {t("chat.capture.denied")}
                </span>
              </>
            )}
          </div>
          <div className="composer-actions">
            <input
              ref={attachmentInputRef}
              type="file"
              className="sr-only"
              multiple
              accept={attachmentAcceptValue(attachments.limits)}
              disabled={attachmentPickerDisabled}
              onChange={(event) => {
                attachments.onFiles(event.target.files);
                event.target.value = "";
              }}
            />
            <Button
              variant="ghost"
              size="sm"
              icon={<PaperclipIcon />}
              disabled={attachmentPickerDisabled}
              onClick={() => attachmentInputRef.current?.click()}
            >
              {t("chat.composer.attach")}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className={cameraActive ? "capture-toggle capture-toggle-active" : "capture-toggle"}
              icon={<CameraIcon />}
              disabled={cameraDisabled}
              aria-pressed={cameraActive}
              aria-label={cameraAriaLabel}
              aria-describedby={cameraReason ? CAPTURE_CAMERA_REASON_ID : undefined}
              onClick={() => toggleCapture("camera")}
            >
              {cameraLabel}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className={screenActive ? "capture-toggle capture-toggle-active" : "capture-toggle"}
              icon={<ScreenShareIcon />}
              disabled={screenDisabled}
              aria-pressed={screenActive}
              aria-label={screenAriaLabel}
              aria-describedby={screenReason ? CAPTURE_SCREEN_REASON_ID : undefined}
              onClick={() => toggleCapture("screen")}
            >
              {screenLabel}
            </Button>
            {screenActive && (
              <label className="attachment-consent">
                <input
                  type="checkbox"
                  checked={capture.maskSensitiveAreas}
                  onChange={(event) =>
                    capture.onMaskSensitiveAreasChange(event.target.checked)
                  }
                />
                {t("chat.composer.maskSensitiveAreas")}
              </label>
            )}
            {cameraReason && (
              <span id={CAPTURE_CAMERA_REASON_ID} className="sr-only">
                {cameraReason}
              </span>
            )}
            {screenReason && (
              <span id={CAPTURE_SCREEN_REASON_ID} className="sr-only">
                {screenReason}
              </span>
            )}
            <VoiceControls
              disabled={voice.disabled}
              cancelSignal={voice.cancelSignal}
              speechEnabled={voice.speechEnabled}
              mode={voice.mode}
              status={voice.status}
              onStatus={voice.onStatus}
              onRecordingChange={voice.onRecordingChange}
            />
            {attachments.attaching && (
              <span className="attachment-meta" role="status">
                {t("chat.composer.attaching")}
              </span>
            )}
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={!conversation || busy || attachments.attaching || !draft.trim()}
              aria-busy={busy}
              icon={busy ? <span className="spinner" aria-hidden="true" /> : undefined}
            >
              {t("chat.composer.send")}
            </Button>
          </div>
        </div>
      </form>
    </footer>
  );
}
