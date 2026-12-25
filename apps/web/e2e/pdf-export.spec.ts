import { expect, test } from "@playwright/test";
import { chooseInput } from "./helpers";


async function pdfCapabilityOn(): Promise<boolean> {
  const apiPort = process.env.SHEETRIGHT_E2E_API_PORT ?? "8000";
  const res = await fetch(`http://127.0.0.1:${apiPort}/api/v1/system/capabilities`);
  const caps = (await res.json()) as { pdfExport?: boolean };
  return caps.pdfExport === true;
}

test("run succeeds → Download PDF appears (capability on) and downloads a .pdf", async ({ page }) => {
  test.skip(!(await pdfCapabilityOn()), "pdfExport capability off — no MuseScore CLI on this host");

  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");
  await chooseInput(page, "audio");

  await page.locator("#bpm-input").fill("120");
  const wav = process.env.SHEETRIGHT_E2E_WAV;
  if (!wav) throw new Error("SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");
  await page.locator("#audio-input").setInputFiles(wav);
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", {
    timeout: 90_000,
  });

  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });

  // accessible name matches the other export buttons; the click downloads
  // the SAVED revision's on-demand PDF (not a publish-time artefact)
  const pdfButton = page.locator("#download-pdf");
  await expect(pdfButton).toBeVisible();
  await expect(pdfButton).toHaveAccessibleName("Download PDF");
  const downloadPromise = page.waitForEvent("download");
  await pdfButton.click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.pdf$/);
});
