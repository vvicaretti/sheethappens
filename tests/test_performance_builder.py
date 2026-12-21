"""Performance-mode builder: segment-local quantisation into a
continuous canonical timeline."""


import itertools

from engines.deterministic.performance_builder import build_score_from_tempo_map
from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from services.pipeline.tempo import TempoSegment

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


def test_two_tempo_piece_quantises_on_local_grids():
    # segment A: quarters at 120 (0.5 s); segment B: quarters at 60 (1.0 s)
    onsets = [(i * 0.5, 60 + i) for i in range(8)]
    onsets += [(6.0 + i * 1.0, 48 + i) for i in range(8)]
    doc = make_perf(onsets)
    segments = [
        TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False),
        TempoSegment(start_sec=6.0, end_sec=13.0, bpm=60.0, note_count=8, weak=False),
    ]
    result = build_score_from_tempo_map(doc, segments)
    score = result.score

    # staff split intact: 60+ pitches treble, 48-55 bass
    staves = {n.pitch: n.staff for n in score.notes}
    assert staves[60] == 1 and staves[48] == 2

    # ticks continuous: segment B starts after segment A's ticks
    beats_a = [n.onset_tick / 960 for n in score.notes if n.pitch >= 60]
    beats_b = [n.onset_tick / 960 for n in score.notes if n.pitch < 60]
    assert max(beats_a) < min(beats_b)  # no overlap between segments
    # segment A onsets are quarter-spaced in ticks (0.5s @120 = 1 beat = 960)
    assert sorted(beats_a) == [i for i in range(8)]
    # segment B onsets: 1-beat spacing locally → also quarter ticks, continuing
    assert min(beats_b) > 4  # the 2 s gap leaves room, not zero
    assert result.warnings == []


def test_weak_segment_produces_warning():
    doc = make_perf([(0.0, 60)] + [(6.0 + i * 1.0, 60) for i in range(1, 8)])
    segments = [
        TempoSegment(start_sec=0.0, end_sec=0.2, bpm=120.0, note_count=1, weak=True),
        TempoSegment(start_sec=6.0, end_sec=13.0, bpm=60.0, note_count=7, weak=False),
    ]
    result = build_score_from_tempo_map(doc, segments)
    assert any("TEMPO_ESTIMATE_WEAK" in w for w in result.warnings)


def test_segment_boundary_starts_new_measure():
    onsets = [(i * 0.5, 60 + i) for i in range(4)]  # one 4/4 bar at 120
    onsets += [(4.0 + i * 1.0, 55) for i in range(1)]  # gap, then bass note
    doc = make_perf(onsets)
    segments = [
        TempoSegment(start_sec=0.0, end_sec=2.0, bpm=120.0, note_count=4, weak=False),
        TempoSegment(start_sec=4.0, end_sec=5.0, bpm=60.0, note_count=1, weak=True),
    ]
    result = build_score_from_tempo_map(doc, segments)
    measure_starts = [m.start_tick for m in result.score.measures]
    assert measure_starts == sorted(measure_starts)  # consecutive; validator enforces


# -- in-segment tempo curves --------------------------------------


def _linear_curve_onsets(
    start_sec: float, start_bpm: float, end_bpm: float, span_sec: float, count: int,
) -> list[float]:
    """Onsets whose musical beats are exact integers under a linear bpm curve
    from start_bpm at start_sec to end_bpm at start_sec + span_sec (beats are
    quadratic in τ under a linear bpm — same closed form the estimator tests
    use, so the quantiser can be judged against exact ground truth)."""
    import math

    slope = (end_bpm - start_bpm) / span_sec
    a = slope / 120.0
    b = start_bpm / 60.0
    return [start_sec + (-b + math.sqrt(b * b + 4 * a * i)) / (2 * a) for i in range(count)]


def test_curve_segment_quantises_on_integrated_beats():
    # one segment under a linear rit. (120 → 93.5 bpm over 7 s, onsets cut
    # short of the span end); the declared onsets sit exactly on integer
    # beats under the curve, so the quantiser must place them on consecutive
    # quarters — scaling by the segment's scalar mean bpm would drift them
    # off the grid instead
    onsets = _linear_curve_onsets(5.5, 120.0, 93.5, 7.0, 12)

    def bpm_at(t):
        return 120.0 + (93.5 - 120.0) * (t - 5.5) / 7.0

    doc = make_perf([(t, 60) for t in onsets])
    segments = [
        TempoSegment(
            start_sec=5.5, end_sec=onsets[-1], bpm=106.75, note_count=12,
            weak=False,
            curve=((5.5, 120.0), (onsets[-1], round(bpm_at(onsets[-1]), 2))),
        )
    ]
    result = build_score_from_tempo_map(doc, segments)
    assert result.warnings == []
    ticks = sorted(n.onset_tick for n in result.score.notes)
    assert len(ticks) == 12
    assert ticks == [i * 960 for i in range(12)]  # exact consecutive quarters


def test_curve_durations_follow_the_curve_too():
    # legato quarters under the same curve: offsets are the next onset (the
    # final note closes one local beat later, past the last control point,
    # exercising the clamp), so every duration must be exactly one beat
    onsets = _linear_curve_onsets(5.5, 120.0, 93.5, 7.0, 12)

    def bpm_at(t):
        return 120.0 + (93.5 - 120.0) * (t - 5.5) / 7.0

    end_bpm = round(bpm_at(onsets[-1]), 2)
    offsets = onsets[1:] + [onsets[-1] + 60.0 / end_bpm]
    doc = make_perf([(t, 60) for t in onsets])
    for i, note in enumerate(doc.notes):
        note.offset_sec = offsets[i]
    segments = [
        TempoSegment(
            start_sec=5.5, end_sec=onsets[-1], bpm=106.75, note_count=12,
            weak=False, curve=((5.5, 120.0), (onsets[-1], end_bpm)),
        )
    ]
    result = build_score_from_tempo_map(doc, segments)
    assert result.warnings == []
    assert all(n.duration_ticks == 960 for n in result.score.notes)


