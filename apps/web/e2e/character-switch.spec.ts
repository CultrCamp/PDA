import { expect, test as base } from "@playwright/test";
import type { Browser, BrowserContext, Page } from "@playwright/test";
import {
  registerOwnerAndProvider,
  startHarnessServer,
  stopHarnessServer,
} from "./harness";
import type { Harness } from "./harness";

const LLM_MODEL = "synthetic-chat";

type StorageState = Awaited<ReturnType<BrowserContext["storageState"]>>;

type CharacterSwitchHarness = Harness & {
  readonly storageState: StorageState;
};

type ActiveMeta = {
  character_id: string;
  bundle_version: number;
  generation_id: string;
  epoch: number;
  version: number;
};

type CharacterBundle = {
  id: string;
  name: string;
  version: number;
  persona_id: string;
  live2d: { character_id: string; model_id: string; rig_path: string };
  personality: { character_id: string; core_version: number; tone: string; system_prompt?: string };
  voice: { character_id: string; provider_id: string | null; voice: string | null; style: string | null };
};

type ActiveView = CharacterBundle & { active: ActiveMeta };

const test = base.extend<Record<string, never>, { harness: CharacterSwitchHarness }>({
  harness: [
    async ({ browser }, use) => {
      const { child, meta } = await startHarnessServer(
        "tests/character_switch_e2e_server.py",
        "character_switch_e2e",
      );
      let context: BrowserContext | undefined;
      try {
        context = await browser.newContext({
          ignoreHTTPSErrors: true,
          viewport: { width: 1280, height: 860 },
        });
        const providerId = await registerOwnerAndProvider(context, meta, {
          providerKey: "character-switch-e2e",
          capabilities: ["llm"],
          capabilityModels: { llm: LLM_MODEL },
        });
        const storageState = await context.storageState();
        await use({
          origin: meta.origin,
          providerEndpoint: meta.providerEndpoint,
          providerId,
          workdir: meta.workdir,
          context,
          storageState,
        });
      } finally {
        await context?.close().catch(() => {});
        stopHarnessServer(child, meta.workdir);
      }
    },
    { scope: "worker" },
  ],
});

async function csrfFor(harness: CharacterSwitchHarness): Promise<string> {
  const cookies = await harness.context.cookies(harness.origin);
  const token = cookies.find((cookie) => cookie.name === "__Host-pda-csrf")?.value;
  if (!token) throw new Error("CSRF cookie is missing from the authenticated context");
  return token;
}

async function createCharacter(
  harness: CharacterSwitchHarness,
  name: string,
  modelId: string,
): Promise<CharacterBundle> {
  const response = await harness.context.request.post(`${harness.origin}/api/v1/characters`, {
    headers: {
      Origin: harness.origin,
      "X-CSRF-Token": await csrfFor(harness),
      "Idempotency-Key": crypto.randomUUID(),
    },
    data: {
      name,
      model_id: modelId,
      tone: "concise and kind",
      system_prompt: "",
    },
  });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()) as CharacterBundle;
}

async function readActive(harness: CharacterSwitchHarness): Promise<ActiveView> {
  const response = await harness.context.request.get(`${harness.origin}/api/v1/characters/active`);
  expect(response.status(), await response.text()).toBe(200);
  return (await response.json()) as ActiveView;
}

async function activateViaApi(
  harness: CharacterSwitchHarness,
  target: CharacterBundle,
): Promise<ActiveView> {
  const active = await readActive(harness);
  const response = await harness.context.request.post(
    `${harness.origin}/api/v1/characters/${target.id}/activate`,
    {
      headers: {
        Origin: harness.origin,
        "X-CSRF-Token": await csrfFor(harness),
        "Idempotency-Key": crypto.randomUUID(),
      },
      data: {
        expected_version: active.active.version,
        expected_epoch: active.active.epoch,
        expected_bundle_version: target.version,
      },
    },
  );
  expect(response.status(), await response.text()).toBe(200);
  return (await response.json()) as ActiveView;
}

