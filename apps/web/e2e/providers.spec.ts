import type { ChildProcess } from "node:child_process";
import { test, expect } from "@playwright/test";
import {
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

test("owner manages unified OpenAI-compatible AI source via server BFF with write-only secret and model discovery", async ({
  page,
  context,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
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

    // Verify frontend never calls any external LLM host directly.
    const externalHosts: string[] = [];
    page.on("request", (request) => {
      const host = new URL(request.url()).hostname;
      if (host !== "localhost" && host !== "127.0.0.1") {
        externalHosts.push(host);
      }
    });

    await page.goto(`${meta.origin}/setup`);
    await expect(page.getByRole("heading", { name: "최초 소유자 등록" })).toBeVisible();
    await page.getByLabel("Setup Token", { exact: true }).fill(meta.setupToken);
    await page.getByRole("button", { name: "소유자 Passkey 등록" }).click();

    await expect(page.getByRole("heading", { name: "초기 설정" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Provider 설정" })).toBeVisible();

    // Register one unified OpenAI-compatible source serving LLM + STT + TTS + Embedding.
    const secretValue = "sk-e2e-write-only-secret-never-echo";
    const providerEndpoint = scriptedProvider!.endpoint;
    await page.getByRole("button", { name: "새 Provider 등록" }).click();
    await expect(page.getByRole("dialog", { name: "새 Provider 등록" })).toBeVisible();
    await page.getByLabel("식별자 (Provider Key)").fill("homelab-ai");
    await page.getByLabel("Base URL (서버에서 호출)").fill(providerEndpoint);
    await page.getByLabel("API Key (Write-only)").fill(secretValue);
    await page.getByLabel("동시 요청 상한").fill("2");
    await page.getByLabel("대기 큐 크기").fill("5");
    await page.getByRole("button", { name: "Provider 저장" }).click();

    await expect(page.getByRole("dialog", { name: "새 Provider 등록" })).toBeHidden();
    await expect(page.getByText("homelab-ai", { exact: true })).toBeVisible();
    await expect(page.getByText("secret://provider/homelab-ai (write-only 저장됨)")).toBeVisible();
    await expect(page.getByText("요청 큐: 동시 2요청 · 대기 버퍼 5")).toBeVisible();
    await page.getByRole("button", { name: "새 Provider 등록" }).click();
    await expect(page.getByLabel("API Key (Write-only)")).toHaveValue("");
    await page.getByRole("button", { name: "새 Provider 등록 닫기" }).click();
    await expect(page.locator("body")).not.toContainText(secretValue);

    // Discover models once on the server and assign LLM + Embedding models on the same source.
    const card = page.locator(".provider-card");
    await card.getByRole("button", { name: "연결·모델 검사" }).click();
    const llmSelect = card.getByLabel("LLM (텍스트 대화) 모델");
    await expect(llmSelect).toBeVisible({ timeout: 20_000 });
    await llmSelect.selectOption("compat-gpt-mini");
    await expect(llmSelect).toHaveValue("compat-gpt-mini");

    const embedSelect = card.getByLabel("Embedding (검색 벡터) 모델");
    await embedSelect.selectOption("compat-llama-70b");
    await expect(embedSelect).toHaveValue("compat-llama-70b");

    // Edit existing source: rotate write-only key and switch usage policy to soft limit.
    const rotatedSecret = "sk-e2e-rotated-secret-never-echo";
    await page.getByRole("button", { name: "설정·키 편집" }).click();
    const editCard = page.locator(".provider-edit-form");
    await card.getByLabel("STT 인식 언어").selectOption("en");
    await editCard.getByLabel("새 API Key (비워두면 기존 키 유지)").fill(rotatedSecret);
    await editCard.getByLabel("사용량 정책").selectOption("soft");
    await editCard.getByLabel("임계치").fill("50");
    await editCard.getByLabel("동시 요청 상한").fill("3");
    await editCard.getByLabel("대기 큐 크기").fill("0");
    await editCard.getByLabel("LLM 스트리밍 사용량 보고 요청", { exact: true }).uncheck();
    await editCard.getByRole("button", { name: "변경 저장" }).click();
    await expect(page.getByText("정책: soft (50 requests/day)")).toBeVisible();
    await expect(page.getByText("요청 큐: 동시 3요청 · 대기 버퍼 0")).toBeVisible();
    await expect(page.locator("body")).not.toContainText(rotatedSecret);

    await page.reload();
    await page.getByRole("button", { name: "설정·키 편집" }).click();
    await expect(editCard.getByLabel("동시 요청 상한")).toHaveValue("3");
    await expect(editCard.getByLabel("대기 큐 크기")).toHaveValue("0");
    await expect(card.getByLabel("STT 인식 언어")).toHaveValue("en");
    await expect(card.getByLabel("TTS 음성", { exact: true })).toHaveCount(0);
    await expect(card.getByLabel("TTS 말하기 스타일", { exact: true })).toHaveCount(0);
    await expect(editCard.getByLabel("LLM 스트리밍 사용량 보고 요청", { exact: true })).not.toBeChecked();
    await card.getByRole("button", { name: "연결·모델 검사" }).click();
    await expect(card.getByRole("button", { name: "연결·모델 검사" })).toBeEnabled({ timeout: 20_000 });
    await card.getByRole("button", { name: "설정·키 편집" }).click();
    await expect(editCard.getByLabel("LLM 스트리밍 사용량 보고 요청", { exact: true })).not.toBeChecked();
    await editCard.getByLabel("LLM 스트리밍 사용", { exact: true }).uncheck();
    await editCard.getByRole("button", { name: "변경 저장" }).click();
    await expect(card.getByText("LLM 스트리밍 설정: 사용 안 함", { exact: false })).toBeVisible();
    await page.reload();
    await card.getByRole("button", { name: "설정·키 편집" }).click();
    await expect(editCard.getByLabel("LLM 스트리밍 사용", { exact: true })).not.toBeChecked();
    await editCard.getByRole("button", { name: "capability 기본값 복원" }).click();
    await editCard.getByRole("button", { name: "변경 저장" }).click();
    await card.getByRole("button", { name: "설정·키 편집" }).click();
    await expect(editCard.getByLabel("LLM 스트리밍 사용량 보고 요청", { exact: true })).toBeChecked();
    await editCard.screenshot({ path: "test-results/provider-capability-settings.png" });
    await page.screenshot({ path: "test-results/voice-provider-settings.png", fullPage: true });
    await page.getByRole("button", { name: "편집 닫기" }).click();

    // Duplicate same-key LLM source is rejected (409).
    await page.getByRole("button", { name: "새 Provider 등록" }).click();
    await page.getByLabel("식별자 (Provider Key)").fill("homelab-ai-dup");
    await page.getByLabel("Base URL (서버에서 호출)").fill(providerEndpoint);
    await page.getByLabel("API Key (Write-only)").fill(rotatedSecret);
    await page.getByRole("button", { name: "Provider 저장" }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다." }),
    ).toBeVisible();
    await page.getByRole("button", { name: "새 Provider 등록 닫기" }).click();

    // Disabled provider: test button is blocked in UI, direct API returns 409 provider_disabled,
    // and re-enabling allows immediate test without any separate approval step.
    await page.getByRole("button", { name: "설정·키 편집" }).click();
    await editCard.getByLabel("활성화").uncheck();
    await editCard.getByRole("button", { name: "변경 저장" }).click();
    await expect(card.getByRole("button", { name: "연결·모델 검사" })).toBeDisabled();
    await expect(card.getByText("비활성화된 Provider는 테스트 및 실행되지 않습니다.")).toBeVisible();
    const disabledResponse = await page.evaluate(async () => {
      const csrf = document.cookie
        .split("; ")
        .find((part) => part.startsWith("__Host-pda-csrf="))
        ?.split("=")[1] ?? "";
      const providerId = document.querySelector<HTMLElement>(".provider-card")?.dataset.providerId ?? "";
      const response = await fetch(`/api/v1/providers/${providerId}/test`, {
        method: "POST",
        headers: { "X-CSRF-Token": csrf },
      });
      return { status: response.status, body: await response.json() };
    });
    expect(disabledResponse.status).toBe(409);
    expect(disabledResponse.body.code).toBe("provider_disabled");

    await page.getByRole("button", { name: "설정·키 편집" }).click();
    await editCard.getByLabel("활성화").check();
    await editCard.getByRole("button", { name: "변경 저장" }).click();
    await expect(card.getByRole("button", { name: "연결·모델 검사" })).toBeEnabled();
    await card.getByRole("button", { name: "연결·모델 검사" }).click();
    await expect(page.getByRole("status").filter({ hasText: "연결 확인 완료" })).toBeVisible({ timeout: 20_000 });

    await page.getByRole("button", { name: "슬롯 상태 확인" }).click();
    await expect(page.getByText("슬롯 상태:")).toBeVisible();

    // Decision Provider endpoints follow the real SSRF policy: loopback is rejected.
    await page.getByRole("button", { name: "새 Provider 등록" }).click();
    await page.getByLabel("Provider Type").selectOption("decision");
    await page.getByLabel("Decision 프로토콜").selectOption("rest_decisions_v1");
    await page.getByLabel("식별자 (Provider Key)").fill("decision-rest");
    await page.getByLabel("Base URL (서버에서 호출)").fill(providerEndpoint);
    await page.getByLabel("API Key (Write-only)").fill("decision-e2e-secret");
    await page.getByLabel("평가 경로").fill("/v1/decisions");
    await page.getByLabel("Fallback 전략").selectOption("fail_fast");
    await page.getByRole("button", { name: "Provider 저장" }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "보안 정책상 허용되지 않는 엔드포인트" }),
    ).toBeVisible();
    await expect(page.locator("body")).not.toContainText("decision-e2e-secret");
    await page.getByRole("button", { name: "새 Provider 등록 닫기" }).click();

    await page.screenshot({ path: "test-results/settings-providers.png", fullPage: true });
    expect(externalHosts).toEqual([]);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
