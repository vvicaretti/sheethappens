// Accessible artefact downloads: visible, keyboard
// focusable buttons in the score workspace trigger runArtefact downloads
// with stable filenames. Filename/mime mapping is pure and unit tested.
import type { ScoreRuntime } from "../runtime";

// "pdf" is a revision export gated on the server's pdfExport
// capability; the
// unconditional EXPORT_KINDS list stays MusicXML/MIDI, and the download
// plumbing remains kind-generic.
export type ExportKind = "musicxml" | "midi" | "midi_source" | "pdf";

export interface ArtefactDownload {
  kind: ExportKind;
  /** Accessible name — also the visible button text. */
  label: string;
  filename: string;
  /** Server mime (services/api/routers/runs.py artefact map). */
  mime: string;
}

/** Filenames are filesystem-safe: run ids are server-generated, but keep the
 * download working even if an id ever carries path/whitespace characters. */
export function safeRunId(runId: string): string {
  const safe = runId.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "");
  return safe || "run";
}

export function artefactDownload(runId: string, kind: ExportKind): ArtefactDownload {
  const base = `sheethappens-${safeRunId(runId)}`;
  const label = EXPORT_LABELS[kind];
  if (kind === "musicxml") {
    return { kind, label, filename: `${base}.musicxml`, mime: "application/vnd.recordare.musicxml+xml" };
  }
  if (kind === "pdf") {
    // run-level pdf artefacts only exist when a publish-side exporter ran;
    // the normal PDF path is the revision export below
    return { kind, label, filename: `${base}.pdf`, mime: "application/pdf" };
  }
  // `midi` is the EXPORTED score MIDI; `midi_source` is the byte-exact run
  // input copy recorded by the midi_import stage — the two kinds
  // must stay distinguishable in the download name.
  if (kind === "midi_source") {
    return { kind, label, filename: `${base}-source.mid`, mime: "audio/midi" };
  }
  return { kind, label, filename: `${base}.mid`, mime: "audio/midi" };
}

export const EXPORT_KINDS: readonly ExportKind[] = ["musicxml", "midi"];

/** One accessible name per kind — used as the visible text and aria-label. */
export const EXPORT_LABELS: Readonly<Record<ExportKind, string>> = {
  musicxml: "Download MusicXML",
  midi: "Download MIDI",
  midi_source: "Download MIDI (original)",
  pdf: "Download PDF",
};

/** Exports a run offers: MIDI-sourced runs additionally carry the byte-exact
 * `midi_source` artefact; audio runs have no such artefact, so
 * offering the button would only produce a 404. "pdf" appears only
 * when the server's pdfExport capability is true — it is a
 * revision export, regenerated from the saved revision on demand. */
export function exportKindsFor(midiSourced: boolean, pdfExport = false): readonly ExportKind[] {
  const kinds: ExportKind[] = [...EXPORT_KINDS];
  if (midiSourced) kinds.push("midi_source");
  if (pdfExport) kinds.push("pdf");
  return kinds;
}

/** Fetch, blob and click a download. Revokes the object URL afterwards. */
export async function downloadArtefact(api: Pick<ScoreRuntime, "runArtefact">, runId: string, kind: ExportKind): Promise<void> {
  const spec = artefactDownload(runId, kind);
  const bytes = await api.runArtefact(runId, kind);
  downloadBlob(bytes, spec);
}

/** Download names for a REVISION's regenerated exports: the
 * revision id is in the filename so an edited export can't be confused with
 * the run's published artefact. */
export type RevisionExportKind = "musicxml" | "midi" | "pdf";

export function revisionDownload(
  runId: string,
  revisionId: string,
  kind: RevisionExportKind,
): ArtefactDownload {
  const base = `sheethappens-${safeRunId(runId)}-${safeRunId(revisionId)}`;
  if (kind === "musicxml") {
    return { kind, label: EXPORT_LABELS.musicxml, filename: `${base}.musicxml`, mime: "application/vnd.recordare.musicxml+xml" };
  }
  if (kind === "pdf") {
    return { kind, label: EXPORT_LABELS.pdf, filename: `${base}.pdf`, mime: "application/pdf" };
  }
  return { kind, label: EXPORT_LABELS.midi, filename: `${base}.mid`, mime: "audio/midi" };
}

/** Fetch a revision's on-demand export and download it (same blob pattern). */
export async function downloadRevisionExport(
  api: Pick<ScoreRuntime, "revisionExport">,
  runId: string,
  revisionId: string,
  kind: RevisionExportKind,
): Promise<void> {
  const spec = revisionDownload(runId, revisionId, kind);
  const bytes = await api.revisionExport(runId, revisionId, kind);
  downloadBlob(bytes, spec);
}

function downloadBlob(bytes: ArrayBuffer, spec: ArtefactDownload): void {
  const url = URL.createObjectURL(new Blob([bytes], { type: spec.mime }));
  const a = document.createElement("a");
  a.href = url;
  a.download = spec.filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
