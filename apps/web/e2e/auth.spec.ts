import type { ChildProcess } from "node:child_process";
import { test, expect } from "@playwright/test";
import { assertSubtitlePlacement } from "./helpers";
import {
  completeRealSetup,
  createProvider,
  startRealServerHarness,
  startScriptedProvider,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta, ScriptedProvider } from "./real-server";

let scriptedProvider: ScriptedProvider | undefined;

test.beforeAll(async () => {
  scriptedProvider = await startScriptedProvider();
});

test.afterAll(() => {
  scriptedProvider?.stop();
});

test("owner registers, logs in, recovers and revokes with a browser Passkey", async ({ page, context }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    const cdp = await context.newCDPSession(page);
    await cdp.send("WebAuthn.enable");
    const original = await cdp.send("WebAuthn.addVirtualAuthenticator", { options: { protocol: "ctap2", transport: "internal",
      hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
    await page.goto(`${meta.origin}/setup`);
    await expect(page.getByRole("heading", { name: "최초 소유자 등록" })).toBeVisible();
    await page.getByLabel("Setup Token", { exact: true }).fill(meta.setupToken);
    await page.getByLabel("Passkey 이름 (선택)", { exact: true }).fill("노트북 Passkey");
    await page.getByRole("button", { name: "소유자 Passkey 등록" }).click();
    await expect(page.getByRole("heading", { name: "초기 설정" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Provider 설정" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "설치용 YAML 생성" })).toBeVisible();
    await expect(page.getByRole("list", { name: "초기 설정 단계" })).toBeVisible();
    await page.screenshot({ path: "test-results/auth-setup.png", fullPage: true });

    const providerId = await createProvider(page, meta, {
      endpoint: scriptedProvider!.endpoint,
    });
    await completeRealSetup(page, providerId);

    await page.goto(`${meta.origin}/app`);
    await expect(page.getByRole("link", { name: "설정", exact: true })).toBeVisible();
    await page.getByRole("link", { name: "설정", exact: true }).click();
    await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
    await expect(page.locator(".settings-subnav .settings-subnav-item")).toHaveCount(15);
    await page.getByRole("link", { name: "보안 · 인증", exact: true }).click();
    await expect(page.getByRole("heading", { name: "보안 · 인증" })).toBeVisible();
    await page.getByRole("link", { name: "서버 설정", exact: true }).click();
    await expect(page.getByRole("heading", { name: "서버 설정" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "DB/Redis 연결 설정" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Provider 설정" })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "설치용 YAML 생성" })).toHaveCount(0);
    await page.screenshot({ path: "test-results/auth-server-settings.png", fullPage: true });
    await page.getByRole("link", { name: "보안 · 인증", exact: true }).click();
    await expect(page.getByRole("heading", { name: "보안 · 인증" })).toBeVisible();
    await page.getByRole("button", { name: "복구 코드 새로 발행" }).click();
    await expect(page.locator("code")).toHaveCount(8);
    const code = await page.locator("code").first().innerText();
    await page.screenshot({ path: "test-results/auth-security.png", fullPage: true });
    await page.getByRole("button", { name: "코드 숨기기" }).click();
    await page.getByRole("button", { name: "로그아웃", exact: true }).click();
    await expect(page.getByRole("button", { name: "Passkey로 로그인", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Passkey로 로그인", exact: true }).click();
    await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 15000 });
    await expect(page.getByRole("status")).toHaveText("정상");
    await page.getByLabel("메시지", { exact: true }).fill("인증 후 채팅 검수");
    await page.getByLabel("메시지", { exact: true }).press("Control+Enter");
    await expect(page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toBeVisible();
    await assertSubtitlePlacement(page);
    await page.screenshot({ path: "test-results/auth-chat-avatar.png", fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByLabel("메시지", { exact: true }).fill("모바일 오버레이에서도 대화하기");
    await page.getByRole("button", { name: "전송", exact: true }).click();
    await expect(page.getByText("인증 후 채팅 검수", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("region", { name: "내 발화" })).toHaveText("모바일 오버레이에서도 대화하기");
    await expect(page.getByRole("region", { name: "에이전트 응답" })).toHaveText("모의 응답입니다. 메시지를 받았어요.");
    await expect(page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toHaveCount(1);
    await assertSubtitlePlacement(page);
    await page.screenshot({ path: "test-results/overlay-chat-mobile.png", fullPage: true });
    await page.setViewportSize({ width: 390, height: 520 });
    await page.getByLabel("메시지", { exact: true }).focus();
    const input = await page.getByLabel("메시지", { exact: true }).boundingBox();
    expect(input).not.toBeNull();
    expect((input?.y ?? 0) + (input?.height ?? 0)).toBeLessThanOrEqual(520);
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByLabel("메시지", { exact: true }).fill("/slow");
    await page.getByRole("button", { name: "전송", exact: true }).click();
    await expect(page.getByRole("region", { name: "내 발화" })).toHaveText("/slow");
    await expect(page.getByRole("button", { name: "응답 중지", exact: true })).toBeVisible();
    const cancellation = page.waitForResponse((response) => response.url().endsWith("/cancellation") && response.request().method() === "PUT");
    await page.getByRole("button", { name: "응답 중지", exact: true }).click();
    expect((await cancellation).status()).toBe(200);
    await expect(page.getByText("응답이 중지되었습니다.", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: "설정", exact: true }).click();
    await page.getByRole("link", { name: "보안 · 인증", exact: true }).click();
    await page.getByRole("button", { name: "로그아웃", exact: true }).click();
    await page.getByRole("button", { name: "복구 코드 사용" }).click();
    await cdp.send("WebAuthn.removeVirtualAuthenticator", { authenticatorId: original.authenticatorId });
    await cdp.send("WebAuthn.addVirtualAuthenticator", { options: { protocol: "ctap2", transport: "internal",
      hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
    await page.getByLabel("복구 코드", { exact: true }).fill(code);
    await page.getByLabel("Passkey 이름 (선택)", { exact: true }).fill("복구 Passkey");
    await page.getByRole("button", { name: "접근 복구 후 Passkey 등록" }).click();
    await expect(page.getByText("복구 Passkey", { exact: true })).toBeVisible();
    await expect(page.getByText("노트북 Passkey", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Passkey 삭제" })).toHaveCount(1);
    const rowOffsets = await page.locator(".auth-list li").evaluateAll((rows) => rows.map((row) => {
      const content = row.firstElementChild?.getBoundingClientRect();
      const button = row.querySelector("button")?.getBoundingClientRect();
      if (!content || !button) return Infinity;
      return Math.abs((content.top + content.height / 2) - (button.top + button.height / 2));
    }));
    expect(rowOffsets.length).toBeGreaterThan(0);
    expect(Math.max(...rowOffsets)).toBeLessThan(2);
    await page.getByRole("button", { name: "모든 기기에서 로그아웃" }).click();
    await expect(page.getByRole("button", { name: "Passkey로 로그인", exact: true })).toBeVisible();
    await page.screenshot({ path: "test-results/auth-login.png", fullPage: true });
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("disabled warning persists on mobile", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/v1/auth/status", (route) => route.fulfill({ json: {
      mode: "disabled", authenticated: false, setup_pending: false, warning: "앱 인증이 꺼져 있습니다. 외부 보호 계층이 필요합니다.",
    } }));
    await page.goto(`${meta.origin}/app`);
    await expect(page.getByRole("alert").filter({ hasText: "앱 인증이 꺼져 있습니다" })).toBeVisible();
    await page.screenshot({ path: "test-results/auth-disabled-mobile.png", fullPage: true });
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
