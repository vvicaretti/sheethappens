import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { ApiProblem, type Run, type RunSettings } from "../api/client";
import { runtime as api } from "../runtime";
import { isMidiFilename } from "./midi";
import { MicCapturePanel } from "./MicCapturePanel";
import { MidiCapturePanel } from "./MidiCapturePanel";
import { WarningSummary } from "./WarningSummary";
import { Info } from "./Info";
import { STAGE_EXPLANATIONS } from "./explain";
import { latestRunFor, recordRun } from "./runCache";
import { useRunStage } from "./runStage";
import { parseRunSettings } from "./runSettings";

const INPUT_CHOICES = [
  { key: "audio", title: "Audio file", detail: "Choose an existing recording (WAV, MP3, WebM, and more)." },
  { key: "mic", title: "Microphone", detail: "Record a piano performance in the browser." },
  { key: "midi", title: "MIDI file", detail: "Use recorded note and timing data from a .mid/.midi file." },
  { key: "keyboard", title: "MIDI keyboard", detail: "Capture notes from a connected instrument." },
] as const;
type InputChoice = (typeof INPUT_CHOICES)[number]["key"];

export function ProjectDetail() {
  const params = useParams<{ pid: string }>();
  const navigate = useNavigate();
  const pid = params.pid ?? null;

  const [runId, setRunId] = useState<string | null>(null);
  // runs timeline (project view): every run of this project, newest first
  const [runs, setRuns] = useState<Run[]>([]);
  const [settingsUsed, setSettingsUsed] = useState<RunSettings | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [selectedInput, setSelectedInput] = useState<InputChoice | null>(null);
  const [pairFile, setPairFile] = useState<File | null>(null);
  const [bpm, setBpm] = useState("");
  const [grid, setGrid] = useState("");
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [uploadingName, setUploadingName] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const pairInput = useRef<HTMLInputElement>(null);

  // The primary take is MIDI exactly when its name carries the server-side
  // extension allowlist (routers/assets.py): .mid/.midi → midi asset.
  const fileIsMidi = file !== null && isMidiFilename(file.name);
  const mode = (file ? fileIsMidi : selectedInput === "midi" || selectedInput === "keyboard")
    ? "performance"
    : "composition";
  // URL-only restore: re-attach to the latest run this browser observed so a
  // reload or shared /projects/:pid link resumes progress/state.
  useEffect(() => {
    if (!pid || runId) return;
    const cached = latestRunFor(localStorage, pid);
    if (cached) {
      setRunId(cached.runId);
      if (cached.settings) setSettingsUsed(cached.settings);
    }
  }, [pid, runId]);

  const { stage, error: stageError } = useRunStage(runId ?? "");

  const progressMode = submitting ? mode : settingsUsed?.mode ?? mode;
  const progressStages = [
    { label: "Upload take", stages: [] },
    { label: "Wait for worker", stages: ["queued"] },
    { label: progressMode === "performance" ? "Read MIDI notes" : "Detect notes in audio",
      stages: ["probe", "normalise", "detect", "midi_import"] },
    { label: "Build score", stages: ["build_score"] },
    { label: "Save score", stages: ["publish", "done"] },
  ];
  const completedStages = submitting ? 0 : stage?.terminal === "succeeded"
    ? progressStages.length
    : Math.max(1, progressStages.findIndex((step) => step.stages.includes(stage?.stage ?? "queued")));

  const [warningReport, setWarningReport] = useState<{ runId: string; warnings: string[] } | null>(null);

  useEffect(() => {
    if (!runId || stage?.terminal !== "succeeded") return;
    let disposed = false;
    api.runArtefact(runId, "manifest").then((bytes) => {
      const manifest = JSON.parse(new TextDecoder().decode(bytes));
      const warnings = Array.isArray(manifest.warnings)
        ? manifest.warnings.filter((entry: unknown): entry is string => typeof entry === "string")
        : [];
      if (!disposed) setWarningReport({ runId, warnings });
    }).catch(() => {
      // The completed score remains available if its warning report cannot load.
    });
    return () => { disposed = true; };
  }, [runId, stage?.terminal]);

  // runs timeline refreshes when a new run is created and again when its
  // stage changes (status included), so the list never goes stale mid-run
  useEffect(() => {
    if (!pid) return;
    let disposed = false;
    api
      .listRuns(pid)
      .then((rs) => {
        if (!disposed) setRuns(rs);
      })
      .catch(() => {
        /* the timeline is supplementary — the submission flow must not fail
           because of it */
      });
    return () => {
      disposed = true;
    };
  }, [pid, runId, stage]);
  // retry on the run page replays the failed run (idempotency-key hit); here a
  // failed/cancelled latest run re-opens submission instead — succeeded runs
  // keep the workspace read-only
  const resubmitAllowed = stage?.terminal === "failed" || stage?.terminal === "cancelled";
  const submissionLocked = !!runId && !resubmitAllowed;

  // keep the library's latest-run status cache warm while the run is live
  useEffect(() => {
    if (!pid || !runId || !stage) return;
    recordRun(localStorage, pid, { runId, status: stage.status, settings: settingsUsed ?? undefined });
  }, [pid, runId, stage, settingsUsed]);

  const submit = async () => {
    // blocked only while a live/succeeded run owns the workspace; a failed or
    // cancelled run frees the page for a NEW submission (fresh upload → new
    // asset id → new dedupe key, so it is a genuinely new run, not a replay)
    if (!pid || !file || submitting || (!!runId && !resubmitAllowed)) return;
    setError(null);
    const parsed = parseRunSettings(mode, mode === "composition" ? bpm : "", grid);
    if (!parsed.ok) {
      setError(parsed.error);
      return;
    }
    // client mirror of the run-binding rule (routers/runs.py): performance
    // transcribes the latest `midi` asset, so an audio file staged as the
    // primary take cannot be the note source — the paired picker is where
    // audio takes belong in performance mode
    if (parsed.settings.mode === "performance" && !isMidiFilename(file.name)) {
      setError("performance mode transcribes a MIDI take — stage a .mid/.midi file as the primary take (an audio take belongs in the paired picker)");
      return;
    }
    setSubmitting(true);
    setUploadPct(0);
    try {
      // upload and run creation only happen here — never on file selection;
      // the paired audio take (if any) uploads after the primary take so the
      // run binds both through the single idempotency key
      const expectedKind = isMidiFilename(file.name) ? "midi" : "original";
      setUploadingName(file.name);
      const primary = await api.uploadAsset(pid, file, (sent) => setUploadPct(sent));
      if (primary.kind !== expectedKind) {
        throw new Error(`server classified ${file.name} as ${primary.kind}, expected ${expectedKind}`);
      }
      if (pairFile) {
        setUploadingName(pairFile.name);
        await api.uploadAsset(pid, pairFile, (sent) => setUploadPct(sent));
      }
      const created = await api.createRun(pid, parsed.settings);
      setSettingsUsed(parsed.settings);
      recordRun(localStorage, pid, { runId: created.id, status: "queued", settings: parsed.settings });
      setRunId(created.id);
    } catch (e) {
      setError(e instanceof ApiProblem ? e.body.message : String(e));
    } finally {
      setUploadPct(null);
      setUploadingName(null);
      setSubmitting(false);
    }
  };

  if (!pid) return <Navigate to="/" replace />;

  return (
    <main>
      <nav className="breadcrumb" aria-label="breadcrumb">
        <Link to="/">Home</Link> <span>›</span> <span className="crumb-here">Project {pid}</span>
      </nav>
      <h1>Project {pid}</h1>
      <section aria-label="runs and sheets">
        <h2>Runs &amp; sheets</h2>
        {runs.length === 0 ? (
          <p id="no-runs" style={{ color: "var(--faint-fg)", fontSize: "var(--text-sm)" }}>
            no runs yet — stage a take below and press Submit
          </p>
        ) : (
          <ul className="run-timeline">
            {runs.map((r) => {
              const assetId = r.midiAssetId ?? r.assetId;
              return (
                <li key={r.id}>
                  {r.status === "succeeded" ? (
                    <Link to={`/sheets/${r.id}`}>
                      <strong>{r.id}</strong>
                    </Link>
                  ) : (
                    <strong>{r.id}</strong>
                  )}
                  <span data-run-status={r.status}>
                    {r.status} · stage: {r.stage}
                  </span>
                  {r.engine.name ? (
                    <span className="badge">
                      {r.engine.name}
                      {r.engine.version ? ` ${r.engine.version}` : ""}
                    </span>
                  ) : null}
                  {r.status === "succeeded" && assetId ? (
                    <a
                      href={api.assetContentUrl(assetId)}
                      className="meta-link"
                      download
                    >
                      original file
                    </a>
                  ) : null}
                  <p className="run-stage-explain">{STAGE_EXPLANATIONS[r.stage] ?? STAGE_EXPLANATIONS.done}</p>
                </li>
              );
            })}
          </ul>
        )}
      </section>
      <section aria-label="choose performance input">
        <h2>Start transcribing</h2>
        <div className="project-input-grid">
          {INPUT_CHOICES.map((choice) => (
            <button key={choice.key} id={`input-${choice.key}`} type="button" className="project-input-card" aria-pressed={selectedInput === choice.key}
              onClick={() => {
                if (choice.key === selectedInput) return;
                setSelectedInput(choice.key);
                setFile(null);
                setPairFile(null);
              }}>
              <span className="card-selected">✓ selected</span>
              <strong>{choice.title}</strong>
              <span>{choice.detail}</span>
            </button>
          ))}
        </div>
      </section>
      {selectedInput === "audio" || selectedInput === "midi" ? <section aria-label="upload">
        <h2>{selectedInput === "midi" ? "Choose a MIDI file" : "Choose an audio file"}</h2>
        <input
          ref={fileInput}
          id="audio-input"
          type="file"
          aria-label="primary audio or MIDI take file"
          accept={selectedInput === "midi" ? ".mid,.midi" : "audio/*,.wav,.flac,.mp3,.m4a,.ogg,.webm,.mp4,.aac"}
          onChange={(e) => {
            setFile(e.target.files?.[0] ?? null);
            setPairFile(null);
          }}
        />
        <button id="start-run" onClick={() => fileInput.current?.click()} disabled={submissionLocked}>
          Choose {selectedInput === "midi" ? "MIDI" : "audio"} file
        </button>
      </section> : null}
      {selectedInput === "keyboard" ? <section aria-label="live MIDI capture">
        <h2>Live MIDI capture</h2>
        <MidiCapturePanel
          onTakeStaged={(captured) => {
            setSelectedInput("keyboard");
            // a fresh capture take IS the primary MIDI take and invalidates
            // any previously staged pair (same binding rule as a picked file)
            setPairFile(null);
            setFile(captured);
          }}
        />
      </section> : null}
      {selectedInput === "mic" ? <section aria-label="microphone capture">
        <h2>Microphone capture</h2>
        <MicCapturePanel
          onTakeStaged={(captured) => {
            setPairFile(null);
            setFile(captured);
          }}
        />
      </section> : null}
        {selectedInput && mode === "performance" ? (
          <section aria-label="paired audio take">
            <input
              ref={pairInput}
              id="audio-pair-input"
              type="file"
              aria-label="paired audio take file"
              accept="audio/*,.wav,.flac,.mp3,.m4a,.ogg,.webm,.mp4,.aac"
              onChange={(e) => setPairFile(e.target.files?.[0] ?? null)}
            />
            <button id="choose-pair" onClick={() => pairInput.current?.click()} disabled={submissionLocked}>
              Choose paired audio (optional)
            </button>
            {selectedInput === "midi" ? (
              <div aria-label="record paired audio">
                <h3>Or record paired audio</h3>
                <MicCapturePanel onTakeStaged={(captured) => setPairFile(captured)} />
              </div>
            ) : null}
            <p id="pairing-state">
              {fileIsMidi
                ? `performance run: ${file.name} is the MIDI note source${pairFile ? `, paired with audio take ${pairFile.name}` : " (no paired audio take)"}`
                : "performance run: stage a .mid/.midi take as the primary file"}
            </p>
          </section>
        ) : null}
      <div role="status">
        {file && selectedInput !== "mic" ? (
          <p className="take-confirmation" id="file-selected" data-name={file.name} data-kind={fileIsMidi ? "midi" : "original"}>
            <strong>✓ Take ready:</strong> {file.name}. Press <strong>Submit</strong> under Run settings
            to start transcription.
          </p>
        ) : null}
        {pairFile ? (
          <p className="take-confirmation" id="pair-selected" data-name={pairFile.name}>
            <strong>✓ Paired audio ready:</strong> {pairFile.name}.
          </p>
        ) : null}
      </div>
      {uploadPct !== null ? (
        <p id="upload-progress" data-file={uploadingName ?? undefined}>
          uploading {uploadingName ?? ""}… {uploadPct} bytes
        </p>
      ) : null}
      {selectedInput ? <section aria-label="run settings">
        <h2>Run settings</h2>
        <div className="run-settings-panel">
          <div>
            <strong>Mode</strong>
            <p>{mode === "composition"
              ? "Composition detects notes in a microphone recording or audio file and turns them into a score."
              : "Performance uses the notes and timing already recorded in a MIDI file or captured from a MIDI keyboard. Optional paired audio is for listening during review."}</p>
          </div>
          {mode === "composition" ? (
            <div className="run-setting-field">
              <div><label htmlFor="bpm-input">Audio tempo (BPM, optional)</label> <Info concept="bpm" /></div>
              <input id="bpm-input" value={bpm} placeholder="Auto" inputMode="decimal" onChange={(e) => setBpm(e.target.value)} />
            </div>
          ) : null}
          <div className="run-setting-field">
            <div><label htmlFor="grid-input">Grid subdivision</label> <Info concept="grid" /></div>
            <input id="grid-input" value={grid} placeholder="Auto" inputMode="numeric" onChange={(e) => setGrid(e.target.value)} />
          </div>
          <button id="submit-run" onClick={() => void submit()} disabled={!file || submissionLocked || submitting}>
            Submit
          </button>
        </div>
      </section> : null}
      <section aria-label="progress">
        {submitting || runId ? (
          <div
            className="run-progress"
            id="run-stage"
            aria-live="polite"
            data-status={stage?.status ?? (submitting ? "uploading" : "loading")}
          >
            <h2>Transcription progress</h2>
            <progress aria-label="Completed transcription stages" value={completedStages} max={progressStages.length} />
            <ol>
              {progressStages.map(({ label }, index) => (
                <li key={label} data-completed={index < completedStages}
                  aria-current={index === completedStages && !stage?.terminal ? "step" : undefined}>
                  {index < completedStages ? "✓ " : ""}{label}
                  <span className="run-step-status">{index < completedStages ? "Completed" :
                    index > completedStages ? "Pending" : submitting ? "In progress" :
                      stage?.terminal ?? "In progress"}</span>
                </li>
              ))}
            </ol>
          </div>
        ) : null}
        {stage?.terminal === "succeeded" && warningReport?.runId === runId && warningReport.warnings.length > 0 ? (
          <WarningSummary warnings={warningReport.warnings} />
        ) : null}
        {stage?.terminal === "succeeded" ? (
          <button id="open-score" onClick={() => runId && navigate(`/runs/${runId}`)}>
            Open score
          </button>
        ) : null}
        {stage?.terminal === "failed" ? (
          <>
            <p id="run-error" role="alert">
              run failed: {stage.stage}
              {stage.errorCode ? ` (${stage.errorCode})` : ""}
            </p>
            <button id="open-run" onClick={() => runId && navigate(`/runs/${runId}`)}>
              Open run
            </button>
          </>
        ) : null}
        {stageError ? <p role="alert">{stageError}</p> : null}
        {error ? <p role="alert">{error}</p> : null}
      </section>
    </main>
  );
}
