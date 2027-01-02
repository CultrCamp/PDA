import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  // Specs with a dedicated self-harness config are excluded so the default
  // suite only runs the real-server specs without duplicating dedicated runs.
  testIgnore: [
    "appearance.spec.ts",
    "auth.spec.ts",
    "avatar.spec.ts",
    "capture.spec.ts",
    "character-switch.spec.ts",
    "diagnostics.spec.ts",
    "diagnostics-settings.spec.ts",
    "diagnostics-limits.spec.ts",
    "inbox.spec.ts",
    "integrations.spec.ts",
    "issue32-*.spec.ts",
    "licenses.spec.ts",
    "mail-mcp.spec.ts",
    "notification-settings.spec.ts",
    "providers.spec.ts",
    "pwa-history.spec.ts",
    "responsive-layout.spec.ts",
    "server-timezone.spec.ts",
    "settings-ui.spec.ts",
    "voice.spec.ts",
  ],
  workers: 1,
  fullyParallel: false,
  timeout: 180_000,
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
