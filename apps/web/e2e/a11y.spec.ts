import { expect, test, type Page } from "@playwright/test";
import { chooseInput } from "./helpers";


/** Tab forward until the given element holds focus.
 *
 * The walk key is engine-aware: WebKit is the Safari engine,
 * where Tab alone reaches only text-entry controls until the user enables
 * full-keyboard access — Safari's own full walk shortcut is Option+Tab,
 * which WebKit honours in e2e too. That is a browser preference, not a page
 * defect (every control stays keyboard reachable); chromium/firefox walk
 * with plain Tab. The same accommodation applies to the reverse walk. */
function walkKey(): string {
  return test.info().project.name === "webkit" ? "Alt+Tab" : "Tab";
}
function backWalkKey(): string {
  return test.info().project.name === "webkit" ? "Shift+Alt+Tab" : "Shift+Tab";
}

async function tabTo(page: import("@playwright/test").Page, id: string): Promise<void> {
  const key = walkKey();
  await expect
    .poll(
      async () => {
        await page.keyboard.press(key);
        return page.evaluate(() => document.activeElement?.id ?? "");
      },
      { timeout: 10_000, intervals: [80] },
    )
    .toBe(id);
}

/** Tab backward until the given element holds focus.
 *
 * Walks that would need to wrap around the whole document must use this
 * instead of tabTo: Firefox exhausts the in-page tab order by moving focus
 * to the browser chrome (document.body) and resumes on re-entry at the last
 * sequential-focus starting point, so a forward wrap never revisits the
 * earlier controls. Chromium wraps inside the page; the engine difference
 * is browser focus-cycling behaviour, not a page defect — short backward
 * walks inside the same region are well-defined on every engine. */
async function backTabTo(page: import("@playwright/test").Page, id: string): Promise<void> {
  const key = backWalkKey();
  await expect
    .poll(
      async () => {
        await page.keyboard.press(key);
        return page.evaluate(() => document.activeElement?.id ?? "");
      },
      { timeout: 10_000, intervals: [80] },
    )
    .toBe(id);
}

/** A control's CSS box must be at least 44×44 (touch-target size, WCAG
 * 2.5.5) at viewport sizes where touch is the expected input. */
async function expectTouchTarget(page: Page, id: string): Promise<void> {
  const box = await page.locator(`#${id}`).boundingBox();
  expect(box, `#${id} must be laid out to measure its touch target`).not.toBeNull();
  expect(box!.height, `#${id} height`).toBeGreaterThanOrEqual(44);
  expect(box!.width, `#${id} width`).toBeGreaterThanOrEqual(44);
}

/** Every button/input/select must have an accessible name (label element,
 * aria-label/-ledby, or text content). Returns offenders for the assertion. */
async function unnamedControls(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const named = (el: HTMLElement): boolean => {
      if (el.getAttribute("aria-label")?.trim()) return true;
      if (el.getAttribute("aria-labelledby")?.trim()) return true;
      if ("labels" in el && (el as HTMLInputElement).labels?.length) return true;
      if ((el.textContent ?? "").trim().length > 0) return true;
      return false;
    };
    return [...document.querySelectorAll("button, input, select, textarea")]
      .filter((el) => {
        const he = el as HTMLElement;
        return he.getAttribute("type") !== "hidden" && !named(he);
      })
      .map((el) => el.id || el.tagName.toLowerCase());
  });
}

