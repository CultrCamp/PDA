import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";
import { pdaServiceWorkerPlugin } from "./sw-plugin.ts";

export default defineConfig(({ mode }) => ({
  plugins: [react(), pdaServiceWorkerPlugin()],
  server: {
    proxy: {
      "/api": {
        target: loadEnv(mode, ".", "PDA_").PDA_API_ORIGIN ?? "http://127.0.0.1:8000",
        ws: true,
        proxyTimeout: 10000,
      },
    },
  },
}));
