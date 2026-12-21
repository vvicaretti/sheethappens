import { describe, expect, it } from "vitest";
import {
  DEFAULT_MICROSECONDS_PER_QUARTER,
  isMidiFilename,
  midiDurationSeconds,
  midiDurationSecondsFixed,
  midiTickToSeconds,
  midiTickToSecondsFixed,
  parseMidi,
  tempoSegments,
} from "./midi";

const u32 = (n: number): number[] => [(n >>> 24) & 0xff, (n >>> 16) & 0xff, (n >>> 8) & 0xff, n & 0xff];
const str = (s: string): number[] => [...s].map((c) => c.charCodeAt(0));
const vlq = (n: number): number[] => {
  if (n < 0x80) return [n];
  if (n < 0x4000) return [0x80 | (n >> 7), n & 0x7f];
  return [0x80 | (n >> 14), 0x80 | ((n >> 7) & 0x7f), n & 0x7f];
};
const chunk = (id: string, body: number[]): number[] => [...str(id), ...u32(body.length), ...body];

function smf(division: number, tracks: number[][]): Uint8Array {
  const header = [...str("MThd"), ...u32(6), 0, 0, 0, tracks.length, (division >> 8) & 0xff, division & 0xff];
  return new Uint8Array([...header, ...tracks.map((t) => chunk("MTrk", t)).flat()]);
}

describe("parseMidi", () => {
  it("parses format 0 with one note and a tempo event", () => {
    // tempo 500000 µs/quarter; note-on C4 ch0 vel 100; off 96 ticks later
    const bytes = smf(96, [
      [
        ...vlq(0), 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20,
        ...vlq(0), 0x90, 0x3c, 0x64,
        ...vlq(96), 0x80, 0x3c, 0x40,
        ...vlq(0), 0xff, 0x2f, 0x00,
      ],
    ]);
    const parsed = parseMidi(bytes);
    expect(parsed.division).toBe(96);
    expect(parsed.tempoChanges).toEqual([{ tick: 0, microsecondsPerQuarter: 500_000 }]);
    expect(parsed.notes).toEqual([
      { channel: 0, pitch: 60, velocity: 100, onsetTick: 0, durationTicks: 96 },
    ]);
  });

  it("pairs notes across running status and treats note-on velocity 0 as note-off", () => {
    const bytes = smf(480, [
      [
        ...vlq(0), 0x90, 0x3c, 0x64,
        // running status: the second note-on and both note-offs omit 0x90/0x80
        ...vlq(10), 0x3e, 0x50,
        ...vlq(470), 0x3c, 0x00, // note-on vel 0 = note-off
        ...vlq(0), 0x3e, 0x40,
        ...vlq(0), 0xff, 0x2f, 0x00,
      ],
    ]);
    const parsed = parseMidi(bytes);
    expect(parsed.tempoChanges).toEqual([]); // default tempo applies
    expect(parsed.notes).toEqual([
      { channel: 0, pitch: 60, velocity: 100, onsetTick: 0, durationTicks: 480 },
      { channel: 0, pitch: 62, velocity: 80, onsetTick: 10, durationTicks: 470 },
    ]);
  });

  it("merges format 1 tracks onto one absolute tick clock", () => {
    const tempoTrack = [...vlq(0), 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20, ...vlq(0), 0xff, 0x2f, 0x00];
    const notesTrack = [
      ...vlq(0), 0x91, 0x40, 0x64, // note-on ch1
      ...vlq(240), 0x81, 0x40, 0x40, // note-off ch1
      ...vlq(0), 0xff, 0x2f, 0x00,
    ];
    const parsed = parseMidi(smf(480, [tempoTrack, notesTrack]));
    expect(parsed.notes).toEqual([
      { channel: 1, pitch: 64, velocity: 100, onsetTick: 0, durationTicks: 240 },
    ]);
    expect(midiTickToSeconds(parsed, 240)).toBeCloseTo(0.25, 6);
  });

  it("skips unknown chunk types and program changes", () => {
    const bytes = new Uint8Array([
      ...smf(96, [[...vlq(0), 0xc0, 0x00, ...vlq(0), 0xff, 0x2f, 0x00]]),
      ...chunk("XFIR", [1, 2, 3]),
    ]);
    expect(parseMidi(bytes).notes).toEqual([]);
  });

  it("rejects truncated and malformed input", () => {
    expect(() => parseMidi(new Uint8Array([0x4d]))).toThrow();
    expect(() => parseMidi(smf(96, []))).toThrow(); // no MTrk chunks
    // SMPTE division (high bit of the high byte set) is unsupported
    const smpte = smf(0xe728, [[...vlq(0), 0xff, 0x2f, 0x00]]);
    expect(() => parseMidi(smpte)).toThrow(/SMPTE/);
  });
});

