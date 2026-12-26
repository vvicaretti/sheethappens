import { defineConfig, devices } from "@playwright/test";

const baseURL = "http://127.0.0.1:53113";

export default defineConfig({
  testDir: "./freenet-e2e",
  timeout: 60_000,
  use: { baseURL },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "webkit", use: { ...devices["Desktop Safari"] } },
  ],
  webServer: {
    command: "npm run preview -- --mode freenet --host 127.0.0.1 --port 53113 --strictPort",
    url: baseURL,
    reuseExistingServer: false,
  },
});
