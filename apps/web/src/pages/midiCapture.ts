// Record Web MIDI events as a format-0 file for the MIDI import pipeline.
/** SMF division for captured takes: 960 ticks/quarter. */
export const CAPTURE_PPQ = 960;
/** Fixed set-tempo 480,000 µs/quarter (125 BPM) ⇒ 500 µs/tick ⇒ tick = ms × 2,
 * zero rounding loss. Not load-bearing: performance mode re-estimates tempo. */
export const CAPTURE_MICROSECONDS_PER_QUARTER = 480_000;
/** Recording length cap: 15 minutes of wall clock. */
export const CAPTURE_MAX_MS = 15 * 60 * 1000;
/** Pedal controllers recorded raw: sustain/sostenuto/soft. */
export const CAPTURED_CONTROLLERS: ReadonlySet<number> = new Set([64, 66, 67]);

export interface CapturedNoteOn {
  kind: "note-on";
  /** Milliseconds since capture start (capture clock = performance.now()). */
  tMs: number;
  channel: number;
  pitch: number;
  velocity: number;
}

export interface CapturedNoteOff {
  kind: "note-off";
  tMs: number;
  channel: number;
  pitch: number;
}

export interface CapturedControlChange {
  kind: "cc";
  tMs: number;
  channel: number;
  controller: number;
  value: number;
}

export type CapturedMidiEvent = CapturedNoteOn | CapturedNoteOff | CapturedControlChange;

/**
 * Pure fold of one raw MIDI message (data bytes) into capture events — the
 * test seam for fake MidiInputs. Normalisation:
 * note-on with velocity 0 IS a note-off; realtime/system bytes (0xF8 clock,
 * 0xFE active sensing, 0xFx sysex/system) are filtered; only CC64/66/67 are
 * kept alongside notes. Returns [] for anything filtered or malformed.
 */
export function foldMidiMessage(data: ArrayLike<number>, tMs: number): CapturedMidiEvent[] {
  if (data.length < 2) return [];
  const status = data[0]!;
  if (status < 0x80 || status >= 0xf0) return []; // data byte / system+realtime
  const channel = status & 0x0f;
  const kind = status & 0xf0;
  if (kind === 0x90 && data.length >= 3) {
    const velocity = data[2]!;
    if (velocity === 0) {
      return [{ kind: "note-off", tMs, channel, pitch: data[1]! }];
    }
    return [{ kind: "note-on", tMs, channel, pitch: data[1]!, velocity }];
  }
  if (kind === 0x80 && data.length >= 3) {
    return [{ kind: "note-off", tMs, channel, pitch: data[1]! }];
  }
  if (kind === 0xb0 && data.length >= 3) {
    const controller = data[1]!;
    if (!CAPTURED_CONTROLLERS.has(controller)) return [];
    return [{ kind: "cc", tMs, channel, controller, value: data[2]! }];
  }
  return []; // program change, pitch bend, aftertouch, …: outside the take
}

export interface MidiTake {
  events: CapturedMidiEvent[];
  /** Wall-clock capture length; held notes clamp to this at serialization. */
  durationMs: number;
  /** True when events past CAPTURE_MAX_MS arrived (take cut short). */
  truncated: boolean;
}

/**
 * Event buffer for one capture session. Timing source is injectable for
 * tests: `now` defaults to performance.now() and `handle` accepts the
 * event's own timestamp (see midiEventTimeMs) or null to use `now()`.
 */
export class MidiTakeRecorder {
  private events: CapturedMidiEvent[] = [];
  private startedAt: number | null = null;
  private truncated = false;

  constructor(private readonly now: () => number = () => performance.now()) {}

  get recording(): boolean {
    return this.startedAt !== null;
  }

  /** Elapsed capture time, clamped to CAPTURE_MAX_MS (null when idle). */
  elapsedMs(): number | null {
    if (this.startedAt === null) return null;
    return Math.min(this.now() - this.startedAt, CAPTURE_MAX_MS);
  }

  /** True once the recording length cap has been reached. */
  overCap(): boolean {
    const elapsed = this.elapsedMs();
    return elapsed !== null && elapsed >= CAPTURE_MAX_MS;
  }

  start(): void {
    this.events = [];
    this.truncated = false;
    this.startedAt = this.now();
  }

