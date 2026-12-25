import { expect, test } from "@playwright/test";
import { chooseInput } from "./helpers";


test("playback advances the cursor and surfaces provenance ids", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");
  await chooseInput(page, "audio");

  await page.locator("#bpm-input").fill("120");
  // The generated fixture path is exported by playwright.config.ts (Task 1).
  const wav = process.env.SHEETRIGHT_E2E_WAV;
  if (!wav) throw new Error("SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");
  await page.locator("#audio-input").setInputFiles(wav);
  // explicit submission: picking a file only stages it
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", {
    timeout: 90_000,
  });

  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });

  const before = await page.locator("#provenance").textContent();
  await page.locator("#play-score").click();
  await expect
    .poll(async () => page.locator("#provenance").textContent(), { timeout: 30_000 })
    .not.toBe(before);
  await expect(page.locator("#provenance")).toContainText("pn_", { timeout: 30_000 });
});
