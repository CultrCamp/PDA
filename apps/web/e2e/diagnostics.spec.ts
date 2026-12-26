import { readFileSync } from "node:fs";
import { expect, test as base } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import {
  registerOwnerAndProvider,
  startHarnessServer,
  stopHarnessServer,
} from "./harness";
import type { Harness } from "./harness";

const LLM_MODEL = "synthetic-chat";

const test = base.extend<Record<string, never>, { harness: Harness }>({
  harness: [
    async ({ browser }, use) => {
      const { child, meta } = await startHarnessServer();
      let context: BrowserContext | undefined;
      try {
        context = await browser.newContext({
          ignoreHTTPSErrors: true,
          viewport: { width: 1280, height: 860 },
          acceptDownloads: true,
        });
        const providerId = await registerOwnerAndProvider(context, meta, {
          providerKey: "diagnostics-e2e",
          capabilities: ["llm"],
          capabilityModels: { llm: LLM_MODEL },
        });
        await use({
          origin: meta.origin,
          providerEndpoint: meta.providerEndpoint,
          providerId,
          workdir: meta.workdir,
          context,
          controlUrl: meta.controlUrl,
        });
      } finally {
        await context?.close().catch(() => {});
        stopHarnessServer(child, meta.workdir);
      }
    },
    { scope: "worker" },
  ],
});

async function openApp(harness: Harness): Promise<Page> {
  const page = await harness.context.newPage();
  await page.goto(`${harness.origin}/app`);
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 30_000 });
  await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
    timeout: 20_000,
  });
  return page;
}

async function sendAndAwaitReply(page: Page, text: string): Promise<void> {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
  await expect(page.getByRole("region", { name: "내 발화" })).toHaveText(text, {
    timeout: 15_000,
  });
  await expect(page.getByRole("region", { name: "에이전트 응답" })).toContainText(
    "확인 응답입니다.",
    { timeout: 20_000 },
  );
  await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final", {
    timeout: 20_000,
  });
}

type ExportComponent = {
  kind: string;
  chars: number;
  truncated: boolean;
  body: unknown;
};

type ExportStep = {
  id: string;
  turn_id: string;
  request_id: string;
  outcome: string;
  capture_status: string;
  missing_reason: string | null;
  truncated: boolean;
  truncation_reason: string | null;
  stored_bytes: number;
  settings: {
    core_prompt_version: number;
    model: string;
    character_name?: string | null;
  };
  components: ExportComponent[];
};

type ExportDocument = {
  format_version: number;
  exported_at: string;
  redacted: boolean;
  stream: {
    kind: string;
    stream_id: string;
    step_count: number;
    character?: { name: string | null } | null;
  };
  steps: ExportStep[];
};

function projectExport(document: ExportDocument): unknown {
  const projected = JSON.parse(JSON.stringify(document)) as ExportDocument;
  delete (projected as { exported_at?: string }).exported_at;
  delete (projected as { redacted?: boolean }).redacted;
  if (projected.stream.character) {
    delete (projected.stream.character as { name?: string | null }).name;
  }
  for (const step of projected.steps) {
    delete (step.settings as { character_name?: string | null }).character_name;
    for (const component of step.components) {
      delete (component as { body?: unknown }).body;
    }
  }
  return projected;
}

