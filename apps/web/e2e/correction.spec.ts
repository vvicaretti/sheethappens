import { expect, test, type Download, type Page } from "@playwright/test";
import fs from "node:fs";
import { chooseInput } from "./helpers";


async function openScore(page: Page): Promise<void> {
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
  await expect(page.locator("#score canvas").first()).toBeVisible({ timeout: 30_000 });
  // both test surfaces must be live before any interaction
  await expect
    .poll(() => page.evaluate(() => window.__sr?.notePoint("sn_0000000001") ?? null), {
      timeout: 30_000,
    })
    .not.toBeNull();
  await expect
    .poll(() => page.evaluate(() => window.__srEdit?.editingRevisionId() ?? null), {
      timeout: 30_000,
    })
    .not.toBeNull();
}

async function clickNote(page: Page, noteId: string): Promise<void> {
  // vexml builds hit geometry for the visible tiled view only: the score
  // must be scrolled into view before clicking notes (what a user does to
  // see the note they are about to edit)
  await page.locator("#score").scrollIntoViewIfNeeded();
  await page.waitForTimeout(300); // let the tiled view settle after scrolling
  const point = await page.evaluate((id) => {
    const p = window.__sr?.notePoint(id);
    if (!p) throw new Error(`no notePoint for ${id}`);
    return p;
  }, noteId);
  await page.mouse.click(point.x, point.y);
}

const editState = (
  page: Page,
): Promise<{
  revisionId: string | null;
  baseVersion: number | null;
  dirty: number;
  canUndo: boolean;
  canRedo: boolean;
  pitch: number | null;
}> =>
  page.evaluate((noteId) => {
    const hook = window.__srEdit;
    return {
      revisionId: hook?.editingRevisionId() ?? null,
      baseVersion: hook?.editingBaseVersion() ?? null,
      dirty: hook?.dirtyCount() ?? -1,
      canUndo: hook?.canUndo() ?? false,
      canRedo: hook?.canRedo() ?? false,
      pitch: hook ? hook.notePitch(noteId) : null,
    };
  }, "sn_0000000001");

test("fix a wrong note, save the revision, reload, export the corrected MusicXML", async ({
  page,
}) => {
  await openScore(page);

  // unedited baseline: the original revision exists, document is clean
  let state = await editState(page);
  expect(state.baseVersion).toBe(1);
  expect(state.dirty).toBe(0);
  expect(state.pitch).toBe(64);
  await expect(page.locator("#revision-count")).toContainText("1 revision");

  // select the wrong note (real pointer click through the vexml canvas)
  await clickNote(page, "sn_0000000001");
  await expect(page.locator("#inspector-note")).toContainText("sn_0000000001");
  await expect(page.locator("#inspector-note")).toContainText("E4");

  // correct the pitch two semitones up: E4 (64) → F#4 (66), undoable locally
  await page.locator("#pitch-up").click();
  await page.locator("#pitch-up").click();
  await expect
    .poll(() => editState(page).then((s) => s.pitch), { timeout: 30_000 })
    .toBe(66);
  state = await editState(page);
  expect(state.dirty).toBe(2);
  expect(state.canUndo).toBe(true);
  await expect(page.locator("#editing-revision")).toContainText("unsaved changes: 2");

  // local undo/redo via mdom history restores the notated state
  await page.locator("#undo-edit").click();
  await expect.poll(() => editState(page).then((s) => s.pitch)).toBe(65);
  await page.locator("#redo-edit").click();
  await expect.poll(() => editState(page).then((s) => s.pitch)).toBe(66);

  // explicit save (no autosave): the tracked op batch becomes a new revision
  await page.locator("#save-revision").click();
  await expect(page.locator("#revision-count")).toContainText("2 revisions");
  await expect(page.locator("#revision-list")).toContainText("edit");
  await expect
    .poll(() => editState(page).then((s) => ({ base: s.baseVersion, dirty: s.dirty })))
    .toEqual({ base: 2, dirty: 0 });

  // reload restores the SAVED state (browser refresh shows the acknowledged
  // edit; the editor shows the corrected pitch)
  await page.reload();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  await expect
    .poll(() => page.evaluate(() => window.__srEdit?.notePitch("sn_0000000001") ?? null), {
      timeout: 30_000,
    })
    .toBe(66);
  state = await editState(page);
  expect(state.baseVersion).toBe(2);
  expect(state.dirty).toBe(0);
  await expect(page.locator("#revision-count")).toContainText("2 revisions");

  // the revision's regenerated MusicXML downloads and carries the corrected
  // pitch (F#4 spelled sharps-only by the exporter)
  const download: Download = await new Promise((resolve) => {
    page.once("download", resolve);
    void page.locator("#download-musicxml").click();
  });
  expect(download.suggestedFilename()).toMatch(/\.musicxml$/);
  const path = await download.path();
  const xml = fs.readFileSync(path!, "utf8");
  expect(xml).toContain("score-partwise");
  expect(xml).toContain("<step>F</step>");
  expect(xml).toContain("<alter>1</alter>");
});

