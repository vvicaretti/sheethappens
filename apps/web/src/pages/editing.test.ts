import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AUTOSAVE_DELAY_MS,
  AutosaveTimer,
  DEFAULT_GRID_TICKS,
  EditTracker,
  EditingTestHook,
  GRID_OPTIONS,
  NOTATED_DURATIONS,
  applyOp,
  applyOpsToMdom,
  beatsToTicks,
  buildMultiDelete,
  buildMultiPitch,
  durationShape,
  eachNote,
  editingTestHook,
  findNoteById,
  findVoice,
  midiOf,
  midiOfPitch,
  newClientOpId,
  newNoteId,
  pitchName,
  pitchSpelling,
  respelledPitchSpec,
  setEditingTestHook,
  snapOnsetToGrid,
  spellingsFor,
  ticksToBeats,
  type CanonicalScoreDoc,
  type EditOp,
} from "./editing";
import { MDOMParser } from "@stringsync/mdom";
import type { MDocument } from "@stringsync/mdom";

const doc: CanonicalScoreDoc = {
  schemaVersion: "1",
  ticksPerQuarter: 960,
  tempoMark: 90,
  timeSignature: { beats: 4, beatUnit: 4 },
  keySignature: { fifths: 0, mode: "major" },
  measures: [{ id: "m_0001", index: 0, startTick: 0, durationTicks: 3840 }],
  notes: [
    {
      id: "sn_0000000001",
      measureId: "m_0001",
      staff: 1,
      voice: 1,
      onsetTick: 0,
      durationTicks: 960,
      pitch: 64,
      sourcePerformanceNoteIds: ["pn_0000000001"],
      provenance: "transcribed",
    },
  ],
};

describe("pitch conversions", () => {
  it("mirrors the exporter's sharps-only spelling", () => {
    expect(pitchSpelling(64)).toEqual({ step: "E", alter: 0, octave: 4 });
    expect(pitchSpelling(66)).toEqual({ step: "F", alter: 1, octave: 4 });
    expect(pitchSpelling(55)).toEqual({ step: "G", alter: 0, octave: 3 });
    expect(pitchSpelling(61)).toEqual({ step: "C", alter: 1, octave: 4 });
    expect(pitchSpelling(60)).toEqual({ step: "C", alter: 0, octave: 4 });
  });

  it("round-trips through midiOf", () => {
    for (const midi of [0, 21, 55, 64, 66, 69, 108, 127]) {
      const { step, alter, octave } = pitchSpelling(midi);
      expect(midiOf(step, alter, octave)).toBe(midi);
    }
  });

  it("names pitches for the inspector", () => {
    expect(pitchName(64)).toBe("E4");
    expect(pitchName(66)).toBe("F#4");
    expect(pitchName(61)).toBe("C#4");
  });
});

describe("duration shape (port of engines.duration)", () => {
  it("matches python duration_shape for grid durations", () => {
    expect(durationShape(960)).toEqual({ type: "quarter", dots: 0 });
    expect(durationShape(480)).toEqual({ type: "eighth", dots: 0 });
    expect(durationShape(720)).toEqual({ type: "eighth", dots: 1 }); // dotted eighth
    expect(durationShape(1920)).toEqual({ type: "half", dots: 0 });
    expect(durationShape(2880)).toEqual({ type: "half", dots: 1 });
    expect(durationShape(3840)).toEqual({ type: "whole", dots: 0 });
    expect(durationShape(240)).toEqual({ type: "16th", dots: 0 });
    expect(durationShape(120)).toEqual({ type: "32nd", dots: 0 });
    expect(durationShape(60)).toEqual({ type: "64th", dots: 0 });
  });

  it("returns null for tuplet-scale durations", () => {
    expect(durationShape(320)).toBeNull();
    expect(durationShape(640)).toBeNull();
    expect(durationShape(1)).toBeNull();
  });
});

