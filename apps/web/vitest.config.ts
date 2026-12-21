import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Product unit tests only: the Playwright specs
// under e2e/ run under the Playwright runner and must never be collected by
// Vitest's default `**/*.spec.ts` include.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "node",
    include: ["src/**/*.{test,spec}.{ts,tsx}"],
    exclude: ["e2e/**", "node_modules/**", "dist/**", "test-results/**"],
  },
});
