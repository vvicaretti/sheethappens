// Hand-rolled Standard MIDI File (SMF) reader + tick→seconds timing
//. The run's `midi` artefact is played back through
// Web Audio; a small dependency-free parser keeps the app fully offline
// (no CDN sample loading) and the timing math unit testable.
//
// Supports the subset the transcription engine publishes: format 0/1 files,
// running status, note on/off pairing (note-on with velocity 0 counts as
// note-off) and the set-tempo meta event. Everything else is skipped.

/** Client-side take classification from the filename: .mid/.midi
 * files are MIDI takes — the server derives the asset kind from the same
 * extension allowlist (routers/assets.py _classify), so this never diverges
 * for the extensions it accepts. */
export function isMidiFilename(name: string): boolean {
  const dot = name.lastIndexOf(".");
  if (dot < 0) return false; // no extension: never a MIDI take
  const ext = name.slice(dot + 1).toLowerCase();
  return ext === "mid" || ext === "midi";
}

export interface MidiNote {
  channel: number;
  pitch: number;
  velocity: number;
  /** Absolute tick from the start of the file (tracks merged). */
  onsetTick: number;
  durationTicks: number;
}

export interface TempoChange {
  tick: number;
  microsecondsPerQuarter: number;
}

export interface ParsedMidi {
  /** Ticks per quarter note (SMF header division; SMPTE time rejected). */
  division: number;
  notes: MidiNote[];
  tempoChanges: TempoChange[];
}

export const DEFAULT_MICROSECONDS_PER_QUARTER = 500_000;

class ByteReader {
  private pos = 0;

  constructor(private readonly bytes: Uint8Array) {}

  get position(): number {
    return this.pos;
  }

  set position(value: number) {
    this.pos = Math.min(Math.max(0, value), this.bytes.length);
  }

  get remaining(): number {
    return this.bytes.length - this.pos;
  }

  u8(): number {
    if (this.pos >= this.bytes.length) throw new Error("midi: truncated");
    return this.bytes[this.pos++]!;
  }

  u32(): number {
    return ((this.u8() * 0x1000000 + (this.u8() << 16) + (this.u8() << 8) + this.u8()) >>> 0);
  }

  /** Variable-length quantity (SMF §VLQ). */
  vlq(): number {
    let value = 0;
    for (;;) {
      const b = this.u8();
      value = (value << 7) | (b & 0x7f);
      if ((b & 0x80) === 0) return value;
    }
  }

  skip(n: number): void {
    this.pos = Math.min(this.pos + n, this.bytes.length);
  }
}

export function parseMidi(bytes: Uint8Array): ParsedMidi {
  const r = new ByteReader(bytes);
  const expect = (tag: string): void => {
    for (const ch of tag) {
      if (r.u8() !== ch.charCodeAt(0)) throw new Error(`midi: expected ${tag}`);
    }
  };
  expect("MThd");
  const headerLen = r.u32();
  const format = (r.u8() << 8) | r.u8();
  const trackCount = (r.u8() << 8) | r.u8();
  const division = (r.u8() << 8) | r.u8();
  if (division & 0x8000) throw new Error("midi: SMPTE time division is not supported");
  r.skip(headerLen - 6);

  const notes: MidiNote[] = [];
  const tempoChanges: TempoChange[] = [];
  let tracks = 0;
  while (r.remaining >= 8) {
    const id = String.fromCharCode(r.u8(), r.u8(), r.u8(), r.u8());
    const len = r.u32();
    const end = r.position + len;
    if (id === "MTrk") {
      parseTrack(r, end, notes, tempoChanges);
      tracks++;
    }
    r.position = end; // skip unknown chunk types (and any overshoot)
  }
  if (tracks === 0) throw new Error("midi: no MTrk chunks");
  if (format !== 0 && format !== 1) throw new Error(`midi: unsupported format ${format}`);
  if (trackCount === 0) throw new Error("midi: empty file");
  return { division, notes, tempoChanges };
}

