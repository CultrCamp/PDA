import { expect, test } from "@playwright/test";

test("owner manages MCP integrations with secrets, auth modes, tool loading and configuration errors", async ({
  page,
}) => {
  await page.goto("/app");
  await expect(page.getByRole("status")).toHaveText("정상", { timeout: 15000 });
  await page.getByRole("link", { name: "설정", exact: true }).click();
  await page.getByRole("link", { name: "연동 · MCP", exact: true }).click();
  await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible();
  await expect(page).toHaveURL(/\/settings\/integrations$/);

  // Bundled MCPs are listed by default with read-only capability and credential info.
  const bundled = page.locator(".integration-card").filter({ hasText: "시계" });
  await expect(bundled).toBeVisible();
  await expect(bundled.getByText("번들", { exact: true })).toBeVisible();
  await expect(bundled.getByText("위젯 OFF", { exact: true })).toBeVisible();
  await expect(bundled.getByText("비밀값: 미설정", { exact: true })).toBeVisible();
  await expect(bundled.getByLabel("활성", { exact: true })).toBeChecked();
  await expect(bundled.getByRole("button", { name: "삭제", exact: true })).toHaveCount(0);
  await expect(bundled.getByRole("button", { name: "편집", exact: true })).toHaveCount(0);

  // Register an HTTP MCP with a stored Bearer token.
  const secretValue = "sk-mcp-e2e-write-only-secret-never-echo";
  await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "새 MCP 등록" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("이름", { exact: true }).fill("monitoring");
  await dialog.getByLabel("서버 주소").fill("https://mcp.example.test/mcp");
  await dialog.getByLabel("인증 방식").selectOption("oauth2");
  await dialog.getByLabel("인증 흐름").selectOption("authorization_code");
  await expect(dialog.getByLabel("인증 URL")).toBeVisible();
  await expect(dialog.getByLabel("토큰 URL")).toBeVisible();
  await dialog.getByLabel("인증 방식").selectOption("bearer");
  await dialog.getByLabel("비밀값 (토큰·비밀번호)").fill(secretValue);
  await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();

  await expect(dialog).toBeHidden();
  await expect(page.getByRole("status").filter({ hasText: "등록했습니다" })).toBeVisible();
  await expect(page.locator("body")).not.toContainText(secretValue);
  const card = page.locator(".integration-card").filter({ hasText: "monitoring" });
  await expect(card).toBeVisible();
  await expect(card.getByText("사용자", { exact: true })).toBeVisible();
  await expect(card.getByText("MCP · Streamable HTTP", { exact: true })).toBeVisible();
  await expect(card.getByText("위젯 OFF", { exact: true })).toBeVisible();
  await expect(card.getByText("인증: Bearer 토큰", { exact: true })).toBeVisible();
  await expect(card.getByText("비밀값: 저장됨", { exact: true })).toBeVisible();
  await expect(card.getByText("권한: 2개 도구 · 서버 읽기, 서버 쓰기", { exact: true })).toBeVisible();

  await card.getByRole("button", { name: "도구 보기" }).click();
  await expect(card.getByRole("region", { name: "monitoring 도구 목록" })).toBeVisible();
  await expect(card.getByText("status", { exact: true })).toBeVisible();
  await expect(card.getByText("서버 읽기", { exact: true })).toBeVisible();
  await expect(card.getByText("restart", { exact: true })).toBeVisible();

  // Widget use OFF: widgets stay empty.
  await card.getByRole("button", { name: "위젯 보기" }).click();
  await expect(card.getByText("위젯 사용이 꺼져 있습니다", { exact: false })).toBeVisible();
  await expect(card.getByText("server-card", { exact: true })).toHaveCount(0);

  // Widget use ON: widgets are listed without raw template or schema dumps, tools stay visible.
  await card.getByLabel("위젯 사용", { exact: true }).check();
  await expect(card.getByText("위젯 ON", { exact: true })).toBeVisible();
  await expect(card.getByText("server-card", { exact: true })).toBeVisible();
  await expect(card.getByText("템플릿", { exact: true })).toBeVisible();
  await expect(card.getByText("<p>{{ state }}</p>", { exact: true })).toHaveCount(0);
  await expect(card.locator("pre.integration-code")).toHaveCount(0);
  await expect(card.getByText("status", { exact: true })).toBeVisible();

  // Reload keeps the integration, auth config and widget use setting.
  await page.reload();
  await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible();
  const reloaded = page.locator(".integration-card").filter({ hasText: "monitoring" });
  await expect(reloaded.getByText("위젯 ON", { exact: true })).toBeVisible();
  await expect(reloaded.getByText("인증: Bearer 토큰", { exact: true })).toBeVisible();

  // Disable and re-enable; widget use is locked while disabled.
  await reloaded.getByLabel("활성", { exact: true }).uncheck();
  await expect(reloaded.getByText("비활성", { exact: true })).toBeVisible();
  await expect(reloaded.getByLabel("위젯 사용", { exact: true })).toBeDisabled();
  await expect(page.getByRole("status").filter({ hasText: "비활성화했습니다" })).toBeVisible();
  await reloaded.getByLabel("활성", { exact: true }).check();
  await expect(reloaded.getByText("활성", { exact: true })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "활성화했습니다" })).toBeVisible();

  // Edit label and switch auth to a custom header, then rotate the stored secret.
  await reloaded.getByRole("button", { name: "편집", exact: true }).click();
  const editForm = reloaded.locator(".provider-edit-form");
  await editForm.getByLabel("이름", { exact: true }).fill("monitoring-2");
  await editForm.getByLabel("인증 방식").selectOption("header");
  await editForm.getByLabel("Header 이름").fill("X-API-Key");
  await editForm.getByRole("button", { name: "변경 저장" }).click();
  const renamed = page.locator(".integration-card").filter({ hasText: "monitoring-2" });
  await expect(renamed).toBeVisible();
  await expect(renamed.getByText("인증: 사용자 Header (X-API-Key)", { exact: true })).toBeVisible();
  await expect(renamed.getByText("비밀값: 저장됨", { exact: true })).toBeVisible();

  const rotatedSecret = "sk-mcp-e2e-rotated-secret-never-echo";
  await renamed.getByRole("button", { name: "편집", exact: true }).click();
  await editForm.getByLabel("새 비밀값 (비워두면 기존 유지)").fill(rotatedSecret);
  await editForm.getByRole("button", { name: "변경 저장" }).click();
  await expect(page.locator("body")).not.toContainText(rotatedSecret);
  await expect(renamed.getByText("비밀값: 저장됨", { exact: true })).toBeVisible();

  // Unsupported endpoint is rejected before registration.
  await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
  await dialog.getByLabel("이름", { exact: true }).fill("blocked-endpoint");
  await dialog.getByLabel("서버 주소").fill("https://evil.example.test/mcp");
  await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
  await expect(
    dialog.getByRole("alert").filter({ hasText: "MCP 서버 주소를 사용할 수 없습니다" }),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "새 MCP 등록 닫기" }).click();
  await expect(dialog).toBeHidden();

  // Unsupported STDIO command and working directory are rejected by server settings.
  await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
  await dialog.getByLabel("이름", { exact: true }).fill("blocked-command");
  await dialog.getByLabel("종류").selectOption("mcp_stdio");
  await dialog.getByLabel("실행 명령").fill("bash");
  await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
  await expect(
    dialog.getByRole("alert").filter({ hasText: "STDIO 실행 명령을 사용할 수 없습니다" }),
  ).toBeVisible();
  await dialog.getByLabel("실행 명령").fill("python");
  await dialog.getByLabel("작업 디렉터리").fill("/etc");
  await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
  await expect(
    dialog.getByRole("alert").filter({ hasText: "STDIO 작업 디렉터리를 사용할 수 없습니다" }),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "새 MCP 등록 닫기" }).click();

  // Supported STDIO integration registers with multi-line arguments and an allowed cwd.
  await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
  await dialog.getByLabel("이름", { exact: true }).fill("stdio-server");
  await dialog.getByLabel("종류").selectOption("mcp_stdio");
  await dialog.getByLabel("실행 명령").fill("python");
  await dialog.getByLabel("인수 (한 줄에 하나)").fill("-m\nmcp_server");
  await dialog.getByLabel("작업 디렉터리").fill("/srv/mcp");
  await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
  await expect(dialog).toBeHidden();
  const stdioCard = page.locator(".integration-card").filter({ hasText: "stdio-server" });
  await expect(stdioCard).toBeVisible();
  await expect(stdioCard.getByText("python -m mcp_server", { exact: false })).toBeVisible();
  await expect(stdioCard.getByText("작업 디렉터리: /srv/mcp", { exact: true })).toBeVisible();
  await stdioCard.getByRole("button", { name: "도구 보기" }).click();
  await expect(stdioCard.getByText("status", { exact: true })).toBeVisible();

  // Delete integrations.
  await stdioCard.getByRole("button", { name: "삭제", exact: true }).click();
  await expect(stdioCard).toHaveCount(0);
  await renamed.getByRole("button", { name: "삭제", exact: true }).click();
  await expect(renamed).toHaveCount(0);
  await expect(page.getByRole("status").filter({ hasText: "삭제했습니다" })).toBeVisible();
});
