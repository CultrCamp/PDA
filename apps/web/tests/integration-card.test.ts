import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type WidgetSpecItem = {
  widget_id: string;
  mode: "template" | "guideline";
  template: string | null;
  guideline: string | null;
  params_schema: Record<string, unknown>;
  version: number;
  template_hash: string;
  enabled: boolean;
};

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

const cardModule = await vite.ssrLoadModule("/src/IntegrationCard.tsx");
const { IntegrationWidgetList } = cardModule as {
  IntegrationWidgetList: React.ComponentType<{
    widgets: readonly WidgetSpecItem[];
  }>;
};

test("IntegrationWidgetList keeps mode, version and disabled badges without placement", () => {
  const widgets: WidgetSpecItem[] = [
    {
      widget_id: "clock.time",
      mode: "template",
      template: "<p>{{ local }}</p>",
      guideline: null,
      params_schema: {},
      version: 2,
      template_hash: "a".repeat(64),
      enabled: true,
    },
    {
      widget_id: "legacy-card",
      mode: "guideline",
      template: null,
      guideline: "show a table",
      params_schema: {},
      version: 1,
      template_hash: "b".repeat(64),
      enabled: false,
    },
  ];
  const legacyPayloads = widgets.map((widget, index) => ({
    ...widget,
    ...(index === 0 ? { placement: "screen" } : { placement: "inline" }),
  })) as WidgetSpecItem[];

  const html = renderToStaticMarkup(
    React.createElement(IntegrationWidgetList, { widgets: legacyPayloads }),
  );

  assert.match(html, /clock\.time/);
  assert.match(html, /<span class="badge">템플릿<\/span>/);
  assert.match(html, /<span class="badge">v2<\/span>/);
  assert.match(html, /<span class="badge">가이드라인<\/span>/);
  assert.match(html, /<span class="badge">v1<\/span>/);
  assert.match(html, /<span class="badge">비활성<\/span>/);
  assert.doesNotMatch(html, /화면/);
  assert.doesNotMatch(html, /인라인/);
});
