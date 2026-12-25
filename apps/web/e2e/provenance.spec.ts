import { expect, test, type Page } from "@playwright/test";
import { chooseInput } from "./helpers";


type MediaState = { currentTime: number; paused: boolean; ended: boolean };

async function openScore(page: Page): Promise<void> {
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
  await expect(page.locator("#score canvas").first()).toBeVisible({ timeout: 30_000 });
  // the test surface must be live (hook + note points) before any interaction
  await expect
    .poll(() => page.evaluate(() => window.__sr?.notePoint("sn_0000000001") ?? null), {
      timeout: 30_000,
    })
    .not.toBeNull();
}

async function clickNote(page: Page, noteId: string): Promise<void> {
  const point = await page.evaluate((id) => {
    const p = window.__sr?.notePoint(id);
    if (!p) throw new Error(`no notePoint for ${id}`);
    return p;
  }, noteId);
  await page.mouse.click(point.x, point.y);
}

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
    return { currentTime: el.currentTime, paused: el.paused, ended: el.ended };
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

test("selecting a note seeks to the padded loop start and loops; another note re-seeks", async ({ page }) => {
  await openScore(page);

  // first note [0.0, 0.4] → padded/clamped window [0, 0.6]
  await clickNote(page, "sn_0000000001");
  await expect(page.locator("#provenance")).toContainText("Source preview · 0.00–0.60 s", {
    timeout: 5_000,
  });
  expect(await hookState(page)).toEqual({
    selectedNoteId: "sn_0000000001",
    loopWindow: { startSec: 0, endSec: 0.6 },
    message: "Source preview · 0.00–0.60 s",
  });

  // transport: seeked to the loop start and playing…
  await expect
    .poll(async () => (await mediaState(page)).currentTime, { timeout: 3_000 })
    .toBeLessThan(0.3);
  expect((await mediaState(page)).paused).toBe(false);
  // …and looping: the position never escapes the loop window while it is armed
  const first = await sampleMedia(page);
  expect(first.paused.every((p) => !p)).toBe(true);
  expect(first.max).toBeLessThan(1.0); // window end 0.6 + timeupdate slack

  // wait until the first loop has rewound (position well below its end) so the
  // re-seek to the THIRD note's window start (0.8) is a jump UP, observable
  await expect
    .poll(async () => (await mediaState(page)).currentTime, { timeout: 5_000 })
    .toBeLessThan(0.25);

  // third note [1.0, 1.4] → window [0.8, 1.6]: re-seek replaces the loop
  await clickNote(page, "sn_0000000003");
  await expect(page.locator("#provenance")).toContainText("Source preview · 0.80–1.60 s", {
    timeout: 5_000,
  });
  expect(await hookState(page)).toEqual({
    selectedNoteId: "sn_0000000003",
    loopWindow: { startSec: 0.8, endSec: 1.6 },
    message: "Source preview · 0.80–1.60 s",
  });

  // transport: the re-seek landed at the new window's start (a jump up from
  // the first loop's early position), and looping continues inside it
  const after = await mediaState(page);
  expect(after.paused).toBe(false);
  expect(after.currentTime).toBeGreaterThan(0.6); // old loop never plays this high this soon
  const third = await sampleMedia(page);
  expect(third.max).toBeLessThan(1.9); // new window end 1.6 + timeupdate slack
});

test("same-note click toggles the loop off; manual original playback cancels an armed loop", async ({ page }) => {
  await openScore(page);

  // second note [0.5, 0.9] → window [0.3, 1.1]
  await clickNote(page, "sn_0000000002");
  await expect(page.locator("#provenance")).toContainText("Source preview · 0.30–1.10 s", {
    timeout: 5_000,
  });
  // poll, never single-read: a pending play() request leaves paused=true
  // until playback actually starts (CI-runner load can stretch that past a
  // single read). While the loop is armed the rewinder prevents EOF, so the
  // poll cannot be satisfied by a paused-at-end state.
  await expect
    .poll(async () => (await mediaState(page)).paused, { timeout: 5_000 })
    .toBe(false);

  // same note again → loop off, media pauses
  await clickNote(page, "sn_0000000002");
  await expect(page.locator("#provenance")).toContainText("Preview stopped", { timeout: 5_000 });
  expect(await hookState(page)).toEqual({
    selectedNoteId: null,
    loopWindow: null,
    message: "Preview stopped",
  });
  await expect
    .poll(async () => (await mediaState(page)).paused, { timeout: 3_000 })
    .toBe(true);

  // arm the loop again, then manual original playback cancels it (user wins)
  await clickNote(page, "sn_0000000002");
  await expect(page.locator("#provenance")).toContainText("Source preview · 0.30–1.10 s", {
    timeout: 5_000,
  });
  await page.locator("#play-original").click();
  await expect(page.locator("#provenance")).toContainText("Playing original recording", {
    timeout: 5_000,
  });
  expect(await hookState(page)).toEqual({
    selectedNoteId: null,
    loopWindow: null,
    message: "Playing original recording",
  });

  // transport: manual playback keeps the media running — the cancel never
  // pauses it. Poll instead of single-reading, and tolerate end-of-media: on
  // engines whose headless media clock advances (Linux CI Firefox; macOS
  // headless freezes the clock) the 3 s fixture reaches EOF here, and HTML
  // media fires pause+ended at EOF. A WRONG cancel-pause shows paused=true
  // with ended=false, which this poll rejects.
  await expect
    .poll(
      async () => {
        const s = await mediaState(page);
        return !s.paused || s.ended;
      },
      { timeout: 5_000 },
    )
    .toBe(true);

  // the loop is truly detached — probe the controller's rewinder directly.
  // The headless media clock is unreliable on every engine here (macOS
  // freezes it, and after a pause/play churn a real seek can stall forever
  // without ever firing a timeupdate; Linux CI Firefox instead runs it fast
  // enough to reach end-of-media), so wall-clock progress and post-seek
  // events cannot be the evidence. Instead: push the media past the old
  // window end and dispatch a timeupdate — the exact event the rewinder
  // listens on (the same technique the controller unit tests use). An armed
  // rewinder would snap currentTime back to the window start (0.30); a
  // detached one leaves the position alone.
  await page.evaluate(() => {
    const el = document.querySelector("#original-audio") as HTMLAudioElement;
    el.currentTime = 2.2;
    el.dispatchEvent(new Event("timeupdate"));
  });
  const manual = await mediaState(page);
  expect(manual.currentTime).toBeGreaterThanOrEqual(2.0); // no snap-back to 0.30
});