async function patchModel(
  harness: CharacterSwitchHarness,
  target: CharacterBundle,
  modelId: string,
): Promise<CharacterBundle> {
  const response = await harness.context.request.patch(
    `${harness.origin}/api/v1/characters/${target.id}/model`,
    {
      headers: {
        Origin: harness.origin,
        "X-CSRF-Token": await csrfFor(harness),
      },
      data: {
        expected_version: target.version,
        model_id: modelId,
        rig_path: `/models/${modelId}/rig.json`,
      },
    },
  );
  expect(response.status(), await response.text()).toBe(200);
  return (await response.json()) as CharacterBundle;
}

async function newDeviceContext(
  browser: Browser,
  harness: CharacterSwitchHarness,
  prefs: Record<string, string> = {},
): Promise<BrowserContext> {
  const entries = Object.entries(prefs);
  const origins =
    entries.length > 0
      ? [
          {
            origin: harness.origin,
            localStorage: entries.map(([name, value]) => ({ name, value })),
          },
        ]
      : [];
  return browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 860 },
    storageState: { cookies: harness.storageState.cookies, origins },
  });
}

async function waitConnected(page: Page): Promise<void> {
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상/, { timeout: 30_000 });
}

async function openCharacterSettings(page: Page, origin: string): Promise<void> {
  await page.goto(`${origin}/settings/character`);
  await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByRole("button", { name: "새 캐릭터 등록" })).toBeVisible();
}

async function openEditDialog(page: Page, name: string) {
  const card = page.getByRole("button", { name: `${name} 수정`, exact: true });
  await expect(card).toBeVisible({ timeout: 30_000 });
  await card.click();
  const dialog = page.getByRole("dialog", { name: /캐릭터 수정/ });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("button", { name: "활성 캐릭터로 설정", exact: true })).toBeVisible();
  return dialog;
}

async function switchViaUi(page: Page, origin: string, targetName: string): Promise<void> {
  await openCharacterSettings(page, origin);
  const dialog = await openEditDialog(page, targetName);
  const activate = dialog.getByRole("button", { name: "활성 캐릭터로 설정", exact: true });
  await expect(activate).toBeEnabled();
  await activate.click();
  await expect(dialog.getByRole("status")).toContainText("활성 캐릭터로 설정했습니다.", {
    timeout: 40_000,
  });
}

async function waitAvatarReady(
  page: Page,
  characterId: string,
  modelId: string,
): Promise<void> {
  const pane = page.locator(".avatar-pane");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 40_000 });
  await expect(pane).toHaveAttribute("data-character-id", characterId);
  await expect(pane).toHaveAttribute("data-avatar-model", modelId);
}

async function readLocalPrefs(page: Page): Promise<Record<string, string | null>> {
  return page.evaluate(() => ({
    "pda:chat-mode": localStorage.getItem("pda:chat-mode"),
    "pda:sidebar-collapsed": localStorage.getItem("pda:sidebar-collapsed"),
    "pda:appearance": localStorage.getItem("pda:appearance"),
    "pda:avatar-viewport": localStorage.getItem("pda:avatar-viewport"),
    "pda:reduced-motion": localStorage.getItem("pda:reduced-motion"),
  }));
}

const APPEARANCE = (skin: string): string =>
  JSON.stringify({ version: 1, layout: "affection", skin, customSkins: [] });

