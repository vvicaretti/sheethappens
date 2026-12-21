// Unit tests for the hand-maintained API client: happy paths and structured
// error shapes for the fetch endpoints, XHR upload progress, and the SSE
// subscribeRun lifecycle — all against stubbed globals (no network).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProblem, SheethappensApi, type RevisionDetail } from "./client";
import type { CanonicalScoreDoc } from "../pages/editing";

// --- global stubs -------------------------------------------------------------

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  onmessage: ((m: { data: string }) => void) | null = null;
  onerror: ((e: unknown) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  close(): void {
    this.closed = true;
  }

  /** Server push: one JSON message. */
  emit(event: unknown): void {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

class FakeXHR {
  static instances: FakeXHR[] = [];
  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: unknown = null;
  status = 0;
  responseText = "";
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  upload: { onprogress: ((e: { loaded: number }) => void) | null } = {
    onprogress: null,
  };

  constructor() {
    FakeXHR.instances.push(this);
  }

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string): void {
    this.headers[name] = value;
  }

  send(body: unknown): void {
    this.body = body;
  }

  finish(status: number, responseText: string): void {
    this.status = status;
    this.responseText = responseText;
    this.onload?.();
  }

  fail(): void {
    this.onerror?.();
  }
}

const fetchMock = vi.fn<(input: unknown, init?: unknown) => Promise<Response>>();

function ok(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

function problem(status: number, body: { code: string; message: string }): Response {
  return new Response(JSON.stringify(body), { status });
}

beforeEach(() => {
  FakeEventSource.instances = [];
  FakeXHR.instances = [];
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("XMLHttpRequest", FakeXHR);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// --- fixtures ------------------------------------------------------------------

const run = {
  id: "r_1",
  projectId: "p_1",
  assetId: "a_1",
  midiAssetId: null,
  status: "queued",
  stage: "queued",
  attempts: 0,
  engine: { name: "engine", version: "1" },
  settings: { mode: "composition", bpm: null, gridSubdivision: null, firstBeat: null },
  errorCode: null,
  errorMessage: null,
  createdAt: "2026-01-01T00:00:00Z",
  finishedAt: null,
};

const revisionDetail: RevisionDetail = {
  id: "rev_2",
  runId: "r_1",
  parentRevisionId: "rev_1",
  kind: "edit",
  baseVersion: 1,
  schemaVersion: "canonical-score-1",
  createdAt: "2026-01-01T00:00:00Z",
  canonical: { schemaVersion: "canonical-score-1" } as CanonicalScoreDoc,
};

const newApi = () => new SheethappensApi("");

describe("fetch endpoints (happy + structured errors)", () => {
  it("capabilities/listProjects/createProject hit their routes and unwrap JSON", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(ok({ pdfExport: true }));
    await expect(api.capabilities()).resolves.toEqual({ pdfExport: true });
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/system/capabilities");

    fetchMock.mockResolvedValueOnce(ok([{ id: "p_1", title: "T", createdAt: "c", updatedAt: "u" }]));
    await expect(api.listProjects()).resolves.toHaveLength(1);
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/projects");

    fetchMock.mockResolvedValueOnce(ok({ id: "p_2", title: null, createdAt: "c", updatedAt: "u" }));
    await expect(api.createProject(null)).resolves.toMatchObject({ id: "p_2" });
    const [url, init] = fetchMock.mock.lastCall!;
    expect(url).toBe("/api/v1/projects");
    expect(init).toMatchObject({ method: "POST", body: JSON.stringify({ title: null }) });
  });

  it("deleteProject tolerates 204 and raises ApiProblem on failure", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(api.deleteProject("p_1")).resolves.toBeUndefined();

    fetchMock.mockResolvedValueOnce(problem(404, { code: "PROJECT_NOT_FOUND", message: "no such project" }));
    await expect(api.deleteProject("p_x")).rejects.toMatchObject({
      status: 404,
      body: { code: "PROJECT_NOT_FOUND", message: "no such project" },
    });
  });

  it("createRun posts settings JSON to the run route", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(ok({ id: "r_9", projectId: "p_1", status: "queued" }));
    const settings = { mode: "performance", bpm: 120, gridSubdivision: 2, firstBeat: null } as const;
    await expect(api.createRun("p_1", settings)).resolves.toMatchObject({ id: "r_9" });
    const [url, init] = fetchMock.mock.lastCall!;
    expect(url).toBe("/api/v1/projects/p_1/runs");
    expect(init).toMatchObject({ method: "POST", body: JSON.stringify(settings) });
  });

  it("getRun/listRuns unwrap Run shapes", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(ok(run));
    await expect(api.getRun("r_1")).resolves.toMatchObject({ id: "r_1" });
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/runs/r_1");

    fetchMock.mockResolvedValueOnce(ok([run]));
    await expect(api.listRuns("p_1")).resolves.toHaveLength(1);
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/projects/p_1/runs");
  });

  it("unwrap turns a problem response into ApiProblem(code, body)", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(
      problem(409, { code: "REVISION_CONFLICT", message: "stale baseVersion" }),
    );
    const err = await api.getRun("r_1").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiProblem);
    const apiProblem = err as ApiProblem;
    expect(apiProblem.status).toBe(409);
    expect(apiProblem.body).toEqual({ code: "REVISION_CONFLICT", message: "stale baseVersion" });
    expect(apiProblem.message).toBe("REVISION_CONFLICT: stale baseVersion");
  });

  it("unwrap falls back to UNKNOWN/statusText when the error body is not JSON", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(new Response("<html>boom</html>", { status: 502, statusText: "Bad Gateway" }));
    const err = (await api.getRun("r_1").catch((e: unknown) => e)) as ApiProblem;
    expect(err).toBeInstanceOf(ApiProblem);
    expect(err.body).toEqual({ code: "UNKNOWN", message: "Bad Gateway" });
    expect(err.status).toBe(502);
  });

  it("revisions: list/create/document unwrap their shapes", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(ok([{ id: "rev_1", kind: "original" }]));
    await expect(api.listRevisions("r_1")).resolves.toHaveLength(1);
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/runs/r_1/revisions");

    fetchMock.mockResolvedValueOnce(ok(revisionDetail));
    const ops = [{ type: "setPitch", noteId: "sn_1", pitch: 66 }] as const;
    await expect(
      api.createRevision("r_1", {
        parentRevisionId: "rev_1",
        baseVersion: 1,
        operations: [...ops],
        clientOpId: "co_x",
      }),
    ).resolves.toMatchObject({ id: "rev_2" });
    const [url, init] = fetchMock.mock.lastCall!;
    expect(url).toBe("/api/v1/runs/r_1/revisions");
    expect(init).toMatchObject({
      method: "POST",
      body: JSON.stringify({
        parentRevisionId: "rev_1",
        baseVersion: 1,
        operations: [...ops],
        clientOpId: "co_x",
      }),
    });

    fetchMock.mockResolvedValueOnce(ok({ schemaVersion: "canonical-score-1" }));
    await expect(api.revisionDocument("r_1", "rev_2")).resolves.toMatchObject({
      schemaVersion: "canonical-score-1",
    });
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/runs/r_1/revisions/rev_2/document");
  });
});

