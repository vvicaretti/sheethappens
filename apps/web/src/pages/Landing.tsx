import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiProblem, SheethappensApi, type Run } from "../api/client";
import { effectiveRunStatus, loadRunCache, saveRunCache, type RunCache } from "./runCache";
import { Info } from "./Info";

const api = new SheethappensApi();

interface ProjectRow {
  id: string;
  title: string | null;
  createdAt: string;
  updatedAt: string;
}

/** One library sheet card: a run plus the manifest facts (warnings count,
 * source-file lineage) fetched for succeeded runs. */
interface SheetCard {
  run: Run;
  projectTitle: string | null;
  warnings: number | null;
  sourceFile: string | null;
}

const WIZARD_INPUTS = [
  {
    key: "audio",
    title: "Audio file",
    blurb: "Bring an existing recording, such as an MP3 or WAV take.",
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
        <path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4" />
      </svg>
    ),
  },
  {
    key: "mic",
    title: "Microphone",
    blurb: "Capture a piano performance live in the browser.",
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
        <rect x="9" y="3" width="6" height="11" rx="3" />
        <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
      </svg>
    ),
  },
  {
    key: "midi-file",
    title: "MIDI file",
    blurb: "Work from recorded note and timing data (.mid/.midi).",
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M14 3H7a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V7z" />
        <path d="M14 3v4h4M10 13v4M13 12v5" />
      </svg>
    ),
  },
  {
    key: "midi-live",
    title: "MIDI keyboard",
    blurb: "Capture notes from a connected instrument.",
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
        <rect x="3" y="5" width="18" height="14" rx="2" />
        <path d="M7 5v6M11 5v6M15 5v6M19 5v6" />
      </svg>
    ),
  },
] as const;

function fmtDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function sourceFileName(relPath: string | null): string | null {
  return relPath ? (relPath.split("/").pop() ?? null) : null;
}

