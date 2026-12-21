import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";


// Provenance on MIDI-sourced runs: the canonical
// score's sn_* notes carry source_performance_note_ids preserved from the
// importer's pn_* ids (one-to-one), and for a run with a paired audio take
// the provenance controller seeks/loops THAT take — no `normalised` artefact
// exists for a MIDI run, so the audio element is bound to the paired asset.
// Smoke-MIDI timeline (2 bars @96 bpm then @120 bpm, 0.45-beat notes):
//   pn_1 [0, 0.28125] → window [0, 0.481]      (SOURCE_PAD_SEC 0.2)
//   pn_6 [2.5, 2.725] → window [2.3, 2.925]   (beat 4.0 is 2.5 s at 96 bpm —
//                                              the tempo map lives in the
//                                              performance document seconds)
//   pn_9 [3.5, 3.725] → interval [3.3, …] is beyond the 3 s paired take →
//                                              the weak-confidence notice.

type MediaState = { currentTime: number; paused: boolean };

const hookState = (page: Page): Promise<{ selectedNoteId: string | null; loopWindow: { startSec: number; endSec: number } | null; message: string | null }> =>
  page.evaluate(() => ({
    selectedNoteId: window.__sr?.selectedNoteId ?? null,
    loopWindow: window.__sr?.loopWindow ?? null,
    message: window.__sr?.message ?? null,
  }));

const mediaState = (page: Page): Promise<MediaState> =>
  page.evaluate(() => {
    const el = document.querySelector<HTMLAudioElement>("#original-audio");
    if (!el) throw new Error("no #original-audio element");
    return { currentTime: el.currentTime, paused: el.paused };
  });

/** Sample the transport over ~1.3 s and report the extremes. */
async function sampleMedia(page: Page, samples = 8): Promise<{ min: number; max: number; paused: boolean[] }> {
  const times: number[] = [];
  const paused: boolean[] = [];
  for (let i = 0; i < samples; i += 1) {
    const s = await mediaState(page);
    times.push(s.currentTime);
    paused.push(s.paused);
    await page.waitForTimeout(180);
  }
  return { min: Math.min(...times), max: Math.max(...times), paused };
}

async function clickNote(page: Page, noteId: string): Promise<void> {
  const point = await page.evaluate((id) => {
    const p = window.__sr?.notePoint(id);
    if (!p) throw new Error(`no notePoint for ${id}`);
    return p;
  }, noteId);
  await page.mouse.click(point.x, point.y);
}

test("midi take with paired audio → run succeeds → score renders → midi_source download", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");

  const midi = process.env.SHEETRIGHT_E2E_MIDI;
  const wav = process.env.SHEETRIGHT_E2E_WAV;
  if (!midi || !wav) throw new Error("SHEETRIGHT_E2E_MIDI/SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");

  // a MIDI take IS a performance run: picking one in the default composition
  // mode flips the mode before anything uploads
  await page.locator("#audio-input").setInputFiles(midi);
  await expect(page.locator("#mode-select")).toHaveValue("performance");
  await expect(page.locator("#file-selected")).toHaveAttribute("data-kind", "midi");
  await expect(page.locator("#pairing-state")).toContainText(`${midi.split("/").pop()} is the MIDI note source`);

  // optional second picker: the paired audio take, staged before Submit
  await page.locator("#audio-pair-input").setInputFiles(wav);
  await expect(page.locator("#pair-selected")).toHaveAttribute("data-name", wav.split("/").pop()!);
  await expect(page.locator("#pairing-state")).toContainText(`paired with audio take ${wav.split("/").pop()}`);

  // explicit submission: uploads (MIDI then paired audio) + run creation
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", { timeout: 90_000 });

  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  await expect(page.locator("#score canvas").first()).toBeVisible({ timeout: 30_000 });
  // the paired take is bound (RunOut.assetId): original playback stays live
  await expect(page.locator("#play-original")).toBeEnabled();
  await expect(page.locator("#original-audio-notice")).toHaveCount(0);

  // byte-exact original MIDI export: fetch + blob download
  const downloadPromise = page.waitForEvent("download");
  await page.locator("#download-midi_source").click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/-source\.mid$/);
});

