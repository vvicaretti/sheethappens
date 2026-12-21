import type { MDocument, Note as MNote, Voice as MVoice } from "@stringsync/mdom";

export const TICKS_PER_QUARTER = 960;

export interface CanonicalNote {
  id: string;
  measureId: string;
  staff: 1 | 2;
  voice: 1;
  onsetTick: number;
  durationTicks: number;
  pitch: number;
  writtenAccidental?: "sharp" | "flat" | "natural" | null;
  sourcePerformanceNoteIds?: string[];
  provenance: "transcribed" | "manual";
}

export interface CanonicalScoreDoc {
  schemaVersion: string;
  ticksPerQuarter: number;
  tempoMark: number;
  timeSignature: { beats: number; beatUnit: number };
  keySignature: { fifths: number; mode: string };
  measures: { id: string; index: number; startTick: number; durationTicks: number }[];
  notes: CanonicalNote[];
  /** Canonical tempo breakpoints — present on
   * gate-passed performance scores; absent/empty = fixed tempoMark. */
  tempoEvents?: { tick: number; bpm: number }[];
}

export type Accidental = "sharp" | "flat" | "natural";

export type EditOp =
  | { type: "setPitch"; noteId: string; pitch: number; accidental?: Accidental | null }
  | { type: "setOnset"; noteId: string; onsetTick: number }
  | { type: "setDuration"; noteId: string; durationTicks: number }
  | { type: "setStaff"; noteId: string; staff: 1 | 2 }
  | { type: "setAccidental"; noteId: string; accidental: Accidental | null }
  | {
      type: "insertNote";
      noteId: string;
      measureId: string;
      staff: 1 | 2;
      voice: 1;
      onsetTick: number;
      durationTicks: number;
      pitch: number;
      accidental?: Accidental | null;
    }
  | { type: "deleteNotes"; noteIds: string[] };

// --- pitch + duration conversions (must match the exporter/backend) ---------

// default spelling, mirroring exporters/musicxml.py _PITCH_SPELLING: the same
// midi pitch must read back identically from MusicXML, mdom and canonical
const SHARP_SPELLING: { step: string; alter: number }[] = [
  { step: "C", alter: 0 },
  { step: "C", alter: 1 },
  { step: "D", alter: 0 },
  { step: "D", alter: 1 },
  { step: "E", alter: 0 },
  { step: "F", alter: 0 },
  { step: "F", alter: 1 },
  { step: "G", alter: 0 },
  { step: "G", alter: 1 },
  { step: "A", alter: 0 },
  { step: "A", alter: 1 },
  { step: "B", alter: 0 },
];

// flat respelling, mirroring exporters/musicxml.py _FLAT_SPELLING: the enharmonic
// equivalents the correction inspector offers for a black-key pitch class
const FLAT_SPELLING: Record<number, { step: string; alter: number }> = {
  1: { step: "D", alter: -1 },
  3: { step: "E", alter: -1 },
  6: { step: "G", alter: -1 },
  8: { step: "A", alter: -1 },
  10: { step: "B", alter: -1 },
};

const BLACK_KEY_PITCH_CLASSES = new Set([1, 3, 6, 8, 10]);

export function pitchSpelling(
  midi: number,
  accidental?: Accidental | null,
): { step: string; alter: number; octave: number } {
  const pc = midi % 12;
  const flat = accidental === "flat" ? FLAT_SPELLING[pc] : undefined;
  const spelled = flat || SHARP_SPELLING[pc];
  if (!spelled) throw new Error(`pitch ${midi} outside MIDI range`);
  return { ...spelled, octave: Math.floor(midi / 12) - 1 };
}

/** Readable name for the inspector ("E4", "F#4", "Db4"). */
export function pitchName(midi: number, accidental?: Accidental | null): string {
  const { step, alter, octave } = pitchSpelling(midi, accidental);
  return `${step}${alter ? (alter > 0 ? "#" : "b") : ""}${octave}`;
}

/** Spelling choices the note's pitch class can carry without contradicting its
 * sounding pitch (mirrors services/api/edits.py _apply_set_accidental): a
 * black-key class respells sharp/flat, a natural class can print a natural,
 * and null restores the exporter's default (sharps-only). */
