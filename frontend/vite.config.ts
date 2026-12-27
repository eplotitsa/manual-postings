import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";

// Версия берётся из backend/app/version.py — один источник для сервера и интерфейса
const version = /VERSION\s*=\s*"([^"]+)"/.exec(readFileSync("../backend/app/version.py", "utf8"))![1];

export default defineConfig({
  plugins: [react()],
  define: { __APP_VERSION__: JSON.stringify(version), __BUILD_TIME__: JSON.stringify(new Date().toISOString()) },
  server: { port: 5173, proxy: { "/api": "http://127.0.0.1:8000" } },
  build: { outDir: "../backend/static", emptyOutDir: true },
});
