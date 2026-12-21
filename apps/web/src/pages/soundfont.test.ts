import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import {
  createPianoPlayer,
  decodeSoundfontDataUri,
  decodePianoSoundfont,
  loadPianoSoundfontCached,
  parseSoundfontObject,
  soundfontKeyToPitch,
  type PianoSamples,
} from "./soundfont";

/** A minimal MIDI.js-shaped soundfont script: JS prelude + object literal
 * with the trailing comma the generator emits. Payloads are real base64 so
 * decode paths are exercised; content is a tiny stand-in for an mp3. */
const PAYLOAD = "ZmFrZS1tcDMtcGF5bG9hZA=="; // "fake-mp3-payload"
const entry = (key: string, payload = PAYLOAD): string => `"${key}": "data:audio/mp3;base64,${payload}",`;
const script = (entries: string): string =>
  `\nif (typeof(MIDI) === 'undefined') var MIDI = {};\n` +
  `if (typeof(MIDI.Soundfont) === 'undefined') MIDI.Soundfont = {};\n` +
  `MIDI.Soundfont.acoustic_grand_piano = {\n${entries}\n\n}\n`;

/** Stub AudioContext surface: records decodeAudioData inputs and returns a
 * minimal AudioBuffer stand-in per call. */
function fakeCtx(opts: { fail?: boolean } = {}) {
  const decoded: ArrayBuffer[] = [];
  return {
    decoded,
    decodeAudioData: vi.fn(async (buf: ArrayBuffer) => {
      if (opts.fail) throw new Error("decode failed");
      decoded.push(buf);
      return { duration: 3.1, sampleRate: 44100 } as unknown as AudioBuffer;
    }),
  };
}

describe("parseSoundfontObject (MIDI.js script tolerantly parsed)", () => {
  it("parses the prelude + trailing-comma object literal", () => {
    const entries = parseSoundfontObject(script(entry("A0") + "\n" + entry("C8")));
    expect(entries["A0"]).toBe(`data:audio/mp3;base64,${PAYLOAD}`);
    expect(entries["C8"]).toBe(`data:audio/mp3;base64,${PAYLOAD}`);
  });

  it("rejects input without a data entry", () => {
    expect(() => parseSoundfontObject("var x = {}; nothing here")).toThrow(
      /object literal not found/,
    );
  });

  it("rejects entries that are not audio data URIs", () => {
    // a fetch-from-CDN entry would break the offline guarantee
    const bad = script(`${entry("A0")}\n"C8": "https://cdn.example.com/a.mp3",`);
    expect(() => parseSoundfontObject(bad)).toThrow(/not an audio data URI/);
  });
});

describe("soundfontKeyToPitch", () => {
  it("maps all 88 bundled keys to MIDI pitches 21–108", () => {
    expect(soundfontKeyToPitch("A0")).toBe(21);
    expect(soundfontKeyToPitch("Bb0")).toBe(22); // generator uses flats
    expect(soundfontKeyToPitch("C8")).toBe(108);
    expect(soundfontKeyToPitch("C4")).toBe(60);
    expect(soundfontKeyToPitch("F#3")).toBe(54); // sharps also accepted
  });

  it("rejects malformed keys", () => {
    expect(() => soundfontKeyToPitch("H5")).toThrow(/bad note key/);
  });
});

describe("decodeSoundfontDataUri", () => {
  it("decodes base64 payload bytes", () => {
    const bytes = decodeSoundfontDataUri(`data:audio/mp3;base64,${PAYLOAD}`);
    expect(new TextDecoder().decode(bytes)).toBe("fake-mp3-payload");
  });

  it("rejects non-base64 data URIs", () => {
    expect(() => decodeSoundfontDataUri("data:audio/mp3,raw")).toThrow(/not base64/);
  });
});

describe("bundled soundfont file (register: docs/licensing/README.md)", () => {
  it("the shipped FluidR3_GM piano parses to exactly 88 pitches A0–C8", () => {
    // reads the verbatim-bundled asset: any regeneration/replacement that
    // breaks the loader's tolerant parse or the key map fails here
    const source = readFileSync(
      new URL("../../public/soundfonts/FluidR3_GM-acoustic_grand_piano-mp3.js", import.meta.url),
      "utf-8",
    );
    const entries = parseSoundfontObject(source);
    const pitches = Object.keys(entries).map(soundfontKeyToPitch).sort((a, b) => a - b);
    expect(pitches.length).toBe(88);
    expect(pitches[0]).toBe(21);
    expect(pitches[pitches.length - 1]).toBe(108);
    expect(new Set(pitches).size).toBe(88); // one exact sample per semitone
  });
});

describe("decodePianoSoundfont (decode path)", () => {
  it("decodes every entry once per pitch, in one pass", async () => {
    const ctx = fakeCtx();
    const { buffers } = await decodePianoSoundfont(ctx, script(entry("A0") + entry("C4")));
    expect([...buffers.keys()].sort((a, b) => a - b)).toEqual([21, 60]);
    expect(ctx.decodeAudioData).toHaveBeenCalledTimes(2);
    // the raw bytes handed to decodeAudioData match the base64 payload
    expect(new TextDecoder().decode(new Uint8Array(ctx.decoded[0]!))).toBe("fake-mp3-payload");
  });

  it("rejects when decodeAudioData fails (caller falls back)", async () => {
    const ctx = fakeCtx({ fail: true });
    await expect(decodePianoSoundfont(ctx, script(entry("A0")))).rejects.toThrow(/decode failed/);
  });
});

