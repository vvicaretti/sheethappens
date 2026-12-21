"""Tempo estimation: segment boundaries at large gaps,
per-segment bpm from median inter-onset interval, in-segment
rubato curve detection and exact beat integration under a curve."""

import json
import math
import pathlib

import pytest
from jsonschema import Draft202012Validator

from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from services.pipeline.tempo import TempoSegment, beats_between, estimate_tempo_map

CHECKSUM = "ab" * 32


def make_perf(onsets_pitch: list[tuple[float, int]]) -> PerformanceDocument:
    return PerformanceDocument(
        asset=Asset(asset_id="a", checksum_sha256=CHECKSUM, duration_sec=60.0,
                    channels=1, sample_rate=44100),
        tempo_hint=MusicalSettings(mode="performance", metre="4/4"),
        notes=[
            PerformanceNote(id=f"pn_{i:010d}", pitch=p, onset_sec=t,
                            offset_sec=t + 0.2, velocity=90, confidence=0.9)
            for i, (t, p) in enumerate(onsets_pitch)
        ],
    )


def test_steady_piece_single_segment():
    # quarters at 120 bpm: 0.5 s spacing
    doc = make_perf([(i * 0.5, 60 + (i % 12)) for i in range(16)])
    segments = estimate_tempo_map(doc)
    assert len(segments) == 1
    assert segments[0].bpm == pytest.approx(120, rel=0.05)
    assert segments[0].start_sec == pytest.approx(0.0)
    assert segments[0].note_count == 16


def test_two_tempo_piece_split_at_gap():
    # 8 quarters at 120 (0.5 s), 2 s gap, 8 quarters at 60 (1.0 s)
    onsets = [(i * 0.5, 60) for i in range(8)]
    onsets += [(8 * 0.5 + 2.0 + i * 1.0, 60) for i in range(8)]
    segments = estimate_tempo_map(make_perf(onsets))
    assert len(segments) == 2
    assert segments[0].bpm == pytest.approx(120, rel=0.05)
    assert segments[1].bpm == pytest.approx(60, rel=0.05)
    assert segments[1].start_sec == pytest.approx(6.0, abs=0.1)


def test_single_note_piece_is_weak():
    doc = make_perf([(0.0, 60)])
    segments = estimate_tempo_map(doc)
    assert len(segments) == 1
    assert segments[0].weak is True  # too few notes to trust the estimate


def test_segment_weak_flag_for_sparse_content():
    # 1 note at 120-ish, gap, 8 notes at 60
    onsets = [(0.0, 60)]
    onsets += [(2.0 + i * 1.0, 60) for i in range(8)]
    segments = estimate_tempo_map(make_perf(onsets))
    assert segments[0].weak is True
    assert segments[1].weak is False


def test_tempo_segment_serialises():
    seg = TempoSegment(start_sec=0.0, end_sec=4.0, bpm=120.0, note_count=8, weak=False)
    payload = seg.as_dict()
    assert payload["bpm"] == 120.0
    assert TempoSegment.from_dict(payload) == seg


# -- rubato curve detection ---------------------------------------


def _linear_curve_onsets(
    start_sec: float, start_bpm: float, end_bpm: float, span_sec: float, count: int,
) -> list[float]:
    """Onsets whose musical beats are exact integers under a linear bpm curve
    from start_bpm at start_sec to end_bpm at start_sec + span_sec: with bpm
    linear in time, beats(τ) is quadratic in τ, so beats(τ) = i has a closed
    form. Gives the fit exact ground truth to recover."""
    slope = (end_bpm - start_bpm) / span_sec  # bpm per second
    a = slope / 120.0  # quadratic coefficient: beats(τ) = start/60·τ + a·τ²
    b = start_bpm / 60.0
    return [
        start_sec + (-b + math.sqrt(b * b + 4 * a * i)) / (2 * a)
        for i in range(count)
    ]


def test_steady_segment_stays_curve_less_and_v1_shaped():
    segments = estimate_tempo_map(make_perf([(i * 0.5, 60) for i in range(16)]))
    assert segments[0].curve is None
    # legacy artefact shape: no curve key at all (byte-identical v1)
    assert set(segments[0].as_dict()) == {
        "startSec", "endSec", "bpm", "noteCount", "weak"
    }