test("primary actions are reachable and operable by keyboard", async ({ page }) => {
  await page.goto("/");

  await tabTo(page, "create-project");
  await page.keyboard.press("Enter"); // create project
  await expect(page.locator("h1")).toContainText("Project p_");

  // The new project flow asks for an input type before showing its controls.
  await tabTo(page, "input-audio");
  await page.keyboard.press("Enter");

  // explicit submission: stage a file, then Submit by keyboard
  await page.locator("#bpm-input").fill("120");
  const wav = process.env.SHEETRIGHT_E2E_WAV;
  if (!wav) throw new Error("SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");
  await page.locator("#audio-input").setInputFiles(wav);
  await tabTo(page, "submit-run");
  await page.keyboard.press("Enter");
  // stage transitions are announced: collect every status observed inside the
  // #run-stage live region while the run progresses to its terminal state
  const seenStatuses = new Set<string>();
  await expect
    .poll(
      async () => {
        seenStatuses.add((await page.getAttribute("#run-stage", "data-status")) ?? "");
        return page.getAttribute("#run-stage", "data-status");
      },
      { timeout: 90_000, intervals: [150] },
    )
    .toBe("succeeded");
  await expect(page.locator("#run-stage")).toHaveAttribute("aria-live", "polite");
  expect(seenStatuses.has("queued")).toBe(true); // the run's first stage
  expect(seenStatuses.size).toBeGreaterThanOrEqual(2); // at least one transition

  await tabTo(page, "open-score");
  await page.keyboard.press("Enter");
  await expect(page.locator("#score-status")).toContainText("score rendered", { timeout: 60_000 });

  // the canvas score is exposed as a labelled image with a visible fallback
  // note (its canvases carry no semantics of their own), and the workspace
  // status line is a live region (loading → rendered transitions announced)
  await expect(page.locator("#score")).toHaveAttribute("role", "img");
  expect((await page.locator("#score").getAttribute("aria-label"))?.trim().length ?? 0).toBeGreaterThan(0);
  await expect(page.locator("#score-canvas-note")).toBeVisible();
  await expect(page.locator("#score-status")).toHaveAttribute("aria-live", "polite");

  // playback by keyboard: the cursor must walk the timeline (provenance ids)
  await tabTo(page, "play-score");
  await page.keyboard.press("Enter");
  await expect(page.locator("#provenance")).toContainText("pn_", { timeout: 30_000 });

  // export by keyboard: Enter triggers the artefact download
  const downloadPromise = page.waitForEvent("download");
  await tabTo(page, "download-musicxml");
  await page.keyboard.press("Enter");
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.musicxml$/);
});

test("keyboard focus is visible (focus-visible outline applies)", async ({ page }) => {
  await page.goto("/");
  await tabTo(page, "create-project");
  const outline = await page.evaluate(() => {
    const el = document.getElementById("create-project");
    if (!el) return null;
    const cs = getComputedStyle(el);
    return { style: cs.outlineStyle, width: cs.outlineWidth, offset: cs.outlineOffset };
  });
  expect(outline).toEqual({ style: "solid", width: "3px", offset: "2px" });
});

test("retry is reachable and operable by keyboard after a failed run", async ({ page }) => {
  await page.goto("/");
  // a non-audio upload fails the pipeline (decode/normalise), surfacing retry
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");
  await chooseInput(page, "audio");
  await page.locator("#audio-input").setInputFiles({
    name: "not-audio.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("definitely not a WAV file"),
  });
  await page.locator("#submit-run").click();
  await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "failed", {
    timeout: 90_000,
  });

  await tabTo(page, "open-run");
  await page.keyboard.press("Enter");
  await expect(page.locator("#run-error")).toBeVisible({ timeout: 30_000 });

  // operability = the keyboard Enter fires the retry POST. The retry button
  // on the run page replays the SAME failed run: the server dedupes on
  // (project, asset, settings), so re-POSTing the failed run's identical
  // settings returns its stored response (same id, 200) — no new attempt.
  // A genuinely new run comes from a new submission on the project page
  // (re-opened after failure, with a fresh upload → new asset id).
  const [retryResp] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === "POST" && /\/api\/v1\/projects\/[^/]+\/runs$/.test(r.url()),
    ),
    (async () => {
      await tabTo(page, "retry-run");
      await page.keyboard.press("Enter");
    })(),
  ]);
  expect(retryResp.status()).toBe(200);
});

test("capture panels and file pickers are keyboard reachable and named", async ({ page }) => {
  await page.goto("/");
  await page.locator("#create-project").click();
  await expect(page.locator("h1")).toContainText("Project p_");
  await chooseInput(page, "audio");

  // no unlabelled control anywhere on the project page (file pickers, panel
  // buttons, settings fields)
  expect(await unnamedControls(page)).toEqual([]);

  // the hidden-by-default affordance pattern: the native file inputs carry
  // aria-labels because their visible counterpart is the Choose button
  await expect(page.locator("#audio-input")).toHaveAttribute(
    "aria-label",
    "primary audio or MIDI take file",
  );

  // Each mutually exclusive card exposes its own relevant controls.
  await chooseInput(page, "midi");
  await expect(page.locator("#audio-input")).toHaveAttribute("accept", ".mid,.midi");
  await chooseInput(page, "keyboard");
  if ((await page.locator("#midi-enable").count()) > 0) {
    await expect(page.locator("#midi-enable")).toBeVisible();
  } else {
    await expect(page.locator("#midi-capture-unavailable")).toBeVisible();
  }
  await chooseInput(page, "mic");

  // both capture panels follow what the page actually renders — feature
  // detection is the app's own issue-#71 pattern, and engine reality is not
  // uniform across builds of the same engine family:
  //   Web MIDI — WebKit has no navigator.requestMIDIAccess, so the MIDI panel
  //   correctly renders the unavailable notice (role=status) instead of an
  //   enable button on WebKit engines.
  //   Microphone — getUserMedia exists everywhere, but the bundled Linux
  //   WebKitGTK build (the CI engine) never exposes MediaRecorder, so the mic
  //   panel correctly renders its unavailable notice (role=note) there;
  //   macOS WebKit and Chromium/Firefox expose MediaRecorder and the enable
  //   button is walked. Asserting the notice IS the reachability contract on
  //   engines without the API (a non-focusable status/note element is the
  //   announced affordance, mirroring the MIDI-panel handling below).
  if ((await page.locator("#midi-enable").count()) > 0) {
    await tabTo(page, "midi-enable");
  } else {
    await expect(page.locator("#midi-capture-unavailable")).toBeVisible();
    await expect(page.locator("#midi-capture-unavailable")).toHaveAttribute("role", "status");
  }
  if ((await page.locator("#mic-enable").count()) > 0) {
    await tabTo(page, "mic-enable");
  } else {
    await expect(page.locator("#mic-capture-unavailable")).toBeVisible();
    await expect(page.locator("#mic-capture-unavailable")).toHaveAttribute("role", "note");
  }
  // not pressing Enter on the enable buttons: granting media-device
  // permissions is environment-dependent; reachability is the a11y contract
  // under test here (status/errors inside the panels announce via
  // role=status / role=alert once a device is granted — DOM-level limit).
});

