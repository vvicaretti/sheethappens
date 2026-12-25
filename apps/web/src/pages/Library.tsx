import { WarningSummary } from "./WarningSummary";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { SheethappensApi, type Run } from "../api/client";
import { effectiveRunStatus, loadRunCache, saveRunCache, type RunCache } from "./runCache";

const api = new SheethappensApi();
interface ProjectRow { id: string; title: string | null; createdAt: string; updatedAt: string }
interface SheetCard { run: Run; projectTitle: string | null; warnings: string[] | null; sourceFile: string | null }

function fmtDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}
function sourceFileName(path: string | null): string | null { return path ? path.split("/").pop() ?? null : null; }

export function Library() {
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "projects" ? "projects" : "sheets";
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  const [lastRuns, setLastRuns] = useState<RunCache>({});
  const [sheets, setSheets] = useState<SheetCard[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let disposed = false;
    setLastRuns(loadRunCache());
    api.listProjects().then(async (rows) => {
      if (disposed) return;
      setProjects(rows);
      const results = await Promise.allSettled(rows.map((p) => api.listRuns(p.id)));
      if (disposed) return;
      const merged = loadRunCache();
      const cards: SheetCard[] = [];
      rows.forEach((p, i) => {
        const result = results[i];
        const runs = result?.status === "fulfilled" ? result.value : [];
        const newest = runs[0];
        const status = effectiveRunStatus(merged[p.id] ?? null, newest ? { runId: newest.id, status: newest.status } : null);
        if (status) merged[p.id] = status;
        for (const run of runs) cards.push({ run, projectTitle: p.title, warnings: null, sourceFile: null });
      });
      saveRunCache(localStorage, merged);
      setLastRuns(merged);
      const decoder = new TextDecoder();
      const enriched = await Promise.all(cards.map(async (card) => {
        if (card.run.status !== "succeeded") return card;
        try {
          const bytes = await api.runArtefact(card.run.id, "manifest");
          const manifest = JSON.parse(decoder.decode(bytes));
          return { ...card, warnings: Array.isArray(manifest.warnings) ? manifest.warnings.filter((entry: unknown): entry is string => typeof entry === "string") : [], sourceFile: sourceFileName(manifest.input?.assetRelPath ?? null) };
        } catch { return card; }
      }));
      if (!disposed) setSheets(enriched);
    }).catch((e) => { if (!disposed) setError(String(e)); });
    return () => { disposed = true; };
  }, []);

  return (
    <main>
      <nav className="breadcrumb" aria-label="breadcrumb"><Link to="/">Home</Link><span>›</span><span className="crumb-here">Library</span></nav>
      <div className="section-head">
        <h1>Library</h1>
        <div className="library-toggle" role="group" aria-label="library view">
          <button type="button" aria-pressed={view === "sheets"} onClick={() => setParams({})}>Sheets</button>
          <button type="button" aria-pressed={view === "projects"} onClick={() => setParams({ view: "projects" })}>Projects</button>
        </div>
      </div>
      {error ? <p role="alert">Could not load the library: {error}</p> : null}
      {view === "projects" ? (
        projects.length ? <ul className="project-list">{projects.map((p) => {
          const last = lastRuns[p.id];
          return <li key={p.id}>
            <Link to={`/projects/${p.id}`}>{p.title || p.id}</Link>
            <span data-run-status={last?.status ?? "none"}>{last ? ` · last run ${last.runId}: ${last.status}` : ""}</span>
          </li>;
        })}</ul> : <p id="no-projects">No projects yet. <Link to="/">Create a project</Link>.</p>
      ) : sheets.length ? (
        <div className="sheet-cards">{sheets.map(({ run, projectTitle, warnings, sourceFile }) => {
          const assetId = run.midiAssetId ?? run.assetId;
          return <article className="sheet-card" key={run.id}>
            <p className="card-title"><Link to={`/sheets/${run.id}`}>{projectTitle || run.id}</Link></p>
            <p className="card-lineage">from {sourceFile ?? (run.midiAssetId ? "a MIDI take" : "an audio take")} in project <Link to={`/projects/${run.projectId}`}>{projectTitle || run.projectId}</Link>{assetId ? <> · <a href={`/api/v1/assets/${assetId}/content`} className="meta-link" download>original file</a></> : null}</p>
            <p className="card-meta"><span>{fmtDate(run.createdAt)}</span>{run.engine.name ? <span className="badge">{run.engine.name}{run.engine.version ? ` ${run.engine.version}` : ""}</span> : null}{warnings === null ? <span className="badge">{run.status}</span> : null}</p>
            {warnings !== null ? <WarningSummary warnings={warnings} /> : null}
          </article>;
        })}</div>
      ) : <p id="no-projects">No sheets yet. <Link to="/">Start a project</Link>.</p>}
    </main>
  );
}
