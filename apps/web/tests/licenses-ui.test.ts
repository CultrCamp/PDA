import assert from "node:assert/strict";
import fs from "node:fs";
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

async function load(modulePath: string) {
  return vite.ssrLoadModule(modulePath);
}

function resolveSourceModule(base: string): string {
  for (const extension of ["", ".ts", ".tsx"]) {
    const file = path.resolve(import.meta.dirname, "..", "src", `${base}${extension}`);
    if (fs.existsSync(file)) return `/src/${base}${extension}`;
  }
  throw new Error(`Unable to locate source module: ${base}`);
}

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function firstMeaningfulLine(text: string): string {
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (trimmed.length >= 8) return trimmed.slice(0, 40);
  }
  return text.trim().slice(0, 40);
}

const { LicensesPage } = await load("/src/LicensesPage.tsx");
const manifest = await load(resolveSourceModule("licenses/manifest"));
const texts = await load(resolveSourceModule("licenses/texts"));

const MANIFEST = manifest.LICENSE_MANIFEST;
const TEXTS = texts.LICENSE_TEXTS as Readonly<Record<string, string>>;

test("LicensesPage renders the static license notice for login and settings entry points", () => {
  for (const backHref of ["/login", "/settings"] as const) {
    const markup = renderToStaticMarkup(
      React.createElement(LicensesPage, { backHref }),
    );
    assert.match(markup, /^<main class="licenses-page">/);
    assert.match(markup, /<header class="licenses-top-bar">/);
    assert.ok(markup.includes(`href="${backHref}"`), `back link must target ${backHref}`);
    assert.match(
      markup,
      /<a href="\/(?:login|settings)" class="mobile-back-link"><span aria-hidden="true">‹<\/span><span>돌아가기<\/span><\/a>/,
    );
    assert.match(markup, /<h1>라이선스 · 출처 고지<\/h1>/);
    assert.match(
      markup,
      /<span class="ui-badge ui-badge-info">인증 불필요 · 정적 페이지<\/span>/,
    );
    assert.ok(
      markup.includes(
        `매니페스트 v${escapeHtml(String(MANIFEST.schemaVersion))} · 기준일 ${escapeHtml(MANIFEST.updatedAt)}`,
      ),
      "manifest version and reference date must render",
    );
    assert.ok(markup.includes("프로젝트와 제3자 구성요소의 라이선스 고지입니다."));
    assert.match(
      markup,
      /<label class="sr-only" for="licenses-search">이름 · 라이선스 검색<\/label>/,
    );
    assert.match(markup, /<input[^>]*id="licenses-search"[^>]*type="search"[^>]*>/);
    assert.ok(markup.includes('placeholder="이름 · 라이선스 검색..."'));
    assert.match(markup, /role="group" aria-label="분류 필터"/);
    assert.match(markup, /aria-pressed="true">전체<\/button>/);
  }
});

test("LicensesPage renders every manifest category, entry and local license text", () => {
  const markup = renderToStaticMarkup(
    React.createElement(LicensesPage, { backHref: "/login" }),
  );
  const categories = manifest.LICENSE_CATEGORY_ORDER.filter((category: string) =>
    MANIFEST.entries.some((entry: { category: string }) => entry.category === category),
  );
  assert.ok(categories.length > 0, "manifest must contain at least one category");

  for (const category of categories) {
    const label = escapeHtml(manifest.LICENSE_CATEGORY_LABELS[category]);
    assert.ok(markup.includes(`id="licenses-category-${category}"`), `section ${category}`);
    assert.ok(markup.includes(`>${label}</h2>`), `heading ${label}`);
    assert.ok(markup.includes(`aria-pressed="false">${label}</button>`), `filter ${label}`);
  }

  for (const entry of MANIFEST.entries) {
    assert.ok(markup.includes(escapeHtml(entry.name)), `entry ${entry.id} name must render`);
    assert.ok(
      markup.includes(escapeHtml(entry.license)),
      `entry ${entry.id} license must render`,
    );
    assert.ok(
      markup.includes(`id="license-text-${entry.id}"`),
      `entry ${entry.id} text panel must exist`,
    );
    assert.ok(
      markup.includes(`aria-controls="license-text-${entry.id}"`),
      `entry ${entry.id} toggle must control its panel`,
    );
  }
  assert.ok(markup.includes('aria-expanded="false"'), "license panels start collapsed");
  assert.ok(markup.includes("라이선스 전문 보기"));
  assert.ok(markup.includes("로컬 라이선스 원문 · 원문 무수정"));

  const textIds = new Set<string>(MANIFEST.entries.map((entry: { licenseTextId: string }) => entry.licenseTextId));
  for (const textId of textIds) {
    const text = TEXTS[textId];
    assert.ok(typeof text === "string" && text.trim().length > 0, `text ${textId} must exist`);
    const snippet = firstMeaningfulLine(text);
    assert.ok(
      markup.includes(escapeHtml(snippet)),
      `local license text ${textId} must render as text`,
    );
  }

  if (MANIFEST.excluded.length > 0) {
    assert.ok(markup.includes("<summary>제외 항목</summary>"));
    for (const item of MANIFEST.excluded) {
      assert.ok(markup.includes(escapeHtml(item.name)), `excluded ${item.id} name`);
      assert.ok(markup.includes(escapeHtml(item.reason)), `excluded ${item.id} reason`);
    }
  }
});

