import { defineConfig } from "@playwright/test";

const channel = process.env.PDA_PLAYWRIGHT_CHANNEL || undefined;

export default defineConfig({
  testDir: "e2e",
  testMatch: "avatar.spec.ts",
  use: {
    baseURL: "http://127.0.0.1:4173",
    browserName: "chromium",
    channel,
    launchOptions: {
      args: ["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist"],
    },
  },
  webServer: {
    command: "npm run preview -- --host 127.0.0.1 --port 4173",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: false,
    timeout: 20_000,
  },
});

process.env.PDA_AVATAR_STANDALONE = "1";
