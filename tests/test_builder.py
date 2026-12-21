"""Deterministic score builder.

All tick expectations are exact: 90 bpm -> 1440 ticks/s; 4/4 measure = 3840
ticks; default grid subdivision 4 -> 240-tick steps. Any test tolerance here
would hide float accumulation — there is none.
"""

import pytest

from engines.deterministic.builder import DeterministicScoreBuilder
from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from engines.score import CanonicalScore, ScoreResult

CHECKSUM = "ab" * 32

COMPOSITION_90 = MusicalSettings(mode="composition", metre="4/4", bpm=90)


def make_perf(notes, bpm=90, duration=10.0) -> PerformanceDocument:
    return PerformanceDocument(
        asset=Asset(
            asset_id="as_x",
            checksum_sha256=CHECKSUM,
            duration_sec=duration,
            channels=2,
            sample_rate=48000,
        ),
        tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=bpm),
        notes=[
            PerformanceNote(
                id=f"pn_{i:010d}",
                pitch=p,
                onset_sec=on,
                offset_sec=off,
                velocity=90,
            )
            for i, (p, on, off) in enumerate(notes)
        ],
    )


def build(doc):
    return DeterministicScoreBuilder().build_score(doc, COMPOSITION_90)


# --- single note ---

def test_single_note_composition_mode():
    result = build(make_perf([(64, 0.0, 0.5)]))
    assert isinstance(result, ScoreResult)
    note = result.score.notes[0]
    # 0.5s @90bpm = 720 ticks = 0.75 quarter = an eighth note; exactly 3x240
    assert note.onset_tick == 0
    assert note.duration_ticks == 720
    assert note.staff == 1  # 64 >= C4(60) -> treble
    assert note.measure_id == "m_0001"
    assert note.source_performance_note_ids == ["pn_0000000000"]
    assert note.provenance == "transcribed"
    assert result.warnings == []
    assert len(result.score.measures) == 1
    assert result.score.measures[0].start_tick == 0
    assert result.score.measures[0].duration_ticks == 3840


def test_tempo_is_replayable_back_to_performance_seconds():
    # The canonical score must determine performance time again: ticks/tempo.
    result = build(make_perf([(64, 0.0, 0.5)]))
    note = result.score.notes[0]
    tick_per_sec = 960 * 90 / 60  # 1440
    assert note.duration_ticks / tick_per_sec == 0.5  # exact: 720/1440


# --- chords / staff split ---

def test_pitch_boundary_60_is_treble_59_is_bass():
    # Merzbow-proof boundary: C4=60 inclusive treble per v0 rule.
    result = build(make_perf([(60, 0.0, 0.5), (59, 1.0, 1.5)]))
    staves = {n.pitch: n.staff for n in result.score.notes}
    assert staves[60] == 1
    assert staves[59] == 2


def test_chord_straddling_c4_splits_by_pitch():
    result = build(make_perf([(55, 0.0, 0.5), (62, 0.0, 0.5)]))
    bass = [n for n in result.score.notes if n.staff == 2]
    treble = [n for n in result.score.notes if n.staff == 1]
    assert [n.pitch for n in bass] == [55]
    assert [n.pitch for n in treble] == [62]
    assert bass[0].onset_tick == treble[0].onset_tick == 0
    assert bass[0].measure_id == treble[0].measure_id == "m_0001"


def test_same_onset_same_staff_becomes_chord_payload_for_exporter():
    # v0 keeps equal onsets as separate ScoreNotes; the exporter marks the
    # successors with <chord/> when staff+voice+onset match.
    result = build(make_perf([(64, 0.0, 0.5), (67, 0.0, 0.5)]))
    notes = result.score.notes
    assert len(notes) == 2
    assert notes[0].onset_tick == notes[1].onset_tick == 0
    assert notes[0].staff == notes[1].staff == 1


# --- measures ---

def test_note_in_second_measure_gets_right_measure_id():
    # 5.0s @90bpm = 7200 ticks -> measure 1 (3840..7680); onset in measure: 7200-3840=3360
    result = build(make_perf([(64, 5.0, 5.5)]))
    note = result.score.notes[0]
    assert note.measure_id == "m_0002"
    assert note.onset_tick == 7200
    assert len(result.score.measures) == 2