// --- multi-note gesture batching, autosave, stale-revision banner -----

async function editStateFull(
  page: Page,
  noteId = "sn_0000000001",
): Promise<{
  revisionId: string | null;
  baseVersion: number | null;
  dirty: number;
  canUndo: boolean;
  canRedo: boolean;
  pitch: number | null;
  selection: string[];
  pendingClientOpId: string | null;
  autosaveDelayMs: number;
}> {
  return page.evaluate((id) => {
    const hook = window.__srEdit;
    return {
      revisionId: hook?.editingRevisionId() ?? null,
      baseVersion: hook?.editingBaseVersion() ?? null,
      dirty: hook?.dirtyCount() ?? -1,
      canUndo: hook?.canUndo() ?? false,
      canRedo: hook?.canRedo() ?? false,
      pitch: hook ? hook.notePitch(id) : null,
      selection: hook?.selectionIds() ?? [],
      pendingClientOpId: hook?.pendingClientOpId() ?? null,
      autosaveDelayMs: hook?.autosaveDelayMs() ?? -1,
    };
  }, noteId);
}

async function shiftClickNote(page: Page, noteId: string): Promise<void> {
  await page.locator("#score").scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  const point = await page.evaluate((id) => {
    const p = window.__sr?.notePoint(id);
    if (!p) throw new Error(`no notePoint for ${id}`);
    return p;
  }, noteId);
  await page.keyboard.down("Shift");
  await page.mouse.click(point.x, point.y);
  await page.keyboard.up("Shift");
}

test("shift-click multi-note delete batches into ONE revision POST", async ({ page }) => {
  await openScore(page);

  // build the gesture set with real shift-clicks on two notes
  await clickNote(page, "sn_0000000001");
  await expect(page.locator("#multi-selection")).toHaveCount(0); // single selection only
  await shiftClickNote(page, "sn_0000000002");
  await expect(page.locator("#multi-count")).toContainText("2 notes selected");
  let state = await editStateFull(page);
  expect(state.selection).toEqual(["sn_0000000001", "sn_0000000002"]);

  // one gesture = ONE tracked op batch: dirty 1, one undo entry — never one
  // entry (or one revision) per note
  await page.locator("#delete-selected").click();
  await expect
    .poll(() => editStateFull(page).then((s) => ({ dirty: s.dirty, canUndo: s.canUndo })))
    .toEqual({ dirty: 1, canUndo: true });
  state = await editStateFull(page);
  expect(state.selection).toEqual([]); // deleted members leave the gesture set
  await expect(page.locator("#editing-revision")).toContainText("unsaved changes: 1");

  // explicit save: ONE new revision carries the whole gesture
  await page.locator("#save-revision").click();
  await expect(page.locator("#revision-count")).toContainText("2 revisions");
  await expect
    .poll(() => editStateFull(page).then((s) => ({ base: s.baseVersion, dirty: s.dirty })))
    .toEqual({ base: 2, dirty: 0 });

  // the saved revision's document lost exactly the two selected notes — the
  // untouched third (sn_0000000003, staff 2) keeps its onset: deletion leaves
  // rest space and never moves neighbours
  const runId = await page.evaluate(() => location.pathname.split("/").pop()!);
  const list = await page.request.get(`/api/v1/runs/${runId}/revisions`);
  const revisions = (await list.json()) as { id: string; baseVersion: number; kind: string }[];
  expect(revisions).toHaveLength(2);
  expect(revisions[0]!.kind).toBe("edit");
  const document = await page.request.get(
    `/api/v1/runs/${runId}/revisions/${revisions[0]!.id}/document`,
  );
  const survivors = ((await document.json()) as { notes: { id: string; onsetTick: number }[] }).notes;
  expect(survivors.map((n) => n.id)).toEqual(["sn_0000000003"]);
  expect(survivors[0]!.onsetTick).toBe(1920);

  // reload shows the persisted state: the deleted notes are gone, the
  // untouched survivor still plays
  await page.reload();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  await expect
    .poll(
      () =>
        page.evaluate(() => ({
          p1: window.__srEdit?.notePitch("sn_0000000001") ?? null,
          p3: window.__srEdit?.notePitch("sn_0000000003") ?? null,
        })),
      { timeout: 30_000 },
    )
    .toEqual({ p1: null, p3: 55 });
  const afterState = await editStateFull(page);
  expect(afterState.baseVersion).toBe(2);
  expect(afterState.dirty).toBe(0);
});

