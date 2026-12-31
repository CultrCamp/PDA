import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { debugBannerHash, readRuntimeInfo } from "../src/runtimeInfo.ts";
import type { FetchLike } from "../src/runtimeInfo.ts";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

test("debugBannerHash returns the six-character hash only in debug mode", () => {
  assert.equal(debugBannerHash({ debug: true, git_hash: "c25df2" }), "c25df2");
  assert.equal(debugBannerHash({ debug: true, git_hash: " C25DF2 " }), "c25df2");
  assert.equal(debugBannerHash({ debug: false, git_hash: "c25df2" }), null);
  assert.equal(debugBannerHash(null), null);
  assert.equal(debugBannerHash(undefined), null);
  assert.equal(debugBannerHash({ debug: true, git_hash: null }), null);
  assert.equal(debugBannerHash({ debug: true, git_hash: "c25df" }), null);
  assert.equal(debugBannerHash({ debug: true, git_hash: "c25df28" }), null);
  assert.equal(debugBannerHash({ debug: true, git_hash: "zzzzzz" }), null);
});

test("readRuntimeInfo requests the runtime endpoint without caching", async () => {
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  const fetchImpl: FetchLike = async (input, init) => {
    calls.push({ url: String(input), init });
    return new Response(JSON.stringify({ debug: true, git_hash: "c25df2" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  const controller = new AbortController();
  const info = await readRuntimeInfo(fetchImpl, controller.signal);
  assert.deepEqual(info, { debug: true, git_hash: "c25df2" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/v1/runtime");
  assert.equal(calls[0].init?.method, "GET");
  assert.equal(calls[0].init?.cache, "no-store");
  assert.equal(calls[0].init?.signal, controller.signal);
});

test("readRuntimeInfo returns null on failures and accepts missing hash", async () => {
  const failures: FetchLike[] = [
    async () => new Response("missing", { status: 404 }),
    async () => new Response("not json", { status: 200 }),
    async () => {
      throw new Error("offline");
    },
  ];
  for (const fetchImpl of failures) {
    assert.equal(await readRuntimeInfo(fetchImpl), null);
  }
  const missingHash = await readRuntimeInfo(async () =>
    new Response(JSON.stringify({ debug: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
  assert.deepEqual(missingHash, { debug: true, git_hash: null });
});

test("DebugBuildBannerView renders the hash only for debug runtime info", async () => {
  const { DebugBuildBannerView } = await vite.ssrLoadModule("/src/DebugBuildBanner.tsx");
  const debugMarkup = renderToStaticMarkup(
    React.createElement(DebugBuildBannerView, {
      info: { debug: true, git_hash: "c25df2" },
    }),
  );
  assert.match(debugMarkup, /class="debug-build-banner"/);
  assert.match(debugMarkup, />c25df2</);
  const releaseMarkup = renderToStaticMarkup(
    React.createElement(DebugBuildBannerView, {
      info: { debug: false, git_hash: "c25df2" },
    }),
  );
  assert.equal(releaseMarkup, "");
});
