import {
  ATTACHMENT_KIND_LABELS,
  attachmentStatusLabel,
  formatAttachmentExpiry,
  formatAttachmentSize,
} from "../attachments";
import { attachmentContentPath } from "../chat";
import type { Attachment } from "../chat";
import { useDisplayTimezone } from "../ServerTimezoneContext";

export interface AttachmentChipProps {
  readonly attachment: Attachment;
  readonly mode?: "full" | "pending";
  readonly onRemove?: (attachmentId: string) => void;
  readonly removeDisabled?: boolean;
}

/** Shared attachment chip used by the composer, chat messages and history. */
export function AttachmentChip({
  attachment,
  mode = "full",
  onRemove,
  removeDisabled = false,
}: AttachmentChipProps) {
  const timeZone = useDisplayTimezone();
  const expiry = formatAttachmentExpiry(attachment.expires_at, timeZone);
  const meta =
    mode === "pending"
      ? `${ATTACHMENT_KIND_LABELS[attachment.kind]} · ${formatAttachmentSize(attachment.size)}`
      : `${ATTACHMENT_KIND_LABELS[attachment.kind]} · ${formatAttachmentSize(attachment.size)} · ${attachmentStatusLabel(attachment)}${expiry ? ` · 만료 ${expiry}` : ""}`;
  return (
    <li className="attachment-chip">
      <span>{attachment.filename ?? "첨부"}</span>
      <span className="attachment-meta">{meta}</span>
      {mode === "full" && attachment.status === "attached" && !attachment.expired && (
        <a className="attachment-download" href={attachmentContentPath(attachment.id)} download>
          내려받기
        </a>
      )}
      {mode === "pending" && onRemove && (
        <button
          type="button"
          onClick={() => onRemove(attachment.id)}
          disabled={removeDisabled}
          aria-label={`${attachment.filename ?? "첨부"} 제거`}
        >
          제거
        </button>
      )}
    </li>
  );
}
