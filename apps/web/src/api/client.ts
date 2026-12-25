// Typed API client generated against services/api OpenAPI.
import type { paths } from "./schema";
import type { CanonicalScoreDoc, EditOp } from "../pages/editing";

type Project = {
  id: string;
  title: string | null;
  createdAt: string;
  updatedAt: string;
};
type RunCreated = { id: string; projectId: string; status: string };

/** RunCreate body (services/api/routers/runs.py): mode is composition|performance,
 * bpm 20–400, gridSubdivision 1–64 and must divide 960, firstBeat
 * is the performance-seconds timestamp of the score's beat 1 (earlier notes are skipped). */
export interface RunSettings {
  mode: "composition" | "performance";
  bpm: number | null;
  gridSubdivision: number | null;
  firstBeat: number | null;
}
export type Run = {
  id: string;
  projectId: string;
  /** Paired audio asset (runs.asset_id) — null for MIDI-only runs. */
  assetId: string | null;
  /** MIDI note source (runs.midi_asset_id) — non-null marks a MIDI-sourced run
   * whose stage order and artefact set differ (no `normalised`). */
  midiAssetId: string | null;
  status: string;
  stage: string;
  attempts: number;
  engine: { name: string | null; version: string | null };
  /** Creation settings persisted server-side (RunOut.settings). */
  settings: RunSettings | null;
  errorCode: string | null;
  errorMessage: string | null;
  createdAt: string;
  finishedAt: string | null;
};
type AssetCreated = {
  id: string;
  projectId: string;
  /** Server-side classification from the x-filename extension (routers/assets.py):
   * .mid/.midi → "midi", anything else → "original" audio. */
  kind: "midi" | "original";
  checksumSha256: string;
  sizeBytes: number;
};

export interface ProblemBody {
  code: string;
  message: string;
}

export interface Revision {
  name?: string | null;
  id: string;
  runId: string;
  parentRevisionId: string | null;
  kind: "original" | "edit";
  baseVersion: number;
  schemaVersion: string;
  createdAt: string;
}

export interface RevisionDetail extends Revision {
  /** The new revision's canonical document (only on POST create). */
  canonical: CanonicalScoreDoc;
}

export class ApiProblem extends Error {
  constructor(readonly status: number, readonly body: ProblemBody) {
    super(`${body.code}: ${body.message}`);
  }
}

export class SheethappensApi {
  constructor(private base = "") {}

  private async unwrap<T>(response: Response): Promise<T> {
    if (!response.ok) {
      const body = (await response.json().catch(() => ({ code: "UNKNOWN", message: response.statusText }))) as ProblemBody;
      throw new ApiProblem(response.status, body);
    }
    return (await response.json()) as T;
  }

  async capabilities(): Promise<Record<string, unknown>> {
    const r = await fetch(`${this.base}/api/v1/system/capabilities`);
    return this.unwrap<Record<string, unknown>>(r);
  }

  async listProjects(): Promise<Project[]> {
    const r = await fetch(`${this.base}/api/v1/projects`);
    return this.unwrap<Project[]>(r);
  }

