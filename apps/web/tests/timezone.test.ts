import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_SETUP_TIMEZONE,
  detectBrowserTimezone,
  filterTimezones,
  listTimezones,
  normalizeTimezoneCandidate,
  resolveInitialTimezone,
} from "../src/timezoneOptions.ts";

test("timezone list includes common IANA zones and UTC sorted by name", () => {
  const zones = listTimezones();
  assert.ok(zones.includes("UTC"));
  assert.ok(zones.includes("Asia/Seoul"));
  assert.ok(zones.includes("America/New_York"));
  assert.deepEqual(zones, [...zones].sort((left, right) => left.localeCompare(right)));
});

test("timezone search filters case-insensitively and matches spaces for underscores", () => {
  const zones = ["Asia/Seoul", "Asia/Tokyo", "America/New_York", "UTC"];
  assert.deepEqual(filterTimezones(zones, "seoul"), ["Asia/Seoul"]);
  assert.deepEqual(filterTimezones(zones, "  ASIA  "), ["Asia/Seoul", "Asia/Tokyo"]);
  assert.deepEqual(filterTimezones(zones, "new york"), ["America/New_York"]);
  assert.deepEqual(filterTimezones(zones, ""), zones);
  assert.deepEqual(filterTimezones(zones, "no-such-zone"), []);
});

test("normalizeTimezoneCandidate accepts trimmed valid IANA identifiers", () => {
  assert.equal(normalizeTimezoneCandidate("Asia/Seoul"), "Asia/Seoul");
  assert.equal(normalizeTimezoneCandidate("  Europe/Berlin  "), "Europe/Berlin");
  assert.equal(normalizeTimezoneCandidate("UTC"), "UTC");
  assert.equal(normalizeTimezoneCandidate("Asia/Calcutta"), "Asia/Calcutta");
});

test("normalizeTimezoneCandidate rejects non-strings and invalid identifiers", () => {
  for (const value of [
    null,
    undefined,
    123,
    {},
    "",
    "   ",
    "+09:00",
    "-05:00",
    "Mars/Phobos",
    "../Asia/Seoul",
    "Asia/Seoul/..",
    "/Asia/Seoul",
    "Asia/Seoul/",
    "Asia\\Seoul",
    "Asia Seoul",
    "Asia/Seoul\u0000",
    "Asia/Seoul\nUTC",
    "A".repeat(65),
  ]) {
    assert.equal(normalizeTimezoneCandidate(value), null, `expected null for ${String(value)}`);
  }
});

test("detectBrowserTimezone reads the browser timezone and fails safe", () => {
  const original = globalThis.Intl;
  try {
    Object.defineProperty(globalThis, "Intl", {
      configurable: true,
      writable: true,
      value: {
        DateTimeFormat: function DateTimeFormat() {
          return { resolvedOptions: () => ({ timeZone: "America/New_York" }) };
        },
      },
    });
    assert.equal(detectBrowserTimezone(), "America/New_York");

    Object.defineProperty(globalThis, "Intl", {
      configurable: true,
      writable: true,
      value: {
        DateTimeFormat: function DateTimeFormat() {
          return { resolvedOptions: () => ({ timeZone: undefined }) };
        },
      },
    });
    assert.equal(detectBrowserTimezone(), null);

    Object.defineProperty(globalThis, "Intl", {
      configurable: true,
      writable: true,
      value: {
        DateTimeFormat: function DateTimeFormat() {
          throw new Error("unavailable");
        },
      },
    });
    assert.equal(detectBrowserTimezone(), null);

    Object.defineProperty(globalThis, "Intl", {
      configurable: true,
      writable: true,
      value: undefined,
    });
    assert.equal(detectBrowserTimezone(), null);
  } finally {
    Object.defineProperty(globalThis, "Intl", {
      configurable: true,
      writable: true,
      value: original,
    });
  }
});

test("resolveInitialTimezone prefers valid browser timezone, then server default", () => {
  assert.equal(DEFAULT_SETUP_TIMEZONE, "Asia/Seoul");
  assert.equal(
    resolveInitialTimezone("Asia/Seoul", "  America/New_York  "),
    "America/New_York",
  );
  assert.equal(resolveInitialTimezone("Asia/Seoul", "Mars/Phobos"), "Asia/Seoul");
  assert.equal(
    resolveInitialTimezone("  Europe/Berlin  ", null),
    "Europe/Berlin",
  );
  assert.equal(resolveInitialTimezone("", "Mars/Phobos"), DEFAULT_SETUP_TIMEZONE);
  assert.equal(resolveInitialTimezone(null, null), DEFAULT_SETUP_TIMEZONE);
  assert.equal(resolveInitialTimezone("   ", undefined), DEFAULT_SETUP_TIMEZONE);
});
