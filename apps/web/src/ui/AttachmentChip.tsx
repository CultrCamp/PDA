import {
  attachmentKindLabel,
  attachmentStatusLabel,
  formatAttachmentExpiry,
  formatAttachmentSize,
} from "../attachments";
import { attachmentContentPath } from "../chat";
import type { Attachment } from "../chat";
import { useDisplayTimezone } from "../ServerTimezoneContext";
import { useI18n } from "../i18n/store.ts";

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
  const { t } = useI18n();
  const timeZone = useDisplayTimezone();
  const expiry = formatAttachmentExpiry(attachment.expires_at, timeZone);
  const kind = attachmentKindLabel(attachment.kind);
  const name = attachment.filename ?? t("attachment.unnamed");
  const meta =
    mode === "pending"
      ? `${kind} · ${formatAttachmentSize(attachment.size)}`
      : `${kind} · ${formatAttachmentSize(attachment.size)} · ${attachmentStatusLabel(attachment)}${expiry ? ` · ${t("attachment.expiry", { date: expiry })}` : ""}`;
  return (
    <li className="attachment-chip">
      <span>{name}</span>
      <span className="attachment-meta">{meta}</span>
      {mode === "full" && attachment.status === "attached" && !attachment.expired && (
        <a className="attachment-download" href={attachmentContentPath(attachment.id)} download>
          {t("attachment.download")}
        </a>
      )}
      {mode === "pending" && onRemove && (
        <button
          type="button"
          onClick={() => onRemove(attachment.id)}
          disabled={removeDisabled}
          aria-label={t("attachment.removeAria", { name })}
        >
          {t("attachment.remove")}
        </button>
      )}
    </li>
  );
}