test("the inspector is labelled, keyboard operable, and announces edit/save outcomes", async ({
  page,
}) => {
  // same fixture + flow as correction.spec.ts (fake-engine take: three notes,
  // sn_0000000001 = E4 / pitch 64); setup uses clicks — keyboard reachability
  // of the entry path is test 1's contract, this test targets the editor era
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

  // no unlabelled control on the score workspace either
  expect(await unnamedControls(page)).toEqual([]);

  // keyboard operability of the inspector: select the wrong note (pointer —
  // canvas selection has no keyboard path, stated honestly in the canvas
  // fallback note), then correct it one semitone UP with Enter on #pitch-up
  await page.locator("#score").scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  const point = await page.evaluate(() => {
    const p = window.__sr?.notePoint("sn_0000000001");
    if (!p) throw new Error("no notePoint for sn_0000000001");
    return p;
  });
  await page.mouse.click(point.x, point.y);
  await expect(page.locator("#inspector-note")).toContainText("sn_0000000001");

  // with a note selected the inspector fields render — every one of them is
  // programmatically labelled
  for (const id of ["grid-select", "onset-input", "duration-shape", "duration-input"]) {
    const label = page.locator(`label[for="${id}"]`);
    await expect(label).toBeVisible();
    await expect(page.locator(`#${id}`)).toHaveAccessibleName((await label.textContent()) ?? "");
  }

  // the four inspector form controls are in the Tab order (focusable by
  // keyboard); their native editing behaviour is the browser's, not ours
  await tabTo(page, "grid-select");
  await tabTo(page, "onset-input");
  await tabTo(page, "duration-shape");
  await tabTo(page, "duration-input");

  // a rejected edit announces itself: an empty onset is not an integer tick
  // count → #edit-error appears as a role=alert announcement.
  // set-onset sits BEFORE duration-input in the DOM (onset-input → set-onset
  // → duration-shape → duration-input), so it is reached with a short
  // backward walk — no tab-order wrap-around (backTabTo rationale above).
  await backTabTo(page, "set-onset");
  await page.keyboard.press("Enter");
  await expect(page.locator("#edit-error")).toBeVisible();
  await expect(page.locator("#edit-error")).toHaveAttribute("role", "alert");

  await backTabTo(page, "pitch-up");
  await page.keyboard.press("Enter"); // E4 (64) → F4 (65): one tracked op
  await expect
    .poll(() => page.evaluate(() => window.__srEdit?.notePitch("sn_0000000001") ?? null))
    .toBe(65);

  // keyboard save: from #pitch-up two Shift+Tab steps land on #save-revision
  // (pitch-down is between them) — walked BEFORE the 1.5 s autosave can fire,
  // so the manual path is the one under test either way; whichever path
  // lands, the outcome must be announced by the #save-status live region
  const post = page.waitForResponse(
    (r) => r.request().method() === "POST" && /\/api\/v1\/runs\/[^/]+\/revisions$/.test(r.url()),
  );
  const backKey = backWalkKey();
  await page.keyboard.press(backKey);
  await page.keyboard.press(backKey);
  await page.keyboard.press("Enter");
  const saveResp = await post;
  expect(saveResp.status()).toBe(201); // created
  await expect(page.locator("#save-status")).toHaveAttribute("role", "status");
  await expect(page.locator("#save-status")).toContainText("saved revision", { timeout: 30_000 });
  await expect(page.locator("#revision-count")).toContainText("2 revisions");
  await expect
    .poll(() => page.evaluate(() => window.__srEdit?.dirtyCount() ?? -1))
    .toBe(0);
});

