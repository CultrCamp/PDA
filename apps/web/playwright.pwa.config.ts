import { defineConfig } from "@playwright/test";

const port = process.env.PDA_PWA_PREVIEW_PORT ?? "9445";
const origin = `https://localhost:${port}`;

export default defineConfig({
  testDir: "e2e",
  testMatch: "pwa-history.spec.ts",
  workers: 1,
  use: {
    baseURL: origin,
    browserName: "chromium",
    ignoreHTTPSErrors: true,
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined,
    launchOptions: {
      args: [
        "--use-gl=angle",
        "--enable-webgl",
        "--ignore-gpu-blocklist",
        "--ignore-certificate-errors",
      ],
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
      PDA_PREVIEW_SEED_HISTORY: "1",
    },
  },
});
