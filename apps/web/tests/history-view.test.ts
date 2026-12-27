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
  // Fetching messages changes result count only; the loader identity must not change.
  const afterFetch = historyLoadKey({
    ...base,
    appliedFilters: { ...base.appliedFilters },
  });
  assert.equal(afterFetch, beforeFetch);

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
