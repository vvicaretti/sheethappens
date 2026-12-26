// Edits made during a save stay queued against the next revision. A conflict
// pauses autosave until the user reloads the server copy.
import { useEffect, useRef, useState } from "react";
import { MDOMParser } from "@stringsync/mdom";
import type { MDocument } from "@stringsync/mdom";
import { EditingSession, render, type Note, type PointerTargetEvent, type Score } from "@stringsync/vexml";
import { ApiProblem, type Revision } from "../api/client";
import { runtime, type ScoreRuntime } from "../runtime";
import {
  ProvenanceLoopController,
  canonicalIdOfNoteElement,
  setProvenanceTestHook,
  type PerformanceNoteTimes,
  type SelectionState,
} from "./provenance";
import {
  applyOp,
  applyOpsToMdom,
  AutosaveTimer,
  AUTOSAVE_DELAY_MS,
  buildMultiDelete,
  buildMultiPitch,
  DEFAULT_GRID_TICKS,
  EditTracker,
  GRID_OPTIONS,
  newClientOpId,
  newNoteId,
  NOTATED_DURATIONS,
  pitchName,
  setEditingTestHook,
  spellingsFor,
  snapOnsetToGrid,
  durationShape,
  type CanonicalScoreDoc,
  type CanonicalNote,
  type EditOp,
} from "./editing";
import {
  downloadArtefact,
  downloadRevisionExport,
  EXPORT_LABELS,
  exportKindsFor,
  type ExportKind,
} from "./exports";
import {
  midiDurationSeconds,
  midiDurationSecondsFixed,
  midiTickToSeconds,
  midiTickToSecondsFixed,
  parseMidi,
  type ParsedMidi,
} from "./midi";
import { gateVerdict, parseTempoMap, type TempoMapArtefact } from "./tempoMap";
import { Info } from "./Info";
import {
  createPianoPlayer,
  loadPianoSoundfontCached,
  type PianoPlayer,
} from "./soundfont";
const FONTS = {
  fonts: {
    notation: {
      family: "Bravura",
      faces: [
        {
          url: "/fonts/BravuraCommon.woff2",
          unicodeRange:
            "U+0000-00FF, U+E000-E00F, U+E040-E06F, U+E080-E08F, U+E0A0-E0DF, U+E1E7, U+E240-E26F, U+E4A0-E4FF, U+E510-E54F, U+E870-E88F, U+ECA0-ECBF",
        },
        { url: "/fonts/Bravura.woff2" },
      ],
    },
  },
} as const;

// Selection highlight colour (canvas repaint via the note's color toggle).
const SELECTED_COLOR = "#1d4ed8";

interface SelectedNote {
  id: string;
  el: Note;
}

/** Reuse the same operation ID and payload when retrying a save. */
interface SavePayload {
  parentRevisionId: string;
  baseVersion: number;
  operations: EditOp[];
  clientOpId: string;
}