test("paired-audio MIDI run: note selection seeks/loops the paired take on the performance timeline", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");

  const midi = process.env.SHEETRIGHT_E2E_MIDI;
  const wav = process.env.SHEETRIGHT_E2E_WAV;
  if (!midi || !wav) throw new Error("SHEETRIGHT_E2E_MIDI/SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");

  await page.locator("#audio-input").setInputFiles(midi);
  await expect(page.locator("#mode-select")).toHaveValue("performance");
  await page.locator("#audio-pair-input").setInputFiles(wav);
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", { timeout: 90_000 });

  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  await expect(page.locator("#score canvas").first()).toBeVisible({ timeout: 30_000 });
  await expect
    .poll(() => page.evaluate(() => window.__sr?.notePoint("sn_0000000001") ?? null), {
      timeout: 30_000,
    })
    .not.toBeNull();

  // the managed original-audio element IS the uploaded paired take, byte for
  // byte: a MIDI run records no `normalised` artefact, so provenance windows
  // are seeked/looped on the paired asset's own timeline
  const wavBytes = fs.readFileSync(wav);
  await expect
    .poll(async () =>
      page.evaluate(async () => {
        const el = document.querySelector<HTMLAudioElement>("#original-audio");
        if (!el?.src) return -1;
        return (await (await fetch(el.src)).blob()).size;
      }))
    .toBe(wavBytes.length);

  // sn_1 → pn_1 [0, 0.28125] → padded/clamped window [0, 0.481]
  await clickNote(page, "sn_0000000001");
  // the loop message embeds the preserved pn_* source id (the panel shows
  // either the selection message or the source-notes fallback, never both)
  await expect(page.locator("#provenance")).toContainText("loop: pn_0000000001 0.00–0.48", {
    timeout: 5_000,
  });
  expect(await hookState(page)).toEqual({
    selectedNoteId: "sn_0000000001",
    loopWindow: { startSec: 0, endSec: 0.481 },
    message: "loop: pn_0000000001 0.00–0.48",
  });

  // transport: seeked to the loop start on the paired take and playing…
  await expect
    .poll(async () => (await mediaState(page)).currentTime, { timeout: 3_000 })
    .toBeLessThan(0.3);
  expect((await mediaState(page)).paused).toBe(false);
  // …and looping: the position never escapes the loop window while it is armed
  const first = await sampleMedia(page);
  expect(first.paused.every((p) => !p)).toBe(true);
  expect(first.max).toBeLessThan(1.0); // window end 0.481 + timeupdate slack

  // wait for the first loop to rewind so the re-seek below is a jump UP
  await expect
    .poll(async () => (await mediaState(page)).currentTime, { timeout: 5_000 })
    .toBeLessThan(0.25);

  // sn_6 → pn_6: beat 4.0 is 2.5 s (96 bpm first half) → window [2.3, 2.925].
  // The window seconds carry the 96→120 bpm tempo map — the loop runs on the
  // performance document's timeline, not a normalised artefact's.
  await clickNote(page, "sn_0000000006");
  await expect(page.locator("#provenance")).toContainText("loop: pn_0000000006 2.30–2.92", {
    timeout: 5_000,
  });
  expect(await hookState(page)).toEqual({
    selectedNoteId: "sn_0000000006",
    loopWindow: { startSec: 2.3, endSec: 2.925 },
    message: "loop: pn_0000000006 2.30–2.92",
  });
  const after = await mediaState(page);
  expect(after.paused).toBe(false);
  expect(after.currentTime).toBeGreaterThan(2.0); // the re-seek jumped up

  // sn_9's source interval starts at 3.3 s — beyond the 3 s paired take:
  // the documented weak-confidence notice, not a hung loop
  await clickNote(page, "sn_0000000009");
  await expect(page.locator("#provenance")).toContainText(
    "weak confidence: source interval for sn_0000000009 is outside the media bounds",
    { timeout: 5_000 },
  );
  expect(await hookState(page)).toEqual({
    selectedNoteId: "sn_0000000009",
    loopWindow: null,
    message: "weak confidence: source interval for sn_0000000009 is outside the media bounds",
  });
});

test("midi-only take: run succeeds, original playback disabled with notice, source download works", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");

  const midi = process.env.SHEETRIGHT_E2E_MIDI;
  if (!midi) throw new Error("SHEETRIGHT_E2E_MIDI is not set — run via npm run test:e2e");

  await page.locator("#audio-input").setInputFiles(midi);
  await expect(page.locator("#mode-select")).toHaveValue("performance");
  await expect(page.locator("#pairing-state")).toContainText("(no paired audio take)");
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", { timeout: 90_000 });

  await page.locator("#open-score").click();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  // no `normalised` artefact and no paired take: hide nothing silently — the
  // button is disabled with an explicit notice
  await expect(page.locator("#play-original")).toBeDisabled();
  await expect(page.locator("#original-audio-notice")).toContainText("no paired audio take");
  // selecting a note states the loop is unavailable instead of hanging on
  // "loading media metadata…" for a sourceless audio element
  await expect(page.locator("#provenance")).toContainText("no active provenance");
  await clickNote(page, "sn_0000000001");
  await expect(page.locator("#provenance")).toContainText(
    "no paired audio take — source loop unavailable for this MIDI-only run",
    { timeout: 5_000 },
  );
  expect(await hookState(page)).toEqual({
    selectedNoteId: "sn_0000000001",
    loopWindow: null,
    message: "no paired audio take — source loop unavailable for this MIDI-only run",
  });

  const downloadPromise = page.waitForEvent("download");
  await page.locator("#download-midi_source").click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/-source\.mid$/);
});

test("malformed MIDI fails the run with a meaningful error and retry", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");

  // junk bytes with a .mid name: the server classifies the asset as `midi`,
  // the importer rejects it with the stable MIDI_MALFORMED code (never a 500)
  await page.locator("#audio-input").setInputFiles({
    name: "broken.mid",
    mimeType: "audio/midi",
    buffer: Buffer.from("this is not a Standard MIDI File"),
  });
  await expect(page.locator("#mode-select")).toHaveValue("performance");
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "failed", { timeout: 90_000 });
  // the failed event's stable code surfaces on the failed-run alert
  await expect(page.locator("#run-error")).toContainText("MIDI_MALFORMED", { timeout: 30_000 });

  await page.locator("#open-run").click();
  await expect(page.locator("#run-error")).toContainText("MIDI_MALFORMED", { timeout: 30_000 });
  // the retry affordance rides the same failed-run path as audio runs
  await expect(page.locator("#retry-run")).toBeVisible();
});