describe("tick/beat conversion", () => {
  it("splits 960 ticks per quarter note", () => {
    expect(ticksToBeats(960)).toBe(1);
    expect(ticksToBeats(480)).toBe(0.5);
    expect(beatsToTicks(0.5)).toBe(480);
    expect(beatsToTicks(ticksToBeats(720))).toBe(720);
  });
});

describe("canonical mirror (services/api/edits.py semantics)", () => {
const firstNote = (d: CanonicalScoreDoc) => d.notes[0]!;

  it("setPitch changes pitch, drops stale accidental, flips manual, keeps back-links", () => {
    const next = applyOp(doc, { type: "setPitch", noteId: "sn_0000000001", pitch: 66 });
    const note = firstNote(next);
    expect(note.pitch).toBe(66);
    expect(note.writtenAccidental).toBeNull();
    expect(note.provenance).toBe("manual");
    expect(note.sourcePerformanceNoteIds).toEqual(["pn_0000000001"]);
    expect(note.onsetTick).toBe(0);
    expect(next.notes.length).toBe(1);
  });

  it("setOnset / setDuration flip manual and preserve the rest", () => {
    const onset = applyOp(doc, { type: "setOnset", noteId: "sn_0000000001", onsetTick: 2880 });
    expect(firstNote(onset).onsetTick).toBe(2880);
    expect(firstNote(onset).pitch).toBe(64);
    expect(firstNote(onset).provenance).toBe("manual");
    const duration = applyOp(doc, {
      type: "setDuration",
      noteId: "sn_0000000001",
      durationTicks: 1920,
    });
    expect(firstNote(duration).durationTicks).toBe(1920);
  });

  it("insertNote appends a manual note without source ids", () => {
    const next = applyOp(doc, {
      type: "insertNote",
      noteId: "sn_aaaa123456",
      measureId: "m_0001",
      staff: 2,
      voice: 1,
      onsetTick: 480,
      durationTicks: 480,
      pitch: 50,
    });
    expect(next.notes).toHaveLength(2);
    const inserted = next.notes[1]!;
    expect(inserted.provenance).toBe("manual");
    expect(inserted.sourcePerformanceNoteIds).toEqual([]);
  });

  it("deleteNotes removes only the named notes", () => {
    const next = applyOp(doc, { type: "deleteNotes", noteIds: ["sn_0000000001"] });
    expect(next.notes).toHaveLength(0);
  });

  it("setStaff moves the note between staves and flips manual (correction slice #4)", () => {
    const next = applyOp(doc, { type: "setStaff", noteId: "sn_0000000001", staff: 2 });
    const note = firstNote(next);
    expect(note.staff).toBe(2);
    expect(note.onsetTick).toBe(0); // a staff move is not a re-timing
    expect(note.measureId).toBe("m_0001");
    expect(note.provenance).toBe("manual");
  });

  it("setAccidental respells the enharmonic spelling without changing the pitch", () => {
    const sharp = applyOp(doc, {
      type: "setPitch",
      noteId: "sn_0000000001",
      pitch: 61, // C#/Db
    });
    const respelled = applyOp(sharp, {
      type: "setAccidental",
      noteId: "sn_0000000001",
      accidental: "flat",
    });
    const note = firstNote(respelled);
    expect(note.pitch).toBe(61); // sounding pitch untouched
    expect(note.writtenAccidental).toBe("flat");
    expect(note.provenance).toBe("manual");
  });

  it("setAccidental null clears the spelling hint", () => {
    const hinted = applyOp(doc, {
      type: "setAccidental",
      noteId: "sn_0000000001",
      accidental: "natural", // E4 is a natural pitch class
    });
    expect(firstNote(hinted).writtenAccidental).toBe("natural");
    const cleared = applyOp(hinted, {
      type: "setAccidental",
      noteId: "sn_0000000001",
      accidental: null,
    });
    expect(firstNote(cleared).writtenAccidental).toBeNull();
  });

  it("is pure — the input doc is untouched", () => {
    applyOp(doc, { type: "setPitch", noteId: "sn_0000000001", pitch: 66 });
    expect(firstNote(doc).pitch).toBe(64);
  });
});

