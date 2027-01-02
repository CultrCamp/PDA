import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, afterEach } from "node:test";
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

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const INTL_LOCALES: Record<SupportedLocale, string> = {
  ko: "ko-KR",
  ja: "ja-JP",
  "zh-CN": "zh-CN",
  "zh-TW": "zh-TW",
  en: "en-US",
};
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const catalogModules = await Promise.all([
  vite.ssrLoadModule("/src/i18n/catalogs/ko.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/ja.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-CN.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-TW.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/en.ts"),
]);
const memoryKnowledgeCatalogModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/memoryKnowledge.ts",
);
const memoryViewModule = await vite.ssrLoadModule("/src/MemoryView.tsx");
const knowledgeViewModule = await vite.ssrLoadModule("/src/KnowledgeView.tsx");
const knowledgeModule = await vite.ssrLoadModule("/src/knowledge.ts");
const timezoneContextModule = await vite.ssrLoadModule(
  "/src/ServerTimezoneContext.tsx",
);
const chatModule = await vite.ssrLoadModule("/src/chat.ts");

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const fullCatalogs: Record<SupportedLocale, Record<string, string>> = {
  ko: (catalogModules[0] as { ko: Record<string, string> }).ko,
  ja: (catalogModules[1] as { ja: Record<string, string> }).ja,
  "zh-CN": (catalogModules[2] as { zhCN: Record<string, string> }).zhCN,
  "zh-TW": (catalogModules[3] as { zhTW: Record<string, string> }).zhTW,
  en: (catalogModules[4] as { en: Record<string, string> }).en,
};

const { memoryKnowledgeCatalogs } = memoryKnowledgeCatalogModule as {
  memoryKnowledgeCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const { MemoryView, MemoryPanel } = memoryViewModule as {
  MemoryView: React.ComponentType<Record<string, unknown>>;
  MemoryPanel: React.ComponentType<{ scope?: Record<string, unknown> }>;
};

const { KnowledgeView, SearchCard, knowledgeFailure } = knowledgeViewModule as {
  KnowledgeView: React.ComponentType<{ activeCharacterId: string | null }>;
  SearchCard: React.ComponentType<{
    hit: Record<string, unknown>;
    targets: Record<string, unknown>[];
    onOpen: () => void;
    disabled: boolean;
    timeZone: string | null;
  }>;
  knowledgeFailure: (
    error: unknown,
    fallback: string,
    t: (key: string, params?: Record<string, string | number>) => string,
  ) => { state: "error" | "permission_denied"; message: string };
};

const { areaLabels, scopeLabels, formatIndexBannerState, formatProvenanceMeta } =
  knowledgeModule as {
    areaLabels: Record<string, string>;
    scopeLabels: Record<string, string>;
    formatIndexBannerState: (
      status: {
        space_id: string | null;
        indexed_chunks: number;
        total_chunks: number;
        pending_chunks: number;
      },
      state?: string,
    ) => { tone: string; label: string };
    formatProvenanceMeta: (hit: { provenance: Record<string, unknown> }) => {
      source: string;
      timestamp: string;
      timestampLabel: string;
      confidence: string;
    };
  };

const { ChatRequestError } = chatModule as {
  ChatRequestError: new (
    status: number,
    message: string,
    code?: string,
    reason?: string | null,
  ) => Error & { status: number; code: string; message: string };
};

const { ServerTimezoneProvider } = timezoneContextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    initialState?: {
      status: string;
      timezone: string | null;
      version: number | null;
      error: string | null;
    };
    children: React.ReactNode;
  }>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertNoHangul(value: string, label: string): void {
  const match = HANGUL.exec(value);
  assert.equal(
    match,
    null,
    `${label} must not contain Korean: ${
      match ? value.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function assertRendered(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 1200)}`,
  );
}

function assertKey(
  markup: string,
  key: string,
  label: string,
  params?: Record<string, string | number>,
): void {
  assertRendered(markup, translate(key, params), `${label} ${key}`);
}

