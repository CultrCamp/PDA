import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  testMatch: "appearance.spec.ts",
  workers: 1,
  fullyParallel: false,
  timeout: 180_000,
  // Visual regression tolerances follow docs/COLOR_SCHEME.md §9: <= 0.2% diff
  // pixels (maxDiffPixelRatio) with a per-channel color threshold of 0.008
  // (~2/255), animations and caret pinned, CSS-pixel scaling, and platform
  // isolated snapshot directories so OS font/anti-aliasing differences never
  // cross-compare.
  expect: {
    timeout: 20_000,
    toHaveScreenshot: {
      animations: "disabled",
      caret: "hide",
      scale: "css",
      maxDiffPixelRatio: 0.002,
      threshold: 0.008,
      timeout: 20_000,
    },
  },
  snapshotPathTemplate: "{testDir}/__screenshots__/{platform}/{arg}{ext}",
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
