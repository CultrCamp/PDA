import { readFileSync } from "node:fs";
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  testIgnore: [
    "auth.spec.ts",
    "voice.spec.ts",
    "capture.spec.ts",
    "diagnostics.spec.ts",
    "diagnostics-settings.spec.ts",
    "diagnostics-limits.spec.ts",
    "issue32-*.spec.ts",
  ],
  use: {
    baseURL: "http://localhost:8080",
    browserName: "chromium",
    launchOptions: {
      args: ["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist"],
    },
    httpCredentials: {
      username: "fixture",
      password: readFileSync("../../deploy/.smoke-secrets/owner-password", "utf8").trim(),
    },
  },
});
