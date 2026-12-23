import assert from "node:assert/strict";
import test from "node:test";
import { parseAppRoute } from "../src/navigation.ts";
import { formatIndexBannerState, formatProvenanceMeta, isExpiringSoon, normalizeScopeForArea } from "../src/knowledge.ts";

test("both knowledge URLs open the knowledge screen", () => {
  assert.deepEqual(parseAppRoute("/app/knowledge"), { kind: "knowledge" });
  assert.deepEqual(parseAppRoute("/knowledge"), { kind: "knowledge" });
});

test("area restrictions enforce character and shared scope", () => {
  assert.deepEqual(normalizeScopeForArea("self", "owner_shared", "active"), { scope_kind: "character", character_id: "active" });
  assert.equal(normalizeScopeForArea("self", "owner_shared", null), null);
  assert.deepEqual(normalizeScopeForArea("infrastructure", "character", "active"), { scope_kind: "owner_shared", character_id: null });
  for (const area of ["personal", "knowledge", "external"] as const) {
    assert.deepEqual(normalizeScopeForArea(area, "character", "active"), { scope_kind: "character", character_id: "active" });
    assert.deepEqual(normalizeScopeForArea(area, "owner_shared", "active"), { scope_kind: "owner_shared", character_id: null });
  }
});

test("index state distinguishes lag, missing space and rebuild outcomes", () => {
  const status = { space_id: "active", indexed_chunks: 2, total_chunks: 2, pending_chunks: 0 };
  assert.equal(formatIndexBannerState(status).tone, "ok");
  assert.equal(formatIndexBannerState({ ...status, pending_chunks: 1 }).tone, "lagging");
  assert.equal(formatIndexBannerState({ ...status, space_id: null }).tone, "no_active_space");
  assert.equal(formatIndexBannerState(status, "building").tone, "building");
  assert.equal(formatIndexBannerState(status, "failed").tone, "failed");
});

test("expiry warning only covers future expiration in the next seven days", () => {
  const now = new Date("2026-12-23T00:00:00Z");
  assert.equal(isExpiringSoon(null, now), false);
  assert.equal(isExpiringSoon("2026-12-23T00:00:00Z", now), false);
  assert.equal(isExpiringSoon("2026-12-30T00:00:00Z", now), true);
  assert.equal(isExpiringSoon("2026-12-30T00:00:01Z", now), false);
});

test("provenance uses the source timestamp when present and falls back to update time", () => {
  const provenance = {
    source_kind: "document" as const, citation: "운영 기록", source_time: "2026-11-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z", expires_at: null, confidence: 0.8, source_ids: [],
  };
  const source = formatProvenanceMeta({ provenance });
  assert.equal(source.timestamp, provenance.source_time);
  assert.match(source.source, /운영 기록/);
  assert.equal(source.confidence, "신뢰도 80%");
  assert.equal(formatProvenanceMeta({ provenance: { ...provenance, source_time: null } }).timestamp, provenance.updated_at);
});
