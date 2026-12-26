export interface BrowserScoreSettings {
  bpm: number;
  gridSubdivision: 2 | 4 | 8 | 16;
}

export const DEFAULT_SCORE_SETTINGS: BrowserScoreSettings = { bpm: 120, gridSubdivision: 4 };

export function parseBrowserScoreSettings(value: unknown): BrowserScoreSettings {
  if (!value || typeof value !== "object" || !("bpm" in value) || !("gridSubdivision" in value)) {
    throw new Error("Invalid browser score settings.");
  }
  const { bpm, gridSubdivision } = value;
  if (typeof bpm !== "number" || !Number.isFinite(bpm) || bpm < 20 || bpm > 400
    || (gridSubdivision !== 2 && gridSubdivision !== 4 && gridSubdivision !== 8 && gridSubdivision !== 16)) {
    throw new Error("Choose a tempo between 20 and 400 BPM and a supported grid.");
  }
  return { bpm, gridSubdivision };
}
