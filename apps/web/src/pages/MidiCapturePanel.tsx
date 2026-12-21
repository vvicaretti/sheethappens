import { useCallback, useEffect, useRef, useState } from "react";
import {
  CAPTURE_MAX_MS,
  MidiTakeRecorder,
  attachRecorder,
  listMidiInputs,
  loadPreferredInputId,
  requestMidiAccess,
  savePreferredInputId,
  takeFile,
  webMidiSupported,
  webMidiUnavailableNotice,
  type MidiTake,
} from "./midiCapture";

const ELAPSED_TICK_MS = 250;

function formatElapsed(ms: number): string {
  const total = Math.floor(ms / 1000);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

export function MidiCapturePanel({ onTakeStaged }: { onTakeStaged: (file: File) => void }) {
  // Feature detection is render-time and stable for the page's lifetime.
  const [supported] = useState(webMidiSupported);
  const [access, setAccess] = useState<MIDIAccess | null>(null);
  const [inputs, setInputs] = useState<MIDIInput[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [recording, setRecording] = useState(false);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);
  const [take, setTake] = useState<MidiTake | null>(null);
  const [error, setError] = useState<string | null>(null);
  const recorderRef = useRef<MidiTakeRecorder | null>(null);
  const detachRef = useRef<(() => void) | null>(null);

  const stopRecording = useCallback(() => {
    detachRef.current?.();
    detachRef.current = null;
    const recorder = recorderRef.current;
    recorderRef.current = null;
    if (recorder) setTake(recorder.stop());
    setRecording(false);
    setElapsedMs(null);
  }, []);
  // the auto-stop interval below must always call the latest closure
  const stopRef = useRef(stopRecording);
  useEffect(() => {
    stopRef.current = stopRecording;
  }, [stopRecording]);

  // elapsed readout + automatic stop at the capture length cap
  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => {
      const recorder = recorderRef.current;
      if (!recorder) return;
      setElapsedMs(recorder.elapsedMs());
      if (recorder.overCap()) stopRef.current();
    }, ELAPSED_TICK_MS);
    return () => window.clearInterval(timer);
  }, [recording]);

  const enable = async () => {
    setError(null);
    try {
      const requested = await requestMidiAccess();
      const list = listMidiInputs(requested);
      setAccess(requested);
      setInputs(list);
      // restore the last device choice; fall back to the first input
      const saved = loadPreferredInputId(localStorage);
      setSelectedId(list.find((input) => input.id === saved)?.id ?? list[0]?.id ?? "");
      // hot-plug: refresh the picker when ports connect/disconnect
      requested.onstatechange = () => setInputs(listMidiInputs(requested));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const startRecording = async () => {
    if (!access || recording) return;
    const input = inputs.find((candidate) => candidate.id === selectedId);
    if (!input) {
      setError("selected MIDI input is not connected");
      return;
    }
    setError(null);
    setTake(null);
    try {
      await input.open(); // best-effort: an implicit open also happens on listen
    } catch {
      // keep recording anyway — the port may open implicitly
    }
    const recorder = new MidiTakeRecorder();
    recorderRef.current = recorder;
    recorder.start();
    detachRef.current = attachRecorder(recorder, input);
    setRecording(true);
    setElapsedMs(0);
  };

  const stageTake = () => {
    const current = take;
    if (!current) return;
    onTakeStaged(takeFile(current));
  };

  if (!supported) {
    // navigator.userAgentData is Chromium-only and not yet in the TS DOM lib;
    // the helper falls back to the classic userAgent string everywhere else.
    const ua = navigator as Navigator & { userAgentData?: { brands: Array<{ brand: string; version: string }> } };
    return (
      <p id="midi-capture-unavailable" role="status">
        {webMidiUnavailableNotice({ brands: ua.userAgentData?.brands, userAgent: navigator.userAgent })}
      </p>
    );
  }

  const noteCount = take?.events.reduce((count, event) => count + (event.kind === "note-on" ? 1 : 0), 0) ?? 0;

  return (
    <div id="midi-capture-panel">
      {access === null ? (
        <>
          <button id="midi-enable" onClick={() => void enable()}>
            Enable MIDI capture
          </button>
          <p id="midi-capture-hint">connects to the piano's USB-MIDI port through the browser</p>
        </>
      ) : (
        <>
          <label htmlFor="midi-device-select">MIDI input</label>
          <select
            id="midi-device-select"
            value={selectedId}
            onChange={(e) => {
              setSelectedId(e.target.value);
              savePreferredInputId(localStorage, e.target.value);
            }}
          >
            {inputs.map((input) => (
              <option key={input.id} value={input.id}>
                {input.name}
              </option>
            ))}
          </select>
          {recording ? (
            <button id="midi-record-stop" onClick={() => stopRef.current()}>
              Stop capture
            </button>
          ) : (
            <button id="midi-record-start" onClick={() => void startRecording()}>
              Start capture
            </button>
          )}
          <span id="midi-elapsed" aria-live="polite" data-recording={recording ? "true" : "false"}>
            {recording ? `recording ${formatElapsed(elapsedMs ?? 0)} / 15:00` : "not recording"}
          </span>
          {take ? (
            <p
              id="midi-take-summary"
              role="status" // the captured take is announced (its summary text)
              data-truncated={take.truncated ? "true" : "false"}
            >
              take captured: {noteCount} notes · {formatElapsed(take.durationMs)}
              {take.truncated ? " (truncated at the 15:00 cap)" : ""}
            </p>
          ) : null}
          <button id="midi-stage-take" onClick={stageTake} disabled={!take || recording}>
            Submit take
          </button>
          <p id="midi-stage-hint">
            stages the take as take.mid below — press Submit to upload and transcribe. Pedal
            (sustain/sostenuto/soft) is recorded in the take but the current score pipeline does
            not render it yet.
          </p>
        </>
      )}
      {error ? <p id="midi-capture-error" role="alert">{error}</p> : null}
    </div>
  );
}