describe("EditTracker (op list in lockstep with mdom history)", () => {
  it("tracks record/undo/redo in order", () => {
    const tracker = new EditTracker();
    const a: Extract<import("./editing").EditOp, { type: "setPitch" }> = {
      type: "setPitch",
      noteId: "sn_0000000001",
      pitch: 66,
    };
    const b: import("./editing").EditOp = {
      type: "setDuration",
      noteId: "sn_0000000001",
      durationTicks: 1920,
    };
    tracker.record([a]);
    tracker.record([b]);
    expect(tracker.dirtyCount).toBe(2);
    expect(tracker.operations()).toEqual([a, b]);
    tracker.undo();
    expect(tracker.dirtyCount).toBe(1);
    expect(tracker.canRedo).toBe(true);
    tracker.undo();
    expect(tracker.dirtyCount).toBe(0);
    expect(tracker.canUndo).toBe(false);
    tracker.redo();
    tracker.redo();
    expect(tracker.operations()).toEqual([a, b]);
    expect(tracker.canRedo).toBe(false);
  });

  it("a new edit discards the redo stack (mdom history semantics)", () => {
    const tracker = new EditTracker();
    tracker.record([{ type: "setPitch", noteId: "sn_0000000001", pitch: 66 }]);
    tracker.undo();
    tracker.record([{ type: "setPitch", noteId: "sn_0000000001", pitch: 70 }]);
    expect(tracker.canRedo).toBe(false);
    expect(tracker.dirtyCount).toBe(1);
  });

  it("clear() resets after a successful save", () => {
    const tracker = new EditTracker();
    tracker.record([{ type: "setPitch", noteId: "sn_0000000001", pitch: 66 }]);
    tracker.clear();
    expect(tracker.dirtyCount).toBe(0);
    expect(tracker.canUndo).toBe(false);
  });
});

describe("newNoteId", () => {
  it("satisfies the canonical-score-1 id pattern", () => {
    for (let i = 0; i < 20; i++) expect(newNoteId()).toMatch(/^sn_[0-9a-z]{10}$/);
  });
});

describe("newClientOpId (autosave idempotency key, migration 0006)", () => {
  it("satisfies the server-side pattern ^co_[0-9a-z]{8,}$ and is unique", () => {
    const seen = new Set<string>();
    for (let i = 0; i < 20; i++) {
      const id = newClientOpId();
      expect(id).toMatch(/^co_[0-9a-z]{8,}$/);
      expect(seen.has(id)).toBe(false);
      seen.add(id);
    }
  });
});

describe("onset grid", () => {
  it("offers quarter/eighth/16th grids with default eighth", () => {
    expect(GRID_OPTIONS.map((g) => g.ticks)).toEqual([960, 480, 240]);
    expect(DEFAULT_GRID_TICKS).toBe(480);
  });

  it("snaps to the nearest grid tick, never below zero", () => {
    expect(snapOnsetToGrid(0, 480)).toBe(0);
    expect(snapOnsetToGrid(470, 480)).toBe(480);
    expect(snapOnsetToGrid(490, 480)).toBe(480);
    expect(snapOnsetToGrid(719, 480)).toBe(480);
    // an exact tie snaps to the NEXT grid tick (Math.round half-up)
    expect(snapOnsetToGrid(720, 480)).toBe(960);
    expect(snapOnsetToGrid(1000, 960)).toBe(960);
    expect(snapOnsetToGrid(0, 240)).toBe(0);
    expect(snapOnsetToGrid(-30, 480)).toBe(0);
    expect(snapOnsetToGrid(200, 240)).toBe(240);
  });

  it("keeps grid-aligned input unchanged (no drift)", () => {
    for (const grid of GRID_OPTIONS) {
      for (let t = 0; t <= 3840; t += grid.ticks) {
        expect(snapOnsetToGrid(t, grid.ticks)).toBe(t);
      }
    }
  });
});