test("LicensesPage renders only safe https source links", () => {
  const markup = renderToStaticMarkup(
    React.createElement(LicensesPage, { backHref: "/login" }),
  );
  const anchors = markup.match(/<a\b[^>]*>/g) ?? [];
  assert.ok(anchors.length >= 1, "page must render links");

  const external = anchors.filter(
    (anchor) => !anchor.includes('href="/login"') && !anchor.includes('href="/settings"'),
  );
  for (const anchor of external) {
    const hrefMatch = /href="([^"]*)"/.exec(anchor);
    assert.ok(hrefMatch, `anchor must have an href: ${anchor}`);
    const href = hrefMatch[1].replaceAll("&amp;", "&");
    assert.ok(href.startsWith("https://"), `external link must use https: ${href}`);
    assert.ok(anchor.includes('target="_blank"'), `external link must open a new tab: ${anchor}`);
    assert.ok(
      anchor.includes('rel="noopener noreferrer"'),
      `external link must set rel="noopener noreferrer": ${anchor}`,
    );
  }

  for (const entry of MANIFEST.entries) {
    if (!entry.sourceUrl) continue;
    assert.ok(entry.sourceUrl.startsWith("https://"), `manifest ${entry.id} source URL must be https`);
    assert.ok(
      markup.includes(`href="${escapeHtml(entry.sourceUrl)}"`),
      `entry ${entry.id} source link must render`,
    );
  }
});

test("LicensesPage source renders text without HTML injection or runtime network clients", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/LicensesPage.tsx"),
    "utf8",
  );
  for (const forbidden of [
    "dangerouslySetInnerHTML",
    "innerHTML",
    "fetch(",
    "XMLHttpRequest",
    "WebSocket",
    "EventSource",
    "sendBeacon",
  ]) {
    assert.ok(!source.includes(forbidden), `LicensesPage.tsx must not use ${forbidden}`);
  }
  assert.match(source, /validateLicenseManifest\(\s*LICENSE_MANIFEST,\s*LICENSE_TEXTS\s*\)/);
  assert.ok(source.includes("라이선스 고지를 표시할 수 없습니다."));
  assert.ok(source.includes('role="alert"'));
  assert.ok(source.includes("LICENSE_TEXTS[entry.licenseTextId]"));
});

test("licenses styles use semantic tokens, responsive grids and reduced motion", () => {
  const css = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/style.css"),
    "utf8",
  );
  const start = css.indexOf(".licenses-page {");
  const end = css.indexOf("/* ---------- History ---------- */");
  assert.ok(start >= 0 && end > start, "licenses style section must exist");
  const section = css.slice(start, end);

  assert.match(
    section,
    /\.licenses-grid\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/,
    "desktop licenses grid must use 2 columns",
  );
  assert.match(
    section,
    /@media\s*\(max-width:\s*767\.98px\)\s*\{[\s\S]*?\.licenses-grid\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/,
    "mobile licenses grid must stack to 1 column",
  );
  assert.match(section, /@media\s*\(prefers-reduced-motion:\s*reduce\)/, "reduced motion rule");
  assert.ok(
    !/#[0-9a-fA-F]{3,8}\b/.test(section),
    "licenses styles must not hardcode hex colors",
  );
  assert.ok(section.includes("var(--color-focus)"), "focus ring must use --color-focus");
  for (const selector of [
    ".licenses-top-bar .mobile-back-link",
    ".licenses-search",
    ".licenses-filter",
    ".licenses-toggle",
    ".licenses-excluded > summary",
  ]) {
    assert.ok(section.includes(selector), `missing licenses selector ${selector}`);
  }
  const touchTargets = section.match(/min-height:\s*44px/g) ?? [];
  assert.ok(touchTargets.length >= 5, "44px touch targets must cover all interactive controls");
});