describe("binary artefacts (asset/run/revision exports)", () => {
  it("assetContent/runArtefact/revisionExport return the body bytes", async () => {
    const api = newApi();
    const bytes = new Uint8Array([1, 2, 3]);
    for (const [call, url] of [
      [
        () => api.assetContent("a_1"),
        "/api/v1/assets/a_1/content",
      ],
      [() => api.runArtefact("r_1", "score"), "/api/v1/runs/r_1/artefacts/score"],
      [
        () => api.revisionExport("r_1", "rev_2", "midi"),
        "/api/v1/runs/r_1/revisions/rev_2/exports/midi",
      ],
    ] as const) {
      fetchMock.mockResolvedValueOnce(new Response(bytes));
      const buf = await call();
      expect(new Uint8Array(buf)).toEqual(bytes);
      expect(fetchMock.mock.lastCall![0]).toBe(url);
    }
  });

  it("asset/run/revision-export errors raise ApiProblem from the problem body", async () => {
    const api = newApi();
    fetchMock.mockResolvedValueOnce(problem(404, { code: "ASSET_NOT_FOUND", message: "gone" }));
    await expect(api.assetContent("a_x")).rejects.toMatchObject({
      status: 404,
      body: { code: "ASSET_NOT_FOUND", message: "gone" },
    });

    fetchMock.mockResolvedValueOnce(problem(404, { code: "ARTEFACT_NOT_FOUND", message: "gone" }));
    await expect(api.runArtefact("r_x", "score")).rejects.toMatchObject({ status: 404 });

    fetchMock.mockResolvedValueOnce(problem(422, { code: "EXPORT_FAILED", message: "no pdf capability" }));
    await expect(api.revisionExport("r_1", "rev_2", "pdf")).rejects.toMatchObject({
      body: { code: "EXPORT_FAILED" },
    });
  });
});