  async createProject(title: string | null): Promise<Project> {
    const r = await fetch(`${this.base}/api/v1/projects`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    return this.unwrap<Project>(r);
  }

  async deleteProject(pid: string): Promise<void> {
    const r = await fetch(`${this.base}/api/v1/projects/${pid}`, { method: "DELETE" });
    if (!r.ok) throw new ApiProblem(r.status, await r.json() as ProblemBody);
  }

  async uploadAsset(pid: string, file: File, onProgress?: (sent: number) => void): Promise<AssetCreated> {
    // binary upload via XHR (progress) — browser MIME not trusted
    return new Promise<AssetCreated>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${this.base}/api/v1/projects/${pid}/assets`);
      xhr.setRequestHeader("X-Filename", file.name);
      xhr.upload.onprogress = (e) => onProgress?.(e.loaded);
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(JSON.parse(xhr.responseText) as AssetCreated);
        } else {
          reject(new ApiProblem(xhr.status, JSON.parse(xhr.responseText || "{}") as ProblemBody));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.send(file);
    });
  }

  async createRun(pid: string, settings: RunSettings): Promise<RunCreated> {
    const r = await fetch(`${this.base}/api/v1/projects/${pid}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    });
    return this.unwrap<RunCreated>(r);
  }

  async getRun(runId: string): Promise<Run> {
    const r = await fetch(`${this.base}/api/v1/runs/${runId}`);
    return this.unwrap<Run>(r);
  }

  /** GET /projects/{pid}/runs (services/api/routers/runs.py): newest first. */
  async listRuns(pid: string): Promise<Run[]> {
    const r = await fetch(`${this.base}/api/v1/projects/${pid}/runs`);
    return this.unwrap<Run[]>(r);
  }

  assetContentUrl(assetId: string): string {
    return `${this.base}/api/v1/assets/${encodeURIComponent(assetId)}/content`;
  }

  async assetContent(assetId: string): Promise<ArrayBuffer> {
    const r = await fetch(this.assetContentUrl(assetId));
    if (!r.ok) throw new ApiProblem(r.status, await r.json() as ProblemBody);
    return r.arrayBuffer();
  }

  async runArtefact(runId: string, kind: string): Promise<ArrayBuffer> {
    const r = await fetch(`${this.base}/api/v1/runs/${runId}/artefacts/${kind}`);
    if (!r.ok) throw new ApiProblem(r.status, await r.json() as ProblemBody);
    return r.arrayBuffer();
  }

  /** Score revision (services/api/routers/revisions.py): kind is
   * 'original' (seeded lazily from the run's score artefact) or 'edit'. */
  async listRevisions(runId: string): Promise<Revision[]> {
    const r = await fetch(`${this.base}/api/v1/runs/${runId}/revisions`);
    return this.unwrap<Revision[]>(r);
  }

  /** Creates an 'edit' revision: ops are applied SERVER-SIDE against the
   * parent's canonical JSON; 409 REVISION_CONFLICT on stale baseVersion
   * (never last-write-wins), 422 EDIT_VALIDATION_FAILED on invalid ops.
   * clientOpId makes retries idempotent: a
   * (run, clientOpId) hit replays the stored revision with 200. */
  async createRevision(
    runId: string,
    body: {
      parentRevisionId: string;
      baseVersion: number;
      operations: EditOp[];
      clientOpId?: string;
    },
  ): Promise<RevisionDetail> {
    const r = await fetch(`${this.base}/api/v1/runs/${runId}/revisions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return this.unwrap<RevisionDetail>(r);
  }

  async importMusicXml(runId: string, parentId: string, file: File): Promise<Revision> {
    const response = await fetch(`${this.base}/api/v1/runs/${runId}/revisions/${parentId}/musicxml`, {
      method: "POST",
      headers: { "Content-Type": "application/vnd.recordare.musicxml+xml" },
      body: file,
    });
    return this.unwrap<Revision>(response);
  }

  async renameRevision(runId: string, revisionId: string, name: string): Promise<Revision> {
    const response = await fetch(`${this.base}/api/v1/runs/${runId}/revisions/${revisionId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    return this.unwrap<Revision>(response);
  }

  /** The revision's canonical JSON (the document of record). */
  async revisionDocument(runId: string, revisionId: string): Promise<CanonicalScoreDoc> {
    const r = await fetch(
      `${this.base}/api/v1/runs/${runId}/revisions/${revisionId}/document`,
    );
    return this.unwrap<CanonicalScoreDoc>(r);
  }

  /** MusicXML/MIDI/PDF regenerated on demand from the revision's canonical
   * JSON; "pdf" only when the server's pdfExport capability is true
   *. */
  async revisionExport(
    runId: string,
    revisionId: string,
    kind: "musicxml" | "midi" | "pdf",
  ): Promise<ArrayBuffer> {
    const r = await fetch(
      `${this.base}/api/v1/runs/${runId}/revisions/${revisionId}/exports/${kind}`,
    );
    if (!r.ok) throw new ApiProblem(r.status, await r.json() as ProblemBody);
    return r.arrayBuffer();
  }

  /** SSE stage events; resolves when the run reaches a terminal event. */
  subscribeRun(runId: string, onEvent: (e: { event: string; [k: string]: unknown }) => void): EventSource {
    const es = new EventSource(`${this.base}/api/v1/runs/${runId}/events`);
    es.onmessage = (m) => {
      const parsed = JSON.parse(m.data) as { event: string; [k: string]: unknown };
      onEvent(parsed);
      if (["succeeded", "failed", "cancelled"].includes(parsed.event)) es.close();
    };
    return es;
  }
}