describe("notated durations (inspector control)", () => {
  it("every choice is representable without tuplets", () => {
    expect(NOTATED_DURATIONS.length).toBeGreaterThan(0);
    for (const d of NOTATED_DURATIONS) {
      expect(durationShape(d.ticks)).not.toBeNull();
    }
  });
});

describe("multi-note gesture batching", () => {
  const selected = [
    { id: "sn_0000000001", pitch: 64 },
    { id: "sn_0000000002", pitch: 67 },
  ];

  it("one pitch delta over N notes is ONE batch of setPitch ops", () => {
    const { ops, error } = buildMultiPitch(selected, 1);
    expect(error).toBeNull();
    expect(ops).toEqual([
      { type: "setPitch", noteId: "sn_0000000001", pitch: 65 },
      { type: "setPitch", noteId: "sn_0000000002", pitch: 68 },
    ]);
  });

  it("all-or-nothing: any out-of-range note rejects the whole gesture", () => {
    const { ops, error } = buildMultiPitch([{ id: "sn_0000000001", pitch: 127 }], 1);
    expect(ops).toEqual([]);
    expect(error).toContain("outside MIDI");
    expect(buildMultiPitch([], 1).error).toContain("no notes");
  });

  it("a multi-note deletion is ONE deleteNotes op", () => {
    const { ops, error } = buildMultiDelete(["sn_0000000001", "sn_0000000002"]);
    expect(error).toBeNull();
    expect(ops).toEqual([
      { type: "deleteNotes", noteIds: ["sn_0000000001", "sn_0000000002"] },
    ]);
    expect(buildMultiDelete([]).error).toContain("no notes");
  });

  it("the batch applies through the canonical mirror like any other batch", () => {
    let work = doc;
    for (const op of buildMultiPitch([{ id: "sn_0000000001", pitch: 64 }], 2).ops) {
      work = applyOp(work, op);
    }
    expect(work.notes.find((n) => n.id === "sn_0000000001")!.pitch).toBe(66);
    expect(work.notes.find((n) => n.id === "sn_0000000001")!.provenance).toBe("manual");
  });
});

describe("EditTracker.takeSaved (drain-after-save)", () => {
  const pitch = (id: string, pitch: number): EditOp => ({ type: "setPitch", noteId: id, pitch });

  it("peels exactly the posted whole-batch prefix, keeping later edits", () => {
    const tracker = new EditTracker();
    tracker.record([pitch("sn_0000000001", 66)]);
    tracker.record([pitch("sn_0000000002", 70), pitch("sn_0000000003", 71)]);
    const taken = tracker.takeSaved(1); // the first batch was posted
    expect(taken).toEqual([pitch("sn_0000000001", 66)]);
    expect(tracker.operations()).toEqual([
      pitch("sn_0000000002", 70),
      pitch("sn_0000000003", 71),
    ]);
    expect(tracker.dirtyCount).toBe(2);
  });

  it("peels several batches at once and leaves the redo stack intact", () => {
    const tracker = new EditTracker();
    tracker.record([pitch("sn_0000000001", 66)]);
    tracker.record([pitch("sn_0000000002", 70)]);
    tracker.record([pitch("sn_0000000003", 71)]);
    tracker.undo(); // the third batch is undone — not part of any save
    const taken = tracker.takeSaved(2);
    expect(taken).toHaveLength(2);
    expect(tracker.operations()).toEqual([]);
    expect(tracker.canRedo).toBe(true);
    tracker.redo();
    expect(tracker.operations()).toEqual([pitch("sn_0000000003", 71)]);
  });

  it("a straddling boundary never drops ops (batch stays tracked)", () => {
    const tracker = new EditTracker();
    tracker.record([pitch("sn_0000000001", 66), pitch("sn_0000000002", 70)]);
    tracker.takeSaved(1); // 1 < batch length 2 — nothing is peeled
    expect(tracker.operations()).toHaveLength(2);
  });
});

