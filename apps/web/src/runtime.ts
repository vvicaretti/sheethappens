import { SheethappensApi } from "./api/client";

/** Operations shared by the Compose and Freenet workspaces. */
export interface WorkspaceRuntime extends Pick<SheethappensApi,
  | "capabilities"
  | "listProjects" | "createProject" | "deleteProject"
  | "uploadAsset" | "assetContent" | "assetContentUrl"
  | "createRun" | "getRun" | "listRuns" | "runArtefact"
  | "listRevisions" | "createRevision" | "importMusicXml"
  | "renameRevision" | "revisionDocument" | "revisionExport"
> {
  subscribeRun(
    runId: string,
    onEvent: (event: { event: string; [key: string]: unknown }) => void,
  ): { close(): void };
}

export type ScoreRuntime = Pick<WorkspaceRuntime,
  | "capabilities" | "assetContent" | "runArtefact"
  | "listRevisions" | "createRevision" | "importMusicXml"
  | "renameRevision" | "revisionDocument" | "revisionExport"
>;

export const runtime: WorkspaceRuntime = new SheethappensApi();