test("owner inspects captured conversation context and exports raw and redacted JSON", async ({
  harness,
}) => {
  const page = await openApp(harness);
  await page.evaluate(
    () =>
      new Promise<void>((resolve, reject) => {
        const timer = setTimeout(
          () => reject(new Error("service worker ready timed out")),
          15_000,
        );
        navigator.serviceWorker.ready.then(
          () => {
            clearTimeout(timer);
            resolve();
          },
          (error: unknown) => {
            clearTimeout(timer);
            reject(error);
          },
        );
      }),
  );
  await page.reload();
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 30_000 });
  await expect
    .poll(() => page.evaluate(() => navigator.serviceWorker.controller !== null), {
      timeout: 15_000,
    })
    .toBe(true);
  const userText = `합성 진단 메시지 ${crypto.randomUUID()}`;
  await sendAndAwaitReply(page, userText);

  await page.goto(`${harness.origin}/settings/diagnostics`);
  await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
  const streamList = page.locator(".diagnostics-stream-list");
  await expect(streamList).toBeVisible({ timeout: 15_000 });
  const streamButton = streamList.locator(".diagnostics-stream-item").first();
  await expect(streamButton).toContainText("1단계");
  await streamButton.click();

  const stepList = page.locator(".diagnostics-step-list");
  await expect(stepList).toBeVisible({ timeout: 15_000 });
  const stepButton = stepList.locator(".diagnostics-step-item").first();
  await expect(stepButton).toContainText("성공");
  await expect(stepButton).toContainText("구성 요소");
  await stepButton.click();

  await expect(page.getByRole("heading", { name: "구성 요소" })).toBeVisible();
  await expect(page.locator(".diagnostics-component-list")).toContainText(
    "핵심 프롬프트",
  );
  await expect(page.locator(".diagnostics-component-list")).toContainText("대화 이력");
  await expect(page.locator(".diagnostics-component-list")).toContainText(userText);
  await page.screenshot({
    path: "test-results/diagnostics-settings.png",
    fullPage: true,
  });
  await test.info().attach("diagnostics-settings", {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });

  const rawRadio = page.getByRole("radio", { name: "원본" });
  await expect(rawRadio).toBeChecked();

  const rawExportResponsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      url.pathname.endsWith("/export") && url.searchParams.get("redacted") === "false"
    );
  });
  const rawDownloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "JSON 내보내기" }).click();
  const rawExportResponse = await rawExportResponsePromise;
  expect(rawExportResponse.status()).toBe(200);
  expect(rawExportResponse.headers()["cache-control"]).toBe("no-store");
  const rawExportUrl = rawExportResponse.url();
  const rawDownload = await rawDownloadPromise;
  expect(rawDownload.suggestedFilename()).toMatch(
    /^context-conversation-[0-9a-f-]+-\d{8}-raw\.json$/,
  );
  const rawDownloadedPath = await rawDownload.path();
  expect(rawDownloadedPath).not.toBeNull();
  if (!rawDownloadedPath) throw new Error("download path is unavailable");
  const rawDocument = JSON.parse(
    readFileSync(rawDownloadedPath, "utf8"),
  ) as ExportDocument;
  expect(rawDocument.format_version).toBe(1);
  expect(rawDocument.redacted).toBe(false);
  expect(rawDocument.exported_at).toMatch(/Z$/);
  expect(rawDocument.stream.kind).toBe("conversation");
  expect(rawDocument.stream.step_count).toBe(1);
  expect(rawDocument.steps[0].outcome).toBe("succeeded");
  expect(rawDocument.steps[0].settings.core_prompt_version).toBe(1);
  expect(rawDocument.steps[0].settings.model).toBe(LLM_MODEL);
  expect(
    rawDocument.steps[0].components.some(
      (component) =>
        component.kind === "conversation_history" && component.body === userText,
    ),
  ).toBe(true);

  const exportPathMatch =
    /^\/api\/v1\/diagnostics\/context\/streams\/conversation\/([^/]+)\/export$/.exec(
      new URL(rawExportUrl).pathname,
    );
  expect(exportPathMatch).not.toBeNull();
  const streamId = exportPathMatch?.[1] ?? "";
  expect(streamId).toBe(rawDocument.stream.stream_id);
  const stepId = rawDocument.steps[0].id;
  expect(stepId).toMatch(
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
  );

  const redactedRadio = page.getByRole("radio", { name: "본문 가림" });
  await redactedRadio.focus();
  await page.keyboard.press("Space");
  await expect(redactedRadio).toBeChecked();

  await page.screenshot({
    path: "test-results/diagnostics-settings-redacted.png",
    fullPage: true,
  });
  await test.info().attach("diagnostics-redacted-export", {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });

  const redactedExportResponsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      url.pathname.endsWith("/export") && url.searchParams.get("redacted") === "true"
    );
  });
  const redactedDownloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "JSON 내보내기" }).click();
  const redactedExportResponse = await redactedExportResponsePromise;
  expect(redactedExportResponse.status()).toBe(200);
  expect(redactedExportResponse.headers()["cache-control"]).toBe("no-store");
  const redactedDownload = await redactedDownloadPromise;
  const redactedFilename = redactedDownload.suggestedFilename();
  expect(redactedFilename).toMatch(
    /^context-conversation-[0-9a-f-]+-\d{8}-redacted\.json$/,
  );
  expect(redactedFilename).not.toContain(userText);
  const redactedDownloadedPath = await redactedDownload.path();
  expect(redactedDownloadedPath).not.toBeNull();
  if (!redactedDownloadedPath) throw new Error("download path is unavailable");
  const redactedText = readFileSync(redactedDownloadedPath, "utf8");
  expect(redactedText).not.toContain(userText);
  const redactedDocument = JSON.parse(redactedText) as ExportDocument;
  expect(redactedDocument.format_version).toBe(1);
  expect(redactedDocument.redacted).toBe(true);
  expect(redactedDocument.exported_at).toMatch(/Z$/);
  expect(redactedDocument.stream.kind).toBe("conversation");
  expect(redactedDocument.stream.step_count).toBe(1);
  expect(redactedDocument.stream.character?.name ?? null).toBeNull();
  for (const step of redactedDocument.steps) {
    expect(step.settings.character_name).toBeNull();
    for (const component of step.components) {
      if (component.body === null) continue;
      const body = component.body as Record<string, unknown>;
      expect(Object.keys(body).sort()).toEqual(["length", "sha256"]);
      expect(body.length).toBeLessThanOrEqual(component.chars);
      if (!component.truncated) {
        expect(body.length).toBe(component.chars);
      }
      expect(body.sha256).toMatch(/^[0-9a-f]{64}$/);
    }
  }
  expect(projectExport(redactedDocument)).toEqual(projectExport(rawDocument));

  const apiRequests = [
    {
      url: "/api/v1/diagnostics/context/streams?kind=conversation",
      expectedStatus: 200,
    },
    {
      url: `/api/v1/diagnostics/context/streams/conversation/${streamId}/steps`,
      expectedStatus: 200,
    },
    {
      url: `/api/v1/diagnostics/context/streams/conversation/${streamId}/steps?include_bodies=true`,
      expectedStatus: 200,
    },
    {
      url: `/api/v1/diagnostics/context/streams/conversation/${streamId}/steps/${stepId}`,
      expectedStatus: 200,
    },
    {
      url: "/api/v1/diagnostics/context/streams/conversation/00000000-0000-4000-8000-000000000000/export",
      expectedStatus: 404,
    },
    {
      url: `/api/v1/diagnostics/context/streams/bogus/${streamId}/export`,
      expectedStatus: 422,
    },
  ];
  const apiResults = await page.evaluate(async (requests) => {
    const results: Array<{
      url: string;
      status: number;
      cacheControl: string | null;
    }> = [];
    for (const request of requests) {
      const response = await fetch(request.url);
      await response.arrayBuffer();
      results.push({
        url: request.url,
        status: response.status,
        cacheControl: response.headers.get("cache-control"),
      });
    }
    return results;
  }, apiRequests);
  expect(apiResults).toHaveLength(apiRequests.length);
  for (let index = 0; index < apiRequests.length; index += 1) {
    const expected = apiRequests[index];
    const actual = apiResults[index];
    expect(actual.url, expected.url).toBe(expected.url);
    expect(actual.status, expected.url).toBe(expected.expectedStatus);
    expect(actual.cacheControl, expected.url).toBe("no-store");
  }

  const cacheState = await page.evaluate(async () => {
    const names = await caches.keys();
    const urls: string[] = [];
    for (const name of names) {
      const cache = await caches.open(name);
      const requests = await cache.keys();
      for (const request of requests) {
        urls.push(request.url);
      }
    }
    return { names, urls };
  });
  expect(cacheState.names.some((name) => name.startsWith("pda-shell-"))).toBe(true);
  const cachedPathnames = cacheState.urls.map((url) => new URL(url).pathname);
  expect(cachedPathnames.filter((pathname) => pathname.startsWith("/api/"))).toEqual([]);
  expect(cacheState.urls.filter((url) => url.includes("/diagnostics/context/"))).toEqual([]);

  try {
    await harness.context.setOffline(true);
    const offlineExport = await page.evaluate(async (url) => {
      try {
        const response = await fetch(url);
        await response.arrayBuffer();
        return { served: true, status: response.status };
      } catch {
        return { served: false };
      }
    }, rawExportUrl);
    expect(offlineExport.served).toBe(false);
  } finally {
    await harness.context.setOffline(false);
  }
});