test("two-device switch syncs the receiver while preserving device-local preferences", async ({
  harness,
  browser,
}) => {
  const tag = crypto.randomUUID().slice(0, 8);
  const charA = await createCharacter(harness, `전환A-${tag}`, "hanaka-haru");
  const charB = await createCharacter(harness, `전환B-${tag}`, "iruka");
  await activateViaApi(harness, charA);
  expect((await readActive(harness)).id).toBe(charA.id);

  const prefsA: Record<string, string> = {
    "pda:chat-mode": "sfw",
    "pda:sidebar-collapsed": "true",
    "pda:appearance": APPEARANCE("Catppuccin/Mocha"),
    "pda:avatar-viewport": JSON.stringify({ zoom: 1.25, panX: 0.1, panY: -0.05 }),
    "pda:reduced-motion": "true",
  };
  const prefsB: Record<string, string> = {
    "pda:chat-mode": "normal",
    "pda:sidebar-collapsed": "false",
    "pda:appearance": APPEARANCE("Catppuccin/Latte"),
    "pda:avatar-viewport": JSON.stringify({ zoom: 1.1, panX: -0.05, panY: 0.02 }),
    "pda:reduced-motion": "false",
  };

  const deviceA = await newDeviceContext(browser, harness, prefsA);
  const deviceB = await newDeviceContext(browser, harness, prefsB);
  try {
    const pageA = await deviceA.newPage();
    const pageB = await deviceB.newPage();

    await pageB.goto(`${harness.origin}/app`);
    await waitConnected(pageB);
    await waitAvatarReady(pageB, charA.id, "hanaka-haru");

    const paneB = pageB.locator(".avatar-pane");
    await expect(pageB.locator(".app-sidebar")).toHaveAttribute("data-collapsed", "false");
    await expect(paneB).toHaveAttribute("data-avatar-zoom", "1.1");
    await expect(paneB).toHaveAttribute("data-avatar-pan-x", "-0.05");
    await expect(paneB).toHaveAttribute("data-avatar-pan-y", "0.02");
    await expect(paneB).toHaveAttribute("data-reduced-motion", "false");
    expect(await readLocalPrefs(pageB)).toEqual(prefsB);

    await switchViaUi(pageA, harness.origin, charB.name);

    await expect(paneB).toHaveAttribute("data-character-id", charB.id, { timeout: 30_000 });
    await expect(paneB).toHaveAttribute("data-avatar-model", "iruka", { timeout: 30_000 });
    await expect(paneB).toHaveAttribute("data-avatar-status", "ready", { timeout: 30_000 });
    // Device-local preferences on the receiver remain untouched by the switch.
    await expect(pageB.locator(".app-sidebar")).toHaveAttribute("data-collapsed", "false");
    await expect(paneB).toHaveAttribute("data-avatar-zoom", "1.1");
    await expect(paneB).toHaveAttribute("data-avatar-pan-x", "-0.05");
    await expect(paneB).toHaveAttribute("data-avatar-pan-y", "0.02");
    await expect(paneB).toHaveAttribute("data-reduced-motion", "false");
    expect(await readLocalPrefs(pageB)).toEqual(prefsB);

    // The initiating device keeps its own preferences as well.
    expect(await readLocalPrefs(pageA)).toEqual(prefsA);
    await pageA.goto(`${harness.origin}/app`);
    await expect(pageA.locator(".chat-workspace")).toHaveAttribute("data-mode", "sfw", {
      timeout: 30_000,
    });
    await expect(pageA.locator(".avatar-pane")).toHaveCount(0);
    await expect(pageA.locator(".app-sidebar")).toHaveAttribute("data-collapsed", "true");
    expect(await readLocalPrefs(pageA)).toEqual(prefsA);
  } finally {
    await deviceA.close();
    await deviceB.close();
  }
});