describe("AutosaveTimer (debounced autosave)", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("fires once after the idle delay", () => {
    expect(AUTOSAVE_DELAY_MS).toBe(1500);
    let fired = 0;
    const timer = new AutosaveTimer(AUTOSAVE_DELAY_MS, () => fired++);
    timer.schedule();
    vi.advanceTimersByTime(1499);
    expect(fired).toBe(0);
    vi.advanceTimersByTime(1);
    expect(fired).toBe(1);
    vi.advanceTimersByTime(5000);
    expect(fired).toBe(1); // one-shot
  });

  it("every pending-batch change reschedules (idle since the LAST edit)", () => {
    let fired = 0;
    const timer = new AutosaveTimer(AUTOSAVE_DELAY_MS, () => fired++);
    timer.schedule();
    vi.advanceTimersByTime(1000);
    timer.schedule(); // second edit within the window restarts the wait
    vi.advanceTimersByTime(1400);
    expect(fired).toBe(0);
    vi.advanceTimersByTime(100);
    expect(fired).toBe(1);
  });

  it("cancel stops the pending fire and is idempotent", () => {
    let fired = 0;
    const timer = new AutosaveTimer(AUTOSAVE_DELAY_MS, () => fired++);
    timer.schedule();
    timer.cancel();
    timer.cancel();
    vi.advanceTimersByTime(5000);
    expect(fired).toBe(0);
  });
});

// --- correction slice: staff moves + enharmonic respelling -------

describe("enharmonic spelling (correction slice #4)", () => {
  it("respells a black-key pitch class the flat way, mirroring the exporter", () => {
    expect(pitchSpelling(61, "flat")).toEqual({ step: "D", alter: -1, octave: 4 });
    expect(pitchSpelling(61)).toEqual({ step: "C", alter: 1, octave: 4 });
    // white keys spell unchanged either way
    expect(pitchSpelling(64, "flat")).toEqual({ step: "E", alter: 0, octave: 4 });
    expect(pitchName(61, "flat")).toBe("Db4");
    expect(pitchName(61, "sharp")).toBe("C#4");
  });

  it("offers only spellings the pitch class can carry", () => {
    const black = spellingsFor(61).map((s) => s.value);
    expect(black).toEqual([null, "sharp", "flat"]);
    const natural = spellingsFor(64).map((s) => s.value);
    expect(natural).toEqual([null, "natural"]);
  });

  it("reads back either spelling to the same sounding pitch", () => {
    expect(midiOfPitch({ step: "C", octave: 4, alter: 1 })).toBe(61);
    expect(midiOfPitch({ step: "D", octave: 4, alter: -1 })).toBe(61);
    expect(respelledPitchSpec(61, "flat")).toEqual({ step: "D", octave: 4, alter: -1 });
    expect(respelledPitchSpec(61, null)).toEqual({ step: "C", octave: 4, alter: 1 });
  });
});