test.describe("small viewport (375×667)", () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test("library, submit and run views stay usable without horizontal overflow", async ({ page }) => {
    const noHorizontalOverflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

    await page.goto("/");
    await expect(page.locator("#create-project")).toBeVisible();
    expect(await noHorizontalOverflow()).toBe(true);
    // touch completion: a phone is a touch device, so the
    // same ≥44px primary controls as the tablet pass apply here — measured
    // while the control's own view is open
    await expectTouchTarget(page, "create-project");

    await page.locator("#create-project").click();
    await expect(page.locator("h1")).toContainText("Project p_");
    await chooseInput(page, "audio");

    const wav = process.env.SHEETRIGHT_E2E_WAV;
    if (!wav) throw new Error("SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");
    await page.locator("#audio-input").setInputFiles(wav);
    await expectTouchTarget(page, "submit-run");
    await page.locator("#submit-run").click();
    await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", {
      timeout: 90_000,
    });
    await expect(page.locator("#open-score")).toBeVisible();
    expect(await noHorizontalOverflow()).toBe(true);

    await page.locator("#open-score").click();
    await expect(page.locator("#score canvas").first()).toBeVisible({ timeout: 30_000 });
    for (const id of ["play-score", "play-original", "download-musicxml", "back"]) {
      await expect(page.locator(`#${id}`)).toBeVisible();
      await expectTouchTarget(page, id);
    }
    // the score canvas may scroll inside #score (overflow-x: auto), but the
    // page itself must never scroll horizontally
    expect(await noHorizontalOverflow()).toBe(true);
  });
});

test.describe("tablet viewport (768×1024)", () => {
  test.use({ viewport: { width: 768, height: 1024 } });

  test("library, submit, run and score views are usable with touch-sized primary controls", async ({
    page,
  }) => {
    const noHorizontalOverflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

    await page.goto("/");
    await expect(page.locator("#create-project")).toBeVisible();
    expect(await noHorizontalOverflow()).toBe(true);
    await expectTouchTarget(page, "create-project");

    await page.locator("#create-project").click();
    await expect(page.locator("h1")).toContainText("Project p_");
    await chooseInput(page, "audio");

    const wav = process.env.SHEETRIGHT_E2E_WAV;
    if (!wav) throw new Error("SHEETRIGHT_E2E_WAV is not set — run via npm run test:e2e");
    await page.locator("#audio-input").setInputFiles(wav);
    await page.locator("#submit-run").click();
    await expect(page.locator("#run-stage")).toHaveAttribute("data-status", "succeeded", {
      timeout: 90_000,
    });
    await expectTouchTarget(page, "submit-run");

    await page.locator("#open-score").click();
    await expect(page.locator("#score-status")).toContainText("score rendered", {
      timeout: 60_000,
    });
    await expect(page.locator("#score canvas").first()).toBeVisible({ timeout: 30_000 });
    for (const id of ["play-score", "play-original", "download-musicxml", "back"]) {
      await expect(page.locator(`#${id}`)).toBeVisible();
      await expectTouchTarget(page, id);
    }
    expect(await noHorizontalOverflow()).toBe(true);

    // correction inspector is usable at tablet size: a canvas note is
    // selectable and every inspector field is visible (same fake-engine take
    // as the keyboard tests above: sn_0000000001 = E4)
    await expect
      .poll(() => page.evaluate(() => window.__sr?.notePoint("sn_0000000001") ?? null), {
        timeout: 30_000,
      })
      .not.toBeNull();
    await page.locator("#score").scrollIntoViewIfNeeded();
    await page.waitForTimeout(300);
    const point = await page.evaluate(() => {
      const p = window.__sr?.notePoint("sn_0000000001");
      if (!p) throw new Error("no notePoint for sn_0000000001");
      return p;
    });
    await page.mouse.click(point.x, point.y);
    await expect(page.locator("#inspector-note")).toContainText("sn_0000000001");
    for (const id of ["grid-select", "onset-input", "duration-shape", "duration-input"]) {
      await expect(page.locator(`label[for="${id}"]`)).toBeVisible();
      await expect(page.locator(`#${id}`)).toBeVisible();
    }
    expect(await noHorizontalOverflow()).toBe(true);
  });
});
