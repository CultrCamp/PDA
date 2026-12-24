import { defineConfig } from "@playwright/test";

const port = process.env.PDA_INTEGRATIONS_PREVIEW_PORT ?? "9449";
const origin = `https://localhost:${port}`;

export default defineConfig({
  testDir: "e2e",
  testMatch: "integrations.spec.ts",
  workers: 1,
  use: {
    baseURL: origin,
    browserName: "chromium",
    ignoreHTTPSErrors: true,
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined,
    launchOptions: {
      args: ["--ignore-certificate-errors"],
    },
  },
  webServer: {
    command: "uv run --locked python ../../tests/auth_preview.py",
    url: `${origin}/api/v1/auth/status`,
    ignoreHTTPSErrors: true,
    reuseExistingServer: false,
    timeout: 30000,
    env: {
      UV_CACHE_DIR: "../../.uv-cache",
      PDA_AUTH_PREVIEW_PORT: port,
      PDA_PREVIEW_AUTH_DISABLED: "1",
    },
  },
});
