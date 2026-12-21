import { describe, expect, it, vi } from "vitest";
import {
  CAPTURE_MAX_MS,
  CAPTURE_MICROSECONDS_PER_QUARTER,
  CAPTURE_PPQ,
  MidiTakeRecorder,
  attachRecorder,
  foldMidiMessage,
  loadPreferredInputId,
  midiEventTimeMs,
  savePreferredInputId,
  serializeTakeToSmf,
  webMidiUnavailableNotice,
  type CapturedMidiEvent,
  type MidiTake,
} from "./midiCapture";
import { parseMidi } from "./midi";

/** Typed take builder: keeps the discriminated-union event kinds literal. */
const takeOf = (events: CapturedMidiEvent[], durationMs: number): MidiTake => ({
  events,
  durationMs,
  truncated: false,
});

const u32 = (n: number): number[] => [(n >>> 24) & 0xff, (n >>> 16) & 0xff, (n >>> 8) & 0xff, n & 0xff];
const str = (s: string): number[] => [...s].map((c) => c.charCodeAt(0));
const vlq = (n: number): number[] => {
  if (n < 0x80) return [n];
  if (n < 0x4000) return [0x80 | (n >> 7), n & 0x7f];
  return [0x80 | (n >> 14), 0x80 | ((n >> 7) & 0x7f), n & 0x7f];
};

describe("foldMidiMessage (capture-event normalisation seam)", () => {
  it("keeps note-on with velocity as a note-on event", () => {
    expect(foldMidiMessage([0x90, 60, 100], 12.5)).toEqual([
      { kind: "note-on", tMs: 12.5, channel: 0, pitch: 60, velocity: 100 },
    ]);
  });

  it("normalises note-on velocity 0 to a note-off", () => {
    expect(foldMidiMessage([0x91, 64, 0], 30)).toEqual([
      { kind: "note-off", tMs: 30, channel: 1, pitch: 64 },
    ]);
  });

  it("keeps explicit note-off messages", () => {
    expect(foldMidiMessage([0x80, 60, 64], 40)).toEqual([
      { kind: "note-off", tMs: 40, channel: 0, pitch: 60 },
    ]);
  });

  it("keeps raw CC64/66/67 and drops other controllers", () => {
    expect(foldMidiMessage([0xb0, 64, 127], 1)).toEqual([
      { kind: "cc", tMs: 1, channel: 0, controller: 64, value: 127 },
    ]);
    expect(foldMidiMessage([0xb0, 66, 64], 2)).toHaveLength(1);
    expect(foldMidiMessage([0xb0, 67, 10], 3)).toHaveLength(1);
    expect(foldMidiMessage([0xb0, 7, 100], 4)).toEqual([]); // volume: not a pedal
  });

  it("filters realtime/system bytes (0xFE active sensing, 0xF8 clock, sysex)", () => {
    expect(foldMidiMessage([0xfe], 5)).toEqual([]);
    expect(foldMidiMessage([0xf8], 6)).toEqual([]);
    expect(foldMidiMessage([0xf0, 0x7e, 0x7f, 0xf7], 7)).toEqual([]);
    expect(foldMidiMessage([0x40], 8)).toEqual([]); // data byte without status
    expect(foldMidiMessage([0x90, 60], 9)).toEqual([]); // truncated message
  });
});

