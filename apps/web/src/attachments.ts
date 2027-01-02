import type { Attachment, AttachmentKind, AttachmentLimits } from "./chat.ts";
import { t } from "./i18n/store.ts";
import { formatIsoDateInZone } from "./serverTimezoneFormat.ts";

export function attachmentKindLabel(kind: AttachmentKind): string {
  switch (kind) {
    case "image":
      return t("attachment.kind.image");
    case "pdf":
      return t("attachment.kind.pdf");
    case "text":
      return t("attachment.kind.text");
    case "office":
      return t("attachment.kind.office");
  }
}

const SIZE_UNITS = ["B", "KB", "MB", "GB"] as const;

export function formatAttachmentSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < SIZE_UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  if (unit === 0) return `${Math.round(value)} ${SIZE_UNITS[unit]}`;
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${SIZE_UNITS[unit]}`;
}

export function attachmentStatusLabel(attachment: Attachment): string {
  if (attachment.status === "deleted") return t("attachment.status.deleted");
  if (attachment.status === "expired" || attachment.expired) return t("attachment.status.expired");
  if (attachment.status === "attached") return t("attachment.status.attached");
  return t("attachment.status.uploaded");
}

export function formatAttachmentExpiry(
  expiresAt: string | null | undefined,
  timeZone: string | null | undefined,
): string | null {
  return formatIsoDateInZone(expiresAt, timeZone);
}

export function attachmentAcceptValue(limits: AttachmentLimits | null): string | undefined {
  if (!limits) return undefined;
  const extensions = limits.allowed.flatMap((item) => item.extensions);
  return extensions.length > 0 ? extensions.join(",") : undefined;
}

export function validateAttachmentFile(file: File, limits: AttachmentLimits | null): string | null {
  if (!limits) return null;
  if (file.size > limits.max_bytes) {
    return t("attachment.error.tooLarge", {
      name: file.name,
      size: formatAttachmentSize(limits.max_bytes),
    });
  }
  const lower = file.name.toLowerCase();
  const extension = lower.includes(".") ? lower.slice(lower.lastIndexOf(".")) : "";
  const accepted = new Set(limits.allowed.flatMap((item) => item.extensions));
  if (!extension || !accepted.has(extension)) {
    return t("attachment.error.unsupportedType", { name: file.name });
  }
  return null;
}

export function canAttachMore(limits: AttachmentLimits | null, currentCount: number): boolean {
  if (!limits) return true;
  return currentCount < limits.max_per_message;
}
