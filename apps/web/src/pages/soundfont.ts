// Bundled piano soundfont loader. Score playback loads the
// FluidR3_GM acoustic grand piano note samples (MIT, registered in
// docs/licensing/README.md) from the locally shipped file
// `public/soundfonts/FluidR3_GM-acoustic_grand_piano-mp3.js` — fully
// offline, no CDN and no runtime network fetch. Any failure to load or
// decode rejects, and the caller (ScoreView) falls back to the oscillator
// synth, which stays the guaranteed baseline.
//
// The shipped file is the MIDI.js soundfont script verbatim: a JS prelude
// followed by one object literal `{ "<note>": "data:audio/mp3;base64,…", …
// }` with a trailing comma before the closing brace (almost-JSON, parsed
// tolerantly below). One sample per semitone A0–C8 (88 notes, mp3 44.1 kHz
// stereo), so every MIDI pitch has an exact match — no pitch shifting.

/** Data URI prefix of the MIDI.js sample entries. */
export const SOUNDFONT_BUNDLED_URL = "soundfonts/FluidR3_GM-acoustic_grand_piano-mp3.js";

/** Parse a MIDI.js soundfont script into `{ key -> data URI }`. Tolerates
 * the JS prelude and the trailing comma before the closing brace that the
 * generator emits (plain JSON.parse rejects both). Throws on any other
 * malformation — callers treat a rejection as "no soundfont this session". */
export function parseSoundfontObject(source: string): Record<string, string> {
  // The prelude contains empty `{}` objects, so anchor the object literal at
  // the first sample entry: the `{` immediately preceding the first data URI.
  const firstData = source.indexOf('"data:');
  if (firstData < 0) throw new Error("soundfont: object literal not found");
  const start = source.lastIndexOf("{", firstData);
  const end = source.lastIndexOf("}");
  if (start < 0 || end <= start) throw new Error("soundfont: object literal not found");
  const body = source.slice(start, end + 1).replace(/,(\s*\})$/, "$1");
  const parsed: unknown = JSON.parse(body);
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("soundfont: object literal expected");
  }
  const entries = parsed as Record<string, unknown>;
  for (const [key, value] of Object.entries(entries)) {
    if (typeof value !== "string" || !value.startsWith("data:audio/")) {
      throw new Error(`soundfont: entry ${key} is not an audio data URI`);
    }
  }
  return entries as Record<string, string>;
}

const NOTE_INDEX: Record<string, number> = {
  C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11,
};

