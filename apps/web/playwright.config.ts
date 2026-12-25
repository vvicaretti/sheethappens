import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

// Starts the API (fake engine) + worker + the vite dev server, then
// drives the full flow.
//
// Isolation rules:
// - API and worker share ONE fresh per-run data dir (same sqlite + artefacts);
//   the DB path is ALSO set explicitly inside it, so a developer's
//   SHEETRIGHT_DATA_DIR / SHEETRIGHT_DB_PATH overrides cannot leak through the
//   inherited environment and bypass fresh-data isolation.
// - The config module is evaluated by the runner AND each test worker: only
//   the first evaluation creates storage (and arms its cleanup); the rest
//   reuse it via the SHEETRIGHT_E2E_DATA_DIR marker, never re-derived from a
//   caller-supplied fixture path.
// - reuseExistingServer: false — an unrelated server already bound to these
//   ports must fail the run loudly, never be reused as the system under test.
//
// Cross-browser projects: the full suite runs on the three
// Playwright engines (chromium, firefox, webkit). mic-flow is chromium-only:
// its fake media device + auto-granted permission flags (--use-fake-ui-
// for-media-stream et al.) are Chromium launch args that Firefox rejects as
// unknown and that WebKit silently ignores, so the mic take cannot be faked
// there — Web MIDI/mic hardware specifics are covered by the in-app notices
// and manual testing, not by fake-device e2e.
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const apiPort = Number(process.env.SHEETRIGHT_E2E_API_PORT ?? "8000");
const workerPort = Number(process.env.SHEETRIGHT_E2E_WORKER_PORT ?? "8100");
const webPort = Number(process.env.SHEETRIGHT_E2E_WEB_PORT ?? "53012");

// Let each local E2E server and the Vite proxy share configurable ports, so a
// developer can run the isolated suite beside an existing Compose instance.
process.env.SHEETRIGHT_PORT = String(apiPort);
process.env.SHEETRIGHT_WORKER_HEALTH_PORT = String(workerPort);
process.env.SHEETRIGHT_WEB_PORT = String(webPort);

if (!process.env.SHEETRIGHT_E2E_DATA_DIR) {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "sheetright-e2e-data-"));
  process.on("exit", () => fs.rmSync(dataDir, { recursive: true, force: true }));
  process.env.SHEETRIGHT_E2E_DATA_DIR = dataDir;
}
const dataDir = process.env.SHEETRIGHT_E2E_DATA_DIR;

// Deterministic audio fixture, generated fresh per run.
// SHEETRIGHT_E2E_WAV may be supplied externally as a media-only override; test
// storage (data dir + DB) always stays in the owned per-run dir.
const wavPath = process.env.SHEETRIGHT_E2E_WAV ?? path.join(dataDir, "smoke-audio.wav");
if (!process.env.SHEETRIGHT_E2E_WAV) {
  execFileSync(
    "uv",
    ["run", "--python", "3.12", "python", "-m", "scripts.smoke_audio", wavPath],
    { cwd: repoRoot, stdio: "inherit" },
  );
}
process.env.SHEETRIGHT_E2E_WAV = wavPath;

// Deterministic MIDI fixture, generated fresh per run by the
// same scripts.smoke_midi generator the backend gates use — an analog of the
// audio fixture above; never committed.
const midiPath = process.env.SHEETRIGHT_E2E_MIDI ?? path.join(dataDir, "smoke-midi.mid");
if (!process.env.SHEETRIGHT_E2E_MIDI) {
  execFileSync(
    "uv",
    ["run", "--python", "3.12", "python", "-m", "scripts.smoke_midi", midiPath],
    { cwd: repoRoot, stdio: "inherit" },
  );
}
process.env.SHEETRIGHT_E2E_MIDI = midiPath;

const engineEnv = {
  ...process.env,
  SHEETRIGHT_ENGINE: "fake",
  SHEETRIGHT_DATA_DIR: dataDir,
  SHEETRIGHT_DB_PATH: path.join(dataDir, "app.sqlite3"),
};

export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  use: { baseURL: `http://127.0.0.1:${webPort}` },
  projects: [
    { name: "chromium", use: { browserName: "chromium" } },
    {
      name: "firefox",
      use: { browserName: "firefox" },
      testIgnore: "**/mic-flow.spec.ts",
    },
    {
      name: "webkit",
      use: { browserName: "webkit" },
      testIgnore: "**/mic-flow.spec.ts",
    },
  ],
  webServer: [
    {
      command: "npm run web:api",
      cwd: "..", // repo root: web:api is a root script
      url: `http://127.0.0.1:${apiPort}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: engineEnv,
    },
    {
      command: "npm run web:worker",
      cwd: "..",
      url: `http://127.0.0.1:${workerPort}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: engineEnv,
    },
    { command: "npm run dev", url: `http://127.0.0.1:${webPort}`, reuseExistingServer: false, timeout: 60_000 },
  ],
});