  /**
   * Feed one raw message. `eventTimeMs` is the message's own timestamp on the
   * same clock as `now` (or null → `now()`); timestamps are relative to
   * capture start. Events at/after CAPTURE_MAX_MS are dropped and mark the
   * take truncated.
   */
  handle(data: ArrayLike<number>, eventTimeMs: number | null): void {
    if (this.startedAt === null) return;
    const raw = eventTimeMs ?? this.now();
    const tMs = Math.max(0, raw - this.startedAt);
    if (tMs >= CAPTURE_MAX_MS) {
      this.truncated = true;
      return;
    }
    this.events.push(...foldMidiMessage(data, tMs));
  }

  stop(): MidiTake {
    const durationMs = this.elapsedMs() ?? 0;
    this.startedAt = null;
    return { events: this.events, durationMs, truncated: this.truncated };
  }
}

/** Defensive timestamp read: the spec draft names
 * the attribute `timeMs`; some engines exposed `Event.timeStamp`. Both share
 * the performance.now() origin. Use the event timestamp only when it is sane
 * (≤100 ms away from the handler-entry clock); otherwise fall back to the
 * entry clock — a wildly-off timestamp is worse than a ≲1 ms handler-lag. */
export function midiEventTimeMs(event: MIDIMessageEvent, fallbackNowMs: number): number {
  const draft = event as { timeMs?: unknown };
  const candidate = typeof draft.timeMs === "number" ? draft.timeMs : event.timeStamp;
  if (
    typeof candidate === "number" &&
    Number.isFinite(candidate) &&
    candidate >= 0 &&
    Math.abs(candidate - fallbackNowMs) <= 100
  ) {
    return candidate;
  }
  return fallbackNowMs;
}

/**
 * Hardware seam: attach a recorder to a MIDIInput's midimessage stream (the
 * unit test fakes the input with an EventTarget). `now` defaults to
 * performance.now() and is injectable for tests. Returns the detach fn.
 */
export function attachRecorder(
  recorder: MidiTakeRecorder,
  input: MIDIInput,
  now: () => number = () => performance.now(),
): () => void {
  const onMessage = (event: Event): void => {
    const message = event as MIDIMessageEvent;
    recorder.handle(message.data ?? new Uint8Array(), midiEventTimeMs(message, now()));
  };
  input.addEventListener("midimessage", onMessage);
  return () => input.removeEventListener("midimessage", onMessage);
}

// ---------------------------------------------------------------------------
// SMF serialization (format 0, CAPTURE_PPQ, fixed 125 BPM tempo meta)
// ---------------------------------------------------------------------------

const tickOf = (ms: number): number => Math.round(ms * (CAPTURE_PPQ / (CAPTURE_MICROSECONDS_PER_QUARTER / 1000)));

function vlq(value: number): number[] {
  const out = [value & 0x7f];
  let rest = Math.floor(value / 0x80);
  while (rest > 0) {
    out.unshift(0x80 | (rest & 0x7f));
    rest = Math.floor(rest / 0x80);
  }
  return out;
}

const clamp7 = (v: number): number => Math.min(127, Math.max(0, Math.round(v)));

interface TrackEvent {
  tick: number;
  /** Same-tick ordering: metas, then note-off, then CC, then note-on —
   * a same-tick release must pair with the PREVIOUS note-on before a
   * re-trigger opens a new one. */
  rank: number;
  bytes: number[];
  seq: number;
}

const eventRank = (e: CapturedMidiEvent): number =>
  e.kind === "note-off" ? 1 : e.kind === "cc" ? 2 : 3;

/** Open note-on awaiting its release (onset already quantised to ticks). */
interface OpenNote {
  channel: number;
  pitch: number;
  velocity: number;
  onsetTick: number;
}

/**
 * Serialize a captured take to a format-0 SMF (single track): header division
 * CAPTURE_PPQ, set-tempo CAPTURE_MICROSECONDS_PER_QUARTER at tick 0, 4/4 time
 * signature, notes (note-off as 0x80), raw CC64/66/67, end-of-track. Held
 * notes clamp to the take end; zero-length notes are dropped.
 */
