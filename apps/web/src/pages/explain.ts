export const CONCEPTS: Record<string, string> = {
  sheet: "A sheet is one generated, correctable score — the end result of a run.",
  project: "A project holds your original takes and every run made from them.",
  run: "A run is one transcription attempt: the engine reads a take and produces a score.",
  engine: "The engine is the transcription model that turns audio or MIDI into notes.",
  bpm: "Leave blank to estimate a steady tempo from the recording. Enter a BPM to set it yourself.",
  mode: "Composition writes a score from audio. Performance transcribes a MIDI take you played.",
  warning: "A warning flags a spot the engine was unsure about — worth a look, not necessarily wrong.",
  provenance: "Provenance links every note in the score back to the exact moment in your take.",
  grid: "Grid subdivision snaps note onsets to the beat (auto is usually right).",
  firstBeat: "First beat is where the score's beat 1 sits — anything played earlier is a lead-in and won't be written.",
  tempoMap: "Automatic tempo follows the rubato and tempo changes detected in your take; fixed tempo plays everything at one steady speed.",
  capture: "Live capture records straight from your piano or microphone in the browser.",
  manifest: "The manifest records how a sheet was made: engine, settings, and every warning.",
};

/** Pipeline stage names → one-line explanations (project runs timeline). */
export const STAGE_EXPLANATIONS: Record<string, string> = {
  queued: "Waiting for a worker to pick the run up.",
  probe: "Reading the take: length, channels, sample rate.",
  normalise: "Converting the take to the format the engine expects.",
  detect: "The engine transcribes the take into notes.",
  import: "Reading the MIDI take's notes directly — no transcription needed.",
  build_score: "Notes become measures, notation and the canonical score.",
  publish: "Storing the finished artefacts (score, MusicXML, MIDI, manifest).",
  done: "All artefacts are stored and the sheet is ready.",
};

export function explain(concept: string): string {
  return CONCEPTS[concept] ?? `No explanation yet for “${concept}”.`;
}