export function spellingsFor(midi: number): { value: Accidental | null; label: string }[] {
  const pc = midi % 12;
  const choices: { value: Accidental | null; label: string }[] = [
    { value: null, label: "default (sharps)" },
  ];
  if (BLACK_KEY_PITCH_CLASSES.has(pc)) {
    choices.push({ value: "sharp", label: `sharp (${pitchName(midi, "sharp")})` });
    choices.push({ value: "flat", label: `flat (${pitchName(midi, "flat")})` });
  } else {
    choices.push({ value: "natural", label: `natural (${pitchName(midi, "natural")})` });
  }
  return choices;
}

/** The step/alter mdom must write for (pitch, accidental) — the write side of
 * the respell, identical to what the exporter spells. */
export function respelledPitchSpec(
  midi: number,
  accidental: Accidental | null,
): { step: string; octave: number; alter: number | undefined } {
  const { step, alter, octave } = pitchSpelling(midi, accidental);
  return { step, octave, alter: alter || undefined };
}

export function midiOf(step: string, alter: number, octave: number): number {
  const index = SHARP_SPELLING.findIndex(
    (s) => s.step === step && s.alter === (alter ?? 0),
  );
  if (index < 0) throw new Error(`unrepresentable pitch: ${step}${alter} (sharps-only spelling)`);
  return (octave + 1) * 12 + index;
}

const STEP_SEMITONE: Record<string, number> = { C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11 };

/** Sounding MIDI pitch of a written mdom pitch — either spelling reads back
 * (C#4 and Db4 are both 61), so a respelled note keeps its identity. */
export function midiOfPitch(pitch: { step: string; octave: number; alter?: number }): number {
  const base = STEP_SEMITONE[pitch.step];
  if (base === undefined) throw new Error(`unknown pitch step: ${pitch.step}`);
  return (pitch.octave + 1) * 12 + base + (pitch.alter ?? 0);
}

const BASE_LENGTHS: [number, string][] = [
  [3840, "whole"],
  [1920, "half"],
  [960, "quarter"],
  [480, "eighth"],
  [240, "16th"],
  [120, "32nd"],
  [60, "64th"],
];
const DOTTED_MULT: Record<number, number> = { 0: 1.0, 1: 1.5, 2: 1.75, 3: 1.875 };

export type NoteType = "whole" | "half" | "quarter" | "eighth" | "16th" | "32nd" | "64th";

/** Exact port of engines.duration.duration_shape: (type, dots) for durations
 * expressible as a base type + ≤3 dots, else null (tuplets unsupported) — mdom needs a type to write a note. */
export function durationShape(durationTicks: number): { type: NoteType; dots: number } | null {
  for (const [base, typeName] of BASE_LENGTHS) {
    for (let dots = 3; dots >= 0; dots--) {
      if (Math.round(base * (DOTTED_MULT[dots] ?? 1)) === durationTicks) {
        return { type: typeName as NoteType, dots };
      }
    }
  }
  return null;
}

export function ticksToBeats(ticks: number): number {
  return ticks / TICKS_PER_QUARTER;
}

/** Notated duration choices for the inspector (all durationShape-
 * representable, no-tuplet subset) — the notated-duration control
 * writes its ticks into the existing duration input. */
export const NOTATED_DURATIONS: { label: string; ticks: number }[] = [
  { label: "whole", ticks: 3840 },
  { label: "dotted half", ticks: 2880 },
  { label: "half", ticks: 1920 },
  { label: "dotted quarter", ticks: 1440 },
  { label: "quarter", ticks: 960 },
  { label: "dotted eighth", ticks: 720 },
  { label: "eighth", ticks: 480 },
  { label: "16th", ticks: 240 },
  { label: "32nd", ticks: 120 },
  { label: "64th", ticks: 60 },
];

export function beatsToTicks(beats: number): number {
  return Math.round(beats * TICKS_PER_QUARTER);
}

// --- canonical mirror (server-side semantics, services/api/edits.py) ---------