function parseTrack(
  r: ByteReader,
  end: number,
  notes: MidiNote[],
  tempoChanges: TempoChange[],
): void {
  let tick = 0;
  let runningStatus = 0;
  const open = new Map<string, { channel: number; pitch: number; velocity: number; onsetTick: number }>();
  const close = (key: string, endTick: number): void => {
    const on = open.get(key);
    if (!on) return;
    open.delete(key);
    if (endTick > on.onsetTick) {
      notes.push({
        channel: on.channel,
        pitch: on.pitch,
        velocity: on.velocity,
        onsetTick: on.onsetTick,
        durationTicks: endTick - on.onsetTick,
      });
    }
  };
  while (r.position < end) {
    tick += r.vlq();
    let status = r.u8();
    if (status < 0x80) {
      // data byte without a status byte: reuse the previous one
      if (runningStatus === 0) throw new Error("midi: running status without a status byte");
      r.skip(-1);
      status = runningStatus;
    } else if (status < 0xf0) {
      runningStatus = status;
    } else if (status !== 0xff) {
      runningStatus = 0; // sysex/escape cancels running status
    }
    if (status === 0xff) {
      const type = r.u8();
      const len = r.vlq();
      if (type === 0x51 && len === 3) {
        tempoChanges.push({
          tick,
          microsecondsPerQuarter: (r.u8() << 16) | (r.u8() << 8) | r.u8(),
        });
      } else {
        r.skip(len);
      }
      if (type === 0x2f) return; // end of track
    } else if (status === 0xf0 || status === 0xf7) {
      r.skip(r.vlq()); // sysex / escape
    } else {
      const kind = status & 0xf0;
      const channel = status & 0x0f;
      if (kind === 0x90) {
        const pitch = r.u8();
        const velocity = r.u8();
        const key = `${channel}:${pitch}`;
        if (velocity === 0) {
          close(key, tick);
        } else {
          close(key, tick); // re-trigger cuts the still-open note
          open.set(key, { channel, pitch, velocity, onsetTick: tick });
        }
      } else if (kind === 0x80) {
        const pitch = r.u8();
        r.u8(); // release velocity — unused
        close(`${channel}:${pitch}`, tick);
      } else if (kind === 0xc0 || kind === 0xd0) {
        r.skip(1); // program change / channel aftertouch: one data byte
      } else {
        r.skip(2); // control change, pitch bend, poly aftertouch
      }
    }
  }
}

export interface TempoSegment {
  startTick: number;
  microsecondsPerQuarter: number;
}

/** Tempo map as contiguous segments starting at tick 0 (default 120 BPM). */
export function tempoSegments(parsed: ParsedMidi): TempoSegment[] {
  const sorted = [...parsed.tempoChanges].sort((a, b) => a.tick - b.tick);
  const segments: TempoSegment[] = [
    { startTick: 0, microsecondsPerQuarter: DEFAULT_MICROSECONDS_PER_QUARTER },
  ];
  for (const c of sorted) {
    const last = segments[segments.length - 1]!;
    if (c.tick <= last.startTick) last.microsecondsPerQuarter = c.microsecondsPerQuarter;
    else segments.push({ startTick: c.tick, microsecondsPerQuarter: c.microsecondsPerQuarter });
  }
  return segments;
}

/** Absolute seconds at `tick`, integrating every tempo change before it. */
export function midiTickToSeconds(parsed: ParsedMidi, tick: number): number {
  const segments = tempoSegments(parsed);
  let seconds = 0;
  for (let i = 0; i < segments.length; i++) {
    const seg = segments[i]!;
    const nextStart = i + 1 < segments.length ? segments[i + 1]!.startTick : Infinity;
    const span = Math.min(tick, nextStart) - seg.startTick;
    if (span > 0) seconds += (span * seg.microsecondsPerQuarter) / (parsed.division * 1_000_000);
  }
  return seconds;
}

/** End of the last note (note-off time) in seconds — the playback length. */
export function midiDurationSeconds(parsed: ParsedMidi): number {
  let end = 0;
  for (const note of parsed.notes) {
    const sec = midiTickToSeconds(parsed, note.onsetTick + note.durationTicks);
    if (sec > end) end = sec;
  }
  return end;
}

/** Absolute seconds at `tick` under one fixed bpm, ignoring the file's set
 * tempo events. `bpm` is the fixed tempo (a score's tempoMark). */
export function midiTickToSecondsFixed(parsed: ParsedMidi, tick: number, bpm: number): number {
  return (tick * 60) / (parsed.division * bpm);
}

/** End of the last note under one fixed bpm. */
export function midiDurationSecondsFixed(parsed: ParsedMidi, bpm: number): number {
  let end = 0;
  for (const note of parsed.notes) {
    const sec = midiTickToSecondsFixed(parsed, note.onsetTick + note.durationTicks, bpm);
    if (sec > end) end = sec;
  }
  return end;
}
