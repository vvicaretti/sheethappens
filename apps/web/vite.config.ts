import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { execFileSync } from "node:child_process";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

const apiPort = process.env.SHEETRIGHT_PORT ?? "8000";
const webPort = Number(process.env.SHEETRIGHT_WEB_PORT ?? "53012");
const appVersion = execFileSync("git", ["describe", "--tags", "--always"], { encoding: "utf8" }).trim();

function freenetAssets(): Plugin {
  const require = createRequire(import.meta.url);
  const modelRoot = dirname(require.resolve("@spotify/basic-pitch/package.json"));
  const appPublic = new URL("./public/", import.meta.url);

  return {
    name: "sheet-happens-freenet-assets",
    generateBundle() {
      for (const file of [
        "brand/icon.svg", "brand/favicon.ico", "brand/favicon.svg", "brand/apple-touch-icon.png",
        "brand/hero/hero-transcription-768.webp", "brand/hero/hero-transcription-1200.webp",
        "brand/hero/hero-transcription-1536.webp",
        "fonts/Bravura.woff2", "fonts/BravuraCommon.woff2", "theme-bootstrap.js",
      ]) {
        this.emitFile({ type: "asset", fileName: file, source: readFileSync(new URL(file, appPublic)) });
      }
      this.emitFile({
        type: "asset", fileName: "fonts/OFL.txt",
        source: readFileSync(new URL("../../docs/licensing/texts/Bravura-OFL.txt", import.meta.url)),
      });
      for (const file of ["model.json", "group1-shard1of1.bin"]) {
        this.emitFile({ type: "asset", fileName: `models/${file}`, source: readFileSync(join(modelRoot, "model", file)) });
      }
      this.emitFile({ type: "asset", fileName: "models/LICENSE", source: readFileSync(join(modelRoot, "LICENSE")) });
    },
  };
}

export default defineConfig(({ mode }) => ({
  base: mode === "freenet" ? "./" : "/",
  define: { __APP_VERSION__: JSON.stringify(appVersion) },
  plugins: [react(), ...(mode === "freenet" ? [freenetAssets()] : [])],
  build: {
    license: { fileName: "dependencies.md" },
    outDir: mode === "freenet" ? "dist-freenet" : "dist",
    copyPublicDir: mode !== "freenet",
  },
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
}));
