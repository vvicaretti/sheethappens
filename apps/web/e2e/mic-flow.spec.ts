import { expect, test } from "@playwright/test";
import { chooseInput } from "./helpers";


test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
  },
});

test("mic take → staged → run succeeds → score renders", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");
  await chooseInput(page, "mic");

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

  // staging: the capture becomes the primary take, ready for transcription
  await page.locator("#mic-stage-take").click();
  await expect(page.locator("#mic-stage-take")).toHaveAttribute("data-staged", "true");
  await expect(page.locator("#mic-stage-hint")).toContainText("Press Submit below to upload and transcribe");
  await expect(page.getByText(/Composition detects notes in a microphone recording/)).toBeVisible();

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
  await chooseInput(page, "midi");

  const midi = process.env.SHEETRIGHT_E2E_MIDI;
  if (!midi) throw new Error("SHEETRIGHT_E2E_MIDI is not set — run via npm run test:e2e");

  // stage the MIDI take first: performance mode, MIDI note source
  await page.locator("#audio-input").setInputFiles(midi);

  // the paired-audio section also allows a microphone take
  await page.locator("#mic-enable").click();
  await expect(page.locator("#mic-record-start")).toBeVisible();
  await page.locator("#mic-record-start").click();
  await expect(page.locator("#mic-elapsed")).toContainText("recording 0:0", { timeout: 5_000 });
  await page.waitForTimeout(1_500);
  await page.locator("#mic-record-stop").click();
  await page.locator("#mic-stage-take").click();
  await expect(page.locator("#pair-selected")).toHaveAttribute("data-name", "take.webm");
  await expect(page.getByText(/Performance uses the notes and timing already recorded/)).toBeVisible();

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