export default function ScoreView({
  runId,
  onBack,
  midiSourced = false,
  pairedAudioAssetId = null,
  api = runtime,
  allowMusicXmlImport = true,
  useSystemTextFont = false,
  useBundledPiano = true,
  onUnsavedChanges,
  embedded = false,
}: {
  api?: ScoreRuntime;
  allowMusicXmlImport?: boolean;
  useSystemTextFont?: boolean;
  useBundledPiano?: boolean;
  onUnsavedChanges?: (pending: boolean) => void;
  embedded?: boolean;
  runId: string;
  onBack: () => void;
  /** RunOut.midiAssetId != null: no `normalised` artefact, plus
   * the byte-exact `midi_source` export. */
  midiSourced?: boolean;
  /** RunOut.assetId: the paired audio take for a MIDI run (asset content
   * route); null for MIDI-only takes and ignored for audio runs. */
  pairedAudioAssetId?: string | null;
}) {
  const scoreEl = useRef<HTMLDivElement>(null);
  const playBtnRef = useRef<HTMLButtonElement>(null);
  const playingRef = useRef(false);
  const scoreRef = useRef<Score | null>(null);
  const cursorRef = useRef<ReturnType<Score["createCursor"]> | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  // bundled piano soundfont: decoded lazily off the playback
  // AudioContext; null (or a failed load) keeps the oscillator synth below
  const pianoRef = useRef<PianoPlayer | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const controllerRef = useRef<ProvenanceLoopController | null>(null);
  const selectedRef = useRef<SelectedNote | null>(null);
  const selectionRef = useRef<SelectionState | null>(null);
  const noteByIdRef = useRef<Map<string, Note>>(new Map());
  // editing bridge: one mdom document + session per loaded revision
  const mdocRef = useRef<MDocument | null>(null);
  const sessionRef = useRef<EditingSession | null>(null);
  const trackerRef = useRef<EditTracker>(new EditTracker());
  // multi-selection: shift-click gestures batch N notes into ONE op
  // batch; the Map keeps document-order ids and their live note elements
  const multiRef = useRef<Map<string, Note>>(new Map());
  // server truth of the loaded revision + local mirror (server doc folded
  // with the tracked ops — the displayed/edited state)
  const baseDocRef = useRef<CanonicalScoreDoc | null>(null);
  const mirrorRef = useRef<CanonicalScoreDoc | null>(null);
  const parsedMidiRef = useRef<ParsedMidi | null>(null);
  // tempo map: the run's `tempo_map` artefact + the
  // auto-tempo gate verdict decide how score playback runs — automatic
  // (follows the map embedded in the exported MIDI) or fixed (the score's
  // tempoMark). The ref keeps the click-time decision out of the play-button
  // listener's closure; the mirror state renders the toggle.
  const tempoMapRef = useRef<TempoMapArtefact | null>(null);
  const tempoModeRef = useRef<"auto" | "fixed">("auto");
  const [tempoMode, setTempoMode] = useState<"auto" | "fixed">("auto");
  const [audioTempo, setAudioTempo] = useState<string | null>(null);
  const [tempoLine, setTempoLine] = useState<{ ok: boolean; reason: string | null } | null>(null);
  const [status, setStatus] = useState("loading artefacts…");
  const [playing, setPlaying] = useState(false); // read: disables #play-score
  const [sourceIds, setSourceIds] = useState<string[]>([]);
  const [selection, setSelection] = useState<SelectionState | null>(null);
  const importBusy = useRef(false);
  const [importStatus, setImportStatus] = useState("");
  const [downloadBusy, setDownloadBusy] = useState<ExportKind | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  // PDF export is capability-gated: the Download PDF
  // button appears only when the server reports a usable MuseScore backend.
  const [pdfExport, setPdfExport] = useState(false);
  const [attempt, setAttempt] = useState(0); // bumped by the retry affordance
  const [epoch, setEpoch] = useState(0); // bumped after save/reload-from-server
  // editing state
  const [revisions, setRevisions] = useState<Revision[]>([]);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [renameStatus, setRenameStatus] = useState("");
  const [currentRevision, setCurrentRevision] = useState<{ id: string; baseVersion: number } | null>(null);
  const [inspectorNoteId, setInspectorNoteId] = useState<string | null>(null);
  const [dirtyCount, setDirtyCount] = useState(0);
  const [undoable, setUndoable] = useState({ undo: false, redo: false });
  const [saveBusy, setSaveBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  // announced outcome of the last save (a11y deepening): failures
  // already speak via role=alert; the success is silent otherwise
  const [saveStatus, setSaveStatus] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [mirrorVersion, setMirrorVersion] = useState(0); // re-render inspector facts
  const [onsetInput, setOnsetInput] = useState("");
  const [durationInput, setDurationInput] = useState("");
  // onset grid + multi-selection + autosave state
  const [gridTicks, setGridTicks] = useState(DEFAULT_GRID_TICKS);
  const [multiIds, setMultiIds] = useState<string[]>([]);
  const [autosaveFailed, setAutosaveFailed] = useState<string | null>(null);
  // debounced autosave: one timer per workspace, fire routed through a ref so
  // the callback always runs against the latest render's closures
  const autosaveRef = useRef<AutosaveTimer | null>(null);
  const autosaveFireRef = useRef<() => void>(() => {});
  const commitPendingRef = useRef<
    (source: "manual" | "autosave", prebuilt?: SavePayload) => Promise<void>
  >(async () => {});
  if (autosaveRef.current === null) {
    autosaveRef.current = new AutosaveTimer(AUTOSAVE_DELAY_MS, () => autosaveFireRef.current());
  }
  // frozen autosave retry: the payload (ops + client operation ID) of the last
  // failed autosave, re-posted verbatim so the server replays a save that
  // actually landed instead of duplicating it (migration 0006)
  const pendingRetryRef = useRef<SavePayload | null>(null);
  const pendingOpIdRef = useRef<string | null>(null);
  const originalUrl = useRef<string | null>(null);
  // original-audio binding resolved by the load effect: loading → bound (a
  // source was assigned) | none (nothing to play for this run shape)
  const [sourceAudio, setSourceAudio] = useState<"loading" | "bound" | "none">("loading");
  // refs mirroring editing state for the test hook + async save paths (read
  // from callbacks that must not close over a stale render)
  const currentRevisionRef = useRef(currentRevision);
  const dirtyRef = useRef(dirtyCount);
  const undoableRef = useRef(undoable);
  const staleRef = useRef(stale);
  const saveBusyRef = useRef(saveBusy);
  currentRevisionRef.current = currentRevision;
  dirtyRef.current = dirtyCount;
  undoableRef.current = undoable;
  staleRef.current = stale;
  saveBusyRef.current = saveBusy;

  useEffect(() => {
    onUnsavedChanges?.(dirtyCount > 0 || saveBusy);
  }, [dirtyCount, saveBusy, onUnsavedChanges]);

  useEffect(() => {
    let disposed = false;
    const el = scoreEl.current;
    const audio = audioRef.current;
    if (!el || !audio) return;
    const controller = new ProvenanceLoopController(audio, (state) => {
      if (disposed) return;
      selectionRef.current = state;
      setSelection(state);
    });
    controllerRef.current = controller;
    let offClick: (() => void) | null = null;
    let offPlay: (() => void) | null = null;
    let offDocumentChange: (() => void) | null = null;
    let rerenderQueued = false;
    void (async () => {
      try {
        // revisioned load: the list lazily seeds the run's
        // 'original' revision server-side; the workspace edits the newest one
        const revisionList = await api.listRevisions(runId);
        if (disposed) return;
        const latest = revisionList[0];
        if (!latest) throw new Error("run has no score revisions");
        setRevisions(revisionList);
        setCurrentRevision({ id: latest.id, baseVersion: latest.baseVersion });
        const [revDoc, revMusicxml, revMidi, perf] = await Promise.all([
          api.revisionDocument(runId, latest.id),
          api.revisionExport(runId, latest.id, "musicxml"),
          api.revisionExport(runId, latest.id, "midi"),
          api.runArtefact(runId, "performance"),
        ]);
        if (disposed) return;
        // Original-audio source: MIDI-sourced runs record no
        // `normalised` artefact, so the source falls back to the paired audio
        // take served by the asset content route; a MIDI-only take has no
        // original audio at all — playback is disabled with a notice below
        // instead of a 404 failing the whole workspace load.
        const sourceBytes = midiSourced
          ? pairedAudioAssetId
            ? await api.assetContent(pairedAudioAssetId)
            : null
          : await api.runArtefact(runId, "normalised");
        if (disposed) return;
        const canonical = revDoc;
        baseDocRef.current = canonical;
        mirrorRef.current = canonical;
        setMirrorVersion((v) => v + 1);
        trackerRef.current = new EditTracker();
        setDirtyCount(0);
        setUndoable({ undo: false, redo: false });
        setStale(false);
        setSaveError(null);
        setEditError(null);
        const perfDoc = JSON.parse(new TextDecoder().decode(perf)) as {
          notes: PerformanceNoteTimes[];
          tempoHint?: { bpm?: number };
        };
        if (!midiSourced) {
          const fallback = perfDoc.tempoHint?.bpm == null;
          setAudioTempo(fallback
            ? `No clear beat detected. Using ${canonical.tempoMark} BPM.`
            : `Score tempo: ${canonical.tempoMark} BPM`);
        }
        // Audio playback source for audio runs: the pipeline's `normalised`
        // artefact — _normalise always decodes to WAV PCM16 44.1 kHz mono
        // (services/pipeline/ffmpeg.py), so the timeline matches the original
        // (decode/resample only — no trimming) and provenance seek/loop
        // windows stay valid. The paired take of a MIDI run plays as-uploaded.
        if (sourceBytes) {
          const blob = new Blob([sourceBytes], { type: midiSourced ? "" : "audio/wav" });
          originalUrl.current = URL.createObjectURL(blob);
          audio.src = originalUrl.current;
          setSourceAudio("bound");
        } else {
          setSourceAudio("none");
        }
        const perfNotesById = new Map<string, PerformanceNoteTimes>(
          perfDoc.notes.map((n) => [n.id, n]),
        );

        // parse the revision's MusicXML with sn_ ids into mdom, wrap
        // it in an EditingSession, render THAT document; edits mutate mdom
        // inside history.edit transactions and re-render from the same doc.
        const revMusicxmlText = new TextDecoder().decode(revMusicxml);
        const mdoc = new MDOMParser().parseFromString(revMusicxmlText);
        const session = new EditingSession(mdoc);
        mdocRef.current = mdoc;
        sessionRef.current = session;
        parsedMidiRef.current = parseMidi(new Uint8Array(revMidi));

        // tempo map + auto-tempo gate: performance runs
        // publish the artefact; composition runs (and pre-map runs) 404 —
        // both mean fixed-tempo playback, so a failed fetch is not an error.
        // The verdict comes from the artefact's published `quality` block
        // (server decision), falling back to the client mirror for legacy
        // artefacts without it.
        const tempoBytes = await api.runArtefact(runId, "tempo_map").catch(() => null);
        if (disposed) return;
        const artefact = tempoBytes ? parseTempoMap(tempoBytes) : null;
        tempoMapRef.current = artefact;
        if (artefact) {
          const verdict = gateVerdict(artefact);
          const initial = verdict.ok ? "auto" : "fixed";
          tempoModeRef.current = initial;
          setTempoMode(initial);
          setTempoLine({ ok: verdict.ok, reason: verdict.ok ? null : verdict.reasons[0] ?? null });
        } else {
          setTempoLine(null);
        }

        const mountScore = async () => {
          if (disposed) return;
          if (scoreRef.current) scoreRef.current.dispose(); // keeps the session
          scoreRef.current = null;
          // render the parsed document itself — session edits
          // mutate mdom and the next re-render shows them (one document, no
          // serialization round-trip).
          const notation = FONTS.fonts.notation;
          const faces = notation.faces.map(({ url, ...face }) => ({
            ...face, url: `${import.meta.env.BASE_URL}${url.slice(1)}`,
          }));
          const score = await render(mdoc, el, {
            fonts: { notation: { ...notation, faces }, text: useSystemTextFont ? { family: "Arial" } : undefined },
            gaps: [],
          });
          if (disposed) {
            score.dispose();
            return;
          }
          scoreRef.current = score;
          // EditingController would intercept clicks used for provenance selection.
          setStatus("score rendered");
          // note selection: click resolves the canonical
          // id via the exporter's MusicXML @id bridge (getSources())
          const noteById = new Map<string, Note>();
          for (const note of score.getElements().notes()) {
            const id = canonicalIdOfNoteElement(note);
            if (id && !noteById.has(id)) noteById.set(id, note);
          }
          noteByIdRef.current = noteById;
          if (offClick) offClick();
          offClick = score.events.on("click", handleSelect);
          // re-highlight the selection on the new elements after a re-render
          if (selectedRef.current) {
            const el2 = noteById.get(selectedRef.current.id);
            if (el2) {
              selectedRef.current = { id: selectedRef.current.id, el: el2 };
              el2.color.on(SELECTED_COLOR);
            } else {
              selectedRef.current = null;
              setInspectorNoteId(null);
            }
          }
          // same for the multi-selection: keep only notes that still exist
          // (deleted members are gone after a re-render)
          if (multiRef.current.size) {
            const kept = new Map<string, Note>();
            for (const [id] of multiRef.current) {
              const el2 = noteById.get(id);
              if (el2) {
                kept.set(id, el2);
                el2.color.on(SELECTED_COLOR);
              }
            }
            if (kept.size !== multiRef.current.size) {
              multiRef.current = kept;
              setMultiIds([...kept.keys()]);
            }
          }
        };
        const scheduleRerender = () => {
          if (rerenderQueued) return;
          rerenderQueued = true;
          setTimeout(() => {
            rerenderQueued = false;
            void mountScore();
          }, 0);
        };
        offDocumentChange = session.events.on("documentchange", scheduleRerender);

        const unhighlight = () => {
          selectedRef.current?.el.color.off();
          selectedRef.current = null;
        };
        const handleSelect = (event: PointerTargetEvent) => {
          const target = event.target;
          if (!target || target.type !== "note") return;
          const noteId = canonicalIdOfNoteElement(target);
          if (!noteId) return;
          setInspectorNoteId(noteId);
          if (event.native.shiftKey) {
            // multi-select gesture: shift-click ADDS the note
            // to the gesture set (a plain click resets it to just that note).
            // The multi op buttons below batch every member into ONE op batch —
            // one history transaction, one undo entry, one revision POST.
            if (!multiRef.current.has(noteId)) {
              multiRef.current.set(noteId, target as Note);
              (target as Note).color.on(SELECTED_COLOR);
              setMultiIds([...multiRef.current.keys()]);
            }
            return; // no loop toggle while building a gesture
          }
          if (selectedRef.current?.id === noteId) {
            controller.clearLoop();
            setInspectorNoteId(null);
            unhighlight();
            multiRef.current = new Map(); // deselected: gesture set resets
            setMultiIds([]);
            return;
          }
          unhighlight();
          selectedRef.current = { id: noteId, el: target as Note };
          (target as Note).color.on(SELECTED_COLOR);
          // a plain click starts a new gesture set containing just this note;
          // shift-clicks grow it (the multi op buttons appear past one member)
          multiRef.current = new Map([[noteId, target as Note]]);
          setMultiIds([noteId]);
          const canonicalNote = canonical.notes.find((n) => n.id === noteId);
          if (!sourceBytes) {
            // MIDI-only run: no original media to loop — say so instead of the
            // controller's "loading media metadata…" notice that would never
            // resolve against a sourceless audio element. Mirror the state
            // into selectionRef too, like the controller callback does, so
            // the documented window.__sr test hook reports this notice.
            const notice: SelectionState = {
              kind: "notice",
              noteId,
              loopWindow: null,
              message: "No paired audio is available to preview this note.",
            };
            selectionRef.current = notice;
            setSelection(notice);
            return;
          }
          controller.select(
            noteId,
            canonicalNote?.sourcePerformanceNoteIds ?? [],
            perfNotesById,
          );
        };

        await mountScore();
        if (disposed) return;

        if (import.meta.env.DEV) {
          setProvenanceTestHook({
            get selectedNoteId() {
              const s = selectionRef.current;
              return s && s.kind !== "idle" ? s.noteId : null;
            },
            get loopWindow() {
              const s = selectionRef.current;
              return s?.kind === "loop" ? s.loopWindow : null;
            },
            get message() {
              return selectionRef.current?.message ?? null;
            },
            notePoint: (noteId) => {
              const note = noteByIdRef.current.get(noteId);
              if (!note) return null;
              const rect = note.getBoundingClientRect();
              return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
            },
          });
          setEditingTestHook({
            editingRevisionId: () => currentRevisionRef.current?.id ?? null,
            editingBaseVersion: () => currentRevisionRef.current?.baseVersion ?? null,
            dirtyCount: () => dirtyRef.current,
            canUndo: () => undoableRef.current.undo,
            canRedo: () => undoableRef.current.redo,
            selectionIds: () => [...multiRef.current.keys()],
            pendingClientOpId: () => pendingOpIdRef.current,
            autosaveDelayMs: () => AUTOSAVE_DELAY_MS,
            notePitch: (noteId) =>
              mirrorRef.current?.notes.find((n) => n.id === noteId)?.pitch ?? null,
            noteOnset: (noteId) =>
              mirrorRef.current?.notes.find((n) => n.id === noteId)?.onsetTick ?? null,
            noteDuration: (noteId) =>
              mirrorRef.current?.notes.find((n) => n.id === noteId)?.durationTicks ?? null,
            noteStaff: (noteId) =>
              mirrorRef.current?.notes.find((n) => n.id === noteId)?.staff ?? null,
            noteAccidental: (noteId) =>
              mirrorRef.current?.notes.find((n) => n.id === noteId)?.writtenAccidental ?? null,
          });
        }

        const audioCtx = new AudioContext();
        audioCtxRef.current = audioCtx;

        // bundled piano soundfont: load + decode once per context
        // from the locally shipped file (offline, no CDN). On any failure the
        // oscillator synth below remains the automatic fallback.
        if (useBundledPiano) {
          loadPianoSoundfontCached(audioCtx)
            .then((samples) => {
              if (!disposed && audioCtxRef.current === audioCtx) {
                pianoRef.current = createPianoPlayer(audioCtx, samples);
              }
            })
            .catch((e) => {
              console.warn("soundfont unavailable — using oscillator synth fallback", e);
            });
        }

        const start = () => {
          const scoreNow = scoreRef.current;
          const parsedMidi = parsedMidiRef.current;
          if (playingRef.current || !scoreNow || !parsedMidi) return; // in-flight guard
          playingRef.current = true;
          const t0 = audioCtx.currentTime + 0.1;
          // automatic tempo: the parsed export's own set_tempo events drive the
          // clock (the performance builder embeds the gate-passed map; a
          // single-event file degrades to the fixed tempoMark). Fixed mode: a
          // controlled take at one steady bpm, embedded events ignored.
          const fixed = tempoModeRef.current === "fixed";
          const fixedBpm = canonical.tempoMark;
          const onsetSec = (tick: number): number =>
            fixed ? midiTickToSecondsFixed(parsedMidi, tick, fixedBpm) : midiTickToSeconds(parsedMidi, tick);
          const piano = pianoRef.current;
          if (piano) {
            // sampled grand piano (bundled FluidR3_GM, MIT)
            for (const note of parsedMidi.notes) {
              piano.play(
                note.pitch,
                note.velocity,
                t0 + onsetSec(note.onsetTick),
                onsetSec(note.onsetTick + note.durationTicks) - onsetSec(note.onsetTick),
              );
            }
          } else {
            // oscillator fallback — also covers the window before the
            // soundfont promise settles on a slow first load
            for (const note of parsedMidi.notes) {
              const durSec = onsetSec(note.onsetTick + note.durationTicks) - onsetSec(note.onsetTick);
              const freq = 440 * Math.pow(2, (note.pitch - 69) / 12);
              const osc = audioCtx.createOscillator();
              const gain = audioCtx.createGain();
              osc.frequency.value = freq;
              gain.gain.setValueAtTime(0.16 * (note.velocity / 127), t0 + onsetSec(note.onsetTick));
              gain.gain.setTargetAtTime(0, t0 + onsetSec(note.onsetTick) + durSec, 0.05);
              osc.connect(gain).connect(audioCtx.destination);
              osc.start(t0 + onsetSec(note.onsetTick));
              osc.stop(t0 + onsetSec(note.onsetTick) + durSec + 0.2);
            }
          }
          const cursor = scoreNow.createCursor();
          cursorRef.current = cursor;
          cursor.seekMs(0);
          const endSec = fixed
            ? midiDurationSecondsFixed(parsedMidi, fixedBpm)
            : midiDurationSeconds(parsedMidi);
          const tick = () => {
            if (audioCtxRef.current === null) return;
            if (scoreRef.current !== scoreNow) {
              // the document was re-rendered mid-playback (edit/undo) — stop
              // instead of steering a disposed cursor
              playingRef.current = false;
              setPlaying(false);
              setSourceIds([]);
              return;
            }
            cursor.seekMs((audioCtx.currentTime - t0) * 1000);
            const active = cursor.getActiveElements();
            const ids: string[] = [];
            for (const noteEl of active) {
              const sources = (
                noteEl as unknown as { getSources?: () => unknown[] }
              ).getSources?.() ?? [];
              for (const src of sources) {
                const id = (src as { getAttribute?: (n: string) => string | null }).getAttribute?.("id");
                if (id && id.startsWith("sn_")) {
                  const canonicalNote = mirrorRef.current?.notes.find((n) => n.id === id);
                  if (canonicalNote) ids.push(...canonicalNote.sourcePerformanceNoteIds ?? []);
                }
              }
            }
            setSourceIds(ids);
            if (audioCtx.currentTime < t0 + endSec + 2) {
              requestAnimationFrame(tick);
            } else {
              playingRef.current = false;
              setPlaying(false);
              setSourceIds([]);
            }
          };
          requestAnimationFrame(tick);
          setPlaying(true);
        };
        // owned listener: stored + removed on unmount/re-attempt — re-adding on
        // every effect run leaked listeners and double-scheduled playback
        const playBtn = playBtnRef.current;
        if (playBtn) {
          playBtn.addEventListener("click", start);
          offPlay = () => playBtn.removeEventListener("click", start);
        }
      } catch (e) {
        setStatus(`error: ${String(e).slice(0, 200)}`);
      }
    })();
    return () => {
      disposed = true;
      pianoRef.current = null; // buffers die with the closed AudioContext
      cursorRef.current = null;
      offClick?.();
      offPlay?.();
      offDocumentChange?.();
      playingRef.current = false;
      setPlaying(false);
      controllerRef.current?.dispose();
      controllerRef.current = null;
      selectedRef.current?.el.color.off();
      selectedRef.current = null;
      sessionRef.current?.dispose();
      sessionRef.current = null;
      mdocRef.current = null;
      audioCtxRef.current?.close(); // release synthesised playback
      audioCtxRef.current = null;
      scoreRef.current?.dispose(); // release the render
      scoreRef.current = null;
      if (import.meta.env.DEV) {
        setEditingTestHook(null);
        setProvenanceTestHook(null);
      }
      if (audio) {
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      }
      if (originalUrl.current) URL.revokeObjectURL(originalUrl.current);
      originalUrl.current = null;
    };
  }, [api, runId, attempt, epoch, midiSourced, pairedAudioAssetId, useSystemTextFont, useBundledPiano]);

  const selectionMessage = selection?.message ?? null;
  const loadFailed = status.startsWith("error:");

  // --- editing: apply ops to mdom + track canonical ops + fold the mirror ---

  const syncEditingState = () => {
    const tracker = trackerRef.current;
    setDirtyCount(tracker.dirtyCount);
    setUndoable({ undo: tracker.canUndo, redo: tracker.canRedo });
    // mirror = server truth folded with the applied ops, in order
    if (baseDocRef.current) {
      mirrorRef.current = tracker.operations().reduce(
        (doc, op) => applyOp(doc, op),
        baseDocRef.current,
      );
    }
    setMirrorVersion((v) => v + 1);
  };

  const scheduleAutosave = () => {
    if (staleRef.current || saveBusyRef.current) return; // no autosave mid-save or while stale
    if (trackerRef.current.dirtyCount === 0) {
      autosaveRef.current?.cancel(); // fully undone — nothing pending
      return;
    }
    autosaveRef.current?.schedule();
  };

  const applyOps = (batch: EditOp[]) => {
    const session = sessionRef.current;
    const mdoc = mdocRef.current;
    if (importBusy.current || !session || !mdoc || batch.length === 0) return;
    try {
      // one batch = one atomic history transaction = one undo step
      session.history.edit(batch[0]!.type, () => {
        applyOpsToMdom(mdoc, batch, baseDocRef.current?.measures ?? []);
      });
    } catch (e) {
      // mdom rejected the gesture (unrepresentable duration, missing element…)
      // — nothing was committed, history is untouched
      setEditError(String(e instanceof Error ? e.message : e).slice(0, 200));
      return;
    }
    setEditError(null);
    setSaveStatus(null); // the last save outcome is stale once editing resumes
    trackerRef.current.record(batch);
    syncEditingState();
    scheduleAutosave();
  };

  const undoEdit = () => {
    const session = sessionRef.current;
    const tracker = trackerRef.current;
    if (saveBusyRef.current) return; // the posted prefix must stay a whole-batch boundary
    if (!session || !tracker.canUndo || !session.history.undo()) return;
    tracker.undo();
    syncEditingState();
    scheduleAutosave();
  };

  const redoEdit = () => {
    const session = sessionRef.current;
    const tracker = trackerRef.current;
    if (saveBusyRef.current) return;
    if (!session || !tracker.canRedo || !session.history.redo()) return;
    tracker.redo();
    syncEditingState();
    scheduleAutosave();
  };

  // Freeze each batch for retries. Edits made during the request become
  // a second batch based on the returned revision. Reload only once drained.
  const commitPending = async (
    source: "manual" | "autosave",
    prebuilt?: SavePayload,
  ): Promise<void> => {
    if (saveBusyRef.current || staleRef.current) return;
    const tracker = trackerRef.current;
    const parent = currentRevisionRef.current;
    const batch = prebuilt?.operations ?? tracker.operations();
    if (!parent || batch.length === 0) return;
    const payload: SavePayload = prebuilt ?? {
      parentRevisionId: parent.id,
      baseVersion: parent.baseVersion,
      operations: batch,
      clientOpId: newClientOpId(),
    };
    pendingOpIdRef.current = payload.clientOpId;
    saveBusyRef.current = true;
    setSaveBusy(true);
    setSaveError(null);
    try {
      const saved = await api.createRevision(runId, {
        parentRevisionId: payload.parentRevisionId,
        baseVersion: payload.baseVersion,
        operations: payload.operations,
        clientOpId: payload.clientOpId,
      });
      pendingRetryRef.current = null; // any frozen retry is subsumed
      setAutosaveFailed(null);
      setSaveStatus(`saved revision ${saved.id}`);
      // the saved revision is the new server truth (and the parent for any
      // chained save); keep the ref in sync for the recursion below
      const nextRevision = { id: saved.id, baseVersion: saved.baseVersion };
      currentRevisionRef.current = nextRevision;
      setCurrentRevision(nextRevision);
      // peel the posted batches off the stack; mid-flight edits (applied after
      // the snapshot) remain tracked
      tracker.takeSaved(batch.length);
      if (tracker.operations().length === 0) {
        autosaveRef.current?.cancel();
        // success → the new revision is the newest server truth; reload the
        // workspace from it (displayed == saved, and the round-trip through
        // the exporter doubles as a sanity check)
        setEpoch((e) => e + 1);
      } else {
        saveBusyRef.current = false;
        setSaveBusy(false);
        syncEditingState();
        await commitPending(source); // chained: absorb the mid-flight edits
      }
    } catch (e) {
      if (e instanceof ApiProblem && e.status === 409) {
        // stale base or a concurrent save — never last-write-wins: the local
        // edits stay until the user explicitly reloads or navigates away;
        // autosave stops and the banner offers Reload
        staleRef.current = true;
        setStale(true);
        autosaveRef.current?.cancel();
      } else if (source === "autosave") {
        // failed autosave → retriable banner (never silent data loss): the
        // payload freezes so Retry re-posts the SAME batch under the SAME
        // client operation ID (idempotent replay if the save actually landed)
        pendingRetryRef.current = payload;
        setAutosaveFailed(String(e instanceof Error ? e.message : e).slice(0, 200));
      } else {
        setSaveError(String(e instanceof Error ? e.message : e).slice(0, 200));
      }
    } finally {
      saveBusyRef.current = false;
      setSaveBusy(false);
    }
  };

  /** Retriable-banner action: unchanged pending batch → verbatim frozen
   * payload (same client operation ID); edited since the failure → the full
   * pending batch under a fresh ID (the stale ID is abandoned; a duplicate
   * that already landed makes this save 409 stale, handled by the banner). */
  const retryAutosave = async (): Promise<void> => {
    const frozen = pendingRetryRef.current;
    if (!frozen || saveBusyRef.current || staleRef.current) return;
    const current = trackerRef.current.operations();
    const unchanged =
      current.length === frozen.operations.length &&
      JSON.stringify(current) === JSON.stringify(frozen.operations);
    setAutosaveFailed(null);
    if (unchanged) {
      pendingRetryRef.current = null;
      await commitPending("autosave", frozen);
    } else {
      pendingRetryRef.current = null;
      await commitPending("autosave");
    }
  };

  // route the autosave timer's fire through refs so the callback always uses
  // the latest render's closures (the timer object itself is created once)
  useEffect(() => {
    autosaveFireRef.current = () => {
      void commitPendingRef.current("autosave");
    };
    commitPendingRef.current = commitPending;
  });

  // multi-note gestures: every member in ONE op batch — one history
  // transaction, one undo entry, one revision POST
  const applyMultiPitch = (delta: number) => {
    const mirror = mirrorRef.current;
    const selected = multiIds
      .map((id) => mirror?.notes.find((n) => n.id === id))
      .filter((n): n is CanonicalNote => n != null);
    const result = buildMultiPitch(selected, delta);
    if (result.error) {
      setEditError(result.error);
      return;
    }
    applyOps(result.ops); // keeps the selection: the notes survive
  };

  const applyMultiDelete = () => {
    const result = buildMultiDelete(multiIds);
    if (result.error) {
      setEditError(result.error);
      return;
    }
    applyOps(result.ops);
    for (const el of multiRef.current.values()) el.color.off();
    multiRef.current = new Map(); // the members are gone after the re-render
    setMultiIds([]);
  };

  const inspectorNote: CanonicalNote | null = inspectorNoteId
    ? (mirrorRef.current?.notes.find((n) => n.id === inspectorNoteId) ?? null)
    : null;

  // capability probe: one fetch; any failure just hides the PDF
  // button — it must never block the workspace
  useEffect(() => {
    let disposed = false;
    void api.capabilities().then(
      (caps) => {
        if (!disposed) setPdfExport(caps.pdfExport === true);
      },
      () => {
        if (!disposed) setPdfExport(false);
      },
    );
    return () => {
      disposed = true;
    };
  }, [api]);

  const importScore = async (file: File) => {
    const parent = currentRevisionRef.current;
    if (!parent || saveBusyRef.current || staleRef.current || trackerRef.current.dirtyCount) return;

    importBusy.current = true;
    saveBusyRef.current = true;
    setSaveBusy(true);
    setImportStatus("Importing MusicXML…");
    try {
      await api.importMusicXml(runId, parent.id, file);
      setImportStatus("MuseScore import saved as a new revision.");
      setEpoch((epoch) => epoch + 1);
    } catch (error) {
      setImportStatus(error instanceof ApiProblem ? error.body.message : String(error));
    } finally {
      importBusy.current = false;
      saveBusyRef.current = false;
      setSaveBusy(false);
    }
  };

  const doDownload = (kind: ExportKind) => {
    setDownloadBusy(kind);
    setDownloadError(null);
    const revision = currentRevisionRef.current;
    const download =
      kind === "midi_source" || !revision
        ? downloadArtefact(api, runId, kind)
        : downloadRevisionExport(api, runId, revision.id, kind);
    void download
      .catch((e) => setDownloadError(String(e instanceof Error ? e.message : e)))
      .finally(() => setDownloadBusy(null));
  };

  // midi_source exists only for MIDI-sourced runs — offering the
  // button on audio runs would only ever produce a 404; pdf appears only when
  // the server's pdfExport capability is true
  const exportKinds = exportKindsFor(midiSourced, pdfExport);
  const inspectorNoteFacts = inspectorNote
    ? {
        // the name follows the note's own spelling hint (Db4 vs C#4)
        pitchName: pitchName(inspectorNote.pitch, inspectorNote.writtenAccidental),
        onset: inspectorNote.onsetTick,
        duration: inspectorNote.durationTicks,
        // notated shape when the duration is expressible without tuplets
        notated: durationShape(inspectorNote.durationTicks),
        spellings: spellingsFor(inspectorNote.pitch),
        otherStaff: (inspectorNote.staff === 1 ? 2 : 1) as 1 | 2,
      }
    : null;
  // onset input parsing + grid snap (rendered as the #onset-snap-hint)
  const onsetInputTicks = /^\d+$/.test(onsetInput) ? Number(onsetInput) : null;
  const onsetSnapped = onsetInputTicks === null ? null : snapOnsetToGrid(onsetInputTicks, gridTicks);

  const Container = embedded ? "section" : "main";
  return (
    <Container>
      <h1>Score</h1>
      {/* status/loading transitions are announced (aria-live polite) */}
      <p id="score-status" aria-live="polite" data-error={loadFailed ? "true" : undefined}>{status}</p>
      {loadFailed ? (
        <button
          id="retry-load"
          onClick={() => {
            setStatus("loading artefacts…");
            setAttempt((a) => a + 1);
          }}
        >
          Retry
        </button>
      ) : null}
      {stale ? (
        <section id="stale-banner" role="alert" aria-label="stale revision">
          <p>
            This score changed on the server (a newer revision was saved). Your local
            edits were kept but cannot be saved on top of it.
          </p>
          <button id="reload-revision" onClick={() => setEpoch((e) => e + 1)}>
            Reload latest revision
          </button>
        </section>
      ) : null}
      <section aria-label="transport">
        <button id="play-score" ref={playBtnRef} disabled={playing}>Play score</button>
        <button
          id="play-original"
          disabled={sourceAudio === "none"}
          onClick={async () => {
            controllerRef.current?.manualPlayback(); // user wins over the loop
            const audio = audioRef.current;
            if (!audio || !originalUrl.current) {
              setStatus("original audio not ready");
              return;
            }
            try {
              await audio.play();
            } catch {
              setStatus("original playback blocked by browser policy");
            }
          }}
        >
          Play original
        </button>
        {sourceAudio === "none" ? (
          <p id="original-audio-notice" role="note">
            no paired audio take — original playback is unavailable for this MIDI-only run
          </p>
        ) : null}
        {!midiSourced && audioTempo && <p role="note">{audioTempo}</p>}
        {tempoLine ? (
          <p id="tempo-mode" role="note">
            {tempoLine.ok ? (
              <>
                tempo: automatic — playback follows your take’s tempo changes <Info concept="tempoMap" />{" "}
                <button
                  id="tempo-toggle"
                  onClick={() => {
                    const next = tempoMode === "auto" ? "fixed" : "auto";
                    tempoModeRef.current = next;
                    setTempoMode(next);
                  }}
                >
                  {tempoMode === "auto" ? "play at fixed tempo" : "play with automatic tempo"}
                </button>
              </>
            ) : (
              <>
                tempo: fixed — {tempoLine.reason}; playback runs at one steady speed{" "}
                <Info concept="tempoMap" />
              </>
            )}
          </p>
        ) : null}
        <button id="back" onClick={onBack}>Back</button>
        <audio id="original-audio" ref={audioRef} preload="metadata" />
      </section>
      <section aria-label="downloads">
        {exportKinds.map((kind) => (
          <button
            key={kind}
            id={`download-${kind}`}
            aria-label={EXPORT_LABELS[kind]}
            onClick={() => doDownload(kind)}
            disabled={downloadBusy !== null}
          >
            {EXPORT_LABELS[kind]}
          </button>
        ))}
        {downloadError ? <p role="alert">download failed: {downloadError}</p> : null}
      </section>
      {allowMusicXmlImport ? <section aria-labelledby="import-score-heading">
        <h2 id="import-score-heading">Import MuseScore edits</h2>
        <p>Export your edited piano score from MuseScore as uncompressed MusicXML (.musicxml or .xml).
          Importing creates a new revision. The original recording stays attached, and imported notes
          have no automatic link to excerpts of that recording.</p>
        <p>Sheet Happens recreates the notation from the imported notes. MuseScore layout and markings
          are omitted. The importer supports one voice per staff and a fixed key and time signature.
          Ties and grace notes are unsupported.</p>
        <label htmlFor="import-score-file">Choose MusicXML</label>{" "}
        <input id="import-score-file" type="file" accept=".musicxml,.xml"
          disabled={!currentRevision || saveBusy || stale || dirtyCount > 0}
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void importScore(file);
          }}
        />
        {importStatus ? <p role="status">{importStatus}</p> : null}
      </section> : null}
      <section aria-label="provenance">
        <p id="provenance">
          {selectionMessage ??
            (sourceIds.length ? `source notes: ${sourceIds.join(", ")}` : "no active provenance")}
        </p>
      </section>
      {/* Canvas fallback (a11y deepening): the notation is an image
          to assistive tech — the canvases carry no semantics — so #score is
          exposed as a labelled image and the honest keyboard alternative is
          stated: selection needs a pointer, but every edit action, undo/redo,
          save, playback and export is keyboard operable (see a11y.spec). */}
      <div
        id="score"
        ref={scoreEl}
        role="img"
        aria-label="rendered score notation (image) — click a note to select it for editing"
      />
      <p id="score-canvas-note" aria-hidden="true">
        the score is a rendered image: click a note with the mouse to select it,
        then edit it in the note inspector below — all edit, undo/redo, save,
        playback and export actions work from the keyboard
      </p>
      <section aria-label="editing" id="editing">
        <p id="editing-revision">
          {currentRevision
            ? `Editing revision ${revisions.find((rev) => rev.id === currentRevision.id)?.name || currentRevision.id} (base ${currentRevision.baseVersion})`
            : "no revision loaded"}
          {dirtyCount > 0 ? ` · unsaved changes: ${dirtyCount}` : ""}
        </p>
        <button id="undo-edit" onClick={undoEdit} disabled={!undoable.undo || playing || saveBusy}>
          Undo
        </button>
        <button id="redo-edit" onClick={redoEdit} disabled={!undoable.redo || playing || saveBusy}>
          Redo
        </button>
        <button
          id="save-revision"
          onClick={() => void commitPending("manual")}
          disabled={dirtyCount === 0 || saveBusy || stale}
        >
          {saveBusy ? "Saving…" : "Save revision"}
        </button>
        <p id="autosave-note">edits autosave {AUTOSAVE_DELAY_MS / 1000}s after you stop</p>
        {saveStatus ? <p id="save-status" role="status">{saveStatus}</p> : null}
        {saveError ? <p role="alert">save failed: {saveError}</p> : null}
        {autosaveFailed ? (
          <section id="autosave-failed" role="alert" aria-label="autosave failed">
            <p>autosave failed: {autosaveFailed} — your edits are kept locally.</p>
            <button id="retry-autosave" onClick={() => void retryAutosave()}>
              Retry autosave
            </button>
          </section>
        ) : null}
        {editError ? <p role="alert" id="edit-error">edit rejected: {editError}</p> : null}
        {multiIds.length > 1 ? (
          <section id="multi-selection" aria-label="multi-selection">
            <p id="multi-count">
              {multiIds.length} notes selected (shift-click adds more; a plain click resets)
            </p>
            <button id="pitch-up-selected" onClick={() => applyMultiPitch(1)}>
              Pitch +1 selected
            </button>
            <button id="pitch-down-selected" onClick={() => applyMultiPitch(-1)}>
              Pitch −1 selected
            </button>
            <button id="delete-selected" onClick={applyMultiDelete}>
              Delete selected
            </button>
          </section>
        ) : null}
      </section>
      {inspectorNote && inspectorNoteFacts ? (
        <section aria-label="note inspector" id="inspector" data-mirror={mirrorVersion}>
            <p id="inspector-note">
              note {inspectorNote.id} · {inspectorNoteFacts.pitchName} · onset{" "}
              {inspectorNoteFacts.onset} ticks · duration {inspectorNoteFacts.duration} ticks
              {inspectorNoteFacts.notated
                ? ` (${inspectorNoteFacts.notated.type}${
                    inspectorNoteFacts.notated.dots
                      ? ` with ${inspectorNoteFacts.notated.dots} dots`
                      : ""
                  })`
                : ""}
              {inspectorNote.provenance === "manual" ? " · manual" : ""}
            </p>
            <button
              id="pitch-down"
              disabled={inspectorNote.pitch <= 0}
              onClick={() => applyOps([
                { type: "setPitch", noteId: inspectorNote.id, pitch: inspectorNote.pitch - 1 },
              ])}
            >
              Pitch −1
            </button>
            <button
              id="pitch-up"
              disabled={inspectorNote.pitch >= 127}
              onClick={() => applyOps([
                { type: "setPitch", noteId: inspectorNote.id, pitch: inspectorNote.pitch + 1 },
              ])}
            >
              Pitch +1
            </button>
            {/* Staff toggle: canonical-score-1 fixes the part as a two-staff
                grand staff (the schema's staff enum IS the layout — there is
                no single-staff representation, so no single-staff disable
                exists); the server still validates collisions on the
                destination staff. */}
            <button
              id="set-staff"
              onClick={() => applyOps([
                { type: "setStaff", noteId: inspectorNote.id, staff: inspectorNoteFacts!.otherStaff },
              ])}
            >
              Move to staff {inspectorNoteFacts!.otherStaff}
            </button>
            <label htmlFor="accidental-select">spelling (enharmonic respell)</label>
            <select
              id="accidental-select"
              value={inspectorNote.writtenAccidental ?? ""}
              onChange={(e) => {
                const raw = e.target.value;
                applyOps([
                  {
                    type: "setAccidental",
                    noteId: inspectorNote.id,
                    accidental: (raw === "" ? null : raw) as "sharp" | "flat" | "natural" | null,
                  },
                ]);
              }}
            >
              {inspectorNoteFacts!.spellings.map((s) => (
                <option key={s.value ?? "default"} value={s.value ?? ""}>
                  {s.label}
                </option>
              ))}
            </select>
            <label htmlFor="grid-select">onset grid</label>
            <select
              id="grid-select"
              value={gridTicks}
              onChange={(e) => setGridTicks(Number(e.target.value))}
            >
              {GRID_OPTIONS.map((g) => (
                <option key={g.ticks} value={g.ticks}>
                  {g.label} ({g.ticks} ticks)
                </option>
              ))}
            </select>
            <label htmlFor="onset-input">onset (ticks, snaps to the grid)</label>
            <input
              id="onset-input"
              type="number"
              min={0}
              value={onsetInput}
              onChange={(e) => setOnsetInput(e.target.value)}
              placeholder={String(inspectorNoteFacts.onset)}
            />
            {onsetSnapped !== null && onsetSnapped !== onsetInputTicks ? (
              <p id="onset-snap-hint">snaps to {onsetSnapped} ticks</p>
            ) : null}
            <button
              id="set-onset"
              onClick={() => {
                const ticks = onsetInputTicks;
                if (ticks === null) {
                  setEditError("onset must be a non-negative integer number of ticks");
                  return;
                }
                // onset edits snap to the visible grid
                const snapped = snapOnsetToGrid(ticks, gridTicks);
                applyOps([{ type: "setOnset", noteId: inspectorNote.id, onsetTick: snapped }]);
                setOnsetInput("");
              }}
            >
              Set onset
            </button>
            <label htmlFor="duration-shape">notated duration</label>
            <select
              id="duration-shape"
              value=""
              onChange={(e) => setDurationInput(e.target.value)}
            >
              <option value="">choose notated length…</option>
              {NOTATED_DURATIONS.map((d) => (
                <option key={d.ticks} value={d.ticks}>
                  {d.label} ({d.ticks} ticks)
                </option>
              ))}
            </select>
            <label htmlFor="duration-input">duration (ticks)</label>
            <input
              id="duration-input"
              type="number"
              min={1}
              value={durationInput}
              onChange={(e) => setDurationInput(e.target.value)}
              placeholder={String(inspectorNoteFacts.duration)}
            />
            <button
              id="set-duration"
              onClick={() => {
                const ticks = Number(durationInput);
                if (!Number.isInteger(ticks) || ticks < 1) {
                  setEditError("duration must be a positive integer number of ticks");
                  return;
                }
                if (!durationShape(ticks)) {
                  setEditError(`duration ${ticks} ticks is not representable without tuplets`);
                  return;
                }
                applyOps([{ type: "setDuration", noteId: inspectorNote.id, durationTicks: ticks }]);
                setDurationInput("");
              }}
            >
              Set duration
            </button>
            <button
              id="insert-note"
              onClick={() => {
                // insert a copy of the selected note right after it, in the
                // same measure/staff/voice (server validates fit + collisions)
                const measure = mirrorRef.current?.measures.find(
                  (m) => m.id === inspectorNote.measureId,
                );
                const start = measure?.startTick ?? 0;
                const length = measure?.durationTicks ?? 0;
                const onset = inspectorNote.onsetTick + inspectorNote.durationTicks;
                const fits =
                  onset >= start && onset + inspectorNote.durationTicks <= start + length;
                if (!fits) {
                  setEditError("no room after this note in its measure for an inserted copy");
                  return;
                }
                applyOps([
                  {
                    type: "insertNote",
                    noteId: newNoteId(),
                    measureId: inspectorNote.measureId,
                    staff: inspectorNote.staff,
                    voice: inspectorNote.voice,
                    onsetTick: onset,
                    durationTicks: inspectorNote.durationTicks,
                    pitch: inspectorNote.pitch,
                    accidental: inspectorNote.writtenAccidental ?? null,
                  },
                ]);
              }}
            >
              Insert copy after
            </button>
            <button
              id="delete-note"
              onClick={() => {
                applyOps([{ type: "deleteNotes", noteIds: [inspectorNote.id] }]);
                // the note is gone after the re-render: drop it from the
                // multi-selection set if it was a member
                if (multiRef.current.delete(inspectorNote.id)) {
                  setMultiIds([...multiRef.current.keys()]);
                }
              }}
            >
              Delete note
            </button>
        </section>
      ) : null}
      <section aria-label="revisions" id="revisions">
        <p id="revision-count">{revisions.length} revision{revisions.length === 1 ? "" : "s"} (newest first)</p>
        <p role="status">{renameStatus}</p>
        <ul id="revision-list">
          {revisions.map((rev) => (
            <li key={rev.id} data-revision-id={rev.id}>
              {rev.name || rev.id} · {rev.kind} · base {rev.baseVersion}
              <form className="revision-name-form" onSubmit={async (event) => {
                event.preventDefault();
                if (renaming) return;
                const name = String(new FormData(event.currentTarget).get("name") ?? "").trim();
                setRenaming(rev.id);
                setRenameStatus("");
                try {
                  const updated = await api.renameRevision(runId, rev.id, name);
                  setRevisions((rows) => rows.map((row) => row.id === updated.id ? updated : row));
                  setRenameStatus(updated.name ? `Revision named “${updated.name}”.` : "Revision name cleared.");
                } catch (error) {
                  setRenameStatus(error instanceof ApiProblem ? error.body.message : String(error));
                } finally {
                  setRenaming(null);
                }
              }}>
                <input key={rev.name ?? ""} name="name" defaultValue={rev.name ?? ""} maxLength={100}
                  placeholder="Revision name" aria-label={`Name for revision ${rev.baseVersion}`} />
                <button type="submit" disabled={renaming !== null}>
                  {renaming === rev.id ? "Saving…" : "Save name"}
                </button>
              </form>
            </li>
          ))}
        </ul>
      </section>
    </Container>
  );
}
