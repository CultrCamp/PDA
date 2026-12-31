import assert from "node:assert/strict";
import test from "node:test";
import {
  isAllowlistedDeepLink,
  readPushSupport,
  safeReturnPath,
  urlBase64ToUint8Array,
} from "../src/notificationPolicy.ts";
import { parseAppRoute } from "../src/navigation.ts";
import { renderServiceWorker } from "../sw-plugin.ts";

test("isAllowlistedDeepLink accepts same-origin paths and rejects everything else", () => {
  assert.equal(isAllowlistedDeepLink("/app/inbox/notifications/abc"), true);
  assert.equal(isAllowlistedDeepLink("/app"), true);
  assert.equal(isAllowlistedDeepLink(null), false);
  assert.equal(isAllowlistedDeepLink(""), false);
  assert.equal(isAllowlistedDeepLink("https://evil.example/x"), false);
  assert.equal(isAllowlistedDeepLink("//evil.example/x"), false);
  assert.equal(isAllowlistedDeepLink("javascript:alert(1)"), false);
  assert.equal(isAllowlistedDeepLink("/app\\evil"), false);
  assert.equal(isAllowlistedDeepLink("/app/\nnew"), false);
});

test("isAllowlistedDeepLink only allows same-origin /app paths", () => {
  // Allowed /app paths (query and hash allowed).
  assert.equal(isAllowlistedDeepLink("/app"), true);
  assert.equal(isAllowlistedDeepLink("/app/"), true);
  assert.equal(isAllowlistedDeepLink("/app/inbox"), true);
  assert.equal(isAllowlistedDeepLink("/app/inbox/notifications/abc?tab=1#top"), true);
  assert.equal(isAllowlistedDeepLink("/app/chat/abc?q=.."), true);
  assert.equal(isAllowlistedDeepLink("/app/infra/targets/t-1"), true);
  assert.equal(isAllowlistedDeepLink(`/app/${"a".repeat(2043)}`), true);

  // Rejected non-/app paths.
  assert.equal(isAllowlistedDeepLink("/"), false);
  assert.equal(isAllowlistedDeepLink("/login"), false);
  assert.equal(isAllowlistedDeepLink("/settings/appearance"), false);
  assert.equal(isAllowlistedDeepLink("/app2"), false);
  assert.equal(isAllowlistedDeepLink("/app2/inbox"), false);

  // Rejected traversal, encoding, and syntax attacks.
  assert.equal(isAllowlistedDeepLink("/app/../x"), false);
  assert.equal(isAllowlistedDeepLink("/app/./x"), false);
  assert.equal(isAllowlistedDeepLink("/app/.."), false);
  assert.equal(isAllowlistedDeepLink("/app/%2e%2e/x"), false);
  assert.equal(isAllowlistedDeepLink("/app/%2E%2E/x"), false);
  assert.equal(isAllowlistedDeepLink("/app/%2e/x"), false);
  assert.equal(isAllowlistedDeepLink("/app/%zz"), false);
  assert.equal(isAllowlistedDeepLink("//evil.example/x"), false);
  assert.equal(isAllowlistedDeepLink("//evil.example/app/inbox"), false);
  assert.equal(isAllowlistedDeepLink("/app\\evil"), false);
  assert.equal(isAllowlistedDeepLink("/app/\nnew"), false);
  assert.equal(isAllowlistedDeepLink("/app/\u007f"), false);
  assert.equal(isAllowlistedDeepLink(`/app/${"a".repeat(2044)}`), false);
  assert.equal(isAllowlistedDeepLink(undefined), false);
  assert.equal(isAllowlistedDeepLink(null), false);
});

test("safeReturnPath preserves query and hash for allowlisted paths and falls back to /app", () => {
  assert.equal(
    safeReturnPath("/app/inbox/notifications/abc", "?tab=1", "#top"),
    "/app/inbox/notifications/abc?tab=1#top",
  );
  assert.equal(safeReturnPath("/app/inbox", "?filter=unread", ""), "/app/inbox?filter=unread");
  assert.equal(safeReturnPath("/app/infra/targets/t-1", "", ""), "/app/infra/targets/t-1");
  assert.equal(safeReturnPath("/app", "", ""), "/app");
  assert.equal(safeReturnPath("/login", "?x=1", "#y"), "/app");
  assert.equal(safeReturnPath("/settings/appearance", "", ""), "/app");
  assert.equal(safeReturnPath("/app/../x", "", ""), "/app");
  assert.equal(safeReturnPath("/app/%2e%2e/x", "", ""), "/app");
  assert.equal(safeReturnPath("//evil", "", ""), "/app");
  assert.equal(safeReturnPath("/app/inbox", "?q=\\evil", ""), "/app");
});

