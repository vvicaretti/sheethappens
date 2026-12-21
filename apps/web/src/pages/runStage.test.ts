import { describe, expect, it } from "vitest";
import type { Run } from "../api/client";
import { applyRunEvent, isTerminalStatus, runToStageState, type RunStageState } from "./runStage";

const queuedRun: Run = {
  id: "r_test",
  projectId: "p_test",
  assetId: "a_test",
  midiAssetId: null,
  status: "queued",
  stage: "queued",
  attempts: 0,
  engine: { name: "fake", version: null },
  settings: { mode: "composition", bpm: null, gridSubdivision: null, firstBeat: null },
  errorCode: null,
  errorMessage: null,
  createdAt: "2026-01-01T00:00:00Z",
  finishedAt: null,
};

const base: RunStageState = {
  status: "running",
  stage: "detect",
  attempts: 1,
  errorCode: null,
  errorMessage: null,
  terminal: null,
};

describe("runToStageState (GET /runs/{id} snapshot)", () => {
  it("seeds a non-terminal snapshot without a terminal marker", () => {
    expect(runToStageState(queuedRun)).toEqual({
      status: "queued",
      stage: "queued",
      attempts: 0,
      errorCode: null,
      errorMessage: null,
      terminal: null,
    });
  });

  it("marks a failed snapshot terminal and keeps the stable errorCode", () => {
    const failed = runToStageState({
      ...queuedRun,
      status: "failed",
      stage: "publish",
      attempts: 3,
      errorCode: "ENGINE_UNAVAILABLE",
      errorMessage: "attempts cap 3 reached",
    });
    expect(failed.terminal).toBe("failed");
    expect(failed.errorCode).toBe("ENGINE_UNAVAILABLE");
    expect(failed.attempts).toBe(3);
  });
});

describe("applyRunEvent (SSE fold — replay-safe for mid-run reloads)", () => {
  it("updates the stage on 'stage' events and keeps prior status/attempts", () => {
    const next = applyRunEvent(base, { event: "stage", stage: "publish" });
    expect(next).toEqual({ ...base, stage: "publish" });
  });

  it("can fold events with no prior snapshot (stream before GET resolves)", () => {
    const next = applyRunEvent(null, { event: "stage", stage: "probe" });
    expect(next?.stage).toBe("probe");
  });

  it("marks failed terminal with the stable errorCode + message", () => {
    const next = applyRunEvent(base, { event: "failed", errorCode: "AUDIO_DECODE_FAILED", message: "bad wav" });
    expect(next).toMatchObject({
      status: "failed",
      terminal: "failed",
      errorCode: "AUDIO_DECODE_FAILED",
      errorMessage: "bad wav",
      attempts: 1,
    });
  });

  it("marks succeeded and cancelled terminal", () => {
    expect(applyRunEvent(base, { event: "succeeded" })?.terminal).toBe("succeeded");
    expect(applyRunEvent(base, { event: "cancelled" })?.terminal).toBe("cancelled");
  });

  it("seeds the base from a terminal event when there is no prior snapshot", () => {
    const failed = applyRunEvent(null, { event: "failed", errorCode: "ENGINE_UNAVAILABLE", message: "cap" });
    expect(failed).toMatchObject({
      status: "failed",
      stage: "queued",
      attempts: 0,
      errorCode: "ENGINE_UNAVAILABLE",
      errorMessage: "cap",
      terminal: "failed",
    });
    const succeeded = applyRunEvent(null, { event: "succeeded" });
    expect(succeeded).toMatchObject({ status: "succeeded", stage: "done", terminal: "succeeded" });
    const cancelled = applyRunEvent(null, { event: "cancelled" });
    expect(cancelled).toMatchObject({ status: "cancelled", stage: "done", terminal: "cancelled" });
  });

  it("a 'stage' event without a stage field keeps the prior stage (null prev falls to queued)", () => {
    expect(applyRunEvent(base, { event: "stage" })?.stage).toBe("detect");
    expect(applyRunEvent(null, { event: "stage" })?.stage).toBe("queued");
  });

  it("a failed event without string error fields stores null (never undefined)", () => {
    const next = applyRunEvent(base, { event: "failed" });
    expect(next?.errorCode).toBeNull();
    expect(next?.errorMessage).toBeNull();
    expect(next?.terminal).toBe("failed");
  });

  it("ignores 'open' and 'timeout' events", () => {
    expect(applyRunEvent(base, { event: "open", runId: "r_test" })).toBe(base);
    expect(applyRunEvent(base, { event: "timeout" })).toBe(base);
  });

  it("replays a mid-run history ending in failure (reload recovery)", () => {
    let state: RunStageState | null = runToStageState(queuedRun);
    for (const e of [
      { event: "stage", stage: "probe" },
      { event: "stage", stage: "detect" },
      { event: "stage", stage: "publish" },
      { event: "failed", errorCode: "ENGINE_UNAVAILABLE", message: "attempts cap 3 reached" },
    ]) {
      state = applyRunEvent(state, e);
    }
    expect(state).toMatchObject({
      status: "failed",
      stage: "publish",
      attempts: 0,
      errorCode: "ENGINE_UNAVAILABLE",
      terminal: "failed",
    });
  });
});

describe("isTerminalStatus", () => {
  it("recognises the terminal statuses", () => {
    for (const s of ["succeeded", "failed", "cancelled"]) expect(isTerminalStatus(s)).toBe(true);
    for (const s of ["queued", "claimed", "running"]) expect(isTerminalStatus(s)).toBe(false);
  });
});