// mdom application of the two new ops (the rendered side of the bridge)
describe("applyOpToMdom: setStaff + setAccidental", () => {
  const XML = `<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>960</divisions><key><fifths>0</fifths><mode>major</mode></key><time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>F</sign><line>4</line></clef></attributes>
<note id="sn_0000000001"><pitch><step>C</step><alter>1</alter><octave>4</octave></pitch><duration>960</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
<note><rest/><duration>2880</duration><voice>1</voice><type>half</type><dot/><staff>1</staff></note>
<backup><duration>3840</duration></backup>
<note><rest/><duration>3840</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
</measure></part></score-partwise>`;

  let mdoc: MDocument;
  const measures = [{ id: "m_0001", startTick: 0 }];

  beforeEach(() => {
    mdoc = new MDOMParser().parseFromString(XML);
  });

  it("setStaff moves the note into the staff-2 voice, keeping its id and onset", () => {
    applyOpsToMdom(mdoc, [{ type: "setStaff", noteId: "sn_0000000001", staff: 2 }], measures);
    const measure = mdoc.score.parts[0]!.measures[0]!;
    const ref = measure.voices.find((v) => v.staff === "2");
    expect(ref?.notes.map((n) => n.getAttribute("id"))).toContain("sn_0000000001");
    const moved = ref!.notes.find((n) => n.getAttribute("id") === "sn_0000000001")!;
    expect(moved.staff).toBe("2");
    expect(moved.beats).toBe(1); // quarter note, onset preserved (beat 0)
  });

  it("setAccidental respells C#4 into Db4 with a printed flat glyph", () => {
    applyOpsToMdom(
      mdoc,
      [{ type: "setAccidental", noteId: "sn_0000000001", accidental: "flat" }],
      measures,
    );
    const note = mdoc.score.parts[0]!.measures[0]!.voices[0]!.notes[0]!;
    expect(note.pitch?.step).toBe("D");
    expect(note.pitch?.alter).toBe(-1);
    expect(note.accidental?.value).toBe("flat");
  });

  it("setAccidental rejects a rest note (no spelling to respell)", () => {
    // stamp a rest with a canonical id so the op resolves it
    const rest = mdoc.score.parts[0]!.measures[0]!.voices[0]!.notes[1]!;
    rest.setAttribute("id", "sn_0000000099");
    expect(() =>
      applyOpsToMdom(
        mdoc,
        [{ type: "setAccidental", noteId: "sn_0000000099", accidental: "flat" }],
        measures,
      ),
    ).toThrow(/rest notes carry no spelling/);
  });
});

// --- mdom mutation-handler edges (the rendered side of the bridge, exercised
// --- by the drag/inspector code paths ScoreView wires up) --------------------

const TWO_MEASURE_XML = `<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>960</divisions><key><fifths>0</fifths><mode>major</mode></key><time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>F</sign><line>4</line></clef></attributes>
<note id="sn_0000000001"><pitch><step>C</step><alter>1</alter><octave>4</octave></pitch><duration>960</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
<note><rest/><duration>2880</duration><voice>1</voice><type>half</type><dot/><staff>1</staff></note>
<backup><duration>3840</duration></backup>
<note><rest/><duration>3840</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
</measure><measure number="2">
<note><rest/><duration>3840</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
<backup><duration>3840</duration></backup>
<note><rest/><duration>3840</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
</measure></part></score-partwise>`;

const SINGLE_STAFF_XML = `<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>960</divisions><key><fifths>0</fifths><mode>major</mode></key><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>
<note id="sn_0000000001"><pitch><step>E</step><octave>4</octave></pitch><duration>960</duration><voice>1</voice><type>quarter</type></note>
<note><rest/><duration>2880</duration><voice>1</voice><type>half</type><dot/></note>
</measure></part></score-partwise>`;

const parseMdom = (xml: string): MDocument => new MDOMParser().parseFromString(xml);

describe("pitch conversion error paths", () => {
  it("midiOf rejects pitches outside the sharps-only spelling table", () => {
    expect(() => midiOf("E", 1, 4)).toThrow(/unrepresentable pitch/);
  });

  it("midiOfPitch rejects an unknown step", () => {
    expect(() => midiOfPitch({ step: "H", octave: 4 })).toThrow(/unknown pitch step/);
  });
});

describe("mdom document helpers", () => {
  let mdoc: MDocument;
  beforeEach(() => {
    mdoc = parseMdom(TWO_MEASURE_XML);
  });

  it("findNoteById resolves a note with its voice, or null when absent", () => {
    const ref = findNoteById(mdoc, "sn_0000000001");
    expect(ref?.voice.staff).toBe("1");
    expect(findNoteById(mdoc, "sn_missing")).toBeNull();
  });

  it("eachNote visits every note of every voice in document order", () => {
    const ids: (string | null)[] = [];
    eachNote(mdoc, (note) => ids.push(note.getAttribute("id")));
    expect(ids).toEqual(["sn_0000000001", null, null, null, null]);
  });

  it("findVoice matches the staff voice and returns null past the last measure", () => {
    expect(findVoice(mdoc, 0, 2)?.staff).toBe("2");
    expect(findVoice(mdoc, 99, 1)).toBeNull(); // no such measure
  });
});

