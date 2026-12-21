import { expect, test } from "@playwright/test";


test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
  },
});

test("mic take → staged → run succeeds → score renders", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");

  // enable-on-gesture: the fake UI flag auto-grants the permission prompt
  await page.locator("#mic-enable").click();
  await expect(page.locator("#mic-record-start")).toBeVisible();

  // record a couple of seconds of the fake device's tone
  await page.locator("#mic-record-start").click();
  await expect(page.locator("#mic-elapsed")).toContainText("recording 0:0", { timeout: 5_000 });
  await page.waitForTimeout(2_000);
  await page.locator("#mic-record-stop").click();
  await expect(page.locator("#mic-take-summary")).toContainText("take.webm");
  await expect(page.locator("#mic-take-summary")).not.toContainText("truncated");

  // staging: composition mode is the DEFAULT for an audio take; Submit
  // uploads take.webm through the same two-step flow as a picked file
  await page.locator("#mic-stage-take").click();
  await expect(page.locator("#file-selected")).toHaveAttribute("data-name", "take.webm");
  await expect(page.locator("#mode-select")).toHaveValue("composition");

  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", {
    timeout: 90_000,
  });
  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
});

test("a mic capture pairs with an already-staged MIDI take", async ({
  page,
}) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");

  const midi = process.env.SHEETRIGHT_E2E_MIDI;
  if (!midi) throw new Error("SHEETRIGHT_E2E_MIDI is not set — run via npm run test:e2e");

  // stage the MIDI take first: performance mode, MIDI note source
  await page.locator("#audio-input").setInputFiles(midi);
  await expect(page.locator("#mode-select")).toHaveValue("performance");

  // the capture is then the PAIRED audio take, not the primary
  await page.locator("#mic-enable").click();
  await expect(page.locator("#mic-record-start")).toBeVisible();
  await page.locator("#mic-record-start").click();
  await expect(page.locator("#mic-elapsed")).toContainText("recording 0:0", { timeout: 5_000 });
  await page.waitForTimeout(1_500);
  await page.locator("#mic-record-stop").click();
  await page.locator("#mic-stage-take").click();
  await expect(page.locator("#pair-selected")).toHaveAttribute("data-name", "take.webm");
  await expect(page.locator("#mode-select")).toHaveValue("performance");

  // performance run: MIDI note source + paired audio take, both upload
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", {
    timeout: 90_000,
  });
  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  // the paired take is bound (RunOut.assetId): original playback stays live
  await expect(page.locator("#play-original")).toBeEnabled();
});
