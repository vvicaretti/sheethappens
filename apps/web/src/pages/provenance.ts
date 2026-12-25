// Map a score selection to the corresponding interval in the original audio.
export const SOURCE_PAD_SEC = 0.2;

export interface PerformanceNoteTimes {
  id: string;
  onsetSec: number;
  offsetSec: number;
}

export interface SourceInterval {
  startSec: number;
  endSec: number;
}

/** The media surface the loop controller needs (satisfied by HTMLAudioElement). */
export interface ProvenanceMedia {
  currentTime: number;
  readonly duration: number;
  paused: boolean;
  play(): Promise<void>;
  pause(): void;
  addEventListener(type: "timeupdate" | "loadedmetadata", listener: () => void): void;
  removeEventListener(type: "timeupdate" | "loadedmetadata", listener: () => void): void;
}

export type SelectionState =
  /** A mapped note: previewing the padded source interval. */
  | { kind: "loop"; noteId: string; loopWindow: SourceInterval; message: string }
  /** Selected without a playable preview: unmapped note or interval outside media bounds. */
  | { kind: "notice"; noteId: string; loopWindow: null; message: string }
  /** Loop ended by a same-note toggle or manual playback. */
  | { kind: "idle"; noteId: null; loopWindow: null; message: string };

const formatSec = (sec: number): string => sec.toFixed(2);

/**
 * Source interval [min onset, max offset] over the canonical note's
 * performance notes, padded by padSec, clamped to the media duration when it
 * is known. `durationSec: null` means metadata has not loaded yet — the raw
 * padded end is returned and the caller must clamp before seeking.
 * Returns null when nothing maps or the interval lies outside the media.
 */
export function sourceInterval(
  perfNotesById: ReadonlyMap<string, PerformanceNoteTimes>,
  sourceIds: readonly string[],
  padSec: number,
  durationSec: number | null,
): SourceInterval | null {
  const notes = sourceIds
    .map((id) => perfNotesById.get(id))
    .filter((n): n is PerformanceNoteTimes => n != null);
  if (notes.length === 0) return null;
  const startSec = roundMs(Math.max(0, Math.min(...notes.map((n) => n.onsetSec)) - padSec));
  const rawEnd = roundMs(Math.max(...notes.map((n) => n.offsetSec)) + padSec);
  const endSec =
    durationSec != null && Number.isFinite(durationSec)
      ? Math.min(rawEnd, durationSec)
      : rawEnd;
  if (endSec <= startSec) return null;
  return { startSec, endSec };
}

// Media transport granularity is milliseconds; rounding kills float noise from
// the pad (e.g. 0.4 + 0.2) without moving any real interval.
function roundMs(sec: number): number {
  return Math.round(sec * 1000) / 1000;
}

/**
 * Drives one managed original-audio element: selection replaces the preview,
 * a same-note click toggles it off, and manual playback cancels it (user
 * wins). Never seeks into an invented interval — a selection is deferred
 * until media metadata provides the real duration to clamp against.
 */
export class ProvenanceLoopController {
  private readonly media: ProvenanceMedia;
  private readonly onState: (state: SelectionState) => void;
  private state: SelectionState | null = null;
  private previewEndListener: (() => void) | null = null;
  private previewEndTimer: ReturnType<typeof setTimeout> | null = null;
  private deferredApply: (() => void) | null = null;

  constructor(media: ProvenanceMedia, onState: (state: SelectionState) => void) {
    this.media = media;
    this.onState = onState;
  }

  get selection(): SelectionState | null {
    return this.state;
  }

  /** Selecting a note replaces any previous selection/preview. */
  select(
    noteId: string,
    sourceIds: readonly string[],
    perfNotesById: ReadonlyMap<string, PerformanceNoteTimes>,
  ): void {
    if (this.previewEndListener) this.media.pause();
    this.detach();
    if (sourceIds.length === 0) {
      this.commit({
        kind: "notice",
        noteId,
        loopWindow: null,
        message: `weak confidence: ${noteId} has no source performance notes`,
      });
      return;
    }
    const duration = finiteDuration(this.media.duration);
    if (duration === null) {
      // No invented intervals: wait for the media's real bounds.
      this.commit({
        kind: "notice",
        noteId,
        loopWindow: null,
        message: "loading media metadata…",
      });
      const apply = () => {
        if (this.deferredApply !== apply) return;
        this.deferredApply = null;
        this.applyWindow(noteId, sourceIds, perfNotesById);
      };
      this.deferredApply = apply;
      this.media.addEventListener("loadedmetadata", apply);
      return;
    }
    this.applyWindow(noteId, sourceIds, perfNotesById);
  }

