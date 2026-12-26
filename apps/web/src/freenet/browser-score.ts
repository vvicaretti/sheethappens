import { ApiProblem, type RevisionDetail } from "../api/client";
import {
  applyOp, durationShape, pitchSpelling, type CanonicalNote, type CanonicalScoreDoc,
} from "../pages/editing";
import { parseMidi, tempoSegments } from "../pages/midi";
import type { PerformanceNoteTimes } from "../pages/provenance";
import type { BrowserScoreSettings } from "./score-settings";
import type { ScoreRuntime } from "../runtime";

const QUARTER = 960;
const BAR = QUARTER * 4;
const GRID = QUARTER / 4;
const MAX_BARS = 256;
const MAX_NOTES = 8192;
const MEASURE_ID = (bar: number) => `m_${bar + 1}`;
const encoder = new TextEncoder();

interface ScoreWarnings {
  collapsed: number;
  barline: number;
  overlap: number;
  durationShape: number;
}

export function buildBrowserScore(bytes: Uint8Array, settings: BrowserScoreSettings | null, pairedAudio: boolean) {
  const midi = parseMidi(bytes);
  if (!midi.division) throw new Error("The MIDI file has an invalid time division.");
  if (!midi.notes.length) throw new Error("The MIDI file has no complete notes.");
  if (midi.notes.length > MAX_NOTES) throw new Error("The browser score supports up to 8,192 notes.");

  const timeline = tempoSegments(midi);
  if (timeline.some((segment) => segment.microsecondsPerQuarter <= 0)) throw new Error("The MIDI tempo must be positive.");
  const times = [0];
  for (let i = 1; i < timeline.length; i++) {
    const previous = timeline[i - 1]!;
    times.push(times[i - 1]! + (timeline[i]!.startTick - previous.startTick) * previous.microsecondsPerQuarter / (midi.division * 1_000_000));
  }
  function secondsAt(tick: number): number {
    let lower = 0, upper = timeline.length;
    while (upper - lower > 1) {
      const middle = Math.floor((lower + upper) / 2);
      if (timeline[middle]!.startTick <= tick) lower = middle;
      else upper = middle;
    }
    const segment = timeline[lower]!;
    return times[lower]! + (tick - segment.startTick) * segment.microsecondsPerQuarter / (midi.division * 1_000_000);
  }

  const startingTempo = midi.tempoChanges.find((tempo) => tempo.tick === 0)?.microsecondsPerQuarter || 500_000;
  const tempoMark = settings?.bpm ?? 60_000_000 / startingTempo;
  const grid = settings ? QUARTER / settings.gridSubdivision : GRID;
  const snap = (tick: number) => Math.round(tick / grid) * grid;
  const warnings: ScoreWarnings = { collapsed: 0, barline: 0, overlap: 0, durationShape: 0 };
  const performance: PerformanceNoteTimes[] = [];

  const notes = midi.notes.map((note, index): CanonicalNote => {
    const onsetSec = secondsAt(note.onsetTick);
    const offsetSec = secondsAt(note.onsetTick + note.durationTicks);
    const id = `pn_${index + 1}`;
    performance.push({ id, onsetSec, offsetSec });
    const onsetTick = snap(settings ? onsetSec * tempoMark * QUARTER / 60 : note.onsetTick * QUARTER / midi.division);
    // Match the Python composition builder by quantising each endpoint.
    // Older archives keep their original grid and timing interpretation.
    const length = settings
      ? snap(offsetSec * tempoMark * QUARTER / 60) - onsetTick
      : snap(note.durationTicks * QUARTER / midi.division);
    if (!Number.isSafeInteger(onsetTick) || onsetTick < 0 || onsetTick >= MAX_BARS * BAR
      || !Number.isSafeInteger(length)) throw new Error("The browser score supports up to 256 measures.");
    if (length <= 0) warnings.collapsed++;
    return {
      id: `sn_${index + 1}`, measureId: MEASURE_ID(Math.floor(onsetTick / BAR)),
      onsetTick, durationTicks: Math.max(grid, length),
      pitch: note.pitch, staff: note.pitch >= 60 ? 1 : 2, voice: 1, provenance: "transcribed",
      sourcePerformanceNoteIds: pairedAudio ? [id] : undefined,
    };
  });
  const bars = Math.floor(Math.max(...notes.map((note) => note.onsetTick)) / BAR) + 1;
  const measures = Array.from({ length: bars }, (_, index) => ({
    id: MEASURE_ID(index), index, startTick: index * BAR, durationTicks: BAR,
  }));

  const ordered = [...notes].sort((a, b) => a.staff - b.staff || a.onsetTick - b.onsetTick);
  // One voice per staff. Preserve simultaneous pitches as chords and report
  // any shortening required by the one-voice browser renderer.
  for (let first = 0; first < ordered.length;) {
    const lead = ordered[first]!;
    let next = first + 1;
    while (ordered[next]?.staff === lead.staff && ordered[next]?.onsetTick === lead.onsetTick) next++;
    const nextNote = ordered[next];
    const endOfBar = (Math.floor(lead.onsetTick / BAR) + 1) * BAR;
    for (const note of ordered.slice(first, next)) {
      let ticks = Math.min(note.durationTicks, endOfBar - note.onsetTick);
      if (ticks < note.durationTicks) warnings.barline++;
      if (nextNote?.staff === lead.staff && nextNote.onsetTick < note.onsetTick + ticks) {
        ticks = nextNote.onsetTick - note.onsetTick;
        warnings.overlap++;
      }
      if (!durationShape(ticks)) {
        warnings.durationShape++;
        if (!settings) {
          while (!durationShape(ticks)) ticks -= grid;
        }
      }
      note.durationTicks = ticks;
    }
    first = next;
  }
  const canonical: CanonicalScoreDoc = {
    schemaVersion: "canonical-score-1", ticksPerQuarter: QUARTER, tempoMark,
    timeSignature: { beats: 4, beatUnit: 4 }, keySignature: { fifths: 0, mode: "major" }, measures, notes,
  };
  return { canonical, performance, warnings };
}

