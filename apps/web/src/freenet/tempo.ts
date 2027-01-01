import { parseMidi, tempoSegments } from "../pages/midi";

/** Estimate a steady quarter-note pulse from detected note attacks. */
export function estimateMidiTempo(bytes: Uint8Array): number | null {
  const midi = parseMidi(bytes);
  const segments = tempoSegments(midi);
  const times = midi.notes.map((note) => {
    let seconds = 0;
    for (let i = 0; i < segments.length; i++) {
      const segment = segments[i]!;
      if (note.onsetTick <= segment.startTick) break;
      const end = Math.min(note.onsetTick, segments[i + 1]?.startTick ?? note.onsetTick);
      seconds += (end - segment.startTick) * segment.microsecondsPerQuarter / (midi.division * 1_000_000);
    }
    return seconds;
  }).sort((a, b) => a - b);
  const attacks: number[] = [];
  for (const time of times) {
    if (attacks.length && time - attacks[attacks.length - 1]! < 0.065) continue;
    attacks.push(time);
  }
  if (attacks.length < 6 || attacks[attacks.length - 1]! - attacks[0]! < 2) return null;

  let bestBpm = 0;
  let bestScore = -1;
  for (let tenth = 450; tenth <= 1900; tenth++) {
    const bpm = tenth / 10;
    const period = 60 / bpm;
    let score = 0;
    let support = 0;
    for (let i = 0; i < attacks.length; i++) {
      for (const beats of [1, 2, 3]) {
        const target = attacks[i]! + beats * period;
        let nearestError = Infinity;
        for (let j = i + 1; j < attacks.length; j++) {
          const error = Math.abs(attacks[j]! - target);
          if (error < nearestError) nearestError = error;
          if (attacks[j]! > target + 0.2) break;
        }
        const tolerance = Math.min(0.055, period * 0.09) * Math.sqrt(beats);
        const agreement = Math.exp(-0.5 * (nearestError / tolerance) ** 2);
        score += agreement * (beats === 1 ? 1 : beats === 2 ? 0.55 : 0.3);
        if (beats === 1 && nearestError < tolerance) support++;
      }
    }
    const prior = Math.exp(-0.38 * Math.log2(bpm / 100) ** 2);
    const weighted = score * prior;
    if (weighted > bestScore) { bestBpm = bpm; bestScore = weighted; }
    void support;
  }
  return bestBpm;
}