/** Apply one op to a canonical doc the way services/api/edits.py does. Pure:
 * returns a new doc; collision/containment checks are the SERVER's job
 * (REVISION_CONFLICT / EDIT_VALIDATION_FAILED surface at save). */
export function applyOp(doc: CanonicalScoreDoc, op: EditOp): CanonicalScoreDoc {
  const manual = (note: CanonicalNote): CanonicalNote => ({ ...note, provenance: "manual" });
  const notes = doc.notes;
  switch (op.type) {
    case "setPitch":
      return {
        ...doc,
        notes: notes.map((n) =>
          n.id === op.noteId
            ? manual({
                ...n,
                pitch: op.pitch,
                // a pitch change without an explicit accidental drops the
                // stale written accidental (exporter spells sharps-only)
                writtenAccidental: op.accidental ?? null,
              })
            : n,
        ),
      };
    case "setOnset":
      return {
        ...doc,
        notes: notes.map((n) => (n.id === op.noteId ? manual({ ...n, onsetTick: op.onsetTick }) : n)),
      };
    case "setDuration":
      return {
        ...doc,
        notes: notes.map((n) =>
          n.id === op.noteId ? manual({ ...n, durationTicks: op.durationTicks }) : n,
        ),
      };
    case "setStaff":
      return {
        ...doc,
        notes: notes.map((n) => (n.id === op.noteId ? manual({ ...n, staff: op.staff }) : n)),
      };
    case "setAccidental":
      return {
        ...doc,
        notes: notes.map((n) =>
          n.id === op.noteId ? manual({ ...n, writtenAccidental: op.accidental }) : n,
        ),
      };
    case "insertNote":
      return {
        ...doc,
        notes: [
          ...notes,
          {
            id: op.noteId,
            measureId: op.measureId,
            staff: op.staff,
            voice: op.voice,
            onsetTick: op.onsetTick,
            durationTicks: op.durationTicks,
            pitch: op.pitch,
            writtenAccidental: op.accidental ?? null,
            sourcePerformanceNoteIds: [],
            provenance: "manual",
          },
        ],
      };
    case "deleteNotes":
      return { ...doc, notes: notes.filter((n) => !op.noteIds.includes(n.id)) };
  }
}

// --- op tracker: canonical ops in lockstep with mdom history ----------------

/** One inspector action = one history.edit transaction = one tracked batch.
 * undo()/redo() must be called only after the matching history call returned
 * true, keeping the stacks 1:1 with mdom history (the single source of truth
 * for document state; this tracker is the canonical-op projection). */
export class EditTracker {
  private applied: EditOp[][] = [];
  private undone: EditOp[][] = [];

  get dirtyCount(): number {
    return this.applied.reduce((n, batch) => n + batch.length, 0);
  }

  get canUndo(): boolean {
    return this.applied.length > 0;
  }

  get canRedo(): boolean {
    return this.undone.length > 0;
  }

  record(batch: EditOp[]): void {
    this.applied.push(batch);
    this.undone = [];
  }

  undo(): void {
    const batch = this.applied.pop();
    if (batch) this.undone.push(batch);
  }

  redo(): void {
    const batch = this.undone.pop();
    if (batch) this.applied.push(batch);
  }

  clear(): void {
    this.applied = [];
    this.undone = [];
  }

  /** Peels the leading `count` flat ops (whole batches) off the applied
   * stack — the saved prefix after a successful save — so only edits applied
   * AFTER the save snapshot remain tracked. Undo/redo is paused while a save
   * is in flight, so the applied stack only grows during it and the leading
   * batches are exactly the posted ones. `undone` (the redo stack) is
   * untouched: those batches were not part of the save. */
  takeSaved(count: number): EditOp[] {
    const taken: EditOp[] = [];
    let remaining = count;
    while (this.applied.length > 0 && remaining >= this.applied[0]!.length) {
      const batch = this.applied.shift()!;
      taken.push(...batch);
      remaining -= batch.length;
    }
    return taken;
  }

  /** All ops in application order — the save payload. */
  operations(): EditOp[] {
    return this.applied.flat();
  }
}

/** Client-side note id for inserts: sn_ + 10 lowercase alphanumerics
 * (canonical-score-1 id pattern). */
