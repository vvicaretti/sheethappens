import { useCallback, useEffect, useRef, useState } from "react";
import {
  MIC_CAPTURE_MAX_MS,
  MicTakeRecorder,
  micErrorMessage,
  micSupported,
  nextPermissionState,
  pickRecorderMime,
  requestMicrophone,
  stopStream,
  type MicPermissionState,
  type MicTake,
} from "./micCapture";

const ELAPSED_TICK_MS = 250;
/** MediaRecorder timeslice: chunks land every second (bounded memory). */
const CHUNK_TIMESLICE_MS = 1000;

function formatElapsed(ms: number): string {
  const total = Math.floor(ms / 1000);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

export function MicCapturePanel({ onTakeStaged }: { onTakeStaged: (file: File) => void }) {
  // Feature detection is render-time and stable for the page's lifetime.
  const [supported] = useState(micSupported);
  const [permission, setPermission] = useState<MicPermissionState>("idle");
  const [recording, setRecording] = useState(false);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);
  const [take, setTake] = useState<MicTake | null>(null);
  const [staged, setStaged] = useState(false);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const takeRef = useRef<MicTakeRecorder | null>(null);

  // Keep the finished recording available for an in-browser quality check.
  // Revoke its object URL when a new take replaces it or this panel unmounts.
  useEffect(() => {
    if (!take) {
      setPreviewUrl(null);
      return;
    }
    const url = URL.createObjectURL(take.blob);
    setPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [take]);

  // stop/unmount teardown: end the recorder, stop every stream track (the
  // OS keeps the mic hot otherwise), then assemble the take
  const finishTake = useCallback(() => {
    const core = takeRef.current;
    takeRef.current = null;
    stopStream(streamRef.current);
    streamRef.current = null;
    if (core) setTake(core.stop());
    setRecording(false);
    setElapsedMs(null);
  }, []);
  // the recorder's onstop and the auto-stop interval must always call the latest closure
  const finishRef = useRef(finishTake);
  useEffect(() => {
    finishRef.current = finishTake;
  }, [finishTake]);

  // elapsed readout + automatic stop at the capture length cap
  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => {
      const core = takeRef.current;
      if (!core) return;
      setElapsedMs(core.elapsedMs());
      if (core.overCap()) finishRef.current();
    }, ELAPSED_TICK_MS);
    return () => window.clearInterval(timer);
  }, [recording]);

  // unmount: hard teardown — a live recorder fires its final chunk but the
  // take is lost with the component; the stream must never outlive the page
  useEffect(
    () => () => {
      const recorder = recorderRef.current;
      if (recorder && recorder.state !== "inactive") recorder.stop();
      stopStream(streamRef.current);
    },
    [],
  );

  const enable = async () => {
    setError(null);
    setPermission((current) => nextPermissionState(current, "enable"));
    try {
      const stream = await requestMicrophone();
      // the granted stream is held live until the first stop — starting a
      // recording after a stop re-requests (the browser remembers the grant)
      streamRef.current = stream;
      setPermission((current) => nextPermissionState(current, "granted"));
    } catch (e) {
      setPermission((current) => nextPermissionState(current, "denied"));
      setError(micErrorMessage(e));
    }
  };

  const startRecording = async () => {
    if (permission !== "granted" || recording) return;
    setError(null);
    setTake(null);
    setStaged(false);
    let stream = streamRef.current;
    if (!stream) {
      try {
        stream = await requestMicrophone(); // granted permission: no prompt
      } catch (e) {
        setPermission("denied");
        setError(micErrorMessage(e));
        return;
      }
    }
    const mimeType = pickRecorderMime((mime) => MediaRecorder.isTypeSupported(mime));
    const core = new MicTakeRecorder(undefined, mimeType);
    const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) core.handleChunk(event.data);
    };
    recorder.onstop = () => finishRef.current();
    core.start();
    recorderRef.current = recorder;
    takeRef.current = core;
    streamRef.current = stream;
    setRecording(true);
    setElapsedMs(0);
    recorder.start(CHUNK_TIMESLICE_MS);
  };

  // recorder.stop flushes the final chunk → onstop → finishTake (teardown +
  // take assembly); a recorder already gone (cap auto-stop raced) finishes directly
  const stopRecording = useCallback(() => {
    const recorder = recorderRef.current;
    recorderRef.current = null;
    if (recorder && recorder.state !== "inactive") recorder.stop();
    else finishTake();
  }, [finishTake]);
  const stopRef = useRef(stopRecording);
  useEffect(() => {
    stopRef.current = stopRecording;
  }, [stopRecording]);

  const stageTake = () => {
    const current = take;
    if (!current) return;
    onTakeStaged(
      new File([current.blob], current.filename, {
        type: current.blob.type || "application/octet-stream",
      }),
    );
    setStaged(true);
  };

  if (!supported) {
    return (
      <p id="mic-capture-unavailable" role="note">
        Microphone capture needs getUserMedia + MediaRecorder (Chrome, Edge, Firefox or Safari;
        served over https:// or localhost). Use the file picker above instead — it uploads the same
        take.
      </p>
    );
  }

  return (
    <div id="mic-capture-panel">
      {permission !== "granted" ? (
        <>
          <button id="mic-enable" onClick={() => void enable()}>
            Enable microphone capture
          </button>
          <p id="mic-capture-hint">
            {permission === "denied"
              ? "microphone permission is denied — allow it in the browser's site settings, then enable again"
              : "asks the browser for microphone permission, then records from it"}
          </p>
        </>
      ) : (
        <>
          {recording ? (
            <button id="mic-record-stop" onClick={() => stopRef.current()}>
              Stop capture
            </button>
          ) : (
            <button id="mic-record-start" onClick={() => void startRecording()}>
              Start capture
            </button>
          )}
          <span id="mic-elapsed" aria-live="polite" data-recording={recording ? "true" : "false"}>
            {recording ? `recording ${formatElapsed(elapsedMs ?? 0)} / 15:00` : "not recording"}
          </span>
          {take ? (
            <>
              <p
                id="mic-take-summary"
                role="status" // the captured take is announced (its summary text)
                data-name={take.filename}
                data-truncated={take.truncated ? "true" : "false"}
              >
                take captured: {take.filename} · {formatElapsed(take.durationMs)}
                {take.truncated ? " (truncated at the 15:00 cap)" : ""}
              </p>
              {previewUrl ? (
                <div id="mic-take-preview">
                  <span id="mic-preview-label">Listen to the recording</span>
                  <audio id="mic-preview-audio" controls preload="metadata" src={previewUrl} aria-labelledby="mic-preview-label" />
                  <a href={previewUrl} download={take.filename}>Download recording</a>
                </div>
              ) : null}
            </>
          ) : null}
          <button id="mic-stage-take" onClick={stageTake} disabled={!take || recording || staged} data-staged={staged}>
            {staged ? "✓ Take ready" : "Submit take"}
          </button>
          <p id="mic-stage-hint" role="status">
            {staged ? "Press Submit below to upload and transcribe. " : "Submit take to use this recording. "}
            The take records
            unprocessed: echo cancellation, noise suppression and auto gain stay off so the piano is
            transcribed as played.
          </p>
        </>
      )}
      {error ? <p id="mic-capture-error" role="alert">{error}</p> : null}
    </div>
  );
}
