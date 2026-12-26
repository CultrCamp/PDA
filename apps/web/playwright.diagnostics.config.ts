import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  testMatch: ["diagnostics.spec.ts", "diagnostics-limits.spec.ts"],
  workers: 1,
  fullyParallel: false,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  use: {
    browserName: "chromium",
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined,
    ignoreHTTPSErrors: true,
    launchOptions: {
      args: ["--ignore-certificate-errors"],
    },
  },
});