function noteShape(ticks: number): string {
  // Like the Python exporter, keep the exact duration in the MusicXML
  // cursor and use the nearest shorter plain glyph when it needs a tuplet.
  const base = [3840, 1920, 960, 480, 240, 120, 60].find((length) => length <= ticks) ?? 60;
  const shape = durationShape(ticks) ?? durationShape(base)!;
  return `<type>${shape.type}</type>${"<dot/>".repeat(shape.dots)}`;
}

function rests(ticks: number, staff: number, voice: number): string {
  let xml = "";
  for (const length of [3840, 1920, 960, 480, 240, 120, 60]) {
    while (ticks >= length) {
      xml += `<note><rest/><duration>${length}</duration><voice>${voice}</voice>${noteShape(length)}<staff>${staff}</staff></note>`;
      ticks -= length;
    }
  }
  if (ticks !== 0) throw new Error("A note is off the supported notation grid.");
  return xml;
}

function xmlScore(doc: CanonicalScoreDoc): string {
  const byMeasure = new Map<string, CanonicalNote[]>();
  for (const note of doc.notes) {
    const group = byMeasure.get(note.measureId);
    if (group) group.push(note);
    else byMeasure.set(note.measureId, [note]);
  }
  const measures = doc.measures.map((bar, index) => {
    const header = index === 0 ? `<attributes><divisions>${QUARTER}</divisions><key><fifths>0</fifths>
      <mode>major</mode></key><time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>
      <clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>F</sign><line>4</line></clef></attributes>
      <direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit>
      <per-minute>${Number(doc.tempoMark.toFixed(2))}</per-minute></metronome></direction-type></direction>` : "";
    const staves = [1, 2].map((staff) => {
      const voice = staff === 1 ? 1 : 5;
      const notes = (byMeasure.get(bar.id) ?? []).filter((note) => note.staff === staff)
        .sort((a, b) => a.onsetTick - b.onsetTick || b.durationTicks - a.durationTicks || a.pitch - b.pitch);
      let cursor = bar.startTick;
      let previousOnset = -1;
      let xml = "";
      for (const note of notes) {
        const chord = note.onsetTick === previousOnset;
        if (!chord) {
          if (note.onsetTick < cursor || note.onsetTick + note.durationTicks > bar.startTick + BAR) {
            throw new Error("The edit overlaps another note on this staff or crosses a bar line.");
          }
          xml += rests(note.onsetTick - cursor, staff, voice);
          cursor = note.onsetTick + note.durationTicks;
          previousOnset = note.onsetTick;
        }
        const { step, alter, octave } = pitchSpelling(note.pitch, note.writtenAccidental);
        const accidental = note.writtenAccidental ? `<accidental>${note.writtenAccidental}</accidental>` : "";
        xml += `<note id="${note.id}">${chord ? "<chord/>" : ""}<pitch><step>${step}</step><alter>${alter}</alter>
          <octave>${octave}</octave></pitch><duration>${note.durationTicks}</duration><voice>${voice}</voice>
          ${noteShape(note.durationTicks)}${accidental}<staff>${staff}</staff></note>`;
      }
      return xml + rests(bar.startTick + BAR - cursor, staff, voice);
    });
    return `<measure number="${index + 1}">${header}${staves.join(`<backup><duration>${BAR}</duration></backup>`)}</measure>`;
  });
  return `<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list><score-part id="P1">
    <part-name>Piano</part-name></score-part></part-list><part id="P1">${measures.join("")}</part></score-partwise>`;
}