describe("MidiTakeRecorder (buffer with injectable clock)", () => {
  it("timestamps events relative to capture start via the event time", () => {
    let clock = 1000;
    const recorder = new MidiTakeRecorder(() => clock);
    expect(recorder.recording).toBe(false);
    recorder.start();
    recorder.handle([0x90, 60, 100], 1100);
    recorder.handle([0x80, 60, 0], 1600);
    clock = 2500;
    const take = recorder.stop();
    expect(take.truncated).toBe(false);
    expect(take.durationMs).toBeCloseTo(1500, 6);
    expect(take.events).toEqual([
      { kind: "note-on", tMs: 100, channel: 0, pitch: 60, velocity: 100 },
      { kind: "note-off", tMs: 600, channel: 0, pitch: 60 },
    ]);
  });

  it("falls back to the injectable clock when the event has no timestamp", () => {
    let clock = 2000;
    const recorder = new MidiTakeRecorder(() => clock);
    recorder.start();
    clock = 2100;
    recorder.handle([0x90, 62, 80], null);
    expect(recorder.stop().events).toEqual([
      { kind: "note-on", tMs: 100, channel: 0, pitch: 62, velocity: 80 },
    ]);
  });

  it("ignores messages before start and after stop", () => {
    const recorder = new MidiTakeRecorder(() => 0);
    recorder.handle([0x90, 60, 100], 0);
    recorder.start();
    recorder.stop();
    recorder.handle([0x90, 62, 80], 10);
    expect(recorder.stop().events).toEqual([]);
  });

  it("caps the take at 15 minutes and flags truncation", () => {
    let clock = 0;
    const recorder = new MidiTakeRecorder(() => clock);
    recorder.start();
    clock = CAPTURE_MAX_MS / 2;
    recorder.handle([0x90, 60, 100], CAPTURE_MAX_MS / 2);
    clock = CAPTURE_MAX_MS + 5000;
    expect(recorder.overCap()).toBe(true);
    recorder.handle([0x80, 60, 0], CAPTURE_MAX_MS + 5000); // past the cap: dropped
    const take = recorder.stop();
    expect(take.truncated).toBe(true);
    expect(take.durationMs).toBe(CAPTURE_MAX_MS);
    expect(take.events).toEqual([
      { kind: "note-on", tMs: CAPTURE_MAX_MS / 2, channel: 0, pitch: 60, velocity: 100 },
    ]);
  });
});

describe("midiEventTimeMs (defensive timestamp read)", () => {
  const fake = (extra: Record<string, unknown>, timeStamp: number): MIDIMessageEvent =>
    ({ timeStamp, ...extra }) as unknown as MIDIMessageEvent;

  it("prefers the spec-draft timeMs attribute when sane", () => {
    const event = fake({ timeMs: 1040 }, 123456); // Event.timeStamp garbage
    expect(midiEventTimeMs(event, 1050)).toBe(1040);
  });

  it("falls back to Event.timeStamp when timeMs is absent", () => {
    const event = fake({}, 1040);
    expect(midiEventTimeMs(event, 1050)).toBe(1040);
  });

  it("falls back to the handler-entry clock when the timestamp is insane", () => {
    expect(midiEventTimeMs(fake({ timeMs: -5 }, 0), 1050)).toBe(1050);
    expect(midiEventTimeMs(fake({}, 500), 1050)).toBe(1050); // 550 ms stale
    expect(midiEventTimeMs(fake({ timeMs: Number.NaN }, 1040), 1050)).toBe(1050);
  });

  it("accepts a timestamp up to 100 ms in the future, no more", () => {
    expect(midiEventTimeMs(fake({ timeMs: 1150 }, 0), 1050)).toBe(1150);
    expect(midiEventTimeMs(fake({ timeMs: 1151 }, 0), 1050)).toBe(1050);
  });
});

describe("attachRecorder (hardware seam: fake MidiInput as EventTarget)", () => {
  it("feeds midimessage events into the recorder and detaches cleanly", () => {
    const input = new EventTarget();
    const recorder = new MidiTakeRecorder(() => 1000);
    const detach = attachRecorder(recorder, input as unknown as MIDIInput, () => 1050);
    recorder.start();
    // Node has no MIDIMessageEvent constructor: a plain Event carrying the
    // data stands in for the hardware boundary under test (the seam itself).
    const message = new Event("midimessage");
    (message as unknown as { data: Uint8Array; timeMs: number }).data = new Uint8Array([0x90, 60, 100]);
    (message as unknown as { timeMs: number }).timeMs = 1150; // Δ 100 ms from the entry clock: accepted
    input.dispatchEvent(message);
    detach();
    const late = new Event("midimessage");
    (late as unknown as { data: Uint8Array }).data = new Uint8Array([0x90, 62, 100]);
    input.dispatchEvent(late);
    const take = recorder.stop();
    expect(take.events).toEqual([
      { kind: "note-on", tMs: 150, channel: 0, pitch: 60, velocity: 100 },
    ]);
  });
});