function withTimezone(element: React.ReactNode): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: {
          status: "ready",
          timezone: "Asia/Seoul",
          version: 1,
          error: null,
        },
      },
      element,
    ),
  );
}

function renderMemoryView(): string {
  return withTimezone(React.createElement(MemoryView));
}

function renderMemoryPanel(scope?: Record<string, unknown>): string {
  return withTimezone(
    React.createElement(MemoryPanel, scope ? { scope } : {}),
  );
}

function renderKnowledgeView(activeCharacterId: string | null): string {
  return withTimezone(
    React.createElement(KnowledgeView, { activeCharacterId }),
  );
}

const TARGETS = [
  {
    id: "target-1",
    kind: "host",
    name: "alpha",
    description: "",
    owner_id: "owner-1",
    created_at: "2026-12-01T00:00:00Z",
  },
  {
    id: "target-2",
    kind: "host",
    name: "beta",
    description: "",
    owner_id: "owner-1",
    created_at: "2026-12-01T00:00:00Z",
  },
];

function makeHit(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const expiresAt = new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString();
  return {
    document_id: "doc-1",
    chunk_id: "chunk-1",
    title: "Quarterly report",
    text: "Plain body text",
    area: "infrastructure",
    scope_kind: "owner_shared",
    character_id: null,
    token_estimate: 10,
    source_ids: [],
    provenance: {
      source_kind: "document",
      citation: "ops log",
      source_time: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-02T00:00:00Z",
      expires_at: expiresAt,
      confidence: 0.8,
      source_ids: [],
    },
    conflicts: [
      {
        id: "conflict-1",
        kind: "contradicts",
        resolution_state: "open",
        note: "note text",
      },
    ],
    targets: [
      {
        target: {
          id: "target-1",
          kind: "host",
          name: "alpha",
          description: "",
          owner_id: "owner-1",
          created_at: "2026-12-01T00:00:00Z",
        },
        depends_on: [
          {
            id: "edge-1",
            owner_id: "owner-1",
            from_target_id: "target-1",
            to_target_id: "target-2",
            kind: "depends_on",
            created_at: "2026-12-01T00:00:00Z",
          },
        ],
        depended_by: [],
      },
    ],
    index_lag: null,
    fts_rank: 1,
    vector_rank: 2,
    rrf_score: 0.1234,
    score: 0.5,
    ...overrides,
  };
}

function renderSearchCard(
  hit: Record<string, unknown>,
  targets: Record<string, unknown>[] = TARGETS,
): string {
  return renderToStaticMarkup(
    React.createElement(SearchCard, {
      hit,
      targets,
      onOpen: () => {},
      disabled: false,
      timeZone: "Asia/Seoul",
    }),
  );
}

