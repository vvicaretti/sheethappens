import { describe, expect, it, vi } from "vitest";
import {
  MIC_CAPTURE_MAX_MS,
  MIC_MIME_CHAIN,
  MicTakeRecorder,
  filenameForMime,
  micErrorMessage,
  micSupported,
  nextPermissionState,
  pickRecorderMime,
  stopStream,
  type MicPermissionEvent,
  type MicPermissionState,
} from "./micCapture";

describe("pickRecorderMime (MediaRecorder container/codec fallback chain)", () => {
  it("picks the first entry the browser reports as supported", () => {
    const supported = new Set<string>(MIC_MIME_CHAIN);
    expect(pickRecorderMime((mime) => supported.has(mime))).toBe("audio/webm;codecs=opus");
  });

  it("skips unsupported entries and lands on the first available one", () => {
    // no webm (e.g. Safari): the chain lands on audio/mp4
    expect(pickRecorderMime((mime) => mime === "audio/mp4")).toBe("audio/mp4");
    // only the bare container: take it over the later entries
    expect(pickRecorderMime((mime) => mime === "audio/webm")).toBe("audio/webm");
    expect(pickRecorderMime((mime) => mime === "audio/ogg")).toBe("audio/ogg");
  });

  it("returns null when nothing in the chain is supported (browser default)", () => {
    expect(pickRecorderMime(() => false)).toBeNull();
  });
});

describe("filenameForMime (upload filename from the recorder mime)", () => {
  it("maps the chain's mime types to take.<ext>", () => {
    expect(filenameForMime("audio/webm;codecs=opus")).toBe("take.webm"); // codecs params stripped
    expect(filenameForMime("audio/webm")).toBe("take.webm");
    expect(filenameForMime("audio/mp4")).toBe("take.mp4");
    expect(filenameForMime("audio/ogg")).toBe("take.ogg");
  });

  it("falls back to take.bin for an unknown or default container", () => {
    // server-side: a permissive allowlist files unknown extensions as
    // `original` audio and ffprobe decides whether it decodes
    expect(filenameForMime("video/x-matroska")).toBe("take.bin");
    expect(filenameForMime("")).toBe("take.bin");
    expect(filenameForMime(null)).toBe("take.bin");
  });
});

describe("nextPermissionState (enable-on-gesture state machine)", () => {
  const transitions = (
    start: MicPermissionState,
    events: MicPermissionEvent[],
  ): MicPermissionState => events.reduce(nextPermissionState, start);

  it("moves idle → prompt on the enable gesture", () => {
    expect(transitions("idle", ["enable"])).toBe("prompt");
  });

  it("lands granted/denied only from prompt", () => {
    expect(transitions("prompt", ["granted"])).toBe("granted");
    expect(transitions("prompt", ["denied"])).toBe("denied");
    // outcome events without a gesture in flight never change state
    expect(transitions("idle", ["granted"])).toBe("idle");
    expect(transitions("granted", ["denied"])).toBe("granted");
  });

  it("re-enables from denied (user allows the mic in site settings)", () => {
    expect(transitions("denied", ["enable", "granted"])).toBe("granted");
    // and a second denial sticks
    expect(transitions("denied", ["enable", "denied"])).toBe("denied");
  });

  it("enable while granted re-prompts (fresh gesture, browser may not re-ask)", () => {
    expect(transitions("granted", ["enable"])).toBe("prompt");
  });
});

describe("MicTakeRecorder (chunk buffer with injectable clock)", () => {
  it("accumulates chunks and assembles the upload blob at stop", async () => {
    let clock = 0;
    const core = new MicTakeRecorder(() => clock, "audio/webm;codecs=opus");
    expect(core.recording).toBe(false);
    expect(core.elapsedMs()).toBeNull();
    core.handleChunk(new Blob(["early"])); // before start: ignored
    core.start();
    clock = 1500;
    core.handleChunk(new Blob(["a"]));
    clock = 2600;
    core.handleChunk(new Blob(["b"]));
    const take = core.stop();
    expect(take.truncated).toBe(false);
    expect(take.durationMs).toBe(2600);
    expect(take.filename).toBe("take.webm");
    expect(take.blob.type).toBe("audio/webm;codecs=opus");
    expect(await take.blob.text()).toBe("ab");
  });

  it("caps the take at 15 minutes and flags truncation", async () => {
    let clock = 0;
    const core = new MicTakeRecorder(() => clock, "audio/ogg");
    core.start();
    clock = MIC_CAPTURE_MAX_MS - 100;
    core.handleChunk(new Blob(["in-cap"]));
    clock = MIC_CAPTURE_MAX_MS;
    expect(core.overCap()).toBe(true);
    clock = MIC_CAPTURE_MAX_MS + 4000;
    core.handleChunk(new Blob(["late"])); // past the cap: dropped, take flagged
    const take = core.stop();
    expect(take.truncated).toBe(true);
    expect(take.durationMs).toBe(MIC_CAPTURE_MAX_MS);
    expect(await take.blob.text()).toBe("in-cap");
    expect(take.filename).toBe("take.ogg");
  });

  it("clamps the elapsed readout to the cap", () => {
    let clock = 0;
    const core = new MicTakeRecorder(() => clock, null);
    core.start();
    clock = MIC_CAPTURE_MAX_MS + 60_000;
    expect(core.elapsedMs()).toBe(MIC_CAPTURE_MAX_MS);
    expect(core.overCap()).toBe(true);
  });

  it("records with the browser default when the chain matched nothing", () => {
    let clock = 0;
    const core = new MicTakeRecorder(() => clock, null);
    core.start();
    clock = 500;
    core.handleChunk(new Blob(["x"]));
    const take = core.stop();
    expect(take.blob.type).toBe("");
    expect(take.filename).toBe("take.bin"); // ffprobe decides the container
  });

  it("stops cleanly when never started", () => {
    const core = new MicTakeRecorder(() => 0, "audio/webm");
    const take = core.stop();
    expect(take.durationMs).toBe(0);
    expect(take.blob.size).toBe(0);
    expect(take.truncated).toBe(false);
  });
});

describe("micErrorMessage (getUserMedia failure → actionable messaging)", () => {
  it("names the site-settings fix for a denied permission", () => {
    const err = Object.assign(new Error("The user has not granted permission"), {
      name: "NotAllowedError",
    });
    expect(micErrorMessage(err)).toContain("site settings");
  });

  it("reports a missing and a busy microphone distinctly", () => {
    expect(micErrorMessage({ name: "NotFoundError" })).toContain("no microphone was found");
    expect(micErrorMessage({ name: "NotReadableError" })).toContain("busy");
  });

  it("keeps the browser's message for anything else", () => {
    expect(micErrorMessage(new Error("boom"))).toContain("boom");
    expect(micErrorMessage("nope")).toContain("could not start");
  });
});

describe("micSupported + stopStream (hardware seams)", () => {
  it("reports support from the navigator seams without hardware", () => {
    // node's test env has neither navigator.mediaDevices nor MediaRecorder
    expect(micSupported()).toBe(false);
  });

  it("stopStream stops every track (teardown on stop/unmount)", () => {
    const stops = [vi.fn(), vi.fn()];
    const stream = {
      getTracks: () => stops.map((stop) => ({ stop })),
    };
    stopStream(stream as unknown as MediaStream);
    expect(stops[0]).toHaveBeenCalledTimes(1);
    expect(stops[1]).toHaveBeenCalledTimes(1);
    stopStream(null); // no-op, no throw
  });
});
