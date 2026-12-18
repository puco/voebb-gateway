/// <reference types="vitest/config" />
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Built into the Python package: FastAPI serves it at /app (src/gateway/spa.py).
// `npm run dev` proxies /web (API, covers, fonts) to a running gateway - e.g. the demo:
//   uv run python scripts/demo.py   (http://localhost:8097, no login, made-up data)
const backend = process.env.VOEBB_BACKEND ?? "http://localhost:8097";

export default defineConfig({
  base: "/app/",
  plugins: [react()],
  build: {
    outDir: fileURLToPath(new URL("../src/gateway/spa", import.meta.url)),
    emptyOutDir: true,
    target: "es2022",
    sourcemap: true,
  },
  server: {
    port: 5173,
    proxy: { "/web": { target: backend, changeOrigin: false } },
    fs: { allow: [".", "../src/gateway/locales"] },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test-setup.ts"],
    passWithNoTests: true,
    globals: true,
  },
});
