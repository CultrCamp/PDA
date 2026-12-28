import assert from "node:assert/strict";
import test from "node:test";
import { historyLoadKey } from "../src/historyLoad.ts";

test("history load key stays stable when result count changes but changes on filter edits", () => {
  const base = {
    appliedFilters: { q: "", from_date: "", to_date: "" },
    backendMode: "normal" as const,
    conversationId: "conv-1",
    online: true,
  };
  const beforeFetch = historyLoadKey(base);

  // Render-only result counts are not loader inputs and must not change identity.
  const withResultCounts = {
    ...base,
    resultCount: 12,
    messageCount: 34,
  } as typeof base & { resultCount: number; messageCount: number };
  assert.equal(historyLoadKey(withResultCounts), beforeFetch);

  // Missing conversation id normalizes to the same key as an empty id.
  assert.equal(
    historyLoadKey({ ...base, conversationId: undefined }),
    historyLoadKey({ ...base, conversationId: "" }),
  );

  assert.notEqual(
    historyLoadKey({ ...base, appliedFilters: { q: "검색", from_date: "", to_date: "" } }),
    beforeFetch,
  );
  assert.notEqual(
    historyLoadKey({ ...base, appliedFilters: { q: "", from_date: "2026-12-01", to_date: "" } }),
    beforeFetch,
  );
  assert.notEqual(historyLoadKey({ ...base, conversationId: "conv-2" }), beforeFetch);
  assert.notEqual(historyLoadKey({ ...base, backendMode: "degraded" }), beforeFetch);
  assert.notEqual(historyLoadKey({ ...base, online: false }), beforeFetch);
});
