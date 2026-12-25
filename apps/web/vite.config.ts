import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { pdaServiceWorkerPlugin } from "./sw-plugin.ts";

export default defineConfig({
  plugins: [react(), pdaServiceWorkerPlugin()],
  server: {
    proxy: {
      "/api": {
        target: "https://localhost:9444",
        changeOrigin: true,
        secure: false,
        ws: true,
        proxyTimeout: 30000,
      },
    },
  },
});