def test_sustained_drift_is_fitted_into_a_curve():
    # 8 steady quarters at 120, section gap, then 12 onsets under a linear
    # rit. 120 → 90 bpm inside ONE segment (no gap large enough to split)
    steady = [i * 0.5 for i in range(8)]
    curve = _linear_curve_onsets(5.5, 120.0, 90.0, 7.0, 12)
    segments = estimate_tempo_map(make_perf([(t, 60) for t in steady + curve]))
    assert len(segments) == 2
    steady_seg, rubato_seg = segments
    assert steady_seg.curve is None
    assert rubato_seg.curve is not None
    (s0, b0), (s1, b1) = rubato_seg.curve
    assert (s0, s1) == (rubato_seg.start_sec, rubato_seg.end_sec)
    assert b0 == pytest.approx(120.0, rel=0.05)  # declared curve at start
    expected_end = 120.0 + (90.0 - 120.0) * (curve[-1] - 5.5) / 7.0
    assert b1 == pytest.approx(expected_end, rel=0.05)
    assert rubato_seg.weak is False  # the drift is explained, not untrusted
    assert steady_seg.weak is False


def test_noise_jitter_does_not_fit_a_curve():
    # alternating ±5% jitter around a steady 0.5 s grid: a drift fit must not
    # materialise (the residual barely improves over the constant median)
    onsets = [0.0]
    for i in range(1, 16):
        onsets.append(onsets[-1] + 0.5 * (1.05 if i % 2 else 0.95))
    segments = estimate_tempo_map(make_perf([(t, 60) for t in onsets]))
    assert len(segments) == 1
    assert segments[0].curve is None


def test_small_drift_below_threshold_stays_constant():
    # 120 → 114 bpm (5% drift < the 15% sustained-drift floor): not rubato
    curve = _linear_curve_onsets(0.0, 120.0, 114.0, 7.0, 12)
    segments = estimate_tempo_map(make_perf([(t, 60) for t in curve]))
    assert len(segments) == 1
    assert segments[0].curve is None


def test_too_few_notes_never_fits_a_curve():
    # 5 onsets under a steep linear rit.: a 2-point curve needs more evidence
    curve = _linear_curve_onsets(0.0, 120.0, 60.0, 7.0, 5)
    segments = estimate_tempo_map(make_perf([(t, 60) for t in curve]))
    assert len(segments) == 1
    assert segments[0].curve is None


def test_drift_outside_ratio_band_is_rejected():
    # 40 → 110 bpm inside one segment (ratio 2.75 > the 0.5–2.0 band): the
    # fit is a mis-estimate; the segment keeps the legacy constant median
    curve = _linear_curve_onsets(0.0, 40.0, 110.0, 7.0, 12)
    segments = estimate_tempo_map(make_perf([(t, 60) for t in curve]))
    assert len(segments) == 1
    assert segments[0].curve is None


def test_curve_round_trips_through_the_artefact_dict():
    seg = TempoSegment(
        start_sec=5.5, end_sec=11.68, bpm=106.75, note_count=12, weak=False,
        curve=((5.5, 120.0), (11.68, 93.5)),
    )
    payload = seg.as_dict()
    assert payload["curve"] == [[5.5, 120.0], [11.68, 93.5]]
    assert TempoSegment.from_dict(payload) == seg


def test_curve_validation_rejects_malformed_segments():
    with pytest.raises(ValueError, match="at least two"):
        TempoSegment(0.0, 4.0, 120.0, 4, False, curve=((0.0, 120.0),))
    with pytest.raises(ValueError, match="span"):
        TempoSegment(0.0, 4.0, 120.0, 4, False, curve=((0.5, 120.0), (4.0, 90.0)))
    with pytest.raises(ValueError, match="strictly increase"):
        TempoSegment(
            0.0, 1.0, 120.0, 4, False, curve=((0.0, 120.0), (1.0, 100.0), (1.0, 90.0)),
        )
    with pytest.raises(ValueError, match="positive"):
        TempoSegment(0.0, 4.0, 120.0, 4, False, curve=((0.0, 120.0), (4.0, 0.0)))


def test_artefact_payload_validates_against_tempo_map_schema():
    schema = json.loads(
        pathlib.Path("contracts/schemas/tempo-map-1.schema.json").read_text()
    )
    validator = Draft202012Validator(schema)
    curve_seg = TempoSegment(
        start_sec=5.5, end_sec=11.68, bpm=106.75, note_count=12, weak=False,
        curve=((5.5, 120.0), (11.68, 93.5)),
    )
    steady_seg = TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False)
    artefact = {"segments": [steady_seg.as_dict(), curve_seg.as_dict()]}
    assert list(validator.iter_errors(artefact)) == []
    # unknown segment field rejected (additionalProperties: false)
    bad = {"segments": [{**steady_seg.as_dict(), "curveSec": 1}]}
    assert list(validator.iter_errors(bad)) != []