export function newNoteId(): string {
  const chars = "0123456789abcdefghijklmnopqrstuvwxyz";
  let id = "";
  for (let i = 0; i < 10; i++) id += chars[Math.floor(Math.random() * chars.length)];
  return `sn_${id}`;
}

/** Client operation ID: co_ + 16 lowercase alphanumerics.
 * One per pending batch, frozen across autosave retries so the server can
 * replay instead of duplicating (migration 0006: unique per (run, key)). */
export function newClientOpId(): string {
  const chars = "0123456789abcdefghijklmnopqrstuvwxyz";
  let id = "";
  for (let i = 0; i < 16; i++) id += chars[Math.floor(Math.random() * chars.length)];
  return `co_${id}`;
}

// --- onset grid -----------

/** Grid choices in ticks. The grid is
 * "visible" as the selectable subdivision the inspector snaps to and labels. */
export const GRID_OPTIONS: { label: string; ticks: number }[] = [
  { label: "quarter", ticks: 960 },
  { label: "eighth", ticks: 480 },
  { label: "16th", ticks: 240 },
];

/** Default grid: the eighth — coarse enough for fast snapping, fine enough
 * for corrections; the inspector lets the user switch (quarter / 16th). */
export const DEFAULT_GRID_TICKS = 480;

/** Snap an absolute onset tick to the nearest grid tick (never below 0). */
export function snapOnsetToGrid(ticks: number, gridTicks: number): number {
  return Math.max(0, Math.round(ticks / gridTicks) * gridTicks);
}

// --- multi-note gesture batching -----------

export interface MultiPitchResult {
  ops: EditOp[];
  error: string | null;
}

/** One pitch delta over MANY notes = ONE batch of setPitch ops applied in a
 * single history transaction (one undo entry, one revision POST). All-or-
 * nothing: any note out of the MIDI range rejects the whole gesture so no
 * partial application ever persists. */
export function buildMultiPitch(selected: { id: string; pitch: number }[], delta: number): MultiPitchResult {
  if (selected.length === 0) return { ops: [], error: "no notes selected" };
  const ops: EditOp[] = [];
  for (const note of selected) {
    const pitch = note.pitch + delta;
    if (pitch < 0 || pitch > 127) {
      return { ops: [], error: `pitch ${pitch} on ${note.id} is outside MIDI 0–127 — nothing was changed` };
    }
    ops.push({ type: "setPitch", noteId: note.id, pitch });
  }
  return { ops, error: null };
}

/** A multi-note deletion is ONE deleteNotes op (the server's contract keeps
 * it one revision) covering every selected id. */
export function buildMultiDelete(ids: string[]): MultiPitchResult {
  if (ids.length === 0) return { ops: [], error: "no notes selected" };
  return { ops: [{ type: "deleteNotes", noteIds: [...ids] }], error: null };
}

// --- autosave -----------

/** Idle delay before the pending batch auto-POSTs as a revision. */
export const AUTOSAVE_DELAY_MS = 1500;

/** Debounced autosave timer: every pending-batch change reschedules the fire
 * at +delay (idle since the LAST edit); fire() is a plain callback so the
 * caller decides whether the pending batch is actually saveable. Cancel is
 * idempotent and mandatory on unmount/reload-from-server. */
export class AutosaveTimer {
  private handle: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly delayMs: number,
    private readonly fire: () => void,
  ) {}

  schedule(): void {
    this.cancel();
    this.handle = setTimeout(() => {
      this.handle = null;
      this.fire();
    }, this.delayMs);
  }

  cancel(): void {
    if (this.handle !== null) {
      clearTimeout(this.handle);
      this.handle = null;
    }
  }
}

// --- mdom document helpers (the rendering side of the bridge) ---------------

export interface MdomNoteRef {
  note: MNote;
  voice: MVoice;
}

/** Traverse every note of every voice in document order. */
export function eachNote(doc: MDocument, visit: (note: MNote, voice: MVoice) => void): void {
  for (const part of doc.score.parts) {
    for (const measure of part.measures) {
      for (const voice of measure.voices) {
        for (const note of voice.notes) visit(note, voice);
      }
    }
  }
}