export function serializeTakeToSmf(take: MidiTake): Uint8Array<ArrayBuffer> {
  const endTick = take.events.reduce((max, e) => Math.max(max, tickOf(e.tMs)), tickOf(take.durationMs));
  const track: TrackEvent[] = [];
  let seq = 0;
  const push = (tick: number, rank: number, bytes: number[]): void => {
    track.push({ tick, rank, bytes, seq: seq++ });
  };
  // Tempo + time signature metas are documentation, not load-bearing (the
  // performance pipeline re-estimates tempo from onsets).
  push(0, 0, [0xff, 0x51, 0x03, (CAPTURE_MICROSECONDS_PER_QUARTER >> 16) & 0xff, (CAPTURE_MICROSECONDS_PER_QUARTER >> 8) & 0xff, CAPTURE_MICROSECONDS_PER_QUARTER & 0xff]);
  push(0, 0, [0xff, 0x58, 0x04, 4, 2, 24, 8]); // 4/4, 24 clocks/click, 8 32nds

  const open = new Map<string, OpenNote[]>();
  const closeNote = (on: OpenNote, endTick: number): void => {
    if (endTick > on.onsetTick) {
      push(on.onsetTick, 3, [0x90 | (on.channel & 0x0f), on.pitch & 0x7f, clamp7(on.velocity)]);
      push(endTick, 1, [0x80 | (on.channel & 0x0f), on.pitch & 0x7f, 0x00]);
    }
  };

  // Pair notes in chronological event order (same-timestamp events keep
  // input order) so a note-on/off pair at one tick still pairs; the rank
  // ordering applies only when EMITTING bytes below.
  const ordered = take.events
    .map((event, index) => ({ event, index }))
    .sort((a, b) => a.event.tMs - b.event.tMs || a.index - b.index);
  for (const { event } of ordered) {
    const tick = tickOf(event.tMs);
    if (event.kind === "note-on") {
      const key = `${event.channel}:${event.pitch}`;
      const stack = open.get(key) ?? [];
      const cut = stack[stack.length - 1];
      if (cut) closeNote(cut, tick); // re-trigger cuts the still-open note
      stack.push({ channel: event.channel, pitch: event.pitch, velocity: event.velocity, onsetTick: tick });
      open.set(key, stack);
    } else if (event.kind === "note-off") {
      const key = `${event.channel}:${event.pitch}`;
      const stack = open.get(key);
      const cut = stack?.pop();
      if (cut) closeNote(cut, tick);
    } else {
      push(tick, 2, [0xb0 | (event.channel & 0x0f), event.controller & 0x7f, clamp7(event.value)]);
    }
  }
  for (const stack of open.values()) {
    for (const held of stack) closeNote(held, endTick); // clamp held notes at stop
  }
  push(endTick, 4, [0xff, 0x2f, 0x00]);

  // delta-encode
  const trackBytes: number[] = [];
  let cursor = 0;
  const sorted = [...track].sort((a, b) => a.tick - b.tick || a.rank - b.rank || a.seq - b.seq);
  for (const event of sorted) {
    trackBytes.push(...vlq(event.tick - cursor), ...event.bytes);
    cursor = event.tick;
  }

  const bytes = [
    0x4d, 0x54, 0x68, 0x64, 0x00, 0x00, 0x00, 0x06, // MThd, len 6
    0x00, 0x00, // format 0
    0x00, 0x01, // one track
    (CAPTURE_PPQ >> 8) & 0xff, CAPTURE_PPQ & 0xff,
    0x4d, 0x54, 0x72, 0x6b, // MTrk
    (trackBytes.length >> 24) & 0xff, (trackBytes.length >> 16) & 0xff, (trackBytes.length >> 8) & 0xff, trackBytes.length & 0xff,
    ...trackBytes,
  ];
  return new Uint8Array(bytes);
}

/** Build the upload File for the existing two-step submission flow. */
export function takeFile(take: MidiTake): File {
  return new File([serializeTakeToSmf(take)], "take.mid", { type: "audio/midi" });
}

// ---------------------------------------------------------------------------
// Web MIDI glue (feature detection, device pick/persist)
// ---------------------------------------------------------------------------

/** Web MIDI feature detection: absent in Firefox and on insecure origins. */
export function webMidiSupported(): boolean {
  return typeof navigator !== "undefined" && typeof navigator.requestMIDIAccess === "function";
}