# -- exact beat integration under a curve -------------------------


def test_beats_between_constant_matches_legacy_scaling_exactly():
    seg = TempoSegment(start_sec=0.0, end_sec=4.0, bpm=120.0, note_count=8, weak=False)
    assert beats_between(seg, 0.0, 0.5) == 1  # exact Fraction, no float residue
    assert beats_between(seg, 1.25, 2.0) * 2 == 3  # 0.75 s @120 = 1.5 beats


def test_beats_between_integrates_a_linear_curve_in_closed_form():
    seg = TempoSegment(
        start_sec=0.0, end_sec=1.0, bpm=90.0, note_count=2, weak=False,
        curve=((0.0, 120.0), (1.0, 60.0)),
    )
    # ∫ bpm dt / 60 over [0, 1] with bpm linear 120→60 = mean bpm × duration
    assert beats_between(seg, 0.0, 1.0) * 2 == 3  # (120+60)/2 / 60 = 1.5 beats
    # first half: ∫0..0.5 (120 - 60t) dt / 60 = 0.5·(120 - 15)/60 = 0.875
    assert beats_between(seg, 0.0, 0.5) * 8 == 7
    # sub-interval inside the curve: ∫0.25..0.75 (120-60t) dt / 60 = 0.75
    assert beats_between(seg, 0.25, 0.75) * 4 == 3


def test_beats_between_rejects_negative_span():
    seg = TempoSegment(start_sec=0.0, end_sec=4.0, bpm=120.0, note_count=8, weak=False)
    with pytest.raises(ValueError, match=">= start_sec"):
        beats_between(seg, 2.0, 1.0)


# -- auto-tempo quality gate ----------------------------


def test_gate_passes_for_a_confident_map():
    from services.pipeline.tempo import tempo_map_quality

    segments = [TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False)]
    quality = tempo_map_quality(segments)
    assert quality.ok is True
    assert quality.reasons == []
    assert quality.as_dict() == {"ok": True, "reasons": []}


def test_gate_fails_on_a_weak_segment():
    from services.pipeline.tempo import tempo_map_quality

    segments = [
        TempoSegment(start_sec=0.0, end_sec=0.2, bpm=120.0, note_count=1, weak=True),
        TempoSegment(start_sec=6.0, end_sec=13.0, bpm=60.0, note_count=8, weak=False),
    ]
    quality = tempo_map_quality(segments)
    assert quality.ok is False
    assert any("weak" in r for r in quality.reasons)


def test_gate_fails_below_the_calibration_evidence_floor():
    from services.pipeline.tempo import tempo_map_quality

    # 6 confident notes: under _GATE_MIN_TOTAL_NOTES (8), the take the segment
    # estimator was calibrated against
    segments = [TempoSegment(start_sec=0.0, end_sec=2.5, bpm=120.0, note_count=6, weak=False)]
    quality = tempo_map_quality(segments)
    assert quality.ok is False
    assert any("notated notes" in r for r in quality.reasons)


def test_gate_fails_on_out_of_range_segment_tempo():
    from services.pipeline.tempo import tempo_map_quality

    # exact maps from a file's set_tempo events can declare out-of-range bpm
    segments = [
        TempoSegment(start_sec=0.0, end_sec=3.5, bpm=400.0, note_count=8, weak=False),
    ]
    quality = tempo_map_quality(segments)
    assert quality.ok is False
    assert any("musical range" in r for r in quality.reasons)


def test_gate_fails_for_an_empty_map():
    from services.pipeline.tempo import tempo_map_quality

    quality = tempo_map_quality([])
    assert quality.ok is False
    assert quality.reasons == ["no tempo evidence"]


def test_artefact_with_quality_block_validates_against_schema():
    schema = json.loads(
        pathlib.Path("contracts/schemas/tempo-map-1.schema.json").read_text()
    )
    validator = Draft202012Validator(schema)
    steady = TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False)
    artefact = {
        "segments": [steady.as_dict()],
        "quality": {"ok": True, "reasons": []},
    }
    assert list(validator.iter_errors(artefact)) == []
    # legacy v1 artefacts (no quality key) stay valid — the field is optional
    assert list(validator.iter_errors({"segments": [steady.as_dict()]})) == []
    bad = {"segments": [steady.as_dict()], "quality": {"ok": "yes", "reasons": []}}
    assert list(validator.iter_errors(bad)) != []