function loadSafeDeepLink(): (value: unknown) => string {
  const sw = renderServiceWorker("abc123", ["/"]);
  const match = /function safeDeepLink\(value\) \{[\s\S]*?\n\}/.exec(sw);
  assert.ok(match, "safeDeepLink function must be rendered in the service worker");
  return new Function(`${match[0]}\nreturn safeDeepLink;`)() as (value: unknown) => string;
}

test("service worker safeDeepLink enforces the /app allowlist", () => {
  const safeDeepLink = loadSafeDeepLink();
  assert.equal(safeDeepLink("/app/inbox/notifications/abc"), "/app/inbox/notifications/abc");
  assert.equal(safeDeepLink("/app"), "/app");
  assert.equal(safeDeepLink("/app/inbox?tab=1#top"), "/app/inbox?tab=1#top");
  assert.equal(safeDeepLink("/app/infra/targets/t-1"), "/app/infra/targets/t-1");

  assert.equal(safeDeepLink("/"), "/app/inbox");
  assert.equal(safeDeepLink("/login"), "/app/inbox");
  assert.equal(safeDeepLink("/settings/appearance"), "/app/inbox");
  assert.equal(safeDeepLink("/app2"), "/app/inbox");
  assert.equal(safeDeepLink("/app/../x"), "/app/inbox");
  assert.equal(safeDeepLink("/app/%2e%2e/x"), "/app/inbox");
  assert.equal(safeDeepLink("/app/%zz"), "/app/inbox");
  assert.equal(safeDeepLink("//evil.example/x"), "/app/inbox");
  assert.equal(safeDeepLink("/app\\evil"), "/app/inbox");
  assert.equal(safeDeepLink("/app/\nnew"), "/app/inbox");
  assert.equal(safeDeepLink("/app/\u007f"), "/app/inbox");
  assert.equal(safeDeepLink(`/app/${"a".repeat(2044)}`), "/app/inbox");
  assert.equal(safeDeepLink(null), "/app/inbox");
  assert.equal(safeDeepLink(undefined), "/app/inbox");
  assert.equal(safeDeepLink(123), "/app/inbox");
});

test("urlBase64ToUint8Array decodes base64url without padding", () => {
  const bytes = urlBase64ToUint8Array("AQID_w");
  assert.deepEqual(Array.from(bytes), [1, 2, 3, 255]);
});

test("readPushSupport reports unsupported outside a browser window", () => {
  const support = readPushSupport();
  assert.equal(support.supported, false);
  assert.equal(support.permission, "unsupported");
  assert.match(support.reason, /브라우저/);
});

test("parseAppRoute resolves inbox and notification detail routes", () => {
  assert.deepEqual(parseAppRoute("/app/inbox"), { kind: "inbox" });
  assert.deepEqual(parseAppRoute("/inbox"), { kind: "inbox" });
  assert.deepEqual(parseAppRoute("/app/inbox/notifications/abc"), {
    kind: "notification",
    notificationId: "abc",
  });
  assert.deepEqual(parseAppRoute("/inbox/notifications/abc"), {
    kind: "notification",
    notificationId: "abc",
  });
});

test("service worker renders generic push handling and allowlisted notification click", () => {
  const sw = renderServiceWorker("abc123", ["/"]);
  assert.match(sw, /self\.addEventListener\("push"/);
  assert.match(sw, /self\.addEventListener\("notificationclick"/);
  assert.match(sw, /data\.type !== "pda\.notification"/);
  assert.match(sw, /function safeDeepLink/);
  assert.match(sw, /showNotification/);
  assert.match(sw, /openWindow\(target\)/);
  // Generic payloads never read a summary/title field from push data.
  assert.doesNotMatch(sw, /data\.summary/);
  assert.doesNotMatch(sw, /data\.title/);
});