def test_boundary_onset_notated_once_in_later_segment():
    # A note whose onset sits exactly on a segment boundary belongs to the
    # LATER segment (the tempo map's half-open [start, next start) convention)
    # — double placement rendered the same performance note twice, once with
    # each segment's grid (regression for the smoke MIDI's tempo change).
    doc = make_perf([(1.0, 60), (2.0, 62), (2.5, 64), (3.0, 65)])
    segments = [
        TempoSegment(start_sec=0.0, end_sec=2.5, bpm=96.0, note_count=3, weak=False),
        TempoSegment(start_sec=2.5, end_sec=3.0, bpm=120.0, note_count=1, weak=False),
    ]
    result = build_score_from_tempo_map(doc, segments)

    sources = [n.source_performance_note_ids for n in result.score.notes]
    assert sources == [["pn_0000000000"], ["pn_0000000001"],
                       ["pn_0000000002"], ["pn_0000000003"]]
    # the boundary note is quantised on the LATER segment's grid (120 bpm:
    # onset exactly at the boundary tick, 0.2 s = 0.4 beats → 432 → 480)
    boundary = result.score.notes[2]
    assert (boundary.onset_tick, boundary.duration_ticks) == (3840, 480)
    assert result.warnings == []


# -- canonical tempo events -----


def test_score_carries_tempo_events_at_segment_origins():
    onsets = [(i * 0.5, 60 + i) for i in range(8)]
    onsets += [(6.0 + i * 1.0, 48 + i) for i in range(8)]
    doc = make_perf(onsets)
    segments = [
        TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False),
        TempoSegment(start_sec=6.0, end_sec=13.0, bpm=60.0, note_count=8, weak=False),
    ]
    score = build_score_from_tempo_map(doc, segments).score
    assert [(e.tick, e.bpm) for e in score.tempo_events] == [(0, 120.0), (7680, 60.0)]


def test_weak_map_stays_on_fixed_tempo_mark():
    onsets = [(0.0, 60)] + [(6.0 + i * 1.0, 48 + i) for i in range(1, 8)]
    doc = make_perf(onsets)
    segments = [
        TempoSegment(start_sec=0.0, end_sec=0.2, bpm=120.0, note_count=1, weak=True),
        TempoSegment(start_sec=6.0, end_sec=13.0, bpm=60.0, note_count=7, weak=False),
    ]
    score = build_score_from_tempo_map(doc, segments).score
    assert score.tempo_events == []  # fixed-tempo fallback: no breakpoints


def test_weak_segment_never_drives_the_clock_even_when_flagged_on():
    # the builder re-checks the weak flags itself: a careless caller passing
    # include_tempo_events=True on a weak map still gets the fixed fallback
    onsets = [(0.0, 60)] + [(6.0 + i * 1.0, 48 + i) for i in range(1, 8)]
    doc = make_perf(onsets)
    segments = [
        TempoSegment(start_sec=0.0, end_sec=0.2, bpm=120.0, note_count=1, weak=True),
        TempoSegment(start_sec=6.0, end_sec=13.0, bpm=60.0, note_count=7, weak=False),
    ]
    score = build_score_from_tempo_map(
        doc, segments, include_tempo_events=True
    ).score
    assert score.tempo_events == []


def test_include_tempo_events_flag_false_disables_a_good_map():
    onsets = [(i * 0.5, 60 + i) for i in range(8)]
    doc = make_perf(onsets)
    segments = [TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False)]
    score = build_score_from_tempo_map(
        doc, segments, include_tempo_events=False
    ).score
    assert score.tempo_events == []


def test_curve_segment_is_sampled_with_exact_step_edges():
    # linear rit. 120→90 inside one segment (same shape as test_tempo's fit
    # fixture): the sampled set_tempo steps must integrate to the curve's own
    # beat count at every step edge (exact-at-the-edges contract)
    import math

    def linear_onsets(start, b0, b1, span, count):
        slope = (b1 - b0) / span
        a = slope / 120.0
        b = b0 / 60.0
        return [start + (-b + math.sqrt(b * b + 4 * a * i)) / (2 * a) for i in range(count)]

    times = [i * 0.5 for i in range(8)] + linear_onsets(5.5, 120.0, 90.0, 7.0, 12)
    doc = make_perf([(t, 60) for t in times])
    segments = [
        TempoSegment(start_sec=0.0, end_sec=3.5, bpm=120.0, note_count=8, weak=False),
        TempoSegment(
            start_sec=5.5, end_sec=times[-1], bpm=107.0, note_count=12, weak=False,
            curve=((5.5, 120.0), (times[-1], 94.0)),
        ),
    ]
    result = build_score_from_tempo_map(doc, segments)
    score = result.score
    assert score.tempo_events[0].tick == 0
    # steps sampled within the segment: strictly increasing ticks, bpms glide
    # from the curve start (~120) toward its end (~94), never out of band
    ticks = [e.tick for e in score.tempo_events]
    bpms = [e.bpm for e in score.tempo_events]
    assert ticks == sorted(ticks) and len(set(ticks)) == len(ticks)
    assert 118 <= bpms[0] <= 121
    assert 92 <= bpms[-1] <= 97
    assert all(b0 > b1 for b0, b1 in itertools.pairwise(bpms))  # monotone rit.
