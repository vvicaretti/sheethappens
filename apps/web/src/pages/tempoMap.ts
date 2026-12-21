// Client mirror of the run's `tempo_map` artefact and
// of the auto-tempo quality gate. The gate is DECIDED server-side
// (services/pipeline/tempo.py tempo_map_quality, published in the artefact's
// `quality` block) and mirrored here so the sheet view can label automatic
// vs fixed-tempo playback from the same evidence without a second endpoint.
// Keep the two in step — the mirror's rules and thresholds are identical.
//
// Legacy artefacts published before the gate carry no `quality` key; the
// mirror recomputes the verdict from the segments in that case, which for
// those artefacts yields the same verdict the server would publish today.

export interface TempoMapSegment {
  startSec: number;
  endSec: number;
  bpm: number;
  noteCount: number;
  weak: boolean;
  curve?: [number, number][];
}

export interface TempoMapQuality {
  ok: boolean;
  reasons: string[];
}

export interface TempoMapArtefact {
  segments: TempoMapSegment[];
  quality?: TempoMapQuality;
}

/** Same floor as services/pipeline/tempo.py _GATE_MIN_TOTAL_NOTES. */
const GATE_MIN_TOTAL_NOTES = 8;
/** Same musical range as services/pipeline/tempo.py _BPM_RANGE. */
const BPM_RANGE: [number, number] = [40.0, 240.0];

/** The auto-tempo quality gate, mirrored from services/pipeline/tempo.py:
 * a map is trusted when it has segments, enough total evidence (≥ 8 notes),
 * no weak segment, and every segment bpm inside the musical 40–240 range.
 * Failing reasons are one-liners; reasons[0] is the fixed-tempo fallback
 * explanation the sheet view shows. */
export function tempoMapGate(segments: TempoMapSegment[]): TempoMapQuality {
  const reasons: string[] = [];
  if (segments.length === 0) {
    reasons.push("no tempo evidence");
  } else {
    const total = segments.reduce((sum, s) => sum + s.noteCount, 0);
    if (total < GATE_MIN_TOTAL_NOTES) {
      reasons.push(`only ${total} notated notes (need ≥ ${GATE_MIN_TOTAL_NOTES})`);
    }
    const weak = segments.filter((s) => s.weak).length;
    if (weak > 0) {
      reasons.push(`${weak} of ${segments.length} segments have weak tempo evidence`);
    }
    if (segments.some((s) => !(s.bpm >= BPM_RANGE[0] && s.bpm <= BPM_RANGE[1]))) {
      reasons.push(
        `segment tempo outside the musical range ${BPM_RANGE[0].toFixed(0)}–${BPM_RANGE[1].toFixed(0)} bpm`,
      );
    }
  }
  return { ok: reasons.length === 0, reasons };
}

export function parseTempoMap(bytes: ArrayBuffer): TempoMapArtefact {
  const parsed = JSON.parse(new TextDecoder().decode(bytes)) as TempoMapArtefact;
  if (!Array.isArray(parsed.segments)) throw new Error("tempo map: no segments");
  return parsed;
}

/** The verdict the sheet view acts on: the published quality block when
 * present (server truth), else the recomputed mirror (legacy artefacts). */
export function gateVerdict(artefact: TempoMapArtefact): TempoMapQuality {
  return artefact.quality ?? tempoMapGate(artefact.segments);
}