/** Browser hints for the unavailable notice: UA-CH brands when the engine
 * exposes navigator.userAgentData (Chromium-only; not yet in the TS DOM lib)
 * plus the classic userAgent string as the universal fallback. Injectable
 * seam, like the capture recorder's clock. */
export interface WebMidiUaHints {
  brands?: ReadonlyArray<{ brand: string; version: string }>;
  userAgent: string;
}

const GENERIC_MIDI_NOTICE =
  "Live MIDI capture needs the Web MIDI API (Chrome/Edge, or Safari 14.1+; served over " +
  "https:// or localhost; Firefox does not support it). Use the offline MIDI import above " +
  "instead — it produces the same score from a .mid file.";

/** UA-CH is only shipped by Chromium engines, so any Chrome/Chromium/Edge
 * brand (beyond the GREASE "Not A Brand" noise) identifies the family. */
const CHROMIUM_BRAND = /chrom|edge/i;

/** Classic-UA Chromium tokens: Chrome/Chromium/CriOS plus the Edge tokens
 * (Edg/ … Edge/, covering the iOS/Android variants). */
const CHROMIUM_UA = /chrome|chromium|crios|edg(e|a|ios)?\//i;

/**
 * The `midi-capture-unavailable` notice text for the current browser
 *: per-engine guidance instead of one generic paragraph. Chrome
 * and Edge need the one-time MIDI permission; Safari gates it per site in
 * Settings → Websites; Firefox has no Web MIDI at all. Every branch keeps
 * the offline-import alternative (the file picker) as the fallback.
 */
export function webMidiUnavailableNotice({ brands, userAgent }: WebMidiUaHints): string {
  if (brands?.some((entry) => CHROMIUM_BRAND.test(entry.brand))) {
    return (
      "Web MIDI needs one-time permission — reload and click Allow in the browser prompt. " +
      "If it was dismissed, the site icon in the address bar → Site settings → MIDI → Allow " +
      "brings the prompt back. Use the offline MIDI import above instead — it produces the " +
      "same score from a .mid file."
    );
  }
  if (/firefox|fxios/i.test(userAgent)) {
    return (
      "Firefox does not implement Web MIDI — use Chrome or Edge, or install a Web MIDI " +
      "add-on (e.g. JazzSoft/WebMIDAPI bridge). Use the offline MIDI import above instead — " +
      "it produces the same score from a .mid file."
    );
  }
  if (CHROMIUM_UA.test(userAgent)) {
    return (
      "Web MIDI needs one-time permission — reload and click Allow in the browser prompt. " +
      "If it was dismissed, the site icon in the address bar → Site settings → MIDI → Allow " +
      "brings the prompt back. Use the offline MIDI import above instead — it produces the " +
      "same score from a .mid file."
    );
  }
  // macOS Safari only: its per-site Websites pane (Settings → Websites →
  // MIDI) is a desktop feature, so iOS/iPadOS Safari keeps the generic text.
  if (/safari/i.test(userAgent) && /macintosh/i.test(userAgent)) {
    return (
      "Safari gates Web MIDI per site — Settings → Websites → MIDI → Allow for this site " +
      "(Safari's Web MIDI support has varied between versions, so also reload and accept " +
      "the page prompt if it appears). Use the offline MIDI import above instead — it " +
      "produces the same score from a .mid file."
    );
  }
  return GENERIC_MIDI_NOTICE;
}

/** Non-sysex access is all the YDP-S54 capture needs. */
export function requestMidiAccess(): Promise<MIDIAccess> {
  return navigator.requestMIDIAccess({ sysex: false });
}

export function listMidiInputs(access: MIDIAccess): MIDIInput[] {
  return [...access.inputs.values()];
}

export const MIDI_INPUT_STORAGE_KEY = "sheetright.midiInputId";

/** Persisted last device choice. */
export function loadPreferredInputId(storage: Pick<Storage, "getItem">): string | null {
  return storage.getItem(MIDI_INPUT_STORAGE_KEY);
}

export function savePreferredInputId(storage: Pick<Storage, "setItem">, id: string): void {
  storage.setItem(MIDI_INPUT_STORAGE_KEY, id);
}
