import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Mini App раздаёт api по /app/. В dev — Vite с прокси API на локальный api.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  server: {
    proxy: { "/api": "http://localhost:8000" },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
  },
  test: {
    environment: "jsdom",
    setupFiles: ["src/test/setup.ts"],
    restoreMocks: true,
  },
});