describe("loadPianoSoundfontCached (fetch + cache)", () => {
  const ok = (body: string): Response => new Response(body, { status: 200 });

  it("fetches the bundled file and caches per context", async () => {
    const ctx = fakeCtx();
    const fetchImpl = vi.fn(async () => ok(script(entry("A0"))));
    const a = await loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl });
    const b = await loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect([...a.buffers.keys()]).toEqual([...b.buffers.keys()]);
  });

  it("shares one in-flight load across concurrent callers", async () => {
    const ctx = fakeCtx();
    let release!: (r: Response) => void;
    const fetchImpl = vi.fn(
      () => new Promise<Response>((resolve) => (release = resolve)) as Promise<Response>,
    );
    const p1 = loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl });
    const p2 = loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl });
    release(ok(script(entry("A0"))));
    const [a, b] = await Promise.all([p1, p2]);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(a).toBe(b); // same promise, one decode
  });

  it("rejects on non-200 without retrying the network", async () => {
    const ctx = fakeCtx();
    const fetchImpl = vi.fn(async () => new Response("nope", { status: 404 }));
    await expect(loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl })).rejects.toThrow(
      /fetch failed with 404/,
    );
  });

  it("allows a fresh load (retry) after a failure", async () => {
    const ctx = fakeCtx();
    const fetchImpl = vi
      .fn<(input: RequestInfo | URL) => Promise<Response>>()
      .mockResolvedValueOnce(new Response("garbage", { status: 500 }))
      .mockResolvedValueOnce(ok(script(entry("A0"))));
    await expect(loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl })).rejects.toThrow(
      /fetch failed with 500/,
    );
    const samples = await loadPianoSoundfontCached(ctx, { url: "s.js", fetchImpl });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect([...samples.buffers.keys()]).toEqual([21]);
  });
});

describe("createPianoPlayer (scheduling)", () => {
  /** Gain/AudioParam/Buffersource stubs that record the scheduling calls. */
  function fakeCtxWithNodes() {
    interface GainStub {
      gain: { value: number; calls: [string, ...unknown[]][]; setValueAtTime(v: number, t: number): void; setTargetAtTime(v: number, t: number, tau: number): void };
      connect: (n: unknown) => GainStub;
    }
    const gains: GainStub[] = [];
    const sources: { buffer: AudioBuffer | null; stopAt: number | null; startedAt: number | null }[] = [];
    const destination = { node: "destination" };
    const ctx = {
      destination,
      createGain: () => {
        const g: GainStub = {
          gain: {
            value: 0,
            calls: [],
            setValueAtTime(v, t) {
              this.calls.push(["setValueAtTime", v, t]);
            },
            setTargetAtTime(v, t, tau) {
              this.calls.push(["setTargetAtTime", v, t, tau]);
            },
          },
          connect: (n) => g,
        };
        gains.push(g);
        return g;
      },
      createDynamicsCompressor: () => ({ connect: (n: unknown) => destination }),
      createBufferSource: () => {
        const s = { buffer: null as AudioBuffer | null, stopAt: null as number | null, startedAt: null as number | null, connect: () => s, start: (t: number) => (s.startedAt = t), stop: (t: number) => (s.stopAt = t) };
        sources.push(s);
        return s;
      },
    };
    return { ctx: ctx as unknown as BaseAudioContext, gains, sources, destination };
  }

  const mkBuffer = (duration = 4): AudioBuffer => ({ duration } as unknown as AudioBuffer);
  const bufferOf = (buffer: AudioBuffer, pitch = 60): PianoSamples["buffers"] =>
    new Map([[pitch, buffer]]);

  it("schedules the sample with velocity-scaled gain and a note-off damp", () => {
    const { ctx, gains, sources } = fakeCtxWithNodes();
    const buf = mkBuffer();
    const player = createPianoPlayer(ctx, { buffers: bufferOf(buf) });
    player.play(60, 127, 10, 1.5);
    const src = sources[0]!;
    expect(src.buffer).toBe(buf);
    expect(src.startedAt).toBe(10);
    expect(src.stopAt).toBeCloseTo(1.5 + 0.6 + 10, 5); // NOTE_OFF_TAIL
    const noteGain = gains[1]!;
    expect(noteGain.gain.calls[0]).toEqual(["setValueAtTime", 4.0, 10]); // full velocity
    expect(noteGain.gain.calls[1]![0]).toBe("setTargetAtTime"); // damp at note-off
    expect(noteGain.gain.calls[1]![3]).toBe(0.12);
  });

  it("quiets lower velocities (single layer shaded by gain)", () => {
    const { ctx, gains } = fakeCtxWithNodes();
    const player = createPianoPlayer(ctx, { buffers: bufferOf(mkBuffer()) });
    player.play(60, 32, 0, 1);
    expect(gains[1]!.gain.calls[0]![1]).toBeLessThan(4.0);
  });

  it("long-held notes run the sample to its natural end without early stop", () => {
    const { ctx, sources } = fakeCtxWithNodes();
    const player = createPianoPlayer(ctx, { buffers: bufferOf(mkBuffer(4)) });
    player.play(60, 100, 0, 10); // held longer than the sample
    const src = sources[0]!;
    expect(src.stopAt).toBeNull();
    expect(src.startedAt).toBe(0);
  });

  it("ignores pitches without a bundled sample instead of throwing", () => {
    const { ctx, sources } = fakeCtxWithNodes();
    const player = createPianoPlayer(ctx, { buffers: bufferOf(mkBuffer()) });
    expect(() => player.play(108, 100, 0, 1)).not.toThrow();
    expect(sources.filter((s) => s.startedAt !== null).length).toBe(0);
  });
});