export function Landing() {
  const navigate = useNavigate();
  const [view, setView] = useState<"sheets" | "projects">("sheets");
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  const [lastRuns, setLastRuns] = useState<RunCache>({});
  const [sheets, setSheets] = useState<SheetCard[]>([]);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let disposed = false;
    // fast first paint / offline fallback: what this browser last observed
    setLastRuns(loadRunCache());
    api
      .listProjects()
      .then(async (projects) => {
        if (disposed) return;
        setProjects(projects);
        // every project resolves independently so one 404/500 cannot blank
        // the library — the run-status cache stays as the offline fallback
        const results = await Promise.allSettled(projects.map((p) => api.listRuns(p.id)));
        if (disposed) return;
        const merged = loadRunCache();
        const cards: SheetCard[] = [];
        projects.forEach((p, i) => {
          const result = results[i] ?? { status: "rejected" as const };
          const runs = result.status === "fulfilled" ? result.value : [];
          const run = runs[0];
          const fresh = run ? { runId: run.id, status: run.status } : null;
          const entry = effectiveRunStatus(merged[p.id] ?? null, fresh);
          if (entry) {
            merged[p.id] = entry;
          }
          // sheet cards: newest first per project (listRuns order)
          for (const r of runs) {
            cards.push({ run: r, projectTitle: p.title, warnings: null, sourceFile: null });
          }
        });
        saveRunCache(localStorage, merged);
        setLastRuns(merged);
        setSheets(cards);
        const decoder = new TextDecoder();
        const enriched = await Promise.all(cards.map(async (card) => {
          if (card.run.status !== "succeeded") return card;
          try {
            const data = await api.runArtefact(card.run.id, "manifest");
            const manifest = JSON.parse(decoder.decode(data));
            return {
              ...card,
              warnings: Array.isArray(manifest.warnings) ? manifest.warnings.length : 0,
              sourceFile: sourceFileName(manifest.input?.assetRelPath ?? null),
            };
          } catch {
            // A missing or malformed manifest should only affect this card.
            return card;
          }
        }));
        if (!disposed) setSheets(enriched);
      })
      .catch((e) => {
        if (!disposed) setError(String(e));
      });
    return () => {
      disposed = true;
    };
  }, []);

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const project = await api.createProject(title.trim() || null);
      navigate(`/projects/${project.id}`);
    } catch (e) {
      setError(e instanceof ApiProblem ? e.body.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="landing">
      <section className="hero" aria-label="introduction">
        <div className="hero-copy">
          <p className="eyebrow">Piano transcription</p>
          <h1>
            You play.
            <br />
            <span className="accent">We write.</span>
          </h1>
          <p className="hero-lead">
            Turn piano performances into sheet music. Start with an audio recording, a
            microphone, a MIDI file or a connected keyboard.
          </p>
          <div className="hero-ctas">
            <Link to="/new" className="btn-primary">
              Start transcribing →
            </Link>
            <a href="#how-it-works" className="btn-secondary" style={{ display: "inline-block", padding: "0.75rem 1.5rem" }}>
              How it works
            </a>
          </div>
          <p className="hero-microcopy">Piano-first · Audio and MIDI</p>
        </div>
        {/* hero artwork (DESIGN-UPDATE): transparent webp set, no frame, same
            art in both themes. Symbolic — not a real transcription result. */}
        <div className="hero-panel">
          <picture>
            <source
              type="image/webp"
              srcSet="/brand/hero/hero-transcription-768.webp 768w, /brand/hero/hero-transcription-1200.webp 1200w, /brand/hero/hero-transcription-1536.webp 1536w"
              sizes="(max-width: 820px) calc(100vw - 36px), 560px"
            />
            <img
              src="/brand/hero/hero-transcription.png"
              alt="An audio waveform becoming piano sheet music"
              width={1536}
              height={1024}
              loading="eager"
              decoding="async"
            />
          </picture>
        </div>
      </section>

      <section aria-label="start with what you have">
        <div className="section-head">
          <h2>Start with what you have.</h2>
          <p className="section-note">Four ways to bring a performance in.</p>
        </div>
        <div className="input-cards">
          {WIZARD_INPUTS.map((input) => (
            <Link key={input.key} to={`/new?input=${input.key}`} className="input-card">
              <span className="card-icon">{input.icon}</span>
              <h3>{input.title}</h3>
              <p>{input.blurb}</p>
            </Link>
          ))}
        </div>
      </section>

      <section id="how-it-works" aria-label="how it works">
        <div className="section-head">
          <h2>From performance to score.</h2>
        </div>
        <div className="how-grid">
          <div className="how-step">
            <p className="step-label">01 / Input</p>
            <h3>Bring in your music.</h3>
            <p>Choose an audio or MIDI source.</p>
          </div>
          <div className="how-step">
            <p className="step-label">02 / Transcribe</p>
            <h3>Turn sound into notes.</h3>
            <p>Process the performance with the transcription engine.</p>
          </div>
          <div className="how-step">
            <p className="step-label">03 / Review</p>
            <h3>See the written music.</h3>
            <p>Review the resulting notation in the score view.</p>
          </div>
        </div>
      </section>

      <section aria-label="library">
        <div className="section-head">
          <h2>Library</h2>
          <div className="library-toggle" role="group" aria-label="library view">
            <button type="button" aria-pressed={view === "sheets"} onClick={() => setView("sheets")}>
              Sheets
            </button>
            <button type="button" aria-pressed={view === "projects"} onClick={() => setView("projects")}>
              Projects
            </button>
          </div>
        </div>

        <section aria-label="new project">
          <input
            placeholder="Project title (optional)"
            aria-label="Project title (optional)"
            value={title}
            maxLength={200}
            onChange={(e) => setTitle(e.target.value)}
          />
          <button id="create-project" onClick={create} disabled={busy}>
            New project
          </button>
          {error ? <p role="alert">{error}</p> : null}
        </section>

        {view === "sheets" ? (
          <section aria-label="sheets">
            <p style={{ fontSize: "var(--text-sm)", color: "var(--muted-fg)", margin: "0 0 var(--space-2)" }}>
              A sheet is one generated score <Info concept="sheet" />
            </p>
            {sheets.length === 0 ? (
              <p id="no-projects">no sheets yet — start with an input above</p>
            ) : (
              <div className="sheet-cards">
                {sheets.map((card) => (
                  <SheetCardView key={card.run.id} card={card} />
                ))}
              </div>
            )}
          </section>
        ) : (
          <section aria-label="projects">
            {projects.length === 0 ? (
              <p id="no-projects">no projects yet</p>
            ) : (
              <ul>
                {projects.map((p) => {
                  const last = lastRuns[p.id] ?? null;
                  return (
                    <li key={p.id}>
                      <button id={`open-${p.id}`} onClick={() => navigate(`/projects/${p.id}`)}>
                        {p.title || p.id}
                      </button>
                      {last ? (
                        <span data-run-status={last.status}>
                          {" "}
                          · last run {last.runId}: {last.status}
                        </span>
                      ) : (
                        <span data-run-status="none" />
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        )}
      </section>

      <footer className="site-footer">
        <div className="footer-inner">
          <span className="footer-brand">
            <img className="logo-light" src="/brand/logo.svg" alt="sheethappens" width={150} height={28} />
            <img className="logo-dark" src="/brand/logo-dark.svg" alt="sheethappens" width={150} height={28} />
          </span>
          <a href="/credits.md">Third-party notices</a>
        </div>
      </footer>
    </main>
  );
}

function SheetCardView({ card }: { card: SheetCard }) {
  const run = card.run;
  const assetId = run.midiAssetId ?? run.assetId;
  return (
    <article className="sheet-card">
      <p className="card-title">
        <Link to={`/sheets/${run.id}`}>{card.projectTitle || run.id}</Link>
      </p>
      <p className="card-lineage">
        from {card.sourceFile ?? (run.midiAssetId ? "a MIDI take" : "an audio take")} in project{" "}
        <Link to={`/projects/${run.projectId}`}>{card.projectTitle || run.projectId}</Link>
        {assetId ? (
          <>
            {" · "}
            <a href={`/api/v1/assets/${assetId}/content`} className="meta-link" download>
              original file
            </a>
          </>
        ) : null}
      </p>
      <p className="card-meta">
        <span>{fmtDate(run.createdAt)}</span>
        {run.engine.name ? (
          <span className="badge">
            {run.engine.name}
            {run.engine.version ? ` ${run.engine.version}` : ""}
          </span>
        ) : null}
        {run.status === "succeeded" && card.warnings !== null ? (
          <span className="badge" data-warnings={card.warnings}>
            {card.warnings} warning{card.warnings === 1 ? "" : "s"}
          </span>
        ) : (
          <span className="badge">{run.status}</span>
        )}
      </p>
    </article>
  );
}