describe("applyOpToMdom: setPitch + setDuration", () => {
  const measures = [{ id: "m_0001", startTick: 0 }, { id: "m_0002", startTick: 3840 }];
  let mdoc: MDocument;
  beforeEach(() => {
    mdoc = parseMdom(TWO_MEASURE_XML);
  });

  it("setPitch rewrites the written pitch spec (E4 -> A#4)", () => {
    applyOpsToMdom(mdoc, [{ type: "setPitch", noteId: "sn_0000000001", pitch: 70 }], measures);
    const note = findNoteById(mdoc, "sn_0000000001")!.note;
    expect(note.pitch?.step).toBe("A");
    expect(note.pitch?.alter).toBe(1);
    expect(note.pitch?.octave).toBe(4);
  });

  it("setPitch throws before mutating on an unknown note id", () => {
    expect(() =>
      applyOpsToMdom(mdoc, [{ type: "setPitch", noteId: "sn_missing", pitch: 70 }], measures),
    ).toThrow(/note sn_missing not found/);
  });

  it("setDuration resizes the note in place (quarter -> half, later onsets kept)", () => {
    applyOpsToMdom(mdoc, [{ type: "setDuration", noteId: "sn_0000000001", durationTicks: 1920 }], measures);
    const note = findNoteById(mdoc, "sn_0000000001")!.note;
    expect(note.duration).toBe(1920);
    expect(note.beats).toBe(2);
  });

  it("setDuration rejects tuplet-scale durations", () => {
    expect(() =>
      applyOpsToMdom(mdoc, [{ type: "setDuration", noteId: "sn_0000000001", durationTicks: 320 }], measures),
    ).toThrow(/not representable without tuplets/);
  });
});

describe("applyOpToMdom: setStaff edge cases", () => {
  const measures = [{ id: "m_0001", startTick: 0 }];

  it("a note already on the target staff is left alone", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    applyOpsToMdom(mdoc, [{ type: "setStaff", noteId: "sn_0000000001", staff: 1 }], measures);
    const voice1 = mdoc.score.parts[0]!.measures[0]!.voices.find((v) => v.staff === "1")!;
    expect(voice1.notes.map((n) => n.getAttribute("id"))).toContain("sn_0000000001");
  });

  it("throws when the destination staff has no voice in the measure", () => {
    const mdoc = parseMdom(SINGLE_STAFF_XML);
    expect(() =>
      applyOpsToMdom(mdoc, [{ type: "setStaff", noteId: "sn_0000000001", staff: 2 }], measures),
    ).toThrow(/no staff-2 voice/);
  });
});

describe("applyOpToMdom: setOnset (remove + re-add with the id re-stamped)", () => {
  const measures = [{ id: "m_0001", startTick: 0 }, { id: "m_0002", startTick: 3840 }];

  it("re-times the note, keeping its canonical id, pitch and duration", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    applyOpsToMdom(mdoc, [{ type: "setOnset", noteId: "sn_0000000001", onsetTick: 1920 }], measures);
    const moved = findNoteById(mdoc, "sn_0000000001")!;
    expect(moved.note.duration).toBe(960);
    expect(moved.note.pitch?.step).toBe("C");
    expect(moved.note.pitch?.alter).toBe(1);
    expect(moved.note.pitch?.octave).toBe(4);
    // the re-added note lands at beat 2; the vacated onset is rest space
    const index = moved.voice.notes.indexOf(moved.note);
    expect(index).toBeGreaterThanOrEqual(1);
    for (const earlier of moved.voice.notes.slice(0, index)) expect(earlier.pitch).toBeNull();
  });

  it("a rest cannot be re-timed", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    const rest = mdoc.score.parts[0]!.measures[0]!.voices[0]!.notes[1]!;
    rest.setAttribute("id", "sn_0000000099");
    expect(() =>
      applyOpsToMdom(mdoc, [{ type: "setOnset", noteId: "sn_0000000099", onsetTick: 1920 }], measures),
    ).toThrow(/rest notes cannot be re-timed/);
  });
});

