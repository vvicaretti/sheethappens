import { describe, expect, it } from "vitest";
import { effectiveRunStatus, latestRunFor, loadRunCache, recordRun } from "./runCache";

class FakeStorage {
  private map = new Map<string, string>();
  getItem(key: string): string | null {
    return this.map.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    this.map.set(key, value);
  }
}

const SETTINGS = { mode: "composition", bpm: 120, gridSubdivision: null, firstBeat: null } as const;

describe("runCache (client-side last-known-run cache)", () => {
  it("round-trips an observation", () => {
    const storage = new FakeStorage();
    recordRun(storage, "p_1", { runId: "r_1", status: "queued", settings: SETTINGS });
    expect(latestRunFor(storage, "p_1")).toMatchObject({ runId: "r_1", status: "queued" });
    expect(loadRunCache(storage)["p_1"]?.settings).toEqual(SETTINGS);
  });

  it("returns null for unknown projects and tolerates corrupt payloads", () => {
    const storage = new FakeStorage();
    expect(latestRunFor(storage, "p_x")).toBeNull();
    storage.setItem("sheetright.runCache.v1", "{not json");
    expect(loadRunCache(storage)).toEqual({});
  });

  it("keeps settings on later status-only observations of the same run", () => {
    const storage = new FakeStorage();
    recordRun(storage, "p_1", { runId: "r_1", status: "queued", settings: SETTINGS });
    recordRun(storage, "p_1", { runId: "r_1", status: "running" });
    const cached = latestRunFor(storage, "p_1");
    expect(cached?.status).toBe("running");
    expect(cached?.settings).toEqual(SETTINGS);
  });

  it("a non-terminal observation must not resurrect a terminal run of the same id", () => {
    const storage = new FakeStorage();
    recordRun(storage, "p_1", { runId: "r_1", status: "failed" });
    recordRun(storage, "p_1", { runId: "r_1", status: "queued" }); // stale SSE replay
    expect(latestRunFor(storage, "p_1")?.status).toBe("failed");
  });

  it("a new run id supersedes a terminal one", () => {
    const storage = new FakeStorage();
    recordRun(storage, "p_1", { runId: "r_1", status: "failed" });
    recordRun(storage, "p_1", { runId: "r_2", status: "queued", settings: SETTINGS });
    expect(latestRunFor(storage, "p_1")).toMatchObject({ runId: "r_2", status: "queued" });
  });

  it("tracks projects independently", () => {
    const storage = new FakeStorage();
    recordRun(storage, "p_1", { runId: "r_1", status: "succeeded" });
    recordRun(storage, "p_2", { runId: "r_2", status: "running" });
    expect(latestRunFor(storage, "p_1")?.status).toBe("succeeded");
    expect(latestRunFor(storage, "p_2")?.status).toBe("running");
  });

  it("a non-terminal GET /projects/{pid}/runs result must not resurrect a terminal cached run", () => {
    const cached = { runId: "r_1", status: "succeeded", settings: null, updatedAt: "t" };
    expect(effectiveRunStatus(cached, { runId: "r_1", status: "running" })).toBe(cached);
    expect(effectiveRunStatus(cached, { runId: "r_1", status: "queued" })).toBe(cached);
  });

  it("a terminal GET result supersedes a non-terminal cached run of the same id", () => {
    const cached = { runId: "r_1", status: "queued", settings: null, updatedAt: "t" };
    const merged = effectiveRunStatus(cached, { runId: "r_1", status: "succeeded" });
    expect(merged).toMatchObject({ runId: "r_1", status: "succeeded" });
  });

  it("a new run id supersedes the cached entry and drops its settings", () => {
    const cached = { runId: "r_1", status: "failed", settings: SETTINGS, updatedAt: "t" };
    expect(effectiveRunStatus(cached, { runId: "r_2", status: "queued" })).toMatchObject({
      runId: "r_2",
      status: "queued",
      settings: null,
    });
  });

  it("keeps settings when the fresh result is for the cached run, and falls back to the cache when the API has no runs", () => {
    const cached = { runId: "r_1", status: "running", settings: SETTINGS, updatedAt: "t" };
    expect(effectiveRunStatus(cached, { runId: "r_1", status: "failed" })?.settings).toEqual(SETTINGS);
    expect(effectiveRunStatus(cached, null)).toBe(cached);
    expect(effectiveRunStatus(null, null)).toBeNull();
    expect(effectiveRunStatus(null, { runId: "r_9", status: "queued" })).toMatchObject({
      runId: "r_9",
      status: "queued",
    });
  });
});
