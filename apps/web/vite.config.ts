import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  server: {
    proxy: {
      "/api": {
        target: loadEnv(mode, ".", "PDA_").PDA_API_ORIGIN ?? "http://127.0.0.1:8000",
        proxyTimeout: 10000,
      },
    },
  },
}));