test("stale activation receives a 409 conflict, resyncs, and never auto-retries", async ({
  harness,
  browser,
}) => {
  const tag = crypto.randomUUID().slice(0, 8);
  const charA = await createCharacter(harness, `충돌A-${tag}`, "hanaka-haru");
  const charB = await createCharacter(harness, `충돌B-${tag}`, "iruka");
  await activateViaApi(harness, charA);
  expect((await readActive(harness)).id).toBe(charA.id);

  const device = await newDeviceContext(browser, harness);
  try {
    const page = await device.newPage();
    let activatePosts = 0;
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        new URL(request.url()).pathname === `/api/v1/characters/${charB.id}/activate`
      ) {
        activatePosts += 1;
      }
    });

    await openCharacterSettings(page, harness.origin);
    const activeSummary = page.getByRole("region", { name: "전역 활성 캐릭터" });
    await expect(activeSummary).toContainText(charA.name);

    const dialog = await openEditDialog(page, charB.name);
    // Concurrently bump the target bundle version on the server; the open modal
    // still holds v1 and its expected_bundle_version is now stale.
    const updated = await patchModel(harness, charB, "baek-sundeok");
    expect(updated.version).toBe(2);

    await dialog.getByRole("button", { name: "활성 캐릭터로 설정", exact: true }).click();
    const alert = dialog.getByRole("alert");
    await expect(alert).toContainText("character_version_conflict", { timeout: 30_000 });

    // The client resyncs to the server state: bundle v2, but the old active
    // character remains active because the conflicting activation was rejected.
    await expect(dialog.getByRole("heading", { name: /캐릭터 수정/ })).toContainText("(v2)");
    await expect(
      page.getByRole("button", { name: `${charB.name} 수정`, exact: true }).locator(
        ".character-thumb-overlay",
      ),
    ).toHaveText(`${charB.name} (v2)`);
    await expect(activeSummary).toContainText(charA.name);
    expect((await readActive(harness)).id).toBe(charA.id);

    // No automatic retry is issued.
    await page.waitForTimeout(1200);
    expect(activatePosts).toBe(1);
  } finally {
    await device.close();
  }
});

test("client preflight failure shows an error and keeps the old active without POST", async ({
  harness,
  browser,
}) => {
  const tag = crypto.randomUUID().slice(0, 8);
  const charA = await createCharacter(harness, `사전A-${tag}`, "hanaka-haru");
  const charB = await createCharacter(harness, `사전B-${tag}`, "baek-sundeok");
  await activateViaApi(harness, charA);
  expect((await readActive(harness)).id).toBe(charA.id);

  const device = await newDeviceContext(browser, harness);
  try {
    const page = await device.newPage();
    let activatePosts = 0;
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        new URL(request.url()).pathname === `/api/v1/characters/${charB.id}/activate`
      ) {
        activatePosts += 1;
      }
    });
    await page.route("**/models/baek-sundeok/rig.json", (route) =>
      route.fulfill({ status: 500, contentType: "text/plain", body: "Simulated rig failure" }),
    );

    await openCharacterSettings(page, harness.origin);
    const activeSummary = page.getByRole("region", { name: "전역 활성 캐릭터" });
    await expect(activeSummary).toContainText(charA.name);

    const dialog = await openEditDialog(page, charB.name);
    await dialog.getByRole("button", { name: "활성 캐릭터로 설정", exact: true }).click();
    await expect(dialog.getByRole("alert")).toContainText("아바타를 미리 불러오지 못했습니다.", {
      timeout: 30_000,
    });

    await page.waitForTimeout(600);
    expect(activatePosts).toBe(0);
    expect((await readActive(harness)).id).toBe(charA.id);
    await expect(activeSummary).toContainText(charA.name);
    await expect(
      page.getByRole("button", { name: `${charB.name} 수정`, exact: true }).locator(
        ".character-active-dot",
      ),
    ).toHaveCount(0);
  } finally {
    await device.close();
  }
});