describe("uploadAsset (binary XHR with progress)", () => {
  const file = new File([new Uint8Array([9, 9])], "take.webm", { type: "audio/webm" });

  it("posts the file with the X-Filename header and reports progress", async () => {
    const api = newApi();
    const progress: number[] = [];
    const pending = api.uploadAsset("p_1", file, (sent) => progress.push(sent));
    const xhr = FakeXHR.instances[0]!;
    expect(xhr.method).toBe("POST");
    expect(xhr.url).toBe("/api/v1/projects/p_1/assets");
    expect(xhr.headers["X-Filename"]).toBe("take.webm");
    expect(xhr.body).toBe(file);

    xhr.upload.onprogress?.({ loaded: 9 });
    xhr.finish(201, JSON.stringify({ id: "a_1", projectId: "p_1", kind: "original", checksumSha256: "x", sizeBytes: 2 }));
    const asset = await pending;
    expect(asset).toMatchObject({ id: "a_1", kind: "original" });
    expect(progress).toEqual([9]);
  });

  it("rejects with ApiProblem carrying the parsed problem body on error status", async () => {
    const api = newApi();
    const pending = api.uploadAsset("p_1", file);
    const xhr = FakeXHR.instances[0]!;
    xhr.finish(413, JSON.stringify({ code: "ASSET_TOO_LARGE", message: "too big" }));
    await expect(pending).rejects.toMatchObject({
      status: 413,
      body: { code: "ASSET_TOO_LARGE", message: "too big" },
    });
  });

  it("rejects with 'network error' when the request fails before a response", async () => {
    const api = newApi();
    const pending = api.uploadAsset("p_1", file);
    FakeXHR.instances[0]!.fail();
    await expect(pending).rejects.toThrow(/network error/);
  });

  it("an error status with an empty body still yields a (sparse) ApiProblem", async () => {
    const api = newApi();
    const pending = api.uploadAsset("p_1", file);
    const xhr = FakeXHR.instances[0]!;
    xhr.finish(500, "");
    const err = (await pending.catch((e: unknown) => e)) as ApiProblem;
    expect(err.status).toBe(500);
    expect(err.body).toEqual({}); // empty body parses as {}
  });
});

describe("subscribeRun (SSE lifecycle)", () => {
  it("streams parsed events and closes only on a terminal event", () => {
    const api = newApi();
    const events: unknown[] = [];
    const es = api.subscribeRun("r_1", (e) => events.push(e));
    expect(es).toBeInstanceOf(FakeEventSource);
    const conn = FakeEventSource.instances[0]!;
    expect(conn.url).toBe("/api/v1/runs/r_1/events");
    expect(conn.closed).toBe(false);

    conn.emit({ event: "stage", stage: "detect" });
    conn.emit({ event: "failed", errorCode: "ENGINE_UNAVAILABLE", message: "cap reached" });
    expect(events).toEqual([
      { event: "stage", stage: "detect" },
      { event: "failed", errorCode: "ENGINE_UNAVAILABLE", message: "cap reached" },
    ]);
    expect(conn.closed).toBe(true); // "failed" is terminal
  });

  it("closes on succeeded and cancelled too, and stays open on non-terminal events", () => {
    const api = newApi();
    for (const terminal of ["succeeded", "cancelled"]) {
      FakeEventSource.instances = [];
      api.subscribeRun("r_1", () => {});
      const es = FakeEventSource.instances[0]!;
      es.emit({ event: "stage", stage: "publish" });
      expect(es.closed).toBe(false);
      es.emit({ event: terminal });
      expect(es.closed).toBe(true);
    }
  });
});
