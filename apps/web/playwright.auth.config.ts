import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e", testMatch: "auth.spec.ts", workers: 1,
  use: { baseURL: "https://localhost:9443", browserName: "chromium", ignoreHTTPSErrors: true,
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined },
  webServer: {
    command: "uv run --locked python ../../tests/auth_preview.py", url: "https://localhost:9443/api/v1/auth/status",
    ignoreHTTPSErrors: true, reuseExistingServer: false, timeout: 30000,
    env: { UV_CACHE_DIR: "../../.uv-cache" },
  },
});
