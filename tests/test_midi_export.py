"""Canonical score → MIDI export."""

import io

import mido
import pytest
from pydantic import ValidationError

from engines.score import (
    CanonicalScore,
    KeySignature,
    Measure,
    ScoreNote,
    ScoreTempoEvent,
    TimeSignature,
)
from exporters.midi import export_midi


def make_score() -> CanonicalScore:
    return CanonicalScore(
        time_signature=TimeSignature(beats=4, beat_unit=4),
        key_signature=KeySignature(fifths=0, mode="major"),
        tempo_mark=90,
        measures=[
            Measure(id="m_0001", index=0, startTick=0, durationTicks=3840),
        ],
        notes=[
            ScoreNote(
                id="sn_0000000001", measure_id="m_0001", staff=1, voice=1,
                onsetTick=0, durationTicks=480, pitch=64,
                sourcePerformanceNoteIds=["pn_0000000000"], provenance="transcribed",
            ),
            ScoreNote(
                id="sn_0000000002", measure_id="m_0001", staff=1, voice=1,
                onsetTick=480, durationTicks=480, pitch=67,
                sourcePerformanceNoteIds=[], provenance="manual",
            ),
            ScoreNote(
                id="sn_0000000003", measure_id="m_0001", staff=2, voice=1,
                onsetTick=0, durationTicks=960, pitch=55,
                sourcePerformanceNoteIds=["pn_0000000001"], provenance="transcribed",
            ),
        ],
    )


def test_exports_type1_with_two_tracks_and_tempo():
    data = export_midi(make_score())
    mid = mido.MidiFile(file=io.BytesIO(data))
    assert mid.type == 1
    assert mid.ticks_per_beat == 960
    # one track per staff + tempo/meta handling
    assert len(mid.tracks) >= 2
    tempos = [m for t in mid.tracks for m in t if m.type == "set_tempo"]
    assert tempos and tempos[0].tempo == mido.bpm2tempo(90)


def test_note_events_match_canonical_exactly():
    mid = mido.MidiFile(file=io.BytesIO(export_midi(make_score())))
    events: list[tuple[int, int, str]] = []
    for track in mid.tracks:
        t = 0
        for msg in track:
            t += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                events.append((msg.note, t, "on"))
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                events.append((msg.note, t, "off"))
    ons = sorted((n, t) for n, t, k in events if k == "on")
    assert ons == [(55, 0), (64, 0), (67, 480)]
    offs = sorted((n, t) for n, t, k in events if k == "off")
    assert offs == [(55, 960), (64, 480), (67, 960)]


def test_staff_tracks_are_separate():
    mid = mido.MidiFile(file=io.BytesIO(export_midi(make_score())))
    treble = mid.tracks[1]
    bass = mid.tracks[2] if len(mid.tracks) > 2 else None
    treble_notes = {m.note for m in treble if m.type == "note_on" and m.velocity > 0}
    assert treble_notes == {64, 67}
    if bass is not None:
        bass_notes = {m.note for m in bass if m.type == "note_on" and m.velocity > 0}
        assert bass_notes == {55}


# -- tempo map in exports --------------------------------


def make_tempo_map_score() -> CanonicalScore:
    """Two-segment performance score: 120 bpm from tick 0, 60 bpm from 7680."""
    return CanonicalScore(
        time_signature=TimeSignature(beats=4, beat_unit=4),
        key_signature=KeySignature(fifths=0, mode="major"),
        tempo_mark=90,
        tempo_events=[
            ScoreTempoEvent(tick=0, bpm=120.0),
            ScoreTempoEvent(tick=7680, bpm=60.0),
        ],
        measures=[
            Measure(id="m_0001", index=0, startTick=0, durationTicks=3840),
            Measure(id="m_0002", index=1, startTick=3840, durationTicks=3840),
            Measure(id="m_0003", index=2, startTick=7680, durationTicks=3840),
        ],
        notes=[
            ScoreNote(
                id="sn_0000000001", measure_id="m_0001", staff=1, voice=1,
                onsetTick=0, durationTicks=960, pitch=64,
                provenance="transcribed",
            ),
            ScoreNote(
                id="sn_0000000002", measure_id="m_0003", staff=1, voice=1,
                onsetTick=7680, durationTicks=960, pitch=67,
                provenance="transcribed",
            ),
        ],
    )


def _tempo_events_with_ticks(data: bytes) -> list[tuple[int, int]]:
    mid = mido.MidiFile(file=io.BytesIO(data))
    out: list[tuple[int, int]] = []
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                out.append((tick, msg.tempo))
    return out


def test_tempo_events_embed_as_set_tempo_at_their_ticks():
    events = _tempo_events_with_ticks(export_midi(make_tempo_map_score()))
    assert events == [
        (0, mido.bpm2tempo(120.0)),
        (7680, mido.bpm2tempo(60.0)),
    ]


def test_score_without_tempo_events_keeps_the_single_tempo_mark():
    events = _tempo_events_with_ticks(export_midi(make_score()))
    assert events == [(0, mido.bpm2tempo(90))]


def test_time_signature_still_sits_at_tick_zero_with_a_map():
    mid = mido.MidiFile(file=io.BytesIO(export_midi(make_tempo_map_score())))
    meta = mid.tracks[0]
    tick = 0
    for msg in meta:
        tick += msg.time
        if msg.type == "time_signature":
            assert tick == 0
            return
    raise AssertionError("no time_signature event on the meta track")


def test_tempo_events_cannot_repeat_a_tick():
    base = make_tempo_map_score().model_dump(by_alias=True, exclude_none=True)
    base["tempoEvents"] = [
        {"tick": 7680, "bpm": 60.0},
        {"tick": 7680, "bpm": 90.0},
    ]
    with pytest.raises(ValidationError, match="strictly increasing"):
        CanonicalScore.model_validate(base)


def test_fractional_fixed_tempo():
    score = make_score().model_copy(update={"tempo_mark": 92.75})
    assert _tempo_events_with_ticks(export_midi(score)) == [(0, mido.bpm2tempo(92.75))]