def test_no_notes_yields_empty_score_with_warning():
    result = build(make_perf([]))
    assert result.score.notes == []
    assert result.score.measures == []
    assert "NO_NOTES" in result.warnings


def test_measures_are_consecutive_from_zero():
    result = build(make_perf([(64, 5.0, 5.5)]))
    ms = result.score.measures
    assert ms[0].start_tick == 0 and ms[1].start_tick == ms[0].duration_ticks
    CanonicalScore.model_validate(result.score.model_dump(by_alias=True, exclude_none=True))


# --- clamping / collisions ---

def test_barline_crossing_duration_clamped_with_warning():
    # end = 3.0s = 4320 ticks > measure end 3840 -> clamp, warn
    result = build(make_perf([(64, 0.0, 3.0)]))
    note = result.score.notes[0]
    assert note.duration_ticks == 3840
    assert any("DURATION_CLAMPED_AT_BARLINE" in w for w in result.warnings)


def test_snapped_collision_keeps_both_notes_and_warns():
    # second note onset 0.25s=360 -> snaps forward to 480, inside first note's
    # [0, 720): keep reality, never rewrite the neighbour
    result = build(make_perf([(64, 0.0, 0.5), (66, 0.25, 0.75)]))
    notes = sorted(result.score.notes, key=lambda n: n.onset_tick)
    assert len(notes) == 2
    assert notes[0].onset_tick == 0 and notes[0].duration_ticks == 720
    assert notes[1].onset_tick == 480
    assert any("UNRESOLVED_COLLISION" in w for w in result.warnings)


def test_ranked_notes_stay_sorted_by_onset_then_pitch():
    result = build(make_perf([(64, 0.5, 1.0), (62, 0.0, 0.5)]))
    onsets = [n.onset_tick for n in result.score.notes]
    assert onsets == sorted(onsets)


# --- settings guards ---

def test_composition_mode_requires_bpm():
    doc = make_perf([(64, 0.0, 0.5)])
    settings = MusicalSettings(mode="composition", metre="4/4", bpm=None)
    with pytest.raises(ValueError, match="bpm"):
        DeterministicScoreBuilder().build_score(doc, settings)


def test_builder_rejects_grid_subdivision_not_dividing_960():
    with pytest.raises(ValueError, match="grid"):
        DeterministicScoreBuilder(grid_subdivision=7)


def test_settings_grid_subdivision_8_gives_120_steps_with_tie_up():
    # At 120 bpm, 60 ticks = 0.03125 s — a decimal-exact float, hence exactly
    # half the 120-tick step of subdivision 8; ties round up, so the note sits
    # off the downbeat. (A rational like 1/24 s cannot be float-exact — see
    # quantise tests: that drift is a known input boundary, not a bug.)
    settings_120 = MusicalSettings(mode="composition", metre="4/4", bpm=120)
    result = DeterministicScoreBuilder(grid_subdivision=8).build_score(
        make_perf([(64, 0.03125, 0.5)], bpm=120), settings_120
    )
    assert result.score.notes[0].onset_tick == 120


def test_unrepresentable_duration_warns():
    # sextuplet grid (subdivision 6 → 160-tick steps): a 320-tick note is on
    # the grid but NOT representable as a dotted base type (960/3)
    doc = PerformanceDocument(
        asset=Asset(asset_id="a", checksum_sha256="ab" * 32, duration_sec=2.0,
                    channels=1, sample_rate=44100),
        tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=120),
        notes=[PerformanceNote(id="pn_0000000000", pitch=60, onset_sec=0.0,
                               offset_sec=1 / 6, velocity=90)],  # 320 ticks
    )
    result = DeterministicScoreBuilder(grid_subdivision=6).build_score(doc, COMPOSITION_90)
    # 1/6 s at 90 bpm = 239.999…997 ticks (decimal drift): the tie rounds DOWN
    # to 160 → not representable → the builder must warn, never silently emit
    assert result.score.notes[0].duration_ticks == 160
    assert any("UNREPRESENTABLE_DURATION" in w for w in result.warnings)
