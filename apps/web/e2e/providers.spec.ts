import { test, expect } from "@playwright/test";

test("owner manages OpenAI-compatible provider via server BFF with write-only secret and model discovery", async ({
  page,
  context,
}) => {
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });

  // Track any outgoing browser request to verify frontend never calls LLM endpoints directly.
  const externalHosts: string[] = [];
  page.on("request", (request) => {
    const host = new URL(request.url()).hostname;
    if (host !== "localhost" && host !== "127.0.0.1") {
      externalHosts.push(host);
    }
  });

  await page.goto("/setup");
  const setupHeading = page.getByRole("heading", { name: "최초 소유자 등록" });
  if (await setupHeading.isVisible()) {
    await page.getByLabel("Setup Token", { exact: true }).fill(
      "synthetic-browser-setup-token-not-a-real-secret-123456",
    );
    await page.getByRole("button", { name: "소유자 Passkey 등록" }).click();
  } else {
    await page.getByRole("button", { name: "Passkey로 로그인", exact: true }).click();
    await page.getByRole("button", { name: "설정", exact: true }).click();
  }

  await expect(page.getByRole("heading", { name: "보안 설정" })).toBeVisible();
  await page.getByRole("button", { name: "Provider 설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Provider 설정" })).toBeVisible();

  // Register an OpenAI-compatible provider with a synthetic write-only secret.
  const secretValue = "sk-e2e-write-only-secret-never-echo";
  await page.getByLabel("식별자 (Provider Key)").fill("personal-openai");
  await page.getByLabel("Base URL (서버에서 호출)").fill("https://compat.example.test/v1");
  await page.getByLabel("API Key (Write-only)").fill(secretValue);
  await page.getByRole("button", { name: "Provider 저장" }).click();

  await expect(page.getByText("personal-openai", { exact: true })).toBeVisible();
  await expect(page.getByText("secret://llm/personal-openai (write-only 저장됨)")).toBeVisible();
  await expect(page.getByLabel("API Key (Write-only)")).toHaveValue("");
  // Secret must NEVER appear anywhere in DOM.
  await expect(page.locator("body")).not.toContainText(secretValue);

  // Trigger server-side explicit connectivity & model discovery test.
  await page.getByRole("button", { name: "연결·모델 검사" }).click();
  await expect(page.getByRole("button", { name: "compat-gpt-mini" })).toBeVisible();
  await expect(page.getByRole("button", { name: "compat-llama-70b" })).toBeVisible();

  // Select one of the dynamically discovered models.
  await page.getByRole("button", { name: "compat-gpt-mini" }).click();
  await expect(page.getByText("선택 모델: compat-gpt-mini")).toBeVisible();

  // Edit existing provider: rotate write-only secret and set soft usage limit.
  const rotatedSecret = "sk-e2e-rotated-secret-never-echo";
  await page.getByRole("button", { name: "설정·키 편집" }).click();
  const editCard = page.locator(".provider-edit-form");
  await editCard.getByLabel("새 API Key (비워두면 기존 키 유지)").fill(rotatedSecret);
  await editCard.getByLabel("사용량 정책").selectOption("soft");
  await editCard.getByLabel("임계치").fill("50");
  await editCard.getByRole("button", { name: "변경 저장" }).click();
  await expect(page.getByText("정책: soft (50 requests/day)")).toBeVisible();
  await expect(page.locator("body")).not.toContainText(rotatedSecret);

  // Register a duplicate same-key LLM provider -> blocked by server policy (409).
  await page.getByLabel("식별자 (Provider Key)").fill("personal-openai-dup");
  await page.getByLabel("Base URL (서버에서 호출)").fill("https://compat.example.test/v1");
  await page.getByLabel("API Key (Write-only)").fill(rotatedSecret);
  await page.getByRole("button", { name: "Provider 저장" }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다." }),
  ).toBeVisible();

  // Check slot status via server API.
  await page.getByRole("button", { name: "슬롯 상태 확인" }).click();
  await expect(page.getByText("슬롯 상태:")).toBeVisible();

  await page.screenshot({ path: "test-results/settings-providers.png", fullPage: true });

  // Verify frontend made zero direct calls to any external LLM host.
  expect(externalHosts).toEqual([]);
});