/** MIDI.js note key ("A0", "Bb0", "C8", …) → MIDI pitch number (21–108). */
export function soundfontKeyToPitch(key: string): number {
  const m = /^([A-G])(b|#)?(-?\d+)$/.exec(key);
  if (!m) throw new Error(`soundfont: bad note key ${key}`);
  const note = NOTE_INDEX[m[1]!]! + (m[2] === "b" ? -1 : m[2] === "#" ? 1 : 0);
  const pitch = 12 * (Number(m[3]) + 1) + note;
  if (pitch < 0 || pitch > 127) throw new Error(`soundfont: note key ${key} out of range`);
  return pitch;
}

/** Decode a `data:audio/…;base64,…` entry to raw bytes. `atob` is available
 * in every browser and in Node ≥ 16, so no dependency is needed. */
export function decodeSoundfontDataUri(dataUri: string): Uint8Array {
  const comma = dataUri.indexOf(",");
  if (comma < 0 || !dataUri.slice(0, comma).includes(";base64")) {
    throw new Error("soundfont: data URI is not base64");
  }
  const binary = atob(dataUri.slice(comma + 1));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

/** One decoded piano note, playable through an AudioBufferSourceNode. */
export interface PianoSamples {
  /** Decoded AudioBuffer per MIDI pitch (88 entries, A0–C8). */
  buffers: Map<number, AudioBuffer>;
}

/** Minimal surface of BaseAudioContext used here — keeps the loader unit
 * testable with a stub (decodeAudioData is the only audio operation at
 * load time). */
export type SoundfontAudioContext = Pick<BaseAudioContext, "decodeAudioData">;

/** Fetch + parse + decode the bundled soundfont on `ctx`. Rejects if the
 * file is missing/corrupt or any sample fails to decode — never falls back
 * to network alternatives (fully offline by design). */
export async function loadPianoSoundfont(
  ctx: SoundfontAudioContext,
  opts: { url?: string; fetchImpl?: typeof fetch } = {},
): Promise<PianoSamples> {
  const url = opts.url ?? `${import.meta.env.BASE_URL}${SOUNDFONT_BUNDLED_URL}`;
  const doFetch = opts.fetchImpl ?? fetch;
  const res = await doFetch(url);
  if (!res.ok) throw new Error(`soundfont: fetch failed with ${res.status} for ${url}`);
  const source = await res.text();
  return decodePianoSoundfont(ctx, source);
}

/** Decode an already-fetched soundfont script into playable buffers. */
export async function decodePianoSoundfont(
  ctx: SoundfontAudioContext,
  source: string,
): Promise<PianoSamples> {
  const entries = parseSoundfontObject(source);
  const pairs = await Promise.all(
    Object.entries(entries).map(async ([key, dataUri]) => {
      const pitch = soundfontKeyToPitch(key);
      const bytes = decodeSoundfontDataUri(dataUri);
      const buffer = await ctx.decodeAudioData(bytes.slice().buffer as ArrayBuffer);
      return [pitch, buffer] as const;
    }),
  );
  const buffers = new Map<number, AudioBuffer>();
  for (const [pitch, buffer] of pairs) buffers.set(pitch, buffer);
  return { buffers };
}

// Decoded buffers belong to one AudioContext, so the cache is per context.
// The module-level cache means the ~2.6 MB bundle is fetched and decoded at
// most once per page load, shared across ScoreView remounts.
const soundfontCache = new WeakMap<SoundfontAudioContext, Promise<PianoSamples>>();

/** Cached variant of loadPianoSoundfont: one fetch+decode per context, with
 * concurrent callers sharing the single in-flight promise. */
export function loadPianoSoundfontCached(
  ctx: SoundfontAudioContext,
  opts: { url?: string; fetchImpl?: typeof fetch } = {},
): Promise<PianoSamples> {
  const cached = soundfontCache.get(ctx);
  if (cached) return cached;
  const promise = loadPianoSoundfont(ctx, opts).catch((e) => {
    soundfontCache.delete(ctx); // allow a retry after a transient failure
    throw e;
  });
  soundfontCache.set(ctx, promise);
  return promise;
}

/** Static envelope constants for sample playback. The mp3 samples already
 * carry the piano's natural attack and decay, so the gain node only scales
 * velocity and damps the tail at note-off. Samples are quiet (~35 dB below
 * full scale), hence the ×4 make-up gain; MASTER gain + compressor keeps
 * chords out of hard clipping. */
export const SAMPLE_MAKEUP_GAIN = 4.0;
export const SAMPLE_MASTER_GAIN = 0.6;
export const NOTE_OFF_FADE_TAU = 0.12; // seconds
export const NOTE_OFF_TAIL = 0.6; // seconds after note-off before stop()

export interface PianoPlayerOptions {
  destination?: AudioNode;
}

/** Schedule-based sample player for the decoded piano. `play` mirrors the
 * oscillator scheduling contract used in ScoreView (absolute AudioContext
 * time, duration seconds) so the two paths stay interchangeable. */
export function createPianoPlayer(
  ctx: BaseAudioContext,
  samples: PianoSamples,
  opts: PianoPlayerOptions = {},
): PianoPlayer {
  const master = ctx.createGain();
  master.gain.value = SAMPLE_MASTER_GAIN;
  const limiter = ctx.createDynamicsCompressor();
  master.connect(limiter).connect(opts.destination ?? ctx.destination);

  return {
    play(pitch: number, velocity: number, onset: number, duration: number): void {
      const buffer = samples.buffers.get(pitch);
      if (!buffer) return;
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      const gain = ctx.createGain();
      const vel = Math.min(127, Math.max(1, velocity)) / 127;
      // velocity curve: quadratic-ish layering substitute — the bundled
      // font has a single velocity layer per key (size budget), so the
      // dynamic shading is done here
      gain.gain.setValueAtTime(SAMPLE_MAKEUP_GAIN * (0.25 + 0.75 * vel * vel), onset);
      src.connect(gain).connect(master);
      // start() MUST be called before stop() — stop() on a source that has
      // not started throws InvalidStateError and would abort scheduling
      src.start(onset);
      if (duration < buffer.duration) {
        // damp with the release-velocity feel of a piano; the sample keeps
        // ringing NOTE_OFF_TAIL past the scheduled stop
        gain.gain.setTargetAtTime(0, onset + duration, NOTE_OFF_FADE_TAU);
        src.stop(onset + duration + NOTE_OFF_TAIL);
      }
    },
  };
}

export interface PianoPlayer {
  play(pitch: number, velocity: number, onset: number, duration: number): void;
}