  /** Same-note click: stop the preview and clear the selection. */
  clearLoop(): void {
    this.detach();
    this.media.pause();
    this.commit({ kind: "idle", noteId: null, loopWindow: null, message: "Preview stopped" });
  }

  /** Manual original playback cancels the preview without touching the transport. */
  manualPlayback(): void {
    this.detach();
    this.commit({
      kind: "idle",
      noteId: null,
      loopWindow: null,
      message: "Playing original recording",
    });
  }

  dispose(): void {
    this.detach();
    this.state = null;
  }

  private applyWindow(
    noteId: string,
    sourceIds: readonly string[],
    perfNotesById: ReadonlyMap<string, PerformanceNoteTimes>,
  ): void {
    const loopWindow = sourceInterval(
      perfNotesById,
      sourceIds,
      SOURCE_PAD_SEC,
      finiteDuration(this.media.duration),
    );
    if (!loopWindow) {
      this.commit({
        kind: "notice",
        noteId,
        loopWindow: null,
        message: `weak confidence: source interval for ${noteId} is outside the media bounds`,
      });
      return;
    }
    const stopAtEnd = () => {
      if (this.previewEndListener !== stopAtEnd) return;
      if (this.media.currentTime >= loopWindow.endSec) {
        this.detach();
        this.media.pause();
      } else if (this.previewEndTimer === null) {
        // `timeupdate` is deliberately coarse and Firefox can emit it after
        // a short preview has already crossed its end. Poll the media clock
        // as a backup so a note preview cannot run to the end of the source.
        this.previewEndTimer = setTimeout(() => {
          this.previewEndTimer = null;
          stopAtEnd();
        }, 40);
      }
    };
    this.previewEndListener = stopAtEnd;
    this.media.addEventListener("timeupdate", stopAtEnd);
    this.media.currentTime = loopWindow.startSec;
    void this.media.play().then(stopAtEnd, () => this.detach());
    this.commit({
      kind: "loop",
      noteId,
      loopWindow,
      message: `Source preview · ${formatSec(loopWindow.startSec)}–${formatSec(loopWindow.endSec)} s`,
    });
  }

  private detach(): void {
    if (this.previewEndTimer !== null) {
      clearTimeout(this.previewEndTimer);
      this.previewEndTimer = null;
    }
    if (this.previewEndListener) {
      this.media.removeEventListener("timeupdate", this.previewEndListener);
      this.previewEndListener = null;
    }
    if (this.deferredApply) {
      this.media.removeEventListener("loadedmetadata", this.deferredApply);
      this.deferredApply = null;
    }
  }

  private commit(state: SelectionState): void {
    this.state = state;
    this.onState(state);
  }
}

function finiteDuration(duration: number): number | null {
  return Number.isFinite(duration) ? duration : null;
}

/** The canonical (sn_) id a rendered vexml note element carries via mdom sources. */
export function canonicalIdOfNoteElement(el: unknown): string | null {
  const sources = (el as { getSources?: () => readonly unknown[] }).getSources?.() ?? [];
  for (const source of sources) {
    const id = (source as { getAttribute?: (name: string) => string | null }).getAttribute?.("id");
    if (id && id.startsWith("sn_")) return id;
  }
  return null;
}

export interface ProvenanceTestHook {
  readonly selectedNoteId: string | null;
  readonly loopWindow: SourceInterval | null;
  readonly message: string | null;
  /** Client-viewport point of a rendered note's head, for real pointer-event clicks in e2e. */
  notePoint(noteId: string): { x: number; y: number } | null;
}

declare global {
  interface Window {
    __sr?: ProvenanceTestHook;
  }
}

export function setProvenanceTestHook(hook: ProvenanceTestHook | null): void {
  if (hook === null) {
    delete window.__sr;
  } else {
    window.__sr = hook;
  }
}