describe("applyOpToMdom: insertNote", () => {
  const measures = [{ id: "m_0001", startTick: 0 }, { id: "m_0002", startTick: 3840 }];

  it("inserts the spelled note at the (onset - measure start) beat with the id stamped", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    applyOpsToMdom(
      mdoc,
      [{ type: "insertNote", noteId: "sn_newnote001", measureId: "m_0002", staff: 2, voice: 1, onsetTick: 4800, durationTicks: 480, pitch: 50 }],
      measures,
    );
    const voice2 = mdoc.score.parts[0]!.measures[1]!.voices.find((v) => v.staff === "2")!;
    const inserted = voice2.notes.find((n) => n.getAttribute("id") === "sn_newnote001")!;
    expect(inserted.pitch?.step).toBe("D");
    expect(inserted.pitch?.alter).toBe(0);
    expect(inserted.pitch?.octave).toBe(3);
    // 4800 - 3840 = beat 1 into measure 2
    expect(inserted.beats).toBe(0.5);
  });

  it("throws on a measure id missing from the canonical measure table", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    expect(() =>
      applyOpsToMdom(
        mdoc,
        [{ type: "insertNote", noteId: "sn_newnote001", measureId: "m_0099", staff: 1, voice: 1, onsetTick: 0, durationTicks: 480, pitch: 50 }],
        measures,
      ),
    ).toThrow(/measure m_0099 not found/);
  });

  it("throws when the measure has no voice on the target staff", () => {
    const mdoc = parseMdom(SINGLE_STAFF_XML);
    expect(() =>
      applyOpsToMdom(
        mdoc,
        [{ type: "insertNote", noteId: "sn_newnote001", measureId: "m_0001", staff: 2, voice: 1, onsetTick: 0, durationTicks: 480, pitch: 50 }],
        [{ id: "m_0001", startTick: 0 }],
      ),
    ).toThrow(/no staff-2 voice in measure m_0001/);
  });
});

describe("applyOpToMdom: deleteNotes", () => {
  it("removes every named note from the rendered document", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    applyOpsToMdom(mdoc, [{ type: "deleteNotes", noteIds: ["sn_0000000001"] }], [
      { id: "m_0001", startTick: 0 },
    ]);
    expect(findNoteById(mdoc, "sn_0000000001")).toBeNull();
  });

  it("throws on an unknown note id", () => {
    const mdoc = parseMdom(TWO_MEASURE_XML);
    expect(() =>
      applyOpsToMdom(mdoc, [{ type: "deleteNotes", noteIds: ["sn_missing"] }], [{ id: "m_0001", startTick: 0 }]),
    ).toThrow(/note sn_missing not found/);
  });
});

describe("editing test hook (window.__srEdit seam, e2e surface)", () => {
  afterEach(() => {
    setEditingTestHook(null);
    vi.unstubAllGlobals();
  });

  it("registers/unregisters the hook on window.__srEdit", () => {
    vi.stubGlobal("window", {} as Window & typeof globalThis);
    const hook = { dirtyCount: () => 3 } as unknown as EditingTestHook;
    setEditingTestHook(hook);
    expect(editingTestHook()).toBe(hook);
    expect(window.__srEdit).toBe(hook);

    setEditingTestHook(null);
    expect(editingTestHook()).toBeNull();
    expect(window.__srEdit).toBeUndefined();
  });

  it("is a no-op window write when the hook is cleared before any registration", () => {
    vi.stubGlobal("window", {} as Window & typeof globalThis);
    setEditingTestHook(null);
    expect(editingTestHook()).toBeNull();
  });
});
