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
