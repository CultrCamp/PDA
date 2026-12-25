import type { Attachment, AttachmentKind, AttachmentLimits } from "./chat.ts";

export const ATTACHMENT_KIND_LABELS: Record<AttachmentKind, string> = {
  image: "이미지",
  pdf: "PDF",
  text: "텍스트",
  office: "Office",
};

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
  if (attachment.status === "deleted") return "삭제됨";
  if (attachment.status === "expired" || attachment.expired) return "만료됨";
  if (attachment.status === "attached") return "첨부됨";
  return "첨부 대기";
}

export function formatAttachmentExpiry(expiresAt: string | null | undefined): string | null {
  if (!expiresAt) return null;
  const date = new Date(expiresAt);
  if (Number.isNaN(date.getTime())) return null;
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function attachmentAcceptValue(limits: AttachmentLimits | null): string | undefined {
  if (!limits) return undefined;
  const extensions = limits.allowed.flatMap((item) => item.extensions);
  return extensions.length > 0 ? extensions.join(",") : undefined;
}

export function validateAttachmentFile(file: File, limits: AttachmentLimits | null): string | null {
  if (!limits) return null;
  if (file.size > limits.max_bytes) {
    return `${file.name} 파일이 ${formatAttachmentSize(limits.max_bytes)} 제한을 초과했습니다.`;
  }
  const lower = file.name.toLowerCase();
  const extension = lower.includes(".") ? lower.slice(lower.lastIndexOf(".")) : "";
  const accepted = new Set(limits.allowed.flatMap((item) => item.extensions));
  if (!extension || !accepted.has(extension)) {
    return `${file.name} 형식은 첨부할 수 없습니다.`;
  }
  return null;
}

export function canAttachMore(limits: AttachmentLimits | null, currentCount: number): boolean {
  if (!limits) return true;
  return currentCount < limits.max_per_message;
}