describe("serializeTakeToSmf (format-0 SMF writer)", () => {
  it("writes the exact golden bytes for one note plus a sustain pedal event", () => {
    const take = takeOf([
        { kind: "cc", tMs: 100, channel: 0, controller: 64, value: 127 },
        { kind: "note-on", tMs: 0, channel: 0, pitch: 60, velocity: 100 },
        { kind: "note-off", tMs: 500, channel: 0, pitch: 60 },
      ], 1000);
    // tick = ms × 2 (960 PPQ at 480,000 µs/quarter): on@0, cc@200, off@1000, EOT@2000
    const track = [
      ...vlq(0), 0xff, 0x51, 0x03, 0x07, 0x53, 0x00, // tempo 480000 µs/quarter
      ...vlq(0), 0xff, 0x58, 0x04, 4, 2, 24, 8, // 4/4
      ...vlq(0), 0x90, 0x3c, 0x64, // note-on C4 vel 100
      ...vlq(200), 0xb0, 0x40, 0x7f, // CC64 sustain 127
      ...vlq(800), 0x80, 0x3c, 0x00, // note-off
      ...vlq(1000), 0xff, 0x2f, 0x00,
    ];
    const expected = new Uint8Array([
      ...str("MThd"), ...u32(6), 0, 0, 0, 1, (CAPTURE_PPQ >> 8) & 0xff, CAPTURE_PPQ & 0xff,
      ...str("MTrk"), ...u32(track.length), ...track,
    ]);
    expect([...serializeTakeToSmf(take)]).toEqual([...expected]);
  });

  it("round-trips through the shipped SMF reader (parseMidi)", () => {
    const take = takeOf([
        { kind: "note-on", tMs: 0, channel: 0, pitch: 60, velocity: 100 },
        { kind: "note-on", tMs: 250.5, channel: 1, pitch: 64, velocity: 64 },
        { kind: "cc", tMs: 300, channel: 0, controller: 66, value: 127 },
        { kind: "note-off", tMs: 500, channel: 0, pitch: 60 },
        { kind: "note-on", tMs: 700, channel: 1, pitch: 64, velocity: 0 }, // vel-0 release
        { kind: "note-off", tMs: 800, channel: 1, pitch: 64 }, // no open note: ignored
      ], 1000);
    const parsed = parseMidi(serializeTakeToSmf(take));
    expect(parsed.division).toBe(CAPTURE_PPQ);
    expect(parsed.tempoChanges).toEqual([
      { tick: 0, microsecondsPerQuarter: CAPTURE_MICROSECONDS_PER_QUARTER },
    ]);
    expect(parsed.notes).toEqual([
      { channel: 0, pitch: 60, velocity: 100, onsetTick: 0, durationTicks: 1000 },
      { channel: 1, pitch: 64, velocity: 64, onsetTick: 501, durationTicks: 899 }, // vel-0 release at 700 ms → off tick 1400
    ]);
  });

  it("orders a same-tick release before a re-trigger so both notes survive", () => {
    const take = takeOf([
        { kind: "note-on", tMs: 0, channel: 0, pitch: 60, velocity: 100 },
        { kind: "note-off", tMs: 100, channel: 0, pitch: 60 },
        { kind: "note-on", tMs: 100, channel: 0, pitch: 60, velocity: 90 },
      ], 300);
    const parsed = parseMidi(serializeTakeToSmf(take));
    expect(parsed.notes).toEqual([
      { channel: 0, pitch: 60, velocity: 100, onsetTick: 0, durationTicks: 200 },
      { channel: 0, pitch: 60, velocity: 90, onsetTick: 200, durationTicks: 400 },
    ]);
  });

  it("clamps notes still held at stop to the take duration", () => {
    const take = takeOf(
      [{ kind: "note-on", tMs: 100, channel: 0, pitch: 60, velocity: 100 }],
      900,
    );
    const parsed = parseMidi(serializeTakeToSmf(take));
    expect(parsed.notes).toEqual([
      { channel: 0, pitch: 60, velocity: 100, onsetTick: 200, durationTicks: 1600 },
    ]);
  });

  it("drops zero-length notes and empty takes still produce a valid file", () => {
    const zeroLength = takeOf(
      [
        { kind: "note-on", tMs: 0, channel: 0, pitch: 60, velocity: 100 },
        { kind: "note-off", tMs: 0, channel: 0, pitch: 60 },
      ],
      100,
    );
    expect(parseMidi(serializeTakeToSmf(zeroLength)).notes).toEqual([]);
    const empty = takeOf([], 0);
    const parsed = parseMidi(serializeTakeToSmf(empty));
    expect(parsed.notes).toEqual([]);
    expect(parsed.division).toBe(CAPTURE_PPQ);
  });

  it("encodes multi-byte VLQ deltas for long takes without loss", () => {
    const t = CAPTURE_MAX_MS - 100; // 899,900 ms → 1,799,800 ticks
    const take = takeOf([
        { kind: "note-on", tMs: 0, channel: 0, pitch: 60, velocity: 100 },
        { kind: "note-off", tMs: t, channel: 0, pitch: 60 },
      ], CAPTURE_MAX_MS);
    const parsed = parseMidi(serializeTakeToSmf(take));
    expect(parsed.notes).toEqual([
      { channel: 0, pitch: 60, velocity: 100, onsetTick: 0, durationTicks: t * 2 },
    ]);
  });
});

