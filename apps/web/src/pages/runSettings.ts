// Submission-settings parsing for the explicit two-step submit: the form
// keeps raw strings; numbers are validated against the RunCreate contract
// (services/api/routers/runs.py — bpm 20–400, gridSubdivision 1–64 dividing
// 960, firstBeat ≥ 0 seconds) before POSTing, mirroring the
// backend's rules.
import type { RunSettings } from "../api/client";

export type ParsedSettings = { ok: true; settings: RunSettings } | { ok: false; error: string };

export function parseRunSettings(
  mode: string,
  bpm: string,
  grid: string,
  firstBeat: string = "",
): ParsedSettings {
  if (mode !== "composition" && mode !== "performance") {
    return { ok: false, error: `unknown mode: ${mode}` };
  }
  let parsedFirstBeat: number | null = null;
  if (firstBeat.trim() !== "") {
    parsedFirstBeat = Number(firstBeat);
    if (!Number.isFinite(parsedFirstBeat) || parsedFirstBeat < 0 || parsedFirstBeat > 3600) {
      return { ok: false, error: "first beat must be a timestamp in seconds between 0 and 3600" };
    }
  }
  let parsedBpm: number | null = null;
  if (bpm.trim() !== "") {
    parsedBpm = Number(bpm);
    if (!Number.isFinite(parsedBpm) || parsedBpm < 20 || parsedBpm > 400) {
      return { ok: false, error: "BPM must be between 20 and 400" };
    }
  }
  let parsedGrid: number | null = null;
  if (grid.trim() !== "") {
    parsedGrid = Number(grid);
    if (!Number.isInteger(parsedGrid) || parsedGrid < 1 || parsedGrid > 64) {
      return { ok: false, error: "grid subdivision must be an integer between 1 and 64" };
    }
    if (960 % parsedGrid !== 0) {
      return { ok: false, error: `grid subdivision ${parsedGrid} must divide 960` };
    }
  }
  return {
    ok: true,
    settings: { mode, bpm: parsedBpm, gridSubdivision: parsedGrid, firstBeat: parsedFirstBeat },
  };
}