test("memory and knowledge catalogs share keys and placeholders and contain no Hangul outside ko", () => {
  const baseKeys = Object.keys(memoryKnowledgeCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(
      key.startsWith("memory.") || key.startsWith("knowledge."),
      `key must be namespaced: ${key}`,
    );
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)]
      .map((match) => match[1])
      .sort();
  for (const locale of LOCALES) {
    const catalog = memoryKnowledgeCatalogs[locale];
    assert.deepEqual(Object.keys(catalog).sort(), baseKeys, `${locale} keys`);
    for (const key of baseKeys) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale}.${key} type`);
      assert.ok(value.trim().length > 0, `${locale}.${key} must not be empty`);
      assert.equal(value, value.trim(), `${locale}.${key} must be trimmed`);
      if (locale !== "ko") {
        assertNoHangul(value, `${locale}.${key}`);
      }
      assert.deepEqual(
        placeholderSets(value),
        placeholderSets(memoryKnowledgeCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("memory and knowledge domain keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(memoryKnowledgeCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = memoryKnowledgeCatalogs[locale][key];
      assert.equal(fullCatalogs[locale][key], expected, `${locale} full catalog ${key}`);
      assert.equal(translate(key), expected, `${locale} t(${key})`);
      if (locale !== "ko") {
        assertNoHangul(translate(key), `${locale} t(${key})`);
      }
    }
  }
});

test("knowledge label helpers localize at call time in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    for (const area of ["personal", "knowledge", "infrastructure", "external", "self"]) {
      const expected = translate(`knowledge.area.${area}`);
      assert.equal(areaLabels[area], expected, label(`areaLabels.${area}`));
      if (locale !== "ko") assertNoHangul(areaLabels[area], label(`areaLabels.${area}`));
    }
    for (const scope of ["owner_shared", "character"]) {
      const expected = translate(`knowledge.scope.${scope}`);
      assert.equal(scopeLabels[scope], expected, label(`scopeLabels.${scope}`));
      if (locale !== "ko") assertNoHangul(scopeLabels[scope], label(`scopeLabels.${scope}`));
    }

    const status = { space_id: "active", indexed_chunks: 2, total_chunks: 2, pending_chunks: 0 };
    const cases: Array<[
      { space_id: string | null; indexed_chunks: number; total_chunks: number; pending_chunks: number },
      string | undefined,
      string,
    ]> = [
      [status, "building", "knowledge.index.building"],
      [status, "failed", "knowledge.index.failed"],
      [{ ...status, space_id: null }, undefined, "knowledge.index.noActiveSpace"],
      [{ ...status, pending_chunks: 1 }, undefined, "knowledge.index.lagging"],
      [status, undefined, "knowledge.index.ok"],
    ];
    for (const [state, spaceState, key] of cases) {
      const banner = formatIndexBannerState(state, spaceState);
      assert.equal(banner.label, translate(key), label(key));
      if (locale !== "ko") assertNoHangul(banner.label, label(key));
    }
  }
});

test("provenance metadata localizes labels and keeps citations verbatim", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const provenance = {
      source_kind: "document",
      citation: "ops log",
      source_time: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-02T00:00:00Z",
      expires_at: null,
      confidence: 0.8,
      source_ids: [],
    };
    const meta = formatProvenanceMeta({ provenance });
    assert.equal(
      meta.source,
      `${translate("knowledge.source.document")} · ops log`,
      label("source"),
    );
    assert.equal(
      meta.timestampLabel,
      translate("knowledge.provenance.sourceTime"),
      label("timestampLabel"),
    );
    const expectedPercent = new Intl.NumberFormat(INTL_LOCALES[locale], {
      style: "percent",
    }).format(0.8);
    assert.equal(
      meta.confidence,
      translate("knowledge.provenance.confidence", { value: expectedPercent }),
      label("confidence"),
    );
    if (locale !== "ko") {
      assertNoHangul(meta.source, label("source"));
      assertNoHangul(meta.timestampLabel, label("timestampLabel"));
      assertNoHangul(meta.confidence, label("confidence"));
    }

    const updated = formatProvenanceMeta({
      provenance: { ...provenance, source_time: null },
    });
    assert.equal(
      updated.timestampLabel,
      translate("knowledge.provenance.updatedTime"),
      label("updated timestampLabel"),
    );
    if (locale !== "ko") {
      assertNoHangul(updated.timestampLabel, label("updated timestampLabel"));
    }

    const koreanCitation = formatProvenanceMeta({
      provenance: { ...provenance, citation: "운영 기록" },
    });
    assert.ok(koreanCitation.source.includes("운영 기록"), label("citation verbatim"));
  }
});

test("MemoryView and MemoryPanel render localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const view = renderMemoryView();
    for (const key of [
      "memory.view.title",
      "memory.view.searchAria",
      "memory.view.loadingCharacter",
      "memory.retention.title",
      "memory.retention.description",
      "memory.retention.aria",
      "memory.ephemeral.title",
      "memory.ephemeral.description",
      "memory.ephemeral.aria",
      "memory.ephemeral.inactive",
    ]) {
      assertKey(view, key, label("MemoryView"));
    }
    if (locale === "ko") {
      assert.ok(view.includes("기억"));
    } else {
      assertNoHangul(view, label("MemoryView"));
    }

    const panel = renderMemoryPanel();
    for (const key of [
      "memory.scope.allHeading",
      "memory.scope.allDescription",
      "memory.search.label",
      "memory.filter.layer",
      "memory.filter.type",
      "memory.filter.area",
      "memory.filter.all",
      "memory.search.submit",
      "memory.export.button",
      "memory.list.empty",
    ]) {
      assertKey(panel, key, label("MemoryPanel"));
    }
    for (const key of [
      "memory.layer.core",
      "memory.layer.working",
      "memory.layer.recent",
      "memory.layer.long_term",
      "memory.layer.archive",
      "memory.type.short_term",
      "memory.type.episodic",
      "memory.type.semantic",
      "memory.type.procedural",
      "memory.type.relational",
      "memory.type.self",
      "memory.area.personal",
      "memory.area.knowledge",
      "memory.area.infrastructure",
      "memory.area.external",
      "memory.area.self",
    ]) {
      assertKey(panel, key, label("MemoryPanel options"));
    }
    if (locale === "ko") {
      assert.ok(panel.includes("조건에 맞는 기억이 없습니다."));
    } else {
      assertNoHangul(panel, label("MemoryPanel"));
    }

    const shared = renderMemoryPanel({ kind: "shared" });
    assertKey(shared, "memory.scope.sharedHeading", label("MemoryPanel shared"));
    assertKey(shared, "memory.scope.sharedDescription", label("MemoryPanel shared"));
    if (locale !== "ko") assertNoHangul(shared, label("MemoryPanel shared"));

    const character = renderMemoryPanel({
      kind: "character",
      characterId: "char-1",
      characterName: "Aoi",
    });
    assertKey(character, "memory.scope.characterHeadingWithName", label("MemoryPanel character"), {
      name: "Aoi",
    });
    assertKey(character, "memory.scope.characterDescription", label("MemoryPanel character"));
    if (locale !== "ko") assertNoHangul(character, label("MemoryPanel character"));
  }
});

test("KnowledgeView renders localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const view = renderKnowledgeView("char-1");
    for (const key of [
      "knowledge.index.sectionAria",
      "knowledge.index.title",
      "knowledge.index.loading",
      "knowledge.index.dimensionsLabel",
      "knowledge.index.reindex",
      "knowledge.search.sectionAria",
      "knowledge.search.title",
      "knowledge.search.queryLabel",
      "knowledge.search.scopeLabel",
      "knowledge.search.scope.activeContext",
      "knowledge.search.scope.sharedOnly",
      "knowledge.search.scope.characterOnly",
      "knowledge.search.submit",
      "knowledge.search.areasLegend",
      "knowledge.documents.sectionAria",
      "knowledge.documents.title",
      "knowledge.documents.loading",
      "knowledge.documents.titleLabel",
      "knowledge.documents.areaLabel",
      "knowledge.documents.scopeLabel",
      "knowledge.documents.bodyLabel",
      "knowledge.documents.citationLabel",
      "knowledge.documents.create",
      "knowledge.documents.targetFormAria",
      "knowledge.documents.targetNameLabel",
      "knowledge.documents.targetKindLabel",
      "knowledge.documents.registerTarget",
    ]) {
      assertKey(view, key, label("KnowledgeView"));
    }
    assertKey(view, "knowledge.search.tokenBudget", label("KnowledgeView"), {
      used: 0,
      budget: 2400,
    });
    for (const area of ["personal", "knowledge", "infrastructure", "external", "self"]) {
      assertKey(view, `knowledge.area.${area}`, label("KnowledgeView area"));
    }
    for (const scope of ["owner_shared", "character"]) {
      assertKey(view, `knowledge.scope.${scope}`, label("KnowledgeView scope"));
    }
    for (const kind of ["host", "service", "container", "database", "network", "endpoint"]) {
      assertKey(view, `knowledge.targetKind.${kind}`, label("KnowledgeView targetKind"));
    }
    if (locale === "ko") {
      assert.ok(view.includes("지식 색인"));
      assert.ok(view.includes("문서 관리"));
    } else {
      assertNoHangul(view, label("KnowledgeView"));
    }

    const noCharacter = renderKnowledgeView(null);
    assertKey(noCharacter, "knowledge.search.scope.characterOnly", label("KnowledgeView no character"));
    if (locale !== "ko") assertNoHangul(noCharacter, label("KnowledgeView no character"));
  }
});

test("SearchCard localizes hit metadata and keeps user content verbatim", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const markup = renderSearchCard(makeHit());
    assertKey(markup, "knowledge.area.infrastructure", label("hit area"));
    assertKey(markup, "knowledge.scope.owner_shared", label("hit scope"));
    assertKey(markup, "knowledge.source.document", label("hit source"));
    assertKey(markup, "knowledge.provenance.sourceTime", label("hit sourceTime"));
    const confidenceValue = new Intl.NumberFormat(INTL_LOCALES[locale], {
      style: "percent",
    }).format(0.8);
    assertKey(markup, "knowledge.provenance.confidence", label("hit confidence"), {
      value: confidenceValue,
    });
    assertKey(markup, "knowledge.hit.expiringSoon", label("hit expiringSoon"));
    assertKey(markup, "knowledge.hit.ranking", label("hit ranking"), {
      fts: 1,
      vector: 2,
      rrf: "0.1234",
    });
    assertKey(markup, "knowledge.hit.target", label("hit target"), { name: "alpha" });
    assertKey(markup, "knowledge.dependency.depends_on", label("hit dependency"));
    assertKey(markup, "knowledge.conflict.contradicts", label("hit conflict"));
    assertKey(markup, "knowledge.resolution.open", label("hit resolution"));
    assertKey(markup, "knowledge.hit.openDocument", label("hit open"));
    assertRendered(markup, "Quarterly report", label("hit title"));
    assertRendered(markup, "Plain body text", label("hit text"));
    assertRendered(markup, "ops log", label("hit citation"));
    assertRendered(markup, "note text", label("hit conflict note"));
    assertRendered(markup, "beta", label("dependency target"));
    if (locale !== "ko") assertNoHangul(markup, label("SearchCard"));

    const expired = renderSearchCard(
      makeHit({
        provenance: {
          source_kind: "external",
          citation: "ops log",
          source_time: null,
          updated_at: "2026-12-02T00:00:00Z",
          expires_at: "2020-01-01T00:00:00Z",
          confidence: 0.8,
          source_ids: [],
        },
        conflicts: [
          { id: "conflict-2", kind: "merges", resolution_state: "resolved", note: "" },
        ],
        targets: [],
      }),
    );
    assertKey(expired, "knowledge.hit.expired", label("hit expired"));
    assertKey(expired, "knowledge.provenance.updatedTime", label("hit updatedTime"));
    assertKey(expired, "knowledge.source.external", label("hit external source"));
    assertKey(expired, "knowledge.conflict.merges", label("hit merge conflict"));
    assertKey(expired, "knowledge.resolution.resolved", label("hit resolved"));
    if (locale !== "ko") assertNoHangul(expired, label("SearchCard expired"));

    const userContent = renderSearchCard(
      makeHit({
        title: "사용자 문서 제목",
        text: "사용자 본문 내용",
        provenance: {
          source_kind: "manual",
          citation: "사용자 인용",
          source_time: "2026-12-01T00:00:00Z",
          updated_at: "2026-12-02T00:00:00Z",
          expires_at: null,
          confidence: 0.8,
          source_ids: [],
        },
        conflicts: [
          { id: "conflict-3", kind: "related", resolution_state: "dismissed", note: "사용자 메모" },
        ],
        targets: [
          {
            target: {
              id: "target-3",
              kind: "service",
              name: "사용자 대상",
              description: "",
              owner_id: "owner-1",
              created_at: "2026-12-01T00:00:00Z",
            },
            depends_on: [],
            depended_by: [],
          },
        ],
      }),
    );
    for (const raw of [
      "사용자 문서 제목",
      "사용자 본문 내용",
      "사용자 인용",
      "사용자 메모",
      "사용자 대상",
    ]) {
      assertRendered(userContent, raw, label("user content verbatim"));
    }
  }
});

test("knowledgeFailure localizes permission errors and preserves server messages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const fallback = translate("knowledge.error.load");

    const denied = knowledgeFailure(
      new ChatRequestError(403, "server forbidden text", "forbidden"),
      fallback,
      translate,
    );
    assert.equal(denied.state, "permission_denied", label("denied state"));
    assert.equal(
      denied.message,
      translate("knowledge.error.permissionDenied"),
      label("denied message"),
    );
    if (locale !== "ko") assertNoHangul(denied.message, label("denied message"));

    const unauthorized = knowledgeFailure(
      new ChatRequestError(401, "server unauthorized text", "unauthorized"),
      fallback,
      translate,
    );
    assert.equal(unauthorized.state, "permission_denied", label("unauthorized state"));
    assert.equal(
      unauthorized.message,
      translate("knowledge.error.permissionDenied"),
      label("unauthorized message"),
    );

    const server = knowledgeFailure(
      new ChatRequestError(500, "server failure text", "internal_error"),
      fallback,
      translate,
    );
    assert.equal(server.state, "error", label("server state"));
    assert.equal(server.message, "server failure text", label("server message verbatim"));

    const requestError = knowledgeFailure(
      new ChatRequestError(500, "generic failure text", "request_error"),
      fallback,
      translate,
    );
    assert.equal(requestError.state, "error", label("request_error state"));
    assert.equal(requestError.message, fallback, label("request_error fallback"));

    const unknown = knowledgeFailure(new Error("boom"), fallback, translate);
    assert.equal(unknown.state, "error", label("unknown state"));
    assert.equal(unknown.message, fallback, label("unknown fallback"));
  }
});

test("memory and knowledge UI sources contain no hardcoded Korean and keep raw content interpolation", () => {
  const sources = new Map<string, string>();
  for (const file of ["MemoryView.tsx", "KnowledgeView.tsx", "knowledge.ts"]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(source, file);
    sources.set(file, source);
  }

  const memory = sources.get("MemoryView.tsx")!;
  for (const raw of [
    "{item.content}",
    "{revision.content}",
    "{source.citation_label}",
    "{revision.reason || t(\"memory.history.noReason\")}",
  ]) {
    assert.ok(
      memory.includes(raw),
      `MemoryView.tsx must keep raw content interpolation: ${raw}`,
    );
  }

  const knowledge = sources.get("KnowledgeView.tsx")!;
  for (const raw of [
    "<h3>{hit.title}</h3>",
    "<p className=\"knowledge-snippet\">{hit.text}</p>",
    "{conflict.note && \" · \" + conflict.note}",
    "name: target.name",
    "value={draft.title}",
    "value={draft.body}",
    "value={draft.citation}",
    "value={targetName}",
  ]) {
    assert.ok(
      knowledge.includes(raw),
      `KnowledgeView.tsx must keep raw content interpolation: ${raw}`,
    );
  }
  for (const key of [
    "knowledge.documents.characterRequired",
    "knowledge.documents.targetsLabel",
    "knowledge.documents.saveChanges",
    "knowledge.documents.delete",
  ]) {
    assert.ok(
      knowledge.includes(`"${key}"`),
      `KnowledgeView.tsx must reference localized key: ${key}`,
    );
  }
});