export function findNoteById(doc: MDocument, id: string): MdomNoteRef | null {
  let found: MdomNoteRef | null = null;
  eachNote(doc, (note, voice) => {
    if (found) return;
    if (note.getAttribute("id") === id) found = { note, voice };
  });
  return found;
}

/** Voice for (measureIndex, staff) — the exporter's grand-staff layout gives
 * treble voice "1" and bass voice "5"; match by staff, fall back to id. */
export function findVoice(doc: MDocument, measureIndex: number, staff: 1 | 2): MVoice | null {
  const part = doc.score.parts[0];
  const measure = part?.measures[measureIndex];
  if (!measure) return null;
  return measure.voices.find((v) => v.staff === String(staff)) ?? null;
}

/** Apply a tracked op batch to the RENDERED document. Every caller wraps this
 * in ONE session.history.edit transaction (one undo step per batch). Throws
 * before any mutation on unrepresentable input (history restores on throw).
 * `measures` is the canonical measure table: mdom onsets are beats relative
 * to their measure, canonical ticks are absolute. */
export function applyOpsToMdom(
  doc: MDocument,
  batch: EditOp[],
  measures: { id: string; startTick: number }[],
): void {
  for (const op of batch) applyOpToMdom(doc, op, measures);
}

function pitchSpecOf(midi: number): { step: string; octave: number; alter: number | undefined } {
  const { step, alter, octave } = pitchSpelling(midi);
  return { step, octave, alter: alter || undefined };
}

function measureIndexById(measures: { id: string }[], measureId: string): number {
  const index = measures.findIndex((m) => m.id === measureId);
  if (index < 0) throw new Error(`measure ${measureId} not found in the loaded document`);
  return index;
}

function requireNote(doc: MDocument, noteId: string): MdomNoteRef {
  const ref = findNoteById(doc, noteId);
  if (!ref) throw new Error(`note ${noteId} not found in the rendered document`);
  return ref;
}

function requireShape(ticks: number, what: string): { type: NoteType; dots: number } {
  const shape = durationShape(ticks);
  if (!shape) {
    throw new Error(`${what}: duration ${ticks} ticks is not representable without tuplets`);
  }
  return shape;
}

