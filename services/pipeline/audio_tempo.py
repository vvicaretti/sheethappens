"""Estimate a steady quarter-note pulse from transcribed piano attacks."""

from collections.abc import Sequence

import numpy as np

from engines.performance import PerformanceNote


def estimate_audio_bpm(notes: Sequence[PerformanceNote]) -> float | None:
    # Treat a spread chord as one attack. Use the strongest key as its accent.
    times: list[float] = []
    accents: list[int] = []
    for note in sorted(notes, key=lambda n: n.onset_sec):
        if times and note.onset_sec - times[-1] < 0.065:
            accents[-1] = max(accents[-1], note.velocity)
        else:
            times.append(note.onset_sec)
            accents.append(note.velocity)

    if len(times) < 6 or times[-1] - times[0] < 2:
        return None

    # Compare each attack with its nearest neighbours one, two and three
    # beats later. Local intervals tolerate gradual drift and leading silence.
    attacks = np.asarray(times)
    weights = np.maximum(np.asarray(accents, dtype=float), 1.0)
    weights /= weights.mean()

    def score_candidates(candidates: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        scores = np.zeros(len(candidates))
        support = np.zeros(len(candidates))
        for i, bpm in enumerate(candidates):
            period = 60 / bpm
            for beats, importance in ((1, 1.0), (2, 0.55), (3, 0.3)):
                targets = attacks + beats * period
                right = np.searchsorted(attacks, targets).clip(1, len(attacks) - 1)
                nearest = np.where(
                    targets - attacks[right - 1] < attacks[right] - targets, right - 1, right
                )
                error = attacks[nearest] - targets
                tolerance = min(0.055, period * 0.09) * beats ** 0.5
                agreement = np.exp(-0.5 * (error / tolerance) ** 2)
                scores[i] += importance * np.sum(agreement * weights * weights[nearest])
                if beats == 1:
                    support[i] = np.mean(np.abs(error) < tolerance)
        return scores, support

    candidates = np.arange(45, 191, dtype=float)
    scores, support = score_candidates(candidates)
    # Prefer moderate tempos only when choosing the beat, so the prior
    # cannot pull the fine estimate away from the measured pulse.
    prior = np.exp(-0.38 * np.log2(candidates / 100) ** 2)
    best = int((scores * prior).argmax())
    bpm = candidates[best]
    selected_support = support[best]

    # Search only fractional neighbours. The coarse pass already scored integers.
    centre = int(bpm * 10)
    tenths = np.arange(max(450, centre - 9), min(1900, centre + 9) + 1)
    refined = tenths[tenths != centre] / 10
    refined_scores, refined_support = score_candidates(refined)
    choice = int(refined_scores.argmax())
    if refined_scores[choice] > scores[best]:
        bpm = refined[choice]
        selected_support = refined_support[choice]
    return float(bpm) if selected_support >= 0.35 else None


def estimate_audio_phase(notes: Sequence[PerformanceNote], bpm: float) -> float | None:
    """Return the dominant attack phase modulo one beat when evidence agrees."""
    if bpm <= 0 or len(notes) < 6:
        return None

    period = 60.0 / bpm
    phases = np.asarray([note.onset_sec % period for note in notes])
    weights = np.asarray([max(note.velocity, 1) for note in notes], dtype=float)
    tolerance = min(0.05, period * 0.07)
    offsets = (phases[:, None] - phases[None, :] + period / 2) % period - period / 2
    supports = np.sum((np.abs(offsets) <= tolerance) * weights[None, :], axis=1)
    best = int(np.argmax(supports))
    total = float(weights.sum())
    confidence = supports[best] / total
    if confidence < 0.65:
        return None
    return float(phases[best])