describe("webMidiUnavailableNotice (browser-detection seam)", () => {
  const OFFLINE_FALLBACK = "Use the offline MIDI import above instead";

  it("guides Chromium engines (userAgentData brands) to the one-time permission", () => {
    expect(
      webMidiUnavailableNotice({
        brands: [{ brand: "Not A;Brand", version: "99" }, { brand: "Google Chrome", version: "126" }],
        userAgent: "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
      }),
    ).toContain("Web MIDI needs one-time permission — reload and click Allow in the browser prompt");
    expect(
      webMidiUnavailableNotice({
        brands: [{ brand: "Not.A/Brand", version: "99" }, { brand: "Microsoft Edge", version: "126" }, { brand: "Chromium", version: "126" }],
        userAgent: "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0",
      }),
    ).toContain("Site settings → MIDI → Allow");
  });

  it("falls back to classic userAgent sniffing when userAgentData is absent", () => {
    expect(
      webMidiUnavailableNotice({
        userAgent: "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
      }),
    ).toContain("one-time permission");
    expect(
      webMidiUnavailableNotice({
        userAgent: "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
      }),
    ).toContain("one-time permission");
    // GREASE-only brands are noise: detection still falls through to the UA
    expect(
      webMidiUnavailableNotice({
        brands: [{ brand: "Not_A Brand", version: "99" }],
        userAgent: "Mozilla/5.0 AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
      }),
    ).toContain("one-time permission");
  });

  it("guides macOS Safari to the per-site Websites pane", () => {
    expect(
      webMidiUnavailableNotice({
        userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
      }),
    ).toContain("Safari gates Web MIDI per site — Settings → Websites → MIDI → Allow for this site");
  });

  it("tells Firefox users Web MIDI is unimplemented and offers an add-on", () => {
    expect(
      webMidiUnavailableNotice({
        userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:127.0) Gecko/20100101 Firefox/127.0",
      }),
    ).toContain("Firefox does not implement Web MIDI");
    expect(
      webMidiUnavailableNotice({
        userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/127.0 Mobile/15E148 Safari/605.1.15",
      }),
    ).toContain("Firefox does not implement Web MIDI");
  });

  it("keeps the generic message for unknown engines (incl. iOS Safari: no Websites pane)", () => {
    const generic =
      "Live MIDI capture needs the Web MIDI API (Chrome/Edge, or Safari 14.1+; served over " +
      "https:// or localhost; Firefox does not support it). Use the offline MIDI import above " +
      "instead — it produces the same score from a .mid file.";
    expect(webMidiUnavailableNotice({ userAgent: "some exotic engine/1.0" })).toBe(generic);
    expect(
      webMidiUnavailableNotice({
        userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
      }),
    ).toBe(generic);
  });

  it("keeps the offline-import alternative in every branch", () => {
    const uas = [
      { brands: [{ brand: "Google Chrome", version: "126" }], userAgent: "Chrome/126" },
      { userAgent: "Mozilla/5.0 Gecko/20100101 Firefox/127.0" },
      { userAgent: "Mozilla/5.0 (Macintosh) Version/17.0 Safari/605.1.15" },
      { userAgent: "some exotic engine/1.0" },
    ];
    for (const hints of uas) {
      expect(webMidiUnavailableNotice(hints)).toContain(OFFLINE_FALLBACK);
    }
  });
});

describe("preferred input persistence", () => {
  it("round-trips the last device choice through a Storage-like seam", () => {
    const store = new Map<string, string>();
    const storage = {
      getItem: (key: string): string | null => store.get(key) ?? null,
      setItem: (key: string, value: string): void => {
        store.set(key, value);
      },
    };
    expect(loadPreferredInputId(storage)).toBeNull();
    savePreferredInputId(storage, "input-1");
    expect(loadPreferredInputId(storage)).toBe("input-1");
  });
});
