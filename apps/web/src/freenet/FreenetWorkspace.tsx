import { lazy, Suspense, useEffect, useRef, useState, type ChangeEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { LandingHero } from "../pages/LandingHero";
import { exportProject, importMidi, importProject } from "./project-file";
import { BROWSER_RUN_ID, getScoreSession, hasScoreSession } from "./score-session";
import { DEFAULT_SCORE_SETTINGS, parseBrowserScoreSettings, type BrowserScoreSettings } from "./score-settings";
import { transcribe } from "./transcribe";
import { estimateMidiTempo } from "./tempo";
import type { BrowserScoreRuntime } from "./browser-score";

const ScoreView = lazy(() => import("../pages/ScoreView"));

type Project = { title: string; take: Blob | null; midi: Blob | null; settings: BrowserScoreSettings | null };
const EMPTY_PROJECT: Project = { title: "", take: null, midi: null, settings: DEFAULT_SCORE_SETTINGS };

function useBlobUrl(blob: Blob | null): string | undefined {
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    if (!blob) {
      setUrl(undefined);
      return;
    }
    const next = URL.createObjectURL(blob);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [blob]);
  return url;
}

export default function FreenetWorkspace() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const isHome = pathname === "/";
  const [project, setProject] = useState<Project>(EMPTY_PROJECT);
  const [editor, setEditor] = useState<BrowserScoreRuntime | null>(null);
  const [busy, setBusy] = useState(false);
  const [unsaved, setUnsaved] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const editorHost = useRef<HTMLDivElement>(null);
  const archiveInput = useRef<HTMLInputElement>(null);
  const audioInput = useRef<HTMLInputElement>(null);
  const midiInput = useRef<HTMLInputElement>(null);
  const audioUrl = useBlobUrl(project.take);
  const midiUrl = useBlobUrl(project.midi);
  const locked = busy || unsaved;
  const settingsLocked = locked || hasScoreSession(project.midi);

  useEffect(() => {
    if (editor) editorHost.current?.scrollIntoView();
  }, [editor]);

  function replace(next: Project) {
    setEditor(null);
    setProject(next);
  }

  async function perform(action: () => Promise<void>) {
    if (locked) return;
    setBusy(true);
    setError("");
    try { await action(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : String(failure)); }
    finally { setBusy(false); }
  }

  function choose(event: ChangeEvent<HTMLInputElement>, action: (file: File) => Promise<void>) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = "";
    if (file) void perform(() => action(file));
  }

  async function loadProject(file: File) {
    const loaded = await importProject(file);
    replace(loaded);
    const notes = loaded.noteCount === null ? "" : ` ${loaded.noteCount} MIDI notes.`;
    const revisions = loaded.revisionCount ? ` Restored ${loaded.revisionCount} score revisions.` : "";
    setStatus(`Project opened.${notes}${revisions}`);
    navigate("/workspace");
  }

  return (
    <>
      {isHome && (
        <main className="home-page">
          <LandingHero description="Turn piano performances into sheet music. Start with an audio recording or a MIDI file.">
            <form className="home-create" onSubmit={(event) => {
              event.preventDefault();
              navigate("/workspace");
            }}>
              <input id="project-title" placeholder="Project title (optional)" aria-label="Project title (optional)"
                value={project.title} maxLength={80} disabled={locked || Boolean(project.take || project.midi)}
                onChange={(event) => setProject({ ...project, title: event.target.value })} />
              <button id="create-project" className="btn-primary" type="submit" disabled={busy}>
                {project.take || project.midi ? "Continue project" : "New project"}
              </button>
            </form>
            <div className="home-links">
              <button type="button" className="btn-secondary" disabled={locked}
                onClick={() => archiveInput.current?.click()}>Open project</button>
              <input id="landing-open-project" ref={archiveInput} type="file" accept=".json,application/json" hidden
                onChange={(event) => choose(event, loadProject)} />
            </div>
            {error && <p role="alert">{error}</p>}
          </LandingHero>
        </main>
      )}
      <main className="freenet-workspace" hidden={isHome}>
        <nav className="breadcrumb" aria-label="breadcrumb"><button type="button" className="freenet-home-button" onClick={() => navigate("/")}>Home</button><span>›</span><span>Project</span></nav>
        <h1>Start transcribing</h1>
        <p>Choose a MIDI file or an audio clip up to 30 seconds. Download your project to keep your work on this device.</p>
        <section aria-labelledby="freenet-input-heading">
          <h2 id="freenet-input-heading">Choose a performance</h2>
          <div className="freenet-inputs">
            <button type="button" className="project-input-card" disabled={locked} onClick={() => audioInput.current?.click()}>
              <strong>Audio file</strong>
              <span>Transcribe an existing recording, such as a WAV, MP3 or WebM.</span>
            </button>
            <button type="button" className="project-input-card" disabled={locked} onClick={() => midiInput.current?.click()}>
              <strong>MIDI file</strong>
              <span>Use recorded note and timing data from a .mid or .midi file.</span>
            </button>
          </div>
          <div className="freenet-controls">
            <input id="file" ref={audioInput} aria-label="Audio file" hidden type="file" accept="audio/*,.webm" disabled={locked} onChange={(event) => choose(event, async (file) => {
              if (file.size > 16 * 1024 * 1024) throw new Error("Choose an audio file of 16 MB or less.");
              replace({ title: project.title.trim() || file.name.replace(/\.[^.]+$/, "").slice(0, 80), take: file, midi: null, settings: DEFAULT_SCORE_SETTINGS });
              setStatus("Take ready.");
            })} />
            <input id="open-midi" ref={midiInput} aria-label="MIDI file" hidden type="file" accept=".mid,.midi,audio/midi" disabled={locked} onChange={(event) => choose(event, async (file) => {
              const { midi, noteCount } = await importMidi(file);
              replace({ title: project.title.trim() || file.name.replace(/\.midi?$/i, "").slice(0, 80), take: null, midi, settings: DEFAULT_SCORE_SETTINGS });
              setStatus(`Imported ${noteCount} MIDI notes.`);
            })} />
            {audioUrl && <audio id="preview" controls src={audioUrl} aria-label="Listen to the recording" />}
            {project.take && <button id="submit" disabled={locked} onClick={() => void perform(async () => {
              if (!project.take) return;
              const { midi, count } = await transcribe(project.take, setStatus);
              const suggestion = estimateMidiTempo(new Uint8Array(await midi.arrayBuffer()));
              replace({ ...project, midi, settings: suggestion === null ? project.settings : {
                ...(project.settings ?? DEFAULT_SCORE_SETTINGS), bpm: suggestion,
              } });
              setStatus(suggestion === null
                ? `Detected ${count} notes. No clear tempo suggestion was found.`
                : `Detected ${count} notes. Suggested tempo: ${suggestion} BPM. You can adjust it below.`);
            })}>Transcribe</button>}
          </div>
        </section>
        <section aria-labelledby="freenet-project-heading">
          <h2 id="freenet-project-heading">Project file</h2>
          <div className="run-settings-panel freenet-controls">
            <label>Project title
              <input id="archive-title" value={project.title} maxLength={80} disabled={busy}
                onChange={(event) => setProject({ ...project, title: event.target.value })} />
            </label>
            <label>Open project
              <input id="open-project" type="file" accept=".json,application/json" disabled={locked} onChange={(event) => choose(event, loadProject)} />
            </label>
            <fieldset disabled={settingsLocked}>
              <legend>Score timing</legend>
              <label>Tempo (BPM)
                <input id="freenet-bpm" type="number" min={20} max={400} step="any"
                  value={project.settings === null ? "" : (Number.isFinite(project.settings.bpm) ? project.settings.bpm : "")}
                  placeholder="Original MIDI tempo"
                  onChange={(event) => setProject({ ...project, settings: {
                    ...(project.settings ?? DEFAULT_SCORE_SETTINGS), bpm: event.target.valueAsNumber,
                  } })} />
              </label>
              {project.take && project.midi && <p>Suggested from detected note timing. Adjust as needed.</p>}
              <label>Quantization grid
                <select id="freenet-grid" value={project.settings?.gridSubdivision ?? 4}
                  onChange={(event) => setProject({ ...project, settings: {
                    ...(project.settings ?? DEFAULT_SCORE_SETTINGS),
                    gridSubdivision: Number(event.target.value) as BrowserScoreSettings["gridSubdivision"],
                  } })}>
                  <option value="2">Eighth note</option>
                  <option value="4">Sixteenth note</option>
                  <option value="8">Thirty-second note</option>
                  <option value="16">Sixty-fourth note</option>
                </select>
              </label>
            </fieldset>
            {hasScoreSession(project.midi) && <p>These timing settings are saved with the score.</p>}
            <div className="freenet-actions">
              <button id="download-project" disabled={locked || (!project.take && !project.midi)} onClick={() => void perform(async () => {
                const archive = await exportProject(project);
                const url = URL.createObjectURL(archive);
                const link = document.createElement("a");
                link.href = url;
                link.download = "sheet-happens-project.json";
                link.click();
                window.setTimeout(() => URL.revokeObjectURL(url), 1000);
                setStatus("Project file prepared for download.");
              })}>Download project</button>
              {midiUrl && <a id="download" href={midiUrl} download="take.mid">Download source MIDI</a>}
              {project.midi && <button id="edit-score" disabled={locked} onClick={() => void perform(async () => {
                if (project.midi) {
                  const settings = project.settings === null ? null : parseBrowserScoreSettings(project.settings);
                  setEditor(editor ? null : await getScoreSession(project.midi, project.take, settings));
                }
              })}>{editor ? "Close score editor" : "Open score editor"}</button>}
            </div>
            {unsaved && <p>Save the current revision before downloading the project.</p>}
          </div>
        </section>
        <p id="status" role="status">{status}</p>
        {error && <p role="alert">{error}</p>}
        {editor && (
          <div ref={editorHost}>
            <p>Browser notation uses 4/4 at a fixed tempo.</p>
            <ScoreWarnings warnings={editor.warnings} />
            <Suspense fallback={<p role="status">Loading score editor…</p>}>
              <ScoreView embedded runId={BROWSER_RUN_ID} midiSourced pairedAudioAssetId={project.take ? "paired-take" : null}
                api={editor} allowMusicXmlImport={false} useBundledPiano={false} useSystemTextFont
                onBack={() => { if (!unsaved) setEditor(null); }} onUnsavedChanges={setUnsaved} />
            </Suspense>
          </div>
        )}
      </main>
      <footer className="freenet-attribution">
        <span>Sheet Happens Freenet beta · {__APP_VERSION__}</span>
        <a href="https://github.com/vvicaretti/sheethappens" target="_blank" rel="noreferrer">GitHub</a>
      </footer>
    </>
  );
}

function ScoreWarnings({ warnings }: { warnings: BrowserScoreRuntime["warnings"] }) {
  const messages = [
    [warnings.collapsed, "notes rounded up to one grid step"],
    [warnings.barline, "notes shortened at a bar line"],
    [warnings.overlap, "notes shortened to fit one voice per staff"],
    [warnings.durationShape, "notes use an approximate notation glyph"],
  ] as const;
  const visible = messages.filter(([count]) => count > 0);
  return visible.length ? (
    <section aria-label="Score warnings">
      <h2>Score warnings</h2>
      <ul>{visible.map(([count, message]) => <li key={message}>{count} {message}</li>)}</ul>
    </section>
  ) : null;
}