test("autosave posts the pending batch after idle and survives a reload", async ({ page }) => {
  await openScore(page);

  await clickNote(page, "sn_0000000001");
  await page.locator("#pitch-up").click(); // E4 64 → F 65
  await expect
    .poll(() => editStateFull(page).then((s) => s.pitch), { timeout: 30_000 })
    .toBe(65);

  // no explicit save: the debounced autosave posts the pending batch itself,
  // under a client operation ID (idempotency key)
  await expect
    .poll(() => editStateFull(page).then((s) => s.pendingClientOpId), { timeout: 30_000 })
    .toMatch(/^co_[0-9a-z]{8,}$/);
  await expect(page.locator("#revision-count")).toContainText("2 revisions", { timeout: 30_000 });
  await expect
    .poll(() => editStateFull(page).then((s) => ({ dirty: s.dirty, base: s.baseVersion })))
    .toEqual({ dirty: 0, base: 2 });

  // a browser reload shows the AUTOSAVED state — nothing was lost
  await page.reload();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  await expect
    .poll(() => page.evaluate(() => window.__srEdit?.notePitch("sn_0000000001") ?? null), {
      timeout: 30_000,
    })
    .toBe(65);
  const state = await editStateFull(page);
  expect(state.baseVersion).toBe(2);
  expect(state.dirty).toBe(0);
});

test("a stale save stops autosave and offers reload, never last-write-wins", async ({ page }) => {
  await openScore(page);

  // a competing save lands server-side while this workspace keeps editing
  const runId = await page.evaluate(() => location.pathname.split("/").pop()!);
  const list = await page.request.get(`/api/v1/runs/${runId}/revisions`);
  const revisions = (await list.json()) as { id: string; baseVersion: number }[];
  const parent = revisions[0]!;
  const competing = await page.request.post(`/api/v1/runs/${runId}/revisions`, {
    data: {
      parentRevisionId: parent.id,
      baseVersion: parent.baseVersion,
      operations: [{ type: "setPitch", noteId: "sn_0000000002", pitch: 70 }],
    },
  });
  expect(competing.status()).toBe(201);

  // the local workspace still edits the stale base: the debounced autosave
  // fires once, gets the 409, STOPS (no retry against the moved base), and
  // the banner offers Reload — never last-write-wins, no revision created
  await clickNote(page, "sn_0000000001");
  await page.locator("#pitch-up").click();
  await expect
    .poll(() => editStateFull(page).then((s) => s.dirty), { timeout: 30_000 })
    .toBe(1);
  await expect(page.locator("#stale-banner")).toBeVisible({ timeout: 30_000 });
  await expect(page.locator("#save-revision")).toBeDisabled();
  // the 409 created NO revision: server-side the competing save is the only edit
  const afterList = await page.request.get(`/api/v1/runs/${runId}/revisions`);
  expect(((await afterList.json()) as unknown[]).length).toBe(2);
  // the retried autosave stays stopped: the pending batch is not re-posted
  await page.waitForTimeout(2 * (await editStateFull(page)).autosaveDelayMs);
  const stillList = await page.request.get(`/api/v1/runs/${runId}/revisions`);
  expect(((await stillList.json()) as unknown[]).length).toBe(2);

  // the offered Reload discards the local (unsavable) edits and re-opens the
  // newest revision — never last-write-wins
  await page.locator("#reload-revision").click();
  await expect
    .poll(() => editStateFull(page).then((s) => ({ base: s.baseVersion, dirty: s.dirty })), {
      timeout: 60_000,
    })
    .toEqual({ base: 2, dirty: 0 });
  await expect(page.locator("#stale-banner")).toHaveCount(0);
  await expect(page.locator("#revision-count")).toContainText("2 revisions");
});

