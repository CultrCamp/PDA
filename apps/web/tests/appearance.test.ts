import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_LAYOUT_ID,
  LAYOUT_IDS,
  parseAppearanceRecord,
  resolveLayoutId,
  serializeAppearanceRecord,
} from "../src/appearance.ts";

test("resolveLayoutId accepts built-in layouts and falls back to default for unknown values", () => {
  for (const id of LAYOUT_IDS) {
    assert.equal(resolveLayoutId(id), id);
  }
  assert.equal(resolveLayoutId("unknown"), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(""), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(null), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(undefined), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(42), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId({ layout: "topbar" }), DEFAULT_LAYOUT_ID);
});

test("parseAppearanceRecord falls back to default for missing, corrupted, or unknown records", () => {
  assert.deepEqual(parseAppearanceRecord(null), { layout: "default" });
  assert.deepEqual(parseAppearanceRecord(undefined), { layout: "default" });
  assert.deepEqual(parseAppearanceRecord(""), { layout: "default" });
  assert.deepEqual(parseAppearanceRecord("{not json"), { layout: "default" });
  assert.deepEqual(parseAppearanceRecord("null"), { layout: "default" });
  assert.deepEqual(parseAppearanceRecord("[]"), { layout: "default" });
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "removed-layout" })), {
    layout: "default",
  });
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "topbar" })), {
    layout: "topbar",
  });
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "split" })), {
    layout: "split",
  });
});

test("serializeAppearanceRecord round-trips a versioned layout record", () => {
  const serialized = serializeAppearanceRecord({ layout: "split" });
  const parsed = JSON.parse(serialized) as { version: number; layout: string };
  assert.equal(parsed.version, 1);
  assert.equal(parsed.layout, "split");
  assert.deepEqual(parseAppearanceRecord(serialized), { layout: "split" });
  assert.equal(JSON.parse(serializeAppearanceRecord({ layout: "invalid" as "default" })).layout, "default");
});