test("receiver keeps the old rig ready on partial Live2D load failure and retries locally", async ({
  harness,
  browser,
}) => {
  const tag = crypto.randomUUID().slice(0, 8);
  const charA = await createCharacter(harness, `부분A-${tag}`, "hanaka-haru");
  const charB = await createCharacter(harness, `부분B-${tag}`, "iruka");
  await activateViaApi(harness, charA);
  expect((await readActive(harness)).id).toBe(charA.id);

  const deviceA = await newDeviceContext(browser, harness);
  const deviceB = await newDeviceContext(browser, harness);
  try {
    const pageA = await deviceA.newPage();
    const pageB = await deviceB.newPage();
    await pageB.goto(`${harness.origin}/app`);
    await waitConnected(pageB);
    await waitAvatarReady(pageB, charA.id, "hanaka-haru");

    // Only the receiver fails to load the new rig; the initiator preloads fine.
    await pageB.route("**/models/iruka/rig.json", (route) =>
      route.fulfill({ status: 500, contentType: "text/plain", body: "Simulated rig failure" }),
    );

    await switchViaUi(pageA, harness.origin, charB.name);

    const paneB = pageB.locator(".avatar-pane");
    await expect(paneB).toHaveAttribute("data-character-id", charB.id, { timeout: 30_000 });
    await expect(paneB).toHaveAttribute("data-avatar-pending-model", "iruka", {
      timeout: 30_000,
    });
    await expect(paneB).toHaveAttribute("data-avatar-error", "ASSET_LOAD_FAILED", {
      timeout: 30_000,
    });
    // The old rig stays visible and ready while the candidate failed.
    await expect(paneB).toHaveAttribute("data-avatar-status", "ready");
    await expect(paneB).toHaveAttribute("data-avatar-model", "hanaka-haru");
    const swapError = pageB.locator(".avatar-swap-error");
    await expect(swapError).toBeVisible();
    await expect(swapError).toHaveAttribute("data-error-code", "ASSET_LOAD_FAILED");
    const retry = swapError.getByRole("button", { name: "아바타 전환 다시 시도" });
    await expect(retry).toBeVisible();

    await pageB.unroute("**/models/iruka/rig.json");
    await retry.click();
    await expect(paneB).toHaveAttribute("data-avatar-model", "iruka", { timeout: 30_000 });
    await expect(paneB).toHaveAttribute("data-avatar-status", "ready", { timeout: 30_000 });
    await expect
      .poll(async () => paneB.getAttribute("data-avatar-pending-model"))
      .toBeNull();
    await expect.poll(async () => paneB.getAttribute("data-avatar-error")).toBeNull();
    await expect(pageB.locator(".avatar-swap-error")).toHaveCount(0);
  } finally {
    await deviceA.close();
    await deviceB.close();
  }
});

test("offline reconnect resyncs coalesced switches to the durable active character", async ({
  harness,
  browser,
}) => {
  const tag = crypto.randomUUID().slice(0, 8);
  const charA = await createCharacter(harness, `오프라인A-${tag}`, "hanaka-haru");
  const charB = await createCharacter(harness, `오프라인B-${tag}`, "iruka");
  const charC = await createCharacter(harness, `오프라인C-${tag}`, "baek-sundeok");
  await activateViaApi(harness, charA);
  expect((await readActive(harness)).id).toBe(charA.id);

  const deviceB = await newDeviceContext(browser, harness);
  try {
    const pageB = await deviceB.newPage();
    await pageB.goto(`${harness.origin}/app`);
    await waitConnected(pageB);
    await waitAvatarReady(pageB, charA.id, "hanaka-haru");

    await deviceB.setOffline(true);
    await expect(
      pageB.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText("오프라인", { timeout: 15_000 });

    // Two switches happen while the receiver is offline; only the durable final
    // state should surface after reconnect.
    await activateViaApi(harness, charB);
    await activateViaApi(harness, charC);
    expect((await readActive(harness)).id).toBe(charC.id);

    await pageB.evaluate(() => {
      const pane = document.querySelector(".avatar-pane");
      const ids: string[] = [];
      if (pane) {
        const initial = pane.getAttribute("data-character-id");
        if (initial) ids.push(initial);
        const observer = new MutationObserver(() => {
          const id = pane.getAttribute("data-character-id");
          if (id && ids[ids.length - 1] !== id) ids.push(id);
        });
        observer.observe(pane, {
          attributes: true,
          attributeFilter: ["data-character-id"],
        });
      }
      (window as unknown as { __characterSwitchIds?: string[] }).__characterSwitchIds = ids;
    });

    await deviceB.setOffline(false);
    await waitConnected(pageB);
    await waitAvatarReady(pageB, charC.id, "baek-sundeok");

    const observed = await pageB.evaluate(
      () => (window as unknown as { __characterSwitchIds?: string[] }).__characterSwitchIds ?? [],
    );
    expect(observed.at(-1)).toBe(charC.id);
    expect(observed).not.toContain(charB.id);
    expect((await readActive(harness)).id).toBe(charC.id);
  } finally {
    await deviceB.close();
  }
});
