import { defineConfig } from "@playwright/test";

const port = process.env.PDA_PROVIDERS_PREVIEW_PORT ?? "9444";
const origin = `https://localhost:${port}`;

export default defineConfig({
  testDir: "e2e",
  testMatch: "providers.spec.ts",
  workers: 1,
  use: {
    baseURL: origin,
    browserName: "chromium",
    ignoreHTTPSErrors: true,
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined,
  },
  webServer: {
    command: "uv run --locked python ../../tests/auth_preview.py",
    url: `${origin}/api/v1/auth/status`,
    ignoreHTTPSErrors: true,
    reuseExistingServer: false,
    timeout: 30000,
    env: { UV_CACHE_DIR: "../../.uv-cache", PDA_AUTH_PREVIEW_PORT: port },
  },
});