describe("midiTickToSeconds (tempo-integrated tick clock)", () => {
  const parsed = {
    division: 480,
    notes: [],
    tempoChanges: [
      { tick: 0, microsecondsPerQuarter: 500_000 },
      { tick: 480, microsecondsPerQuarter: 250_000 },
    ],
  };

  it("integrates every tempo segment before the tick", () => {
    expect(midiTickToSeconds(parsed, 0)).toBe(0);
    expect(midiTickToSeconds(parsed, 240)).toBeCloseTo(0.25, 6); // 0.5 s/quarter
    expect(midiTickToSeconds(parsed, 480)).toBeCloseTo(0.5, 6);
    expect(midiTickToSeconds(parsed, 960)).toBeCloseTo(0.75, 6); // + 0.25 s/quarter
  });

  it("uses the default tempo when the file declares none", () => {
    const plain = { division: 480, notes: [], tempoChanges: [] };
    expect(tempoSegments(plain)).toEqual([
      { startTick: 0, microsecondsPerQuarter: DEFAULT_MICROSECONDS_PER_QUARTER },
    ]);
    expect(midiTickToSeconds(plain, 480)).toBeCloseTo(0.5, 6);
  });

  it("computes the playback length from the last note-off", () => {
    const withNotes = {
      division: 480,
      notes: [
        { channel: 0, pitch: 60, velocity: 100, onsetTick: 0, durationTicks: 480 },
        { channel: 0, pitch: 67, velocity: 100, onsetTick: 480, durationTicks: 240 },
      ],
      tempoChanges: [{ tick: 0, microsecondsPerQuarter: 500_000 }],
    };
    expect(midiDurationSeconds(withNotes)).toBeCloseTo(0.75, 6);
    expect(midiDurationSeconds({ division: 480, notes: [], tempoChanges: [] })).toBe(0);
  });
});

describe("isMidiFilename (client-side take classification)", () => {
  it("accepts the server-side .mid/.midi extension allowlist", () => {
    expect(isMidiFilename("take.mid")).toBe(true);
    expect(isMidiFilename("TAKE.MIDI")).toBe(true);
    expect(isMidiFilename("no-extension.mid")).toBe(true);
  });

  it("treats everything else as an audio/original take", () => {
    expect(isMidiFilename("take.wav")).toBe(false);
    expect(isMidiFilename("take.mp3")).toBe(false);
    expect(isMidiFilename("midifake.midx")).toBe(false);
    expect(isMidiFilename("mid")).toBe(false);
    expect(isMidiFilename("")).toBe(false);
  });
});

describe("fixed-tempo playback", () => {
  it("maps ticks linearly at the given bpm, ignoring embedded tempo events", () => {
    // same file as the tempo-integration test above: 480 ppq, tempo 60 (1 s
    // per quarter) then a change to 120 mid-file
    const tempoTrack = [
      ...vlq(0), 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20, // 500000 µs (120bpm)
      ...vlq(480), 0xff, 0x51, 0x03, 0x0f, 0x42, 0x40, // 1000000 µs at tick 480
      ...vlq(0), 0xff, 0x2f, 0x00,
    ];
    const parsed = parseMidi(smf(480, [tempoTrack]));
    // fixed 60 bpm: every quarter is exactly 1 s regardless of the events
    expect(midiTickToSecondsFixed(parsed, 0, 60)).toBe(0);
    expect(midiTickToSecondsFixed(parsed, 480, 60)).toBe(1);
    expect(midiTickToSecondsFixed(parsed, 960, 60)).toBe(2);
    // the integrated (automatic) clock DOES follow the event: tick 960 is 1.5 s
    expect(midiTickToSeconds(parsed, 960)).toBe(1.5);
  });

  it("durations under fixed tempo use the same linear clock", () => {
    const tempoTrack = [...vlq(0), 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20, ...vlq(0), 0xff, 0x2f, 0x00];
    const notesTrack = [
      ...vlq(0), 0x90, 60, 100,
      ...vlq(960), 0x80, 60, 0,
      ...vlq(0), 0xff, 0x2f, 0x00,
    ];
    const parsed = parseMidi(smf(480, [tempoTrack, notesTrack]));
    expect(midiDurationSecondsFixed(parsed, 120)).toBe(1); // 960 ticks @120 bpm, 480 ppq
  });
});
