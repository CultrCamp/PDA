import assert from "node:assert/strict";
import test from "node:test";
import {
  expireSession,
  isSessionExpiredStatus,
  replaceHistoryWithLogin,
} from "../src/sessionExpiry.ts";

test("isSessionExpiredStatus only treats 401 as session expiry", () => {
  assert.equal(isSessionExpiredStatus(401), true);
  assert.equal(isSessionExpiredStatus(403), false);
  assert.equal(isSessionExpiredStatus(500), false);
});

test("replaceHistoryWithLogin replaces the current entry and skips /login", () => {
  const replaced: string[] = [];
  const location = {
    pathname: "/app/history",
    replace: (url: string) => {
      replaced.push(url);
    },
  };
  assert.equal(replaceHistoryWithLogin(location), true);
  assert.deepEqual(replaced, ["/login"]);

  assert.equal(
    replaceHistoryWithLogin({
      pathname: "/login",
      replace: (url: string) => {
        replaced.push(url);
      },
    }),
    false,
  );
  assert.deepEqual(replaced, ["/login"]);
});

test("expireSession clears transient history storage and redirects once", () => {
  const calls: string[] = [];
  const original = (globalThis as { window?: unknown }).window;
  (globalThis as { window?: unknown }).window = {
    location: {
      pathname: "/app/history",
      replace: (url: string) => {
        calls.push(`replace:${url}`);
      },
    },
    sessionStorage: {
      clear: () => {
        calls.push("clear");
      },
    },
  };
  try {
    expireSession();
    // Parallel 401 responses before the document unloads must not navigate twice.
    expireSession();
  } finally {
    (globalThis as { window?: unknown }).window = original;
  }
  assert.deepEqual(calls, ["clear", "replace:/login"]);
});