function variableLength(value: number): number[] {
  const bytes = [value & 127];
  while ((value >>= 7) > 0) bytes.unshift((value & 127) | 128);
  return bytes;
}

function midiScore(doc: CanonicalScoreDoc): ArrayBuffer {
  const tempo = Math.min(0xffffff, Math.round(60_000_000 / doc.tempoMark));
  const track = [0, 0xff, 0x51, 3, tempo >>> 16, (tempo >>> 8) & 255, tempo & 255];
  const events = doc.notes.flatMap((note) => [
    { tick: note.onsetTick, status: 0x90, pitch: note.pitch, velocity: 80 },
    { tick: note.onsetTick + note.durationTicks, status: 0x80, pitch: note.pitch, velocity: 0 },
  ]).sort((a, b) => a.tick - b.tick || a.status - b.status);
  let previous = 0;
  for (const event of events) {
    track.push(...variableLength(event.tick - previous), event.status, event.pitch, event.velocity);
    previous = event.tick;
  }
  track.push(0, 0xff, 0x2f, 0);
  const bytes = new Uint8Array(22 + track.length);
  bytes.set([77, 84, 104, 100, 0, 0, 0, 6, 0, 0, 0, 1, QUARTER >>> 8, QUARTER & 255, 77, 84, 114, 107]);
  new DataView(bytes.buffer).setUint32(18, track.length);
  bytes.set(track, 22);
  return bytes.buffer;
}

interface ArchivedRevision {
  createdAt: string;
  name: string | null;
  notes: CanonicalNote[];
}

const MAX_REVISIONS = 256;

function restoreNotes(raw: unknown, doc: CanonicalScoreDoc, sources: ReadonlySet<string>): CanonicalNote[] {
  if (!Array.isArray(raw) || raw.length > MAX_NOTES) throw new Error("Invalid score notes in project file.");
  const measures = new Map(doc.measures.map((measure) => [measure.id, measure]));
  const ids = new Set<string>();
  return raw.map((note) => {
    if (!note || typeof note !== "object") throw new Error("Invalid score note in project file.");
    const { id, measureId, staff, voice, onsetTick, durationTicks, pitch, writtenAccidental, provenance, sourcePerformanceNoteIds } = note;
    const measure = measures.get(measureId);
    if (typeof id !== "string" || !/^sn_[a-z0-9]{1,32}$/.test(id) || ids.has(id) || !measure
      || (staff !== 1 && staff !== 2) || voice !== 1
      || !Number.isInteger(onsetTick) || onsetTick < measure.startTick || onsetTick % 60 !== 0
      || !Number.isInteger(durationTicks) || durationTicks <= 0 || durationTicks % 60 !== 0
      || onsetTick + durationTicks > measure.startTick + measure.durationTicks
      || !Number.isInteger(pitch) || pitch < 0 || pitch > 127
      || (writtenAccidental != null && !["sharp", "flat", "natural"].includes(writtenAccidental))
      || (provenance !== "manual" && provenance !== "transcribed")) {
      throw new Error("Invalid score note in project file.");
    }
    if (sourcePerformanceNoteIds !== undefined
      && (!Array.isArray(sourcePerformanceNoteIds) || sourcePerformanceNoteIds.length > 1
        || sourcePerformanceNoteIds.some((source) => !sources.has(source)))) {
      throw new Error("Invalid source note reference in project file.");
    }
    ids.add(id);
    return {
      id, measureId, staff, voice, onsetTick, durationTicks, pitch, writtenAccidental, provenance,
      sourcePerformanceNoteIds,
    };
  });
}