function applyOpToMdom(
  doc: MDocument,
  op: EditOp,
  measures: { id: string; startTick: number }[],
): void {
  switch (op.type) {
    case "setPitch": {
      const ref = requireNote(doc, op.noteId);
      ref.note.setPitch(pitchSpecOf(op.pitch));
      break;
    }
    case "setDuration": {
      const ref = requireNote(doc, op.noteId);
      const shape = requireShape(op.durationTicks, `setDuration ${op.noteId}`);
      // resize keeps later entries at their onsets — the canonical
      // setDuration semantics (voice ripple is deferred, see services/api/edits.py)
      ref.voice.resize(ref.note, { type: shape.type, dots: shape.dots });
      break;
    }
    case "setStaff": {
      const ref = requireNote(doc, op.noteId);
      if (ref.note.staff === String(op.staff)) break; // already there
      // The exporter's grand-staff layout names treble voice "1" and bass
      // voice "5"; the destination voice exists in every measure because the
      // exporter rest-fills both staffs. setVoice preserves the note's
      // timeline onset via backup/forward and keeps the sn_ id. Limit: a
      // <chord/> sibling sharing the onset moves with it (mdom moves the
      // stack); the canonical mirror + server stay per-note.
      const part = ref.voice.part;
      const measureIndex = part.measures.indexOf(ref.voice.measure);
      const destination = findVoice(doc, measureIndex, op.staff);
      if (!destination) {
        throw new Error(`setStaff ${op.noteId}: no staff-${op.staff} voice in the measure`);
      }
      ref.note.setVoice(destination.id, { staff: String(op.staff) });
      break;
    }
    case "setAccidental": {
      const ref = requireNote(doc, op.noteId);
      const pitch = ref.note.pitch;
      if (!pitch) throw new Error(`setAccidental ${op.noteId}: rest notes carry no spelling`);
      // respell the written pitch (C# -> Db) and stamp the printed glyph;
      // the sounding MIDI pitch never changes
      ref.note.setPitch(respelledPitchSpec(midiOfPitch(pitch), op.accidental));
      ref.note.setAccidental(op.accidental);
      break;
    }
    case "setOnset": {
      const ref = requireNote(doc, op.noteId);
      const pitch = ref.note.pitch;
      if (!pitch) throw new Error(`setOnset ${op.noteId}: rest notes cannot be re-timed`);
      // mdom duration is in divisions; the exporter writes divisions = 960 =
      // ticksPerQuarter, so mdom duration == canonical ticks here
      const shape = requireShape(ref.note.duration ?? 0, `setOnset ${op.noteId}`);
      const part = ref.voice.part;
      const measureIndex = part.measures.indexOf(ref.voice.measure);
      if (measureIndex < 0) throw new Error(`setOnset ${op.noteId}: measure not found`);
      const startTick = measures[measureIndex]?.startTick ?? 0;
      // Remove + re-add with the id re-stamped so
      // canonical identity (sn_ ids) survives the move
      ref.voice.removeEntry(ref.note);
      const moved = ref.voice.addNote({
        onset: ticksToBeats(op.onsetTick - startTick),
        step: pitch.step,
        octave: pitch.octave,
        alter: pitch.alter || undefined,
        type: shape.type,
        dots: shape.dots,
      });
      moved.setAttribute("id", op.noteId);
      break;
    }
    case "insertNote": {
      const measureIndex = measureIndexById(measures, op.measureId);
      const voice = findVoice(doc, measureIndex, op.staff);
      if (!voice) {
        throw new Error(`insertNote: no staff-${op.staff} voice in measure ${op.measureId}`);
      }
      const shape = requireShape(op.durationTicks, `insertNote ${op.noteId}`);
      const startTick = measures[measureIndex]?.startTick;
      if (startTick === undefined) throw new Error(`measure ${op.measureId} has no startTick`);
      const spec = pitchSpecOf(op.pitch);
      const note = voice.addNote({
        onset: ticksToBeats(op.onsetTick - startTick),
        step: spec.step,
        octave: spec.octave,
        alter: spec.alter,
        type: shape.type,
        dots: shape.dots,
      });
      note.setAttribute("id", op.noteId);
      break;
    }
    case "deleteNotes": {
      for (const noteId of op.noteIds) {
        const ref = requireNote(doc, noteId);
        // removing a chord member drops one tone; removing the lead fills the
        // time with rests — both match "deletion leaves rest space"
        ref.voice.removeEntry(ref.note);
      }
      break;
    }
  }
}

/** Documented editing test surface (provenance.ts pattern): e2e reads the
 * editing state and canonical note facts through window.__srEdit instead of
 * pixel/coordinate guessing. */
export interface EditingTestHook {
  editingRevisionId(): string | null;
  editingBaseVersion(): number | null;
  dirtyCount(): number;
  canUndo(): boolean;
  canRedo(): boolean;
  /** Multi-selection, document order — e2e
   * asserts a gesture batches N notes into ONE tracked op batch. */
  selectionIds(): string[];
  /** The pending batch's client operation ID (autosave idempotency key),
   * null when no save has been attempted for the current batch. */
  pendingClientOpId(): string | null;
  /** Milliseconds the debounced autosave waits after the last edit. */
  autosaveDelayMs(): number;
  /** canonical facts of a note from the LOCAL mirror (edited state) */
  notePitch(noteId: string): number | null;
  noteOnset(noteId: string): number | null;
  noteDuration(noteId: string): number | null;
  noteStaff(noteId: string): 1 | 2 | null;
  noteAccidental(noteId: string): Accidental | null;
}

let editingHook: EditingTestHook | null = null;

export function setEditingTestHook(hook: EditingTestHook | null): void {
  editingHook = hook;
  if (hook) window.__srEdit = hook;
  else delete window.__srEdit;
}

export function editingTestHook(): EditingTestHook | null {
  return editingHook;
}

declare global {
  interface Window {
    __srEdit?: EditingTestHook;
  }
}
