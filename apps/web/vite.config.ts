import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const apiPort = process.env.SHEETRIGHT_PORT ?? "8000";
const webPort = Number(process.env.SHEETRIGHT_WEB_PORT ?? "53012");

export default defineConfig({
  plugins: [react()],
  build: { license: { fileName: "dependencies.md" } },
  server: {
    host: "127.0.0.1",
    port: webPort,
    strictPort: true,
    proxy: { "/api": `http://127.0.0.1:${apiPort}`, "/healthz": `http://127.0.0.1:${apiPort}` },
  },
  preview: {
    host: "127.0.0.1",
    port: webPort,
    strictPort: true,
  },
});
