import { describe, expect, it } from "vitest";
import {
  artefactDownload,
  exportKindsFor,
  EXPORT_KINDS,
  EXPORT_LABELS,
  revisionDownload,
  safeRunId,
} from "./exports";

describe("artefactDownload (accessible export naming/mime)", () => {
  it("maps each export kind to a filename and the server mime", () => {
    expect(artefactDownload("r_1", "musicxml")).toEqual({
      kind: "musicxml",
      label: "Download MusicXML",
      filename: "sheethappens-r_1.musicxml",
      mime: "application/vnd.recordare.musicxml+xml",
    });
    expect(artefactDownload("r_1", "midi")).toEqual({
      kind: "midi",
      label: "Download MIDI",
      filename: "sheethappens-r_1.mid",
      mime: "audio/midi",
    });
    // midi_source: byte-exact run input copy — distinct name from
    // the exported score MIDI so the two never collide in the downloads dir
    expect(artefactDownload("r_1", "midi_source")).toEqual({
      kind: "midi_source",
      label: "Download MIDI (original)",
      filename: "sheethappens-r_1-source.mid",
      mime: "audio/midi",
    });
  });

  it("does not advertise pdf unconditionally", () => {
    // the unconditional list stays MusicXML/MIDI; "pdf" is appended by
    // exportKindsFor only when the server's pdfExport capability is true
    expect(EXPORT_KINDS).not.toContain("pdf");
  });

  it("names revision exports with the revision id so an edited export can't be confused with the run artefact", () => {
    expect(revisionDownload("r_1", "sv_ab12cd34ef56", "musicxml")).toEqual({
      kind: "musicxml",
      label: "Download MusicXML",
      filename: "sheethappens-r_1-sv_ab12cd34ef56.musicxml",
      mime: "application/vnd.recordare.musicxml+xml",
    });
    expect(revisionDownload("r_1", "sv_ab12cd34ef56", "midi")).toEqual({
      kind: "midi",
      label: "Download MIDI",
      filename: "sheethappens-r_1-sv_ab12cd34ef56.mid",
      mime: "audio/midi",
    });
    // pdf is a revision export: regenerated from the saved
    // revision, named with the revision id, served as application/pdf
    expect(revisionDownload("r_1", "sv_ab12cd34ef56", "pdf")).toEqual({
      kind: "pdf",
      label: "Download PDF",
      filename: "sheethappens-r_1-sv_ab12cd34ef56.pdf",
      mime: "application/pdf",
    });
  });

  it("exposes one stable accessible name per kind", () => {
    expect(EXPORT_KINDS).toEqual(["musicxml", "midi"]);
    for (const kind of EXPORT_KINDS) {
      expect(EXPORT_LABELS[kind]).toMatch(/^Download /);
      expect(artefactDownload("r_1", kind).label).toBe(EXPORT_LABELS[kind]);
    }
    expect(EXPORT_LABELS.midi_source).toMatch(/^Download /);
    expect(artefactDownload("r_1", "midi_source").label).toBe(EXPORT_LABELS.midi_source);
  });
});

describe("exportKindsFor (run-shape-aware export list)", () => {
  it("offers midi_source only for MIDI-sourced runs", () => {
    expect(exportKindsFor(false)).toEqual(["musicxml", "midi"]);
    expect(exportKindsFor(true)).toEqual(["musicxml", "midi", "midi_source"]);
  });

  it("offers pdf only when the server's pdfExport capability is true", () => {
    expect(exportKindsFor(false, false)).toEqual(["musicxml", "midi"]);
    expect(exportKindsFor(false, true)).toEqual(["musicxml", "midi", "pdf"]);
    expect(exportKindsFor(true, true)).toEqual(["musicxml", "midi", "midi_source", "pdf"]);
    // default keeps the pre-pdf call signature working
    expect(exportKindsFor(true)).toEqual(["musicxml", "midi", "midi_source"]);
  });
});

describe("safeRunId (filesystem-safe download names)", () => {
  it("keeps ordinary run ids intact", () => {
    expect(safeRunId("r_abc-123.4")).toBe("r_abc-123.4");
  });

  it("replaces path separators, whitespace and control characters", () => {
    expect(safeRunId("a/b\\c d:e")).toBe("a_b_c_d_e");
    expect(safeRunId("\u0000x")).toBe("x");
  });

  it("never yields an empty filename segment", () => {
    expect(safeRunId("///")).toBe("run");
    expect(safeRunId("")).toBe("run");
  });
});
