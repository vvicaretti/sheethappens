import { describe, expect, it } from "vitest";
import {
  SOURCE_PAD_SEC,
  ProvenanceLoopController,
  sourceInterval,
  type PerformanceNoteTimes,
  type ProvenanceMedia,
  type SelectionState,
} from "./provenance";

// The fake-engine performance document shape (services/api/testing.py):
// three notes at 0.5 s spacing, each 0.4 s long.
const PERF_NOTES: Map<string, PerformanceNoteTimes> = new Map(
  [
    { id: "pn_0000000000", onsetSec: 0.0, offsetSec: 0.4 },
    { id: "pn_0000000001", onsetSec: 0.5, offsetSec: 0.9 },
    { id: "pn_0000000002", onsetSec: 1.0, offsetSec: 1.4 },
  ].map((n) => [n.id, n]),
);

const MEDIA_DURATION = 2.0; // fake engine declares 2.0 s

class FakeMedia implements ProvenanceMedia {
  currentTime = 0;
  duration = MEDIA_DURATION;
  paused = true;
  pauseCount = 0;
  private readonly listeners = new Map<string, Set<() => void>>();

  play(): Promise<void> {
    this.paused = false;
    return Promise.resolve();
  }

  pause(): void {
    if (!this.paused) this.pauseCount += 1;
    this.paused = true;
  }

  addEventListener(type: "timeupdate" | "loadedmetadata", listener: () => void): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: "timeupdate" | "loadedmetadata", listener: () => void): void {
    this.listeners.get(type)?.delete(listener);
  }

  emit(type: "timeupdate" | "loadedmetadata"): void {
    for (const listener of [...(this.listeners.get(type) ?? [])]) listener();
  }

  listenerCount(type: "timeupdate" | "loadedmetadata"): number {
    return this.listeners.get(type)?.size ?? 0;
  }
}

function controllerWith(media: FakeMedia): {
  controller: ProvenanceLoopController;
  states: SelectionState[];
} {
  const states: SelectionState[] = [];
  const controller = new ProvenanceLoopController(media, (s) => states.push(s));
  return { controller, states };
}

describe("sourceInterval", () => {
  it("pads the source interval by SOURCE_PAD_SEC and clamps to the media duration", () => {
    expect(SOURCE_PAD_SEC).toBe(0.2);
    expect(sourceInterval(PERF_NOTES, ["pn_0000000000"], SOURCE_PAD_SEC, MEDIA_DURATION)).toEqual({
      startSec: 0.0,
      endSec: 0.6,
    });
    expect(sourceInterval(PERF_NOTES, ["pn_0000000001"], SOURCE_PAD_SEC, MEDIA_DURATION)).toEqual({
      startSec: 0.3,
      endSec: 1.1,
    });
  });

  it("spans min onset to max offset when a note maps to several performance notes", () => {
    const wide = sourceInterval(
      PERF_NOTES,
      ["pn_0000000000", "pn_0000000002"],
      SOURCE_PAD_SEC,
      MEDIA_DURATION,
    );
    expect(wide).toEqual({ startSec: 0.0, endSec: 1.6 });
  });

  it("clamps a padded end that would run past the media duration", () => {
    expect(sourceInterval(PERF_NOTES, ["pn_0000000002"], SOURCE_PAD_SEC, 1.5)).toEqual({
      startSec: 0.8,
      endSec: 1.5,
    });
  });

  it("keeps the raw end when metadata has not loaded yet (duration unknown)", () => {
    expect(sourceInterval(PERF_NOTES, ["pn_0000000002"], SOURCE_PAD_SEC, null)).toEqual({
      startSec: 0.8,
      endSec: 1.6,
    });
  });

  it("returns null for notes with no mapped performance notes or unknown ids", () => {
    expect(sourceInterval(PERF_NOTES, [], SOURCE_PAD_SEC, MEDIA_DURATION)).toBeNull();
    expect(sourceInterval(PERF_NOTES, ["pn_does_not_exist"], SOURCE_PAD_SEC, MEDIA_DURATION)).toBeNull();
  });

  it("returns null when the whole source interval sits beyond the media bounds", () => {
    expect(sourceInterval(PERF_NOTES, ["pn_0000000002"], SOURCE_PAD_SEC, 0.5)).toBeNull();
  });
});

