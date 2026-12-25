import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiProblem, SheethappensApi, type RunSettings } from "../api/client";
import { isMidiFilename } from "./midi";
import { MicCapturePanel } from "./MicCapturePanel";
import { MidiCapturePanel } from "./MidiCapturePanel";
import { recordRun } from "./runCache";
import { parseRunSettings } from "./runSettings";
import { Info } from "./Info";

const api = new SheethappensApi();

type WizardInput = "midi-file" | "midi-live" | "audio" | "mic";

const STEP_LABELS = ["Input", "Settings", "Review"] as const;

const INPUT_META: Record<WizardInput, { title: string; blurb: string }> = {
  "midi-file": { title: "MIDI file", blurb: "Work from recorded note and timing data (.mid/.midi)." },
  "midi-live": { title: "MIDI keyboard", blurb: "Capture notes live from a connected instrument." },
  audio: { title: "Audio file", blurb: "Transcribe an existing recording (WAV, FLAC, MP3, WebM…)." },
  mic: { title: "Microphone", blurb: "Record a take with the microphone, right here." },
};

function inputFromParam(v: string | null): WizardInput | null {
  return v === "midi-file" || v === "midi-live" || v === "audio" || v === "mic" ? v : null;
}

function acceptsFor(input: WizardInput): string {
  return input === "midi-file" ? ".mid,.midi,audio/*" : "audio/*,.wav,.flac,.mp3,.m4a,.ogg,.webm,.mp4,.aac";
}

