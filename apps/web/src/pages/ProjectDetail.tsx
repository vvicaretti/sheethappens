import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { ApiProblem, SheethappensApi, type Run, type RunSettings } from "../api/client";
import { isMidiFilename } from "./midi";
import { MicCapturePanel } from "./MicCapturePanel";
import { MidiCapturePanel } from "./MidiCapturePanel";
import { Info } from "./Info";
import { STAGE_EXPLANATIONS } from "./explain";
import { latestRunFor, recordRun } from "./runCache";
import { useRunStage } from "./runStage";
import { parseRunSettings } from "./runSettings";

const api = new SheethappensApi();

export function ProjectDetail() {
  const params = useParams<{ pid: string }>();
  const navigate = useNavigate();
  const pid = params.pid ?? null;

  const [runId, setRunId] = useState<string | null>(null);
  // runs timeline (project view): every run of this project, newest first
  const [runs, setRuns] = useState<Run[]>([]);
  const [settingsUsed, setSettingsUsed] = useState<RunSettings | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [pairFile, setPairFile] = useState<File | null>(null);
  const [mode, setMode] = useState<RunSettings["mode"]>("composition");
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
    const parsed = parseRunSettings(mode, bpm, grid);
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
        <p style={{ fontSize: "var(--text-sm)", color: "var(--muted-fg)", margin: "0 0 var(--space-2)" }}>
          A run is one transcription attempt <Info concept="run" /> — a succeeded one becomes a
          sheet.
        </p>
        {runs.length === 0 ? (
          <p id="no-runs" style={{ color: "var(--faint-fg)", fontSize: "var(--text-sm)" }}>
            no runs yet — stage a take below and press Submit
          </p>
        ) : (
          <ul className="run-timeline">
            {runs.map((r) => (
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
                {r.status === "succeeded" ? (
                  <a
                    href={`/api/v1/assets/${r.midiAssetId ?? r.assetId}/content`}
                    className="meta-link"
                    download
                  >
                    original file
                  </a>
                ) : null}
                <p className="run-stage-explain">{STAGE_EXPLANATIONS[r.stage] ?? STAGE_EXPLANATIONS.done}</p>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section aria-label="upload">
        <h2>Stage a take</h2>
        <input
          ref={fileInput}
          id="audio-input"
          type="file"
          aria-label="primary audio or MIDI take file"
          accept="audio/*,.wav,.flac,.mp3,.m4a,.ogg,.mid,.midi"
          onChange={(e) => {
            const picked = e.target.files?.[0] ?? null;
            setFile(picked);
            // a MIDI take IS a performance run: the
            // mode follows the file so the Submit never posts a composition
            // run that would ignore the MIDI asset server-side
            if (picked && isMidiFilename(picked.name) && mode === "composition") {
              setMode("performance");
            }
          }}
        />
        <button id="start-run" onClick={() => fileInput.current?.click()} disabled={submissionLocked}>
          Choose audio or MIDI take
        </button>
        {file ? (
          <p id="file-selected" role="status" data-name={file.name} data-kind={fileIsMidi ? "midi" : "original"}>
            selected: {file.name} ({fileIsMidi ? "MIDI take" : "audio take"}) — press Submit to upload and transcribe
          </p>
        ) : null}
        {mode === "performance" ? (
          <section aria-label="paired audio take">
            <input
              ref={pairInput}
              id="audio-pair-input"
              type="file"
              aria-label="paired audio take file"
              accept="audio/*,.wav,.flac,.mp3,.m4a,.ogg"
              onChange={(e) => setPairFile(e.target.files?.[0] ?? null)}
            />
            <button id="choose-pair" onClick={() => pairInput.current?.click()} disabled={submissionLocked}>
              Choose paired audio (optional)
            </button>
            {pairFile ? (
              <p id="pair-selected" role="status" data-name={pairFile.name}>
                paired audio take: {pairFile.name}
              </p>
            ) : null}
            <p id="pairing-state">
              {fileIsMidi
                ? `performance run: ${file.name} is the MIDI note source${pairFile ? `, paired with audio take ${pairFile.name}` : " (no paired audio take)"}`
                : "performance run: stage a .mid/.midi take as the primary file"}
            </p>
          </section>
        ) : null}
        {uploadPct !== null ? (
          <p id="upload-progress" data-file={uploadingName ?? undefined}>
            uploading {uploadingName ?? ""}… {uploadPct} bytes
          </p>
        ) : null}
      </section>
      <section aria-label="live MIDI capture">
        <h2>Live MIDI capture</h2>
        <MidiCapturePanel
          onTakeStaged={(captured) => {
            // a fresh capture take IS the primary MIDI take and invalidates
            // any previously staged pair (same binding rule as a picked file)
            setPairFile(null);
            setFile(captured);
            setMode("performance");
          }}
        />
      </section>
      <section aria-label="microphone capture">
        <h2>Microphone capture</h2>
        <MicCapturePanel
          onTakeStaged={(captured) => {
            if (file && isMidiFilename(file.name)) {
              setPairFile(captured);
            } else {
              // a fresh capture take IS the primary audio take and invalidates
              // any previously staged pair (same rule as a picked file)
              setPairFile(null);
              setFile(captured);
              setMode("composition");
            }
          }}
        />
      </section>
      <section aria-label="run settings">
        <h2>Run settings</h2>
        <label htmlFor="mode-select">Mode</label>
        <Info concept="mode" />
        <select
          id="mode-select"
          value={mode}
          onChange={(e) => {
            const next = e.target.value as RunSettings["mode"];
            if (next === "performance" && file && !isMidiFilename(file.name)) {
              // a staged audio take can only be the paired take in performance
              // mode — move it instead of silently submitting it as note source
              setPairFile(file);
              setFile(null);
            }
            if (next === "composition") setPairFile(null); // composition has no pairing
            setMode(next);
          }}
        >
          <option value="composition">composition</option>
          <option value="performance">performance</option>
        </select>
        <label htmlFor="bpm-input">Audio tempo (BPM, optional)</label>
        <input id="bpm-input" value={bpm} placeholder="Auto-detect" inputMode="decimal" onChange={(e) => setBpm(e.target.value)} />
        <Info concept="bpm" />
        <label htmlFor="grid-input">Grid subdivision</label>
        <input id="grid-input" value={grid} placeholder="auto" onChange={(e) => setGrid(e.target.value)} />
        <Info concept="grid" />
        <button id="submit-run" onClick={() => void submit()} disabled={!file || submissionLocked || submitting}>
          Submit
        </button>
      </section>
      <section aria-label="progress">
        {/* stage transitions announced politely; terminal failure speaks via
            the #run-error role=alert below */}
        {stage ? (
          <p id="run-stage" aria-live="polite" data-status={stage.status}>
            stage: {stage.stage} ({stage.status}) · attempt {stage.attempts}
            {STAGE_EXPLANATIONS[stage.stage] ? ` — ${STAGE_EXPLANATIONS[stage.stage]}` : ""}
          </p>
        ) : (
          <p id="run-stage" data-status="none">no run yet</p>
        )}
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