describe("ProvenanceLoopController", () => {
  it("selecting a mapped note seeks to the padded loop start, plays, and arms the rewind", () => {
    const media = new FakeMedia();
    media.currentTime = 1.8; // somewhere else in the media
    const { controller, states } = controllerWith(media);

    controller.select("sn_0000000001", ["pn_0000000000"], PERF_NOTES);

    expect(media.currentTime).toBe(0.0); // seeked to the loop start
    expect(media.paused).toBe(false);
    expect(media.listenerCount("timeupdate")).toBe(1);
    expect(states.at(-1)).toEqual({
      kind: "loop",
      noteId: "sn_0000000001",
      loopWindow: { startSec: 0.0, endSec: 0.6 },
      message: "loop: pn_0000000000 0.00–0.60",
    });

    media.currentTime = 0.61; // playback reached the loop end…
    media.emit("timeupdate");
    expect(media.currentTime).toBe(0.0); // …and rewound to the loop start
  });

  it("re-seeks and replaces the loop when another note is selected", () => {
    const media = new FakeMedia();
    const { controller } = controllerWith(media);

    controller.select("sn_0000000001", ["pn_0000000000"], PERF_NOTES);
    controller.select("sn_0000000002", ["pn_0000000001"], PERF_NOTES);

    expect(media.currentTime).toBe(0.3); // re-seeked to the new loop start
    expect(media.listenerCount("timeupdate")).toBe(1); // old rewind detached
    expect(controller.selection?.loopWindow).toEqual({ startSec: 0.3, endSec: 1.1 });

    // a time past the OLD loop end (0.6) but inside the new one must not rewind
    media.currentTime = 0.9;
    media.emit("timeupdate");
    expect(media.currentTime).toBe(0.9);
  });

  it("clicking the same note again toggles the loop off and pauses the media", () => {
    const media = new FakeMedia();
    const { controller } = controllerWith(media);

    controller.select("sn_0000000001", ["pn_0000000000"], PERF_NOTES);
    expect(media.paused).toBe(false);

    controller.clearLoop();

    expect(media.paused).toBe(true);
    expect(media.listenerCount("timeupdate")).toBe(0);
    expect(controller.selection).toEqual({
      kind: "idle",
      noteId: null,
      loopWindow: null,
      message: "loop: off",
    });
    media.currentTime = 5.0;
    media.emit("timeupdate");
    expect(media.currentTime).toBe(5.0); // no rewind left behind
  });

  it("selecting an unmapped note shows the weak-confidence notice and never touches the transport", () => {
    const media = new FakeMedia();
    media.currentTime = 1.2;
    const { controller, states } = controllerWith(media);

    controller.select("sn_0000000004", [], PERF_NOTES);

    expect(media.currentTime).toBe(1.2); // no seek
    expect(media.paused).toBe(true); // no play
    expect(media.listenerCount("timeupdate")).toBe(0);
    expect(states.at(-1)?.kind).toBe("notice");
    expect(states.at(-1)?.message).toContain("weak confidence");
    expect(states.at(-1)?.message).toContain("sn_0000000004");
  });

  it("manual playback cancels the loop without pausing (user wins)", () => {
    const media = new FakeMedia();
    const { controller } = controllerWith(media);

    controller.select("sn_0000000002", ["pn_0000000001"], PERF_NOTES);
    expect(media.paused).toBe(false);

    controller.manualPlayback();

    expect(media.paused).toBe(false); // playback keeps running
    expect(media.listenerCount("timeupdate")).toBe(0);
    expect(controller.selection?.loopWindow).toBeNull();
    // media keeps playing past the old loop end without rewinding
    media.currentTime = 1.5;
    media.emit("timeupdate");
    expect(media.currentTime).toBe(1.5);
    expect(controller.selection?.message).toContain("manual playback");
  });

  it("defers seeking until media metadata has loaded, then clamps to the real duration", () => {
    const media = new FakeMedia();
    media.duration = Number.NaN; // metadata not loaded yet
    const { controller, states } = controllerWith(media);

    controller.select("sn_0000000003", ["pn_0000000002"], PERF_NOTES);

    expect(media.paused).toBe(true); // nothing scheduled on an unknown duration
    expect(media.listenerCount("timeupdate")).toBe(0);
    expect(states.at(-1)?.message).toContain("metadata");

    media.duration = 1.5; // metadata arrives, clamped shorter than padded end
    media.emit("loadedmetadata");

    expect(media.currentTime).toBe(0.8);
    expect(media.paused).toBe(false);
    expect(media.listenerCount("timeupdate")).toBe(1);
    expect(controller.selection?.loopWindow).toEqual({ startSec: 0.8, endSec: 1.5 });
  });

  it("a metadata-deferred selection can still be cancelled before it applies", () => {
    const media = new FakeMedia();
    media.duration = Number.NaN;
    const { controller } = controllerWith(media);

    controller.select("sn_0000000003", ["pn_0000000002"], PERF_NOTES);
    controller.clearLoop();

    media.duration = MEDIA_DURATION;
    media.emit("loadedmetadata");

    expect(media.currentTime).toBe(0.0); // deferred apply must not fire
    expect(media.listenerCount("loadedmetadata")).toBe(0);
    expect(media.listenerCount("timeupdate")).toBe(0);
  });

  it("dispose detaches every media listener", () => {
    const media = new FakeMedia();
    const { controller } = controllerWith(media);
    media.duration = Number.NaN;
    controller.select("sn_0000000003", ["pn_0000000002"], PERF_NOTES);

    controller.dispose();

    expect(media.listenerCount("loadedmetadata")).toBe(0);
    expect(media.listenerCount("timeupdate")).toBe(0);
  });
});
