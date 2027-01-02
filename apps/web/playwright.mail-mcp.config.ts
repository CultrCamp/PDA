import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  testMatch: "mail-mcp.spec.ts",
  workers: 1,
  fullyParallel: false,
  timeout: 240_000,
  expect: { timeout: 20_000 },
  use: {
    browserName: "chromium",
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined,
    ignoreHTTPSErrors: true,
    launchOptions: {
      args: [
        "--use-gl=angle",
        "--enable-webgl",
        "--ignore-gpu-blocklist",
        "--ignore-certificate-errors",
      ],
    },
  },
});
