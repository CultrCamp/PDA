import assert from "node:assert/strict";
import test from "node:test";
import {
  attachmentAcceptValue,
  attachmentStatusLabel,
  canAttachMore,
  formatAttachmentExpiry,
  formatAttachmentSize,
  validateAttachmentFile,
} from "../src/attachments.ts";
import type { Attachment, AttachmentLimits } from "../src/chat.ts";

const limits: AttachmentLimits = {
  max_bytes: 1024,
  max_per_message: 2,
  upload_ttl_seconds: 3600,
  allowed: [
    { kind: "image", mime: "image/png", extensions: [".png"] },
    { kind: "text", mime: "text/plain", extensions: [".txt", ".log"] },
  ],
};

function attachment(overrides: Partial<Attachment> = {}): Attachment {
  return {
    id: "attachment-1",
    kind: "text",
    mime: "text/plain",
    size: 128,
    content_hash: "0".repeat(64),
    consent: true,
    persistence: true,
    status: "attached",
    created_at: "2026-12-26T00:00:00Z",
    ...overrides,
  };
}

function fakeFile(name: string, size: number): File {
  const file = new File([new Uint8Array(Math.min(size, 16))], name, {
    type: "application/octet-stream",
  });
  Object.defineProperty(file, "size", { value: size });
  return file;
}

test("formatAttachmentSize uses binary units and guards invalid input", () => {
  assert.equal(formatAttachmentSize(0), "0 B");
  assert.equal(formatAttachmentSize(512), "512 B");
  assert.equal(formatAttachmentSize(1024), "1.0 KB");
  assert.equal(formatAttachmentSize(1536), "1.5 KB");
  assert.equal(formatAttachmentSize(10 * 1024 * 1024), "10 MB");
  assert.equal(formatAttachmentSize(-5), "0 B");
  assert.equal(formatAttachmentSize(Number.NaN), "0 B");
});

test("attachmentStatusLabel reports upload, attached, expired and deleted states", () => {
  assert.equal(attachmentStatusLabel(attachment({ status: "uploaded" })), "첨부 대기");
  assert.equal(attachmentStatusLabel(attachment({ status: "attached" })), "첨부됨");
  assert.equal(attachmentStatusLabel(attachment({ status: "expired" })), "만료됨");
  assert.equal(attachmentStatusLabel(attachment({ status: "deleted" })), "삭제됨");
  assert.equal(
    attachmentStatusLabel(attachment({ status: "attached", expired: true })),
    "만료됨",
  );
});

test("formatAttachmentExpiry renders YYYY-MM-DD in the explicit timezone", () => {
  const instant = "2027-01-23T02:00:00Z";
  assert.equal(formatAttachmentExpiry(instant, "Asia/Seoul"), "2027-01-23");
  assert.equal(formatAttachmentExpiry(instant, "America/New_York"), "2027-01-22");
  assert.equal(formatAttachmentExpiry(null, "Asia/Seoul"), null);
  assert.equal(formatAttachmentExpiry(undefined, "Asia/Seoul"), null);
  assert.equal(formatAttachmentExpiry("not-a-date", "Asia/Seoul"), null);
  assert.equal(formatAttachmentExpiry(instant, null), null);
  assert.equal(formatAttachmentExpiry(instant, undefined), null);
  assert.equal(formatAttachmentExpiry(instant, "Mars/Phobos"), null);
});

test("attachmentAcceptValue collects allowed extensions", () => {
  assert.equal(attachmentAcceptValue(limits), ".png,.txt,.log");
  assert.equal(attachmentAcceptValue(null), undefined);
});

test("validateAttachmentFile enforces size and allowed extensions", () => {
  assert.equal(validateAttachmentFile(fakeFile("notes.txt", 100), limits), null);
  assert.equal(validateAttachmentFile(fakeFile("photo.PNG", 100), limits), null);
  assert.match(validateAttachmentFile(fakeFile("big.txt", 2048), limits) ?? "", /제한을 초과/);
  assert.match(validateAttachmentFile(fakeFile("tool.exe", 10), limits) ?? "", /첨부할 수 없습니다/);
  assert.match(validateAttachmentFile(fakeFile("noext", 10), limits) ?? "", /첨부할 수 없습니다/);
  assert.equal(validateAttachmentFile(fakeFile("anything.exe", 999999), null), null);
});

test("canAttachMore respects the per-message limit", () => {
  assert.equal(canAttachMore(limits, 0), true);
  assert.equal(canAttachMore(limits, 1), true);
  assert.equal(canAttachMore(limits, 2), false);
  assert.equal(canAttachMore(null, 99), true);
});
