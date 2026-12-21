/** Recording length cap: 15 minutes of wall clock (mirrors MidiCapturePanel). */
export const MIC_CAPTURE_MAX_MS = 15 * 60 * 1000;

/**
 * MediaRecorder container/codec fallback chain: the browser picks
 * the FIRST entry it reports via isTypeSupported. webm/opus covers
 * Chromium/Firefox, audio/mp4 covers Safari, audio/ogg is Firefox's native
 * container; a browser supporting none of them records with its own default
 * (pickRecorderMime → null) and the take is named from the actual blob type.
 */
export const MIC_MIME_CHAIN: readonly string[] = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4",
  "audio/ogg",
];

/**
 * First supported recorder mime from MIC_MIME_CHAIN, or null to record with
 * the browser default. `isTypeSupported` is the seam for MediaRecorder
 * .isTypeSupported (unit-tested with a fake).
 */
export function pickRecorderMime(isTypeSupported: (mime: string) => boolean): string | null {
  return MIC_MIME_CHAIN.find((mime) => isTypeSupported(mime)) ?? null;
}

const MIME_EXT: Readonly<Record<string, string>> = {
  "audio/webm": "webm",
  "audio/mp4": "mp4",
  "audio/ogg": "ogg",
  "audio/mpeg": "mp3",
  "audio/wav": "wav",
  "audio/x-wav": "wav",
  "audio/aac": "aac",
};

/** Upload filename from the recorder mime (codecs params stripped). An
 * unknown/default container maps to .bin: the server's permissive extension
 * allowlist files it as an `original` audio asset and ffprobe decides. */
export function filenameForMime(mimeType: string | null): string {
  const base = (mimeType ?? "").split(";")[0]?.trim().toLowerCase() ?? "";
  return `take.${MIME_EXT[base] ?? "bin"}`;
}

// ---------------------------------------------------------------------------
// Permission state machine
// ---------------------------------------------------------------------------

export type MicPermissionState = "idle" | "prompt" | "granted" | "denied";
export type MicPermissionEvent = "enable" | "granted" | "denied";

/**
 * Enable-on-gesture state machine: any state can move to "prompt" (a
 * previously denied browser can be re-enabled after the user changes site
 * settings); granted/denied only land from "prompt" (a real gesture outcome).
 */
export function nextPermissionState(
  current: MicPermissionState,
  event: MicPermissionEvent,
): MicPermissionState {
  switch (event) {
    case "enable":
      return "prompt";
    case "granted":
      return current === "prompt" ? "granted" : current;
    case "denied":
      return current === "prompt" ? "denied" : current;
  }
}

/** Clear, actionable messaging per getUserMedia failure name. */
export function micErrorMessage(err: unknown): string {
  const name = (err as { name?: string } | null)?.name ?? "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "microphone permission was denied — allow it in the browser's site settings, then press Enable again";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "no microphone was found — connect one, then press Enable again";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "the microphone is busy (another application is using it) — close it, then press Enable again";
  }
  return err instanceof Error && err.message
    ? `microphone capture could not start: ${err.message}`
    : "microphone capture could not start";
}

// ---------------------------------------------------------------------------
// Recorder core (chunk buffer + elapsed clock)
// ---------------------------------------------------------------------------

export interface MicTake {
  blob: Blob;
  filename: string;
  /** Wall-clock capture length, clamped to MIC_CAPTURE_MAX_MS. */
  durationMs: number;
  /** True when chunks past MIC_CAPTURE_MAX_MS arrived (take cut short). */
  truncated: boolean;
}

/**
 * Chunk buffer + clock for one capture session. MediaRecorder owns the audio
 * encoding itself — this core accumulates its ondataavailable chunks, tracks
 * elapsed time against MIC_CAPTURE_MAX_MS and assembles the upload Blob at
 * stop. Timing source and recorder mime are injectable for tests.
 */
export class MicTakeRecorder {
  private parts: Blob[] = [];
  private startedAt: number | null = null;
  private truncated = false;

  constructor(
    private readonly now: () => number = () => performance.now(),
    private readonly mimeType: string | null = null,
  ) {}

  get recording(): boolean {
    return this.startedAt !== null;
  }

  /** Elapsed capture time, clamped to MIC_CAPTURE_MAX_MS (null when idle). */
  elapsedMs(): number | null {
    if (this.startedAt === null) return null;
    return Math.min(this.now() - this.startedAt, MIC_CAPTURE_MAX_MS);
  }

  /** True once the recording length cap has been reached. */
  overCap(): boolean {
    const elapsed = this.elapsedMs();
    return elapsed !== null && elapsed >= MIC_CAPTURE_MAX_MS;
  }

  start(): void {
    this.parts = [];
    this.truncated = false;
    this.startedAt = this.now();
  }

  /** One MediaRecorder ondataavailable chunk; ignored before start. */
  handleChunk(chunk: Blob): void {
    if (this.startedAt === null) return;
    if (this.overCap()) {
      this.truncated = true;
      return;
    }
    this.parts.push(chunk);
  }

  /** Assemble the take; further chunks after stop are ignored. */
  stop(): MicTake {
    const durationMs = this.elapsedMs() ?? 0;
    this.startedAt = null;
    const mimeType = this.mimeType ?? "";
    const blob = new Blob(this.parts, { type: mimeType });
    return {
      blob,
      filename: filenameForMime(mimeType || null),
      durationMs,
      truncated: this.truncated,
    };
  }
}

// ---------------------------------------------------------------------------
// Hardware glue (feature detection, unprocessed-audio request, teardown)
// ---------------------------------------------------------------------------

/** Feature detection: getUserMedia + MediaRecorder, secure origin only. */
export function micSupported(): boolean {
  return (
    typeof navigator !== "undefined" &&
    !!navigator.mediaDevices &&
    typeof navigator.mediaDevices.getUserMedia === "function" &&
    typeof MediaRecorder !== "undefined"
  );
}

/**
 * Request the microphone with unprocessed audio:
 * echoCancellation/noiseSuppression/autoGainControl are all off so the take
 * is the piano as played — see the module header for why that matters.
 */
export function requestMicrophone(): Promise<MediaStream> {
  return navigator.mediaDevices.getUserMedia({
    audio: {
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: false,
    },
  });
}

/**
 * Stream teardown: every live track must stop or the OS keeps the mic hot
 * after a take. Called on stop and on unmount.
 */
export function stopStream(stream: MediaStream | null): void {
  for (const track of stream?.getTracks() ?? []) track.stop();
}
