import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  testMatch: "voice.spec.ts",
  workers: 1,
  fullyParallel: false,
  timeout: 180_000,
  expect: { timeout: 20_000 },
  use: {
    browserName: "chromium",
    channel: process.env.PDA_PLAYWRIGHT_CHANNEL || undefined,
    ignoreHTTPSErrors: true,
    permissions: ["microphone"],
    launchOptions: {
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--use-gl=angle",
        "--enable-webgl",
        "--ignore-gpu-blocklist",
        "--ignore-certificate-errors",
      ],
    },
  },
});