function restoreRevisions(raw: unknown, original: RevisionDetail, sources: ReadonlySet<string>): RevisionDetail[] {
  if (raw === null) return [original];
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > MAX_REVISIONS) {
    throw new Error("Invalid score revision history in project file.");
  }
  return raw.map((entry, index) => {
    if (!entry || typeof entry !== "object") throw new Error("Invalid score revision in project file.");
    const { createdAt, name, notes } = entry;
    if (typeof createdAt !== "string" || createdAt.length > 32 || !Number.isFinite(Date.parse(createdAt))
      || (name !== null && (typeof name !== "string" || name.length > 120))) {
      throw new Error("Invalid score revision metadata in project file.");
    }
    const canonical = { ...original.canonical, notes: restoreNotes(notes, original.canonical, sources) };
    xmlScore(canonical);
    return {
      ...original, canonical, createdAt, name,
      id: index === 0 ? original.id : `revision-${index + 1}`,
      parentRevisionId: index === 0 ? null : index === 1 ? original.id : `revision-${index}`,
      baseVersion: index + 1, kind: index === 0 ? "original" : "edit",
    };
  });
}

export interface BrowserScoreRuntime extends ScoreRuntime {
  archiveRevisions(): ArchivedRevision[];
  warnings: ScoreWarnings;
}

export function browserScoreRuntime(
  runId: string, source: Uint8Array, audio?: Blob | null, archived: unknown = null,
  settings: BrowserScoreSettings | null = null,
): BrowserScoreRuntime {
  const { canonical, performance, warnings } = buildBrowserScore(source, settings, Boolean(audio));
  const sources = new Set(audio ? performance.map(({ id }) => id) : []);
  const revisions = restoreRevisions(archived, {
    id: "original", runId, parentRevisionId: null, baseVersion: 1, kind: "original",
    schemaVersion: canonical.schemaVersion, createdAt: new Date().toISOString(), canonical,
  }, sources);
  const applied = new Map<string, RevisionDetail>();
  const get = (id: string) => {
    const revision = revisions.find((item) => item.id === id);
    if (!revision) throw new Error("Score revision not found.");
    return revision;
  };
  return {
    warnings,
    archiveRevisions() {
      return revisions.map(({ createdAt, name, canonical }) => ({
        createdAt, name: name ?? null, notes: canonical.notes,
      }));
    },
    async capabilities() { return {}; },
    async assetContent() {
      if (!audio) throw new Error("No paired audio.");
      return audio.arrayBuffer();
    },
    async runArtefact(_runId, kind) {
      if (kind === "performance") return encoder.encode(JSON.stringify({ notes: audio ? performance : [] })).buffer;
      if (kind === "midi_source") return Uint8Array.from(source).buffer;
      throw new Error("This artefact is unavailable.");
    },
    async listRevisions() { return revisions.slice().reverse(); },
    async revisionDocument(_runId, id) { return get(id).canonical; },
    async revisionExport(_runId, id, kind) {
      const doc = get(id).canonical;
      if (kind === "musicxml") return encoder.encode(xmlScore(doc)).buffer;
      if (kind === "midi") return midiScore(doc);
      throw new Error("PDF export is unavailable.");
    },
    async createRevision(_runId, body) {
      const replay = body.clientOpId && applied.get(body.clientOpId);
      if (replay) return replay;
      const latest = revisions.at(-1)!;
      if (body.parentRevisionId !== latest.id || body.baseVersion !== latest.baseVersion) {
        throw new ApiProblem(409, { code: "REVISION_CONFLICT", message: "The score revision changed." });
      }
      if (revisions.length >= MAX_REVISIONS) throw new Error("This project has reached the 256-revision limit.");
      const proposed = body.operations.reduce(applyOp, latest.canonical);
      const edited = { ...proposed, notes: restoreNotes(proposed.notes, proposed, sources) };
      xmlScore(edited);
      const saved: RevisionDetail = {
        ...latest, id: `revision-${latest.baseVersion + 1}`, parentRevisionId: latest.id,
        kind: "edit", baseVersion: latest.baseVersion + 1, name: null,
        createdAt: new Date().toISOString(), canonical: edited,
      };
      revisions.push(saved);
      if (body.clientOpId) applied.set(body.clientOpId, saved);
      return saved;
    },
    async renameRevision(_runId, id, name) {
      const revision = get(id);
      if (name.length > 120) throw new Error("Revision names are limited to 120 characters.");
      revision.name = name;
      return revision;
    },
    async importMusicXml() { throw new Error("MusicXML import is unavailable in the browser prototype."); },
  };
}
