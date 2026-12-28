import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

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

test("ChatComposer attaches files without a separate consent checkbox", async () => {
  const { ChatComposer } = await vite.ssrLoadModule("/src/ChatComposer.tsx");
  const markup = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      notice: "",
      draft: "",
      onDraftChange: () => {},
      onSubmit: () => {},
      conversation: { id: "conversation-1", persona_name: "Main" },
      busy: false,
      chatMode: "normal",
      micCaption: "마이크 꺼짐",
      retentionDays: 30,
      attachments: {
        items: [],
        limits: { max_bytes: 1024, max_per_message: 2, upload_ttl_seconds: 3600, allowed: [] },
        attaching: false,
        onFiles: () => {},
        onRemove: () => {},
      },
      voice: {
        disabled: false,
        cancelSignal: 0,
        speechEnabled: true,
        mode: "normal",
        status: "중지됨",
        onStatus: () => {},
      },
      capture: {
        status: "idle",
        kind: null,
        capabilities: {
          camera: { supported: true },
          screen: { supported: true },
          faceDetector: "fallback",
        },
        maskSensitiveAreas: true,
        onMaskSensitiveAreasChange: () => {},
        onStart: () => {},
        onStop: () => {},
      },
    }),
  );

  assert.ok(!markup.includes("첨부 동의"), "consent checkbox copy should not render");
  const attachButton = markup
    .match(/<button[^>]*>[\s\S]*?<\/button>/g)
    ?.find((button) => button.includes("첨부"));
  assert.ok(attachButton, "첨부 button should render");
  assert.ok(!/\sdisabled=""/.test(attachButton), "첨부 button should be enabled");
});

test("uploadAttachment sends file and explicit consent FormData fields", async () => {
  const { uploadAttachment } = await vite.ssrLoadModule("/src/chat.ts");
  const globals = globalThis as unknown as Record<string, unknown>;
  const previousFetch = globals.fetch;
  const previousDocument = globals.document;
  let capturedUrl = "";
  let capturedInit: RequestInit | undefined;
  globals.document = { cookie: "__Host-pda-csrf=csrf-token" };
  globals.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    capturedUrl = typeof input === "string" ? input : input.toString();
    capturedInit = init;
    return new Response(
      JSON.stringify({
        id: "att-1",
        filename: "note.txt",
        kind: "text",
        mime: "text/plain",
        size: 5,
        content_hash: "a".repeat(64),
        consent: true,
        persistence: true,
        status: "uploaded",
        created_at: "2026-12-29T00:00:00Z",
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  };
  try {
    const file = new File(["hello"], "note.txt", { type: "text/plain" });
    await uploadAttachment(file);
    assert.equal(capturedUrl, "/api/v1/attachments");
    assert.equal(capturedInit?.method, "POST");
    const body = capturedInit?.body;
    assert.ok(body instanceof FormData, "upload body must be FormData");
    assert.equal(body.get("consent"), "true");
    const uploaded = body.get("file");
    assert.ok(uploaded instanceof File, "file field must contain the selected File");
    assert.equal(uploaded.name, "note.txt");
    assert.equal(await uploaded.text(), "hello");
    const headers = capturedInit?.headers;
    assert.ok(headers instanceof Headers);
    assert.equal(headers.get("X-CSRF-Token"), "csrf-token");
  } finally {
    if (previousFetch === undefined) delete globals.fetch;
    else globals.fetch = previousFetch;
    if (previousDocument === undefined) delete globals.document;
    else globals.document = previousDocument;
  }
});
