import assert from "node:assert/strict";
import test from "node:test";
import {
  isAllowlistedDeepLink,
  readPushSupport,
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
