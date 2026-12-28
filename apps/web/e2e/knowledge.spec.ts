import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

async function api<T>(
  page: Page,
  path: string,
  method = "GET",
  body?: object,
  headers?: Record<string, string>,
): Promise<T> {
  return page.evaluate(async ({ path, method, body, headers }) => {
    const csrf = document.cookie.split("; ").find((part) => part.startsWith("__Host-pda-csrf="))?.split("=")[1] ?? "";
    const response = await fetch("/api/v1" + path, {
      method,
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, ...headers },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!response.ok) {
      const detail = await response.text().catch(() => "");
      throw new Error(method + " " + path + " returned " + response.status + " " + detail);
    }
    return response.json();
  }, { path, method, body, headers });
}

async function activateCharacter(page: Page, character: { id: string; version: number }): Promise<void> {
  const active = await api<{ active: { version: number; epoch: number } }>(page, "/characters/active");
  await api(
    page,
    "/characters/" + character.id + "/activate",
    "POST",
    {
      expected_version: active.active.version,
      expected_epoch: active.active.epoch,
      expected_bundle_version: character.version,
    },
    { "Idempotency-Key": crypto.randomUUID() },
  );
}

async function createCharacter(
  page: Page,
  name: string,
): Promise<{ id: string; version: number }> {
  return api(
    page,
    "/characters",
    "POST",
    {
      name,
      model_id: "synthetic-chat",
      rig_path: "/models/iruka/rig.json",
      tone: "concise and kind",
    },
    { "Idempotency-Key": crypto.randomUUID() },
  );
}

test("register, search, edit and delete infrastructure knowledge", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta);
    const title = "한글 백업 운영 기록 " + crypto.randomUUID();
    await page.goto(`${meta.origin}/app/knowledge`);
    await expect(page.getByRole("region", { name: "색인 상태" })).toContainText("벡터 대기");
    const ids: string[] = [];
    const targetIds: string[] = [];
    try {
      const targetResponse = page.waitForResponse((response) =>
        response.url().endsWith("/knowledge/targets") && response.request().method() === "POST");
      await page.getByLabel("대상 이름").fill("백업 서비스 " + title);
      await page.getByRole("button", { name: "대상 등록" }).click();
      const target = await targetResponse;
      expect(target.status()).toBe(201);
      const { id: targetId } = await target.json();
      targetIds.push(targetId);
      const dependency = await api<{ id: string }>(page, "/knowledge/targets", "POST", {
        kind: "host", name: "백업 호스트 " + title,
      });
      targetIds.push(dependency.id);
      await api(page, "/knowledge/targets/" + targetId + "/dependencies", "POST", { to_target_id: dependency.id });

      await page.getByLabel("문서 영역").selectOption("infrastructure");
      await expect(page.getByLabel("문서 범위")).toBeDisabled();
      await page
        .getByRole("listbox", { name: "인프라 대상", exact: true })
        .selectOption(targetId);
      await page.getByLabel("제목", { exact: true }).fill(title);
      await page.getByLabel("본문").fill("매일 한글 백업을 검증하고 복구 기록을 남긴다.");
      await page.getByLabel("인용").fill("운영 일지");
      const registration = page.waitForResponse((response) =>
        response.url().endsWith("/knowledge/documents") && response.request().method() === "POST");
      await page.getByRole("button", { name: "문서 등록" }).click();
      const created = await registration;
      expect(created.status()).toBe(201);
      const { document: { id } } = await created.json();
      ids.push(id);
      const other = await api<{ document: { id: string } }>(page, "/knowledge/documents", "POST", {
        title: "기존 기록 " + title, body: "복구 점검이 끝나지 않았다.",
      });
      ids.push(other.document.id);
      await api(page, "/knowledge/documents/" + id + "/conflicts", "POST", {
        to_document_id: other.document.id, kind: "contradicts", note: "복구 기록 확인 필요",
      });

      await page.getByLabel("검색어").fill(title);
      await page.getByRole("button", { name: "검색", exact: true }).click();
      const hit = page.getByRole("article").filter({ has: page.getByRole("heading", { name: title, exact: true }) });
      await expect(hit).toContainText("문서 · 운영 일지");
      await expect(hit.locator("time")).toHaveAttribute("datetime", /T/);
      await expect(hit).toContainText("충돌");
      await expect(hit).toContainText("백업 서비스");
      await expect(hit).toContainText("의존");
      await expect(hit).toContainText("RRF");
      await test.info().attach("knowledge-search", {
        body: await page.screenshot({ fullPage: true }),
        contentType: "image/png",
      });

      await hit.getByRole("button", { name: "문서 열기" }).click();
      await page.getByLabel("제목", { exact: true }).fill(title + " 수정");
      await page.getByRole("button", { name: "변경 저장" }).click();
      await expect(page.getByText("문서를 저장했습니다.")).toBeVisible();
      await page.getByRole("button", { name: "문서 삭제" }).click();
      await expect(page.getByText("문서를 삭제했습니다.")).toBeVisible();
      ids.shift();
    } finally {
      for (const id of ids) await api(page, "/knowledge/documents/" + id, "DELETE");
      for (const id of targetIds) await api(page, "/knowledge/targets/" + id, "DELETE");
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("active character switch removes the previous character's results", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta);
    let characters = await api<{ id: string; version: number }[]>(page, "/characters");
    if (characters.length === 0) {
      await createCharacter(page, "기본 캐릭터 " + crypto.randomUUID());
      characters = await api<{ id: string; version: number }[]>(page, "/characters");
    }
    const original = await api<{ id: string; version: number }>(page, "/characters/active");
    if (characters.every(({ id }) => id === original.id)) {
      await createCharacter(page, "보조 캐릭터 " + crypto.randomUUID());
      characters = await api<{ id: string; version: number }[]>(page, "/characters");
    }
    const alternate = characters.find(({ id }) => id !== original.id);
    test.skip(!alternate, "A second configured character is required for the switch scenario.");
    if (!alternate) return;
    await page.goto(`${meta.origin}/app/knowledge`);

    const title = "캐릭터 회고 " + crypto.randomUUID();
    const { document: { id } } = await api<{ document: { id: string } }>(page, "/knowledge/documents", "POST", {
      title, body: "캐릭터 전용 회고", area: "self", scope_kind: "character", character_id: original.id,
    });
    try {
      await page.getByLabel("검색어").fill(title);
      await page.getByRole("button", { name: "검색", exact: true }).click();
      await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
      const reloaded = page.waitForResponse((response) =>
        response.url().includes("/knowledge/documents?") && response.url().includes(alternate.id));
      await activateCharacter(page, alternate);
      expect((await reloaded).ok()).toBe(true);
      await expect(page.getByRole("heading", { name: title, exact: true })).toHaveCount(0);
      await page.getByLabel("검색어").fill(title);
      const search = page.getByRole("button", { name: "검색", exact: true });
      const response = page.waitForResponse((reply) => reply.url().endsWith("/knowledge/search"));
      await search.click();
      expect((await response).ok()).toBe(true);
      await expect(search).toBeEnabled();
      await expect(page.getByRole("heading", { name: title, exact: true })).toHaveCount(0);
    } finally {
      await activateCharacter(page, original);
      await api(page, "/knowledge/documents/" + id + "?character_id=" + original.id, "DELETE");
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
