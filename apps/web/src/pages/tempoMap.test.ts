import { describe, expect, it } from "vitest";
import { gateVerdict, parseTempoMap, tempoMapGate, type TempoMapSegment } from "./tempoMap";

const seg = (over: Partial<TempoMapSegment> = {}): TempoMapSegment => ({
  startSec: 0,
  endSec: 3.5,
  bpm: 120,
  noteCount: 8,
  weak: false,
  ...over,
});

describe("tempoMapGate (client mirror of services/pipeline/tempo.py tempo_map_quality)", () => {
  it("passes a confident map with enough evidence", () => {
    expect(tempoMapGate([seg()])).toEqual({ ok: true, reasons: [] });
  });

  it("fails on a weak segment", () => {
    const gate = tempoMapGate([seg({ noteCount: 1, weak: true }), seg({ startSec: 6 })]);
    expect(gate.ok).toBe(false);
    expect(gate.reasons.some((r) => r.includes("weak"))).toBe(true);
  });

  it("fails below the evidence floor (8 notes)", () => {
    const gate = tempoMapGate([seg({ noteCount: 6 })]);
    expect(gate.ok).toBe(false);
    expect(gate.reasons[0]).toContain("notated notes");
  });

  it("fails on out-of-musical-range segment tempos", () => {
    const gate = tempoMapGate([seg({ bpm: 400 })]);
    expect(gate.ok).toBe(false);
    expect(gate.reasons[0]).toContain("musical range");
  });

  it("fails an empty map", () => {
    expect(tempoMapGate([])).toEqual({ ok: false, reasons: ["no tempo evidence"] });
  });
});

describe("gateVerdict (published quality block vs recomputed mirror)", () => {
  it("prefers the published quality block (server truth)", () => {
    const artefact = parseTempoMap(
      new TextEncoder().encode(
        JSON.stringify({ segments: [seg()], quality: { ok: false, reasons: ["published reason"] } }),
      ).buffer as ArrayBuffer,
    );
    expect(gateVerdict(artefact)).toEqual({ ok: false, reasons: ["published reason"] });
  });

  it("recomputes from segments for legacy artefacts without quality", () => {
    const artefact = parseTempoMap(
      new TextEncoder().encode(JSON.stringify({ segments: [seg()] })).buffer as ArrayBuffer,
    );
    expect(gateVerdict(artefact)).toEqual({ ok: true, reasons: [] });
  });

  it("rejects a malformed artefact", () => {
    expect(() => parseTempoMap(new TextEncoder().encode("{}").buffer as ArrayBuffer)).toThrow();
  });
});
