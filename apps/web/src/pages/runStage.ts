import { useEffect, useState } from "react";
import { SheethappensApi, type Run } from "../api/client";

const api = new SheethappensApi();

export type RunEvent = { event: string; [k: string]: unknown };

export interface RunStageState {
  status: string;
  stage: string;
  attempts: number;
  errorCode: string | null;
  errorMessage: string | null;
  /** Non-null once a terminal event (or terminal snapshot) was seen. */
  terminal: string | null;
}

export const TERMINAL_STATUSES = ["succeeded", "failed", "cancelled"] as const;

export function isTerminalStatus(status: string): boolean {
  return (TERMINAL_STATUSES as readonly string[]).includes(status);
}

/** Seed state from a GET /runs/{id} snapshot (RunOut). */
export function runToStageState(run: Run): RunStageState {
  return {
    status: run.status,
    stage: run.stage,
    attempts: run.attempts,
    errorCode: run.errorCode,
    errorMessage: run.errorMessage,
    terminal: isTerminalStatus(run.status) ? run.status : null,
  };
}

/** Fold one SSE event into the current state (pure — unit tested). */
export function applyRunEvent(prev: RunStageState | null, e: RunEvent): RunStageState | null {
  if (e.event === "stage") {
    const stage = String(e.stage ?? prev?.stage ?? "queued");
    if (!prev) return { status: "running", stage, attempts: 0, errorCode: null, errorMessage: null, terminal: null };
    return { ...prev, stage };
  }
  if (e.event === "failed") {
    const base: RunStageState = prev ?? {
      status: "failed",
      stage: "queued",
      attempts: 0,
      errorCode: null,
      errorMessage: null,
      terminal: null,
    };
    return {
      ...base,
      status: "failed",
      errorCode: typeof e.errorCode === "string" ? e.errorCode : null,
      errorMessage: typeof e.message === "string" ? e.message : null,
      terminal: "failed",
    };
  }
  if (e.event === "succeeded" || e.event === "cancelled") {
    const base: RunStageState = prev ?? {
      status: e.event,
      stage: "done",
      attempts: 0,
      errorCode: null,
      errorMessage: null,
      terminal: null,
    };
    return { ...base, status: e.event, terminal: e.event };
  }
  // "open" and "timeout" carry no state
  return prev;
}

export interface RunStageResult {
  /** Initial GET snapshot (RunOut) — projectId/assetId for the run page. */
  run: Run | null;
  stage: RunStageState | null;
  error: string | null;
}

/**
 * Snapshot + live SSE for one run. Subscribes only while the run is
 * non-terminal (a terminal snapshot needs no stream); EventSource reconnects
 * on its own and the server replays all past events, so a mid-run reload
 * picks up the full history and continues live.
 */
export function useRunStage(runId: string): RunStageResult {
  const [result, setResult] = useState<RunStageResult>({ run: null, stage: null, error: null });

  useEffect(() => {
    if (!runId) return;
    let disposed = false;
    let es: EventSource | null = null;
    setResult({ run: null, stage: null, error: null });
    void api
      .getRun(runId)
      .then((run) => {
        if (disposed) return;
        setResult({ run, stage: runToStageState(run), error: null });
        if (!isTerminalStatus(run.status)) {
          es = api.subscribeRun(runId, (e) => {
            if (disposed) return;
            setResult((prev) => {
              const next = applyRunEvent(prev.stage, e);
              return next === prev.stage ? prev : { ...prev, stage: next };
            });
            if (["succeeded", "failed", "cancelled"].includes(String(e.event))) es?.close();
          });
        }
      })
      .catch((e) => {
        if (!disposed) setResult({ run: null, stage: null, error: e instanceof Error ? e.message : String(e) });
      });
    return () => {
      disposed = true;
      es?.close();
    };
  }, [runId]);

  return result;
}
