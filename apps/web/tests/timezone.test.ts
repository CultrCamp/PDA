import assert from "node:assert/strict";
import test from "node:test";
import { filterTimezones, listTimezones } from "../src/timezoneOptions.ts";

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
