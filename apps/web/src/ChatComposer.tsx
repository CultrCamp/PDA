import { useRef } from "react";
import type { FormEvent } from "react";
import { attachmentAcceptValue, canAttachMore } from "./attachments";
import type { Attachment, AttachmentLimits, Conversation } from "./chat";
import { AttachmentChip } from "./ui/AttachmentChip";
import { Button } from "./ui/primitives";
import { PaperclipIcon, ScreenShareIcon } from "./ui/icons";
import { VoiceControls } from "./VoiceControls";

export interface ComposerAttachmentState {
  readonly items: readonly Attachment[];
  readonly limits: AttachmentLimits | null;
  readonly consent: boolean;
  readonly onConsentChange: (value: boolean) => void;
  readonly attaching: boolean;
  readonly onFiles: (files: FileList | null) => void;
  readonly onRemove: (attachmentId: string) => void;
}

export interface ComposerVoiceState {
  readonly disabled: boolean;
  readonly cancelSignal: number;
  readonly speechEnabled: boolean;
  readonly status: string;
  readonly onStatus: (status: string) => void;
}

export interface ChatComposerProps {
  readonly notice: string;
  readonly draft: string;
  readonly onDraftChange: (value: string) => void;
  readonly onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  readonly conversation: Conversation | undefined;
  readonly busy: boolean;
  readonly chatMode: "normal" | "sfw";
  readonly micCaption: string;
  readonly retentionDays: number;
  readonly attachments: ComposerAttachmentState;
  readonly voice: ComposerVoiceState;
  readonly onScreenShare: () => void;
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
  onScreenShare,
}: ChatComposerProps) {
  const attachmentInputRef = useRef<HTMLInputElement>(null);
  const attachmentPickerDisabled =
    !conversation ||
    busy ||
    attachments.attaching ||
    !attachments.consent ||
    !canAttachMore(attachments.limits, attachments.items.length);

  return (
    <footer className="chat-composer">
      {notice && (
        <p className="notice" role="alert">
          {notice}
        </p>
      )}
      <form onSubmit={onSubmit}>
        <label htmlFor="draft" className="sr-only">
          메시지
        </label>
        <textarea
          id="draft"
          rows={1}
          maxLength={4000}
          placeholder="메시지를 입력하세요..."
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
          <ul className="attachment-list" aria-label="첨부 파일">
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
          <div className="composer-caption">
            <span className="composer-mic-caption">
              {chatMode === "sfw" ? "SFW · 음성 비활성" : micCaption}
            </span>
            <span className="composer-retention-caption"> · 원문 {retentionDays}일 보관</span>
          </div>
          <div className="composer-actions">
            <label className="attachment-consent">
              <input
                type="checkbox"
                checked={attachments.consent}
                disabled={busy || attachments.attaching || !conversation}
                onChange={(event) => attachments.onConsentChange(event.target.checked)}
              />
              첨부 동의
            </label>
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
              첨부
            </Button>
            <Button variant="ghost" size="sm" icon={<ScreenShareIcon />} onClick={onScreenShare}>
              화면 공유
            </Button>
            <VoiceControls
              disabled={voice.disabled}
              cancelSignal={voice.cancelSignal}
              speechEnabled={voice.speechEnabled}
              status={voice.status}
              onStatus={voice.onStatus}
            />
            {attachments.attaching && (
              <span className="attachment-meta" role="status">
                첨부 확인 중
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
              전송
            </Button>
          </div>
        </div>
      </form>
    </footer>
  );
}