export function NewSheet() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [input, setInput] = useState<WizardInput | null>(() => inputFromParam(params.get("input")));
  const [file, setFile] = useState<File | null>(null);
  const [bpm, setBpm] = useState("");
  const [grid, setGrid] = useState("");
  // first-beat override: only offered for MIDI-file
  // takes, where a pickup/lead-in before the score's beat 1 is common
  const [firstBeat, setFirstBeat] = useState("");
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const isCapture = input === "midi-live" || input === "mic";
  // the MIDI-binding rule (project page + routers/runs.py): a MIDI take is
  // the performance note source; audio takes are composition note sources
  const mode: RunSettings["mode"] | null =
    input === null ? null : input === "midi-file" || input === "midi-live" || (file !== null && isMidiFilename(file.name)) ? "performance" : "composition";

  // a MIDI file staged under the "audio" input is still a performance take —
  // re-derive the effective input label from the file, like the project page
  useEffect(() => {
    if (file && isMidiFilename(file.name) && input === "audio") setInput("midi-file");
  }, [file, input]);

  const stage = (picked: File | null) => {
    setFile(picked);
    setError(null);
  };

  const captureStaged = (captured: File) => {
    // a fresh capture take IS the primary take (same rule as the project page)
    setFile(captured);
    setError(null);
  };

  const step1Ready = input !== null && file !== null;

  const create = async () => {
    if (!input || !file || creating) return;
    const effectiveMode = mode ?? "composition";
    const parsed = parseRunSettings(
      effectiveMode,
      input === "midi-file" || input === "midi-live" ? "" : bpm,
      grid,
      input === "midi-file" ? firstBeat : "",
    );
    if (!parsed.ok) {
      setError(parsed.error);
      return;
    }
    if (parsed.settings.mode === "performance" && !isMidiFilename(file.name)) {
      setError("performance mode transcribes a MIDI take — this input stages audio, which cannot be the note source");
      return;
    }
    setCreating(true);
    setError(null);
    setUploadPct(0);
    try {
      const baseName = file.name.replace(/\.[^.]+$/, "");
      const project = await api.createProject(baseName.trim() ? baseName : null);
      const expectedKind = isMidiFilename(file.name) ? "midi" : "original";
      const primary = await api.uploadAsset(project.id, file, (sent) => setUploadPct(sent));
      if (primary.kind !== expectedKind) {
        throw new Error(`server classified ${file.name} as ${primary.kind}, expected ${expectedKind}`);
      }
      const created = await api.createRun(project.id, parsed.settings);
      recordRun(localStorage, project.id, { runId: created.id, status: "queued", settings: parsed.settings });
      navigate(`/sheets/${created.id}`);
    } catch (e) {
      setError(e instanceof ApiProblem ? e.body.message : String(e));
      setUploadPct(null);
    } finally {
      setCreating(false);
    }
  };

  const inputTitle = input ? INPUT_META[input].title : null;
  const settingsSummary = useMemo(() => {
    if (!input) return null;
    if (input === "midi-file" || input === "midi-live") {
      const parts = ["performance mode — notes come straight from the take"];
      const parsed = parseRunSettings("performance", "", "", input === "midi-file" ? firstBeat : "");
      if (parsed.ok && parsed.settings.firstBeat !== null) {
        parts.push(`first beat at ${parsed.settings.firstBeat}s`);
      }
      return `${inputTitle}: ${parts.join(" · ")}`;
    }
    const parsed = parseRunSettings("composition", bpm, grid);
    const parts = [`composition mode`];
    if (parsed.ok) parts.push(parsed.settings.bpm === null ? "automatic tempo" : `${parsed.settings.bpm} BPM`);
    if (parsed.ok && parsed.settings.gridSubdivision !== null) parts.push(`grid ${parsed.settings.gridSubdivision}`);
    return `${inputTitle}: ${parts.join(" · ")}`;
  }, [input, inputTitle, bpm, grid, firstBeat]);

  return (
    <main>
      <nav className="breadcrumb" aria-label="breadcrumb">
        <Link to="/">Home</Link> <span>›</span> <span className="crumb-here">New sheet</span>
      </nav>
      <h1>New sheet</h1>
      <p id="wizard-intro" style={{ color: "var(--muted-fg)", marginTop: 0 }}>
        A run is one transcription attempt — the engine reads a take and produces a score.{" "}
        <Info concept="run" />
      </p>
      <ol className="wizard-steps" aria-label="wizard steps">
        {STEP_LABELS.map((label, i) => (
          <li key={label} data-current={step === i + 1 ? "true" : "false"}>
            {i + 1}. {label}
          </li>
        ))}
      </ol>

      {step === 1 ? (
        <section aria-label="choose input">
          <div className="wizard-cards">
            {(Object.keys(INPUT_META) as WizardInput[]).map((key) => (
              <button
                key={key}
                type="button"
                className="input-card"
                aria-pressed={input === key ? "true" : "false"}
                onClick={() => {
                  setInput(key);
                  setFile(null);
                }}
              >
                <span className="card-selected">✓ selected</span>
                <h3>{INPUT_META[key].title}</h3>
                <p>{INPUT_META[key].blurb}</p>
              </button>
            ))}
          </div>
          {input && !isCapture ? (
            <div className="wizard-panel" style={{ marginTop: "var(--space-4)" }}>
              {/* the visible Choose button is the affordance (keyboard + AT);
                  the native input stays in the DOM, labelled and testable */}
              <input
                ref={fileInput}
                type="file"
                className="wizard-file-input"
                aria-label={`${INPUT_META[input].title} file`}
                accept={acceptsFor(input)}
                onChange={(e) => stage(e.target.files?.[0] ?? null)}
              />
              <button type="button" onClick={() => fileInput.current?.click()}>
                Choose file
              </button>
              {file ? (
                <p role="status" data-name={file.name}>
                  selected: {file.name}
                </p>
              ) : null}
            </div>
          ) : null}
          {input === "midi-live" ? (
            <section aria-label="live MIDI capture">
              <MidiCapturePanel onTakeStaged={captureStaged} />
            </section>
          ) : null}
          {input === "mic" ? (
            <section aria-label="microphone capture">
              <MicCapturePanel onTakeStaged={captureStaged} />
            </section>
          ) : null}
          <div className="wizard-nav">
            <button type="button" onClick={() => setStep(2)} disabled={!step1Ready}>
              Continue →
            </button>
          </div>
        </section>
      ) : null}

      {step === 2 ? (
        <section aria-label="run settings" className="wizard-panel">
          {input === "midi-file" || input === "midi-live" ? (
            <>
              <p>
                Performance mode <Info concept="mode" /> — the MIDI take carries its own notes and
                timing{input === "midi-live" ? ", so there is nothing to set" : ""}.
              </p>
              {input === "midi-file" ? (
                <>
                  <label htmlFor="wizard-firstbeat">First beat (optional)</label>{" "}
                  <input
                    id="wizard-firstbeat"
                    value={firstBeat}
                    placeholder="start of the take"
                    onChange={(e) => setFirstBeat(e.target.value)}
                  />{" "}
                  <Info concept="firstBeat" />
                </>
              ) : (
                <p id="settings-none" style={{ color: "var(--faint-fg)", fontSize: "var(--text-sm)" }}>
                  no settings needed for this input
                </p>
              )}
            </>
          ) : (
            <>
              <p>
                Composition mode <Info concept="mode" /> — the engine transcribes the audio into a
                written score.
              </p>
              <label htmlFor="wizard-bpm">Tempo (BPM, optional)</label>
              <input id="wizard-bpm" value={bpm} placeholder="Auto-detect" inputMode="decimal" onChange={(e) => setBpm(e.target.value)} />{" "}
              <Info concept="bpm" />
              <label htmlFor="wizard-grid">Grid subdivision (optional)</label>
              <input id="wizard-grid" value={grid} placeholder="auto" onChange={(e) => setGrid(e.target.value)} />{" "}
              <Info concept="grid" />
            </>
          )}
          <div className="wizard-nav">
            <button type="button" onClick={() => setStep(1)}>
              ← Back
            </button>
            <button type="button" className="btn-primary" onClick={() => setStep(3)}>
              Continue →
            </button>
          </div>
        </section>
      ) : null}

      {step === 3 ? (
        <section aria-label="review and start" className="wizard-panel">
          <h2>Review &amp; start</h2>
          <ul>
            <li>
              <strong>Take:</strong> {file ? file.name : "none staged"}
            </li>
            <li>
              <strong>Input:</strong> {inputTitle ?? "—"}
            </li>
            <li>
              <strong>Settings:</strong> {settingsSummary ?? "—"} <Info concept="engine" />
            </li>
          </ul>
          {uploadPct !== null ? (
            <p id="wizard-upload-progress" role="status">
              uploading… {uploadPct} bytes
            </p>
          ) : null}
          <div className="wizard-nav">
            <button type="button" onClick={() => setStep(2)} disabled={creating}>
              ← Back
            </button>
            <button type="button" id="wizard-create" className="btn-primary" onClick={() => void create()} disabled={!file || creating}>
              Create sheet
            </button>
          </div>
        </section>
      ) : null}

      {error ? (
        <p role="alert">
          {error} — go back and adjust, or create a project from the{" "}
          <Link to="/">library</Link> for the full submission form.
        </p>
      ) : null}
    </main>
  );
}