// --- correction slice: staff moves + enharmonic respelling -------

// staff + spelling facts through the editing hook (documented test surface)
const spellingState = (
  page: Page,
  noteId = "sn_0000000001",
): Promise<{ staff: number | null; accidental: string | null; pitch: number | null }> =>
  page.evaluate((id) => {
    const hook = window.__srEdit;
    return {
      staff: hook?.noteStaff(id) ?? null,
      accidental: hook?.noteAccidental(id) ?? null,
      pitch: hook?.notePitch(id) ?? null,
    };
  }, noteId);

test("move a note to the other staff and respell C#4 as Db4: save, reload, export reflects it", async ({
  page,
}) => {
  await openScore(page);

  // fixture note sn_0000000001 is E4 (64) on staff 1
  await clickNote(page, "sn_0000000001");
  await expect(page.locator("#inspector-note")).toContainText("sn_0000000001");

  // respell requires a black-key pitch class first: pitch-up twice → F#4 (66)
  await page.locator("#pitch-up").click();
  await page.locator("#pitch-up").click();
  await expect
    .poll(() => spellingState(page).then((s) => s.pitch))
    .toBe(66);

  // the spelling select offers the enharmonic pair for F#4; respell → Gb4
  const options = await page.locator("#accidental-select option").allTextContents();
  expect(options.some((o) => o.includes("sharp"))).toBe(true);
  expect(options.some((o) => o.includes("flat"))).toBe(true);
  await page.locator("#accidental-select").selectOption("flat");
  await expect
    .poll(() => spellingState(page).then((s) => s.accidental))
    .toBe("flat");
  await expect(page.locator("#inspector-note")).toContainText("Gb4");

  // move the note to the bass staff (one tracked op per gesture)
  await page.locator("#set-staff").click();
  await expect
    .poll(() => spellingState(page).then((s) => s.staff))
    .toBe(2);
  // the respell survived the staff move (independent facts)
  const after = await spellingState(page);
  expect(after.pitch).toBe(66);
  expect(after.accidental).toBe("flat");
  await expect(page.locator("#editing-revision")).toContainText("unsaved changes: 4");

  // explicit save → new revision; reload restores the saved state
  await page.locator("#save-revision").click();
  await expect(page.locator("#revision-count")).toContainText("2 revisions");
  await page.reload();
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });
  await expect
    .poll(() => spellingState(page), { timeout: 30_000 })
    .toEqual({ staff: 2, accidental: "flat", pitch: 66 });

  // the persisted revision's exported MusicXML carries the respelling (Gb4:
  // step G / alter -1, printed flat glyph) and the staff-2 voice (voice 5)
  const runId = await page.evaluate(() => location.pathname.split("/").pop()!);
  const revisions = await (await page.request.get(`/api/v1/runs/${runId}/revisions`)).json();
  const document_ = await page.request.get(
    `/api/v1/runs/${runId}/revisions/${revisions[0]!.id}/document`,
  );
  const note = ((await document_.json()) as {
    notes: { id: string; staff: number; pitch: number; writtenAccidental: string }[];
  }).notes.find((n) => n.id === "sn_0000000001")!;
  expect(note).toMatchObject({ staff: 2, pitch: 66, writtenAccidental: "flat" });

  const download: Download = await new Promise((resolve) => {
    page.once("download", resolve);
    void page.locator("#download-musicxml").click();
  });
  const xml = fs.readFileSync((await download.path())!, "utf8");
  // fixture notes are dotted eighths at the flow's 120 bpm (720 ticks)
  expect(xml).toContain(
    '<note id="sn_0000000001"><pitch><step>G</step><alter>-1</alter><octave>4</octave></pitch><duration>720</duration><voice>5</voice><type>eighth</type><dot /><accidental>flat</accidental><staff>2</staff></note>',
  );
});
