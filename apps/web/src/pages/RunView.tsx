import { lazy, Suspense, useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { ApiProblem, SheethappensApi, type RunSettings } from "../api/client";
import { latestRunFor, recordRun } from "./runCache";
import { useRunStage } from "./runStage";

const ScoreView = lazy(() => import("./ScoreView"));

const api = new SheethappensApi();

// The same asset and settings resolve to the original run.
const DEFAULT_SETTINGS: RunSettings = {
  mode: "composition",
  bpm: null,
  gridSubdivision: null,
  firstBeat: null,
};

export function RunView() {
  const params = useParams<{ runId: string }>();
  const navigate = useNavigate();
  const runId = params.runId ?? null;

  const { run, stage, error: stageError } = useRunStage(runId ?? "");
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);

  // keep the library's latest-run status cache warm while the run is live
  useEffect(() => {
    if (!runId || !run || !stage) return;
    recordRun(localStorage, run.projectId, { runId, status: stage.status });
  }, [runId, run, stage]);

  const retry = async () => {
    if (!runId || !run || retrying) return;
    setRetrying(true);
    setRetryError(null);
    const cached = latestRunFor(localStorage, run.projectId);
    const settings =
      cached?.runId === runId && cached.settings
        ? cached.settings
        : (run.settings ?? DEFAULT_SETTINGS);
    try {
      const created = await api.createRun(run.projectId, settings);
      recordRun(localStorage, run.projectId, { runId: created.id, status: "queued", settings });
      navigate(`/runs/${created.id}`);
    } catch (e) {
      setRetryError(e instanceof ApiProblem ? e.body.message : String(e));
    } finally {
      setRetrying(false);
    }
  };

  if (!runId) return <Navigate to="/" replace />;
  if (stage?.terminal === "succeeded") {
    return (
      <>
        <div className="page-head">
          <nav className="breadcrumb" aria-label="breadcrumb">
            <Link to="/">Home</Link> <span>›</span>
            {run ? (
              <>
                <Link to={`/projects/${run.projectId}`}>{run.projectId}</Link> <span>›</span>
              </>
            ) : null}
            <span className="crumb-here">Sheet</span>
          </nav>
          {run ? (
            <p className="run-again-line">
              <Link to={`/projects/${run.projectId}`} id="run-again">
                Run again with different settings
              </Link>
            </p>
          ) : null}
        </div>
        <Suspense fallback={<main role="status">Loading score…</main>}>
          <ScoreView
            runId={runId}
            onBack={() => navigate(run ? `/projects/${run.projectId}` : "/")}
            midiSourced={run?.midiAssetId != null}
            pairedAudioAssetId={run?.assetId ?? null}
          />
        </Suspense>
      </>
    );
  }

  const failed = stage?.terminal === "failed";

  return (
    <main>
      <nav className="breadcrumb" aria-label="breadcrumb">
        <Link to="/">Home</Link> <span>›</span>
        {run ? (
          <>
            <Link to={`/projects/${run.projectId}`}>{run.projectId}</Link> <span>›</span>
          </>
        ) : null}
        <span className="crumb-here">Sheet</span>
      </nav>
      <h1>Sheet {runId}</h1>
      {run ? (
        <p>
          <Link to={`/projects/${run.projectId}`} id="run-again">
            Run again with different settings
          </Link>
        </p>
      ) : null}
      <section aria-label="run status">
        {/* stage transitions are announced politely (a11y deepening);
            terminal failure speaks via the #run-error role=alert below */}
        {stage ? (
          <p id="run-stage" aria-live="polite" data-status={stage.status}>
            stage: {stage.stage} ({stage.status}) · attempt {stage.attempts}
          </p>
        ) : (
          <p id="run-stage" aria-live="polite" data-status={stageError ? "error" : "loading"}>
            {stageError ?? "loading run…"}
          </p>
        )}
        {failed ? (
          <>
            <p id="run-error" role="alert">
              run failed: {stage?.errorCode ?? "unknown error"}
              {stage?.errorMessage ? ` — ${stage.errorMessage}` : ""}
            </p>
            <button id="retry-run" onClick={() => void retry()} disabled={retrying}>
              Retry
            </button>
          </>
        ) : null}
        {retryError ? <p role="alert">{retryError}</p> : null}
      </section>
      <section aria-label="navigation">
        <button id="back" onClick={() => navigate(run ? `/projects/${run.projectId}` : "/")}>
          Back to project
        </button>
      </section>
    </main>
  );
}
