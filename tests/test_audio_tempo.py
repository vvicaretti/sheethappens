from random import Random

import pytest

from engines.performance import PerformanceNote
from services.pipeline.audio_tempo import estimate_audio_bpm, estimate_audio_phase


def attacks(times):
    return [
        PerformanceNote(
            id=f"pn_{i:010d}", pitch=60, onset_sec=t, offset_sec=t + 0.15, velocity=90
        )
        for i, t in enumerate(times)
    ]


@pytest.mark.parametrize("bpm", [45, 89.9, 90, 112.4, 120])
def test_three_minutes_of_steady_beats(bpm):
    beats = int(180 * bpm / 60)
    notes = attacks(i * 60 / bpm for i in range(beats + 1))
    detected = estimate_audio_bpm(notes)
    assert detected == bpm
    assert abs(60 * beats / detected - 60 * beats / bpm) <= 0.25


def test_leading_silence_and_spread_chords():
    times = [1.7 + i * 60 / 89.9 for i in range(32)]
    notes = attacks(t + delay for t in times for delay in (0, 0.02, 0.04))
    for i, note in enumerate(notes):
        note.pitch = (60, 64, 67)[i % 3]
    assert estimate_audio_bpm(notes) == 89.9


def test_missing_and_jittered_attacks():
    rng = Random(87)
    notes = attacks(
        1.7 + i * 60 / 112.4 + rng.uniform(-0.01, 0.01)
        for i in range(338)
        if rng.random() >= 0.05
    )
    assert estimate_audio_bpm(notes) == pytest.approx(112.4, abs=0.1)


@pytest.mark.parametrize("times", [
    [],
    [0, 1, 2, 3, 4],
    [0, 0.25, 0.5, 0.75, 1, 1.25],
    [0, 2, 4, 6, 8, 10],
])
def test_insufficient_evidence(times):
    assert estimate_audio_bpm(attacks(times)) is None


@pytest.mark.parametrize("delay", [0.0, 0.4, 1.7])
def test_phase_is_steady_across_capture_delays(delay):
    period = 60 / 89.9
    notes = attacks(delay + i * period for i in range(24))
    phase = estimate_audio_phase(notes, 89.9)
    assert phase is not None
    assert phase == pytest.approx(delay % period, abs=1e-8)


def test_phase_rejects_competing_subdivision_attacks():
    period = 0.5
    times = [i * period / 2 for i in range(48)]
    assert estimate_audio_phase(attacks(times), 120) is None
