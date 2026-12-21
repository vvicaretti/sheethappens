"""MIDI importer: timing math, pedal separation, malformed files,
multi-track merge, repeated-note pairing, v1/v2 document compatibility."""

import io

import mido
import pytest

from engines.performance import load_performance_document
from services.pipeline.midi_import import MidiImportError, parse_smf

PPQ = 960


def ticks(seconds: float, bpm: float, ppq: int = PPQ) -> int:
    """Absolute tick position for an elapsed-seconds point at a tempo."""
    return round(seconds * bpm / 60 * ppq)


def track(*pairs: tuple[int, mido.Message]) -> mido.MidiTrack:
    """Track from (absolute_tick, message) pairs — mido stores delta times."""
    events = sorted(pairs, key=lambda p: p[0])
    out = mido.MidiTrack()
    prev = 0
    for abs_tick, msg in events:
        out.append(msg.copy(time=abs_tick - prev))
        prev = abs_tick
    return out


def make_midi(tracks: list[mido.MidiTrack], *, fmt: int = 1, ppq: int = PPQ) -> bytes:
    mid = mido.MidiFile(type=fmt, ticks_per_beat=ppq)
    for t in tracks:
        mid.tracks.append(t)
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def note_on(pitch: int, vel: int = 90, channel: int = 0) -> mido.Message:
    return mido.Message("note_on", note=pitch, velocity=vel, channel=channel, time=0)


def note_off(pitch: int, channel: int = 0) -> mido.Message:
    return mido.Message("note_off", note=pitch, velocity=0, channel=channel, time=0)


# --- timing ------------------------------------------------------------------


def test_constant_tempo_tick_to_seconds():
    bpm = 96
    events = track(
        (0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm))),
        (ticks(0.0, bpm), note_on(60, 80)),
        (ticks(0.5, bpm), note_off(60)),
        (ticks(1.0, bpm), note_on(64, 80)),
        (ticks(1.5, bpm), note_off(64)),
    )
    doc = parse_smf(make_midi([events])).document
    assert [n.onset_sec for n in doc.notes] == pytest.approx([0.0, 1.0], abs=1e-6)
    assert [n.offset_sec for n in doc.notes] == pytest.approx([0.5, 1.5], abs=1e-6)


def test_tempo_change_retimes_later_events():
    bpm_a, bpm_b = 120, 60
    events = track(
        (ticks(0.0, bpm_a), note_on(60, 80)),
        (ticks(0.5, bpm_a), note_off(60)),
        (ticks(0.5, bpm_a), mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm_b))),
        (ticks(0.5, bpm_a) + ticks(1.0, bpm_b), note_on(64, 80)),
        (ticks(0.5, bpm_a) + ticks(1.5, bpm_b), note_off(64)),
    )
    doc = parse_smf(make_midi([events])).document
    # first note: 0.5 s at 120 bpm; the second lives entirely at 60 bpm
    assert doc.notes[0].onset_sec == pytest.approx(0.0, abs=1e-6)
    assert doc.notes[0].offset_sec == pytest.approx(0.5, abs=1e-6)
    assert doc.notes[1].onset_sec == pytest.approx(0.5 + 1.0, abs=1e-6)
    assert doc.notes[1].offset_sec == pytest.approx(0.5 + 1.5, abs=1e-6)
    # only the explicit set_tempo is an event; the 120 bpm start is the SMF default
    assert [t.bpm for t in doc.tempo_events] == pytest.approx([60.0], abs=1e-6)
    assert [t.sec for t in doc.tempo_events] == pytest.approx([0.5], abs=1e-6)


def test_meta_and_pedal_events_carry_absolute_seconds():
    bpm = 120
    events = track(
        (0, mido.MetaMessage("time_signature", numerator=3, denominator=4)),
        (ticks(0.25, bpm), mido.Message("control_change", control=64, value=127)),
        (ticks(0.75, bpm), mido.Message("control_change", control=67, value=40)),
    )
    doc = parse_smf(make_midi([events])).document
    assert [(m.numerator, m.denominator) for m in doc.meter_events] == [(3, 4)]
    assert [(p.cc, p.value) for p in doc.pedal_events] == [(64, 127), (67, 40)]
    assert doc.pedal_events[0].sec == pytest.approx(0.25, abs=1e-6)
    assert doc.pedal_events[1].sec == pytest.approx(0.75, abs=1e-6)


# --- pedal separation --------------------------------------------------------


def test_sustain_pedal_never_ends_notes():
    """CC64 up/down are evidence only; a note survives a pedal-up."""
    bpm = 120
    events = track(
        (ticks(0.0, bpm), note_on(60, 80)),
        (ticks(0.25, bpm), mido.Message("control_change", control=64, value=127)),
        (ticks(0.75, bpm), mido.Message("control_change", control=64, value=0)),
        (ticks(1.0, bpm), note_off(60)),
    )
    doc = parse_smf(make_midi([events])).document
    assert len(doc.notes) == 1
    assert doc.notes[0].offset_sec == pytest.approx(1.0, abs=1e-6)
    assert [p.value for p in doc.pedal_events] == [127, 0]


def test_pedal_evidence_kept_for_all_three_ccs():
    events = track(
        (0, mido.Message("control_change", control=64, value=100)),
        (0, mido.Message("control_change", control=66, value=127)),
        (0, mido.Message("control_change", control=67, value=30)),
        (0, mido.Message("control_change", control=1, value=20)),  # modwheel: ignored
    )
    doc = parse_smf(make_midi([events])).document
    assert [p.cc for p in doc.pedal_events] == [64, 66, 67]


# --- repeated notes ----------------------------------------------------------


def test_repeated_notes_pair_fifo():
    """note on/off/on/off on the same pitch → two distinct notes."""
    bpm = 120
    events = track(
        (ticks(0.0, bpm), note_on(60, 90)),
        (ticks(0.5, bpm), note_off(60)),
        (ticks(0.5, bpm), note_on(60, 70)),
        (ticks(1.0, bpm), note_off(60)),
    )
    doc = parse_smf(make_midi([events])).document
    assert len(doc.notes) == 2
    assert [n.velocity for n in doc.notes] == [90, 70]
    assert [n.onset_sec for n in doc.notes] == pytest.approx([0.0, 0.5], abs=1e-6)
    assert [n.offset_sec for n in doc.notes] == pytest.approx([0.5, 1.0], abs=1e-6)


def test_overlapping_same_pitch_across_channels_pair_separately():
    bpm = 120
    events = track(
        (ticks(0.0, bpm), note_on(60, 90, channel=0)),
        (ticks(0.1, bpm), note_on(60, 80, channel=1)),
        (ticks(0.4, bpm), note_off(60, channel=0)),
        (ticks(0.5, bpm), note_off(60, channel=1)),
    )
    doc = parse_smf(make_midi([events])).document
    assert [n.velocity for n in doc.notes] == [90, 80]
    assert [n.onset_sec for n in doc.notes] == pytest.approx([0.0, 0.1], abs=1e-6)


# --- multi-track -------------------------------------------------------------


def test_multi_track_merge_is_deterministic_and_tiebreak_documented():
    """Notes merge by (onsetSec, pitch, track, message index)."""
    bpm = 120
    bass = track(
        (ticks(0.0, bpm), note_on(48, 80)),
        (ticks(1.0, bpm), note_off(48)),
    )
    treble = track(
        (ticks(0.0, bpm), note_on(64, 90)),
        (ticks(0.5, bpm), note_off(64)),
    )
    doc = parse_smf(make_midi([bass, treble])).document
    # same onset: lower pitch first, independent of track order
    assert [n.pitch for n in doc.notes] == [48, 64]
    facts = parse_smf(make_midi([treble, bass]))
    assert [n.pitch for n in facts.document.notes] == [48, 64]  # track order irrelevant
    assert facts.track_count == 2


# --- malformed / invalid -----------------------------------------------------


def test_not_a_midi_file_is_structured_rejection():
    with pytest.raises(MidiImportError) as exc:
        parse_smf(b"RIFF-fake-audio")
    assert exc.value.code == "MIDI_MALFORMED"


def test_truncated_file_is_structured_rejection():
    good = make_midi([track((0, note_on(60)), (480, note_off(60)))])
    with pytest.raises(MidiImportError) as exc:
        parse_smf(good[: len(good) // 2])
    assert exc.value.code == "MIDI_MALFORMED"


def test_smf_format_2_is_rejected():
    with pytest.raises(MidiImportError) as exc:
        parse_smf(make_midi([track((0, note_on(60)), (480, note_off(60)))], fmt=2))
    assert exc.value.code == "MIDI_FORMAT_UNSUPPORTED"


def test_release_without_note_on_is_rejected():
    with pytest.raises(MidiImportError) as exc:
        parse_smf(make_midi([track((0, note_off(60)))]))
    assert exc.value.code == "MIDI_INVALID_NOTES"


def test_unterminated_note_on_is_rejected():
    with pytest.raises(MidiImportError) as exc:
        parse_smf(make_midi([track((0, note_on(60)))]))
    assert exc.value.code == "MIDI_INVALID_NOTES"


# --- extreme-but-valid values → structured rejection (never a pydantic 500) ---


def test_tempo_above_1000_bpm_is_out_of_range():
    """SMF permits any 3-byte tempo; bpm > 1000 violates the TempoEvent bound.
    The 1000 bpm boundary itself (60000 µs/quarter) stays valid."""
    boundary = track(
        (0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(1000))),
        (0, note_on(60)), (480, note_off(60)),
    )
    assert parse_smf(make_midi([boundary])).document.tempo_events[0].bpm == 1000.0

    too_fast = track(
        (0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(1200))),
        (0, note_on(60)), (480, note_off(60)),
    )
    with pytest.raises(MidiImportError) as exc:
        parse_smf(make_midi([too_fast]))
    assert exc.value.code == "MIDI_VALUE_OUT_OF_RANGE"


def test_meter_denominator_above_64_is_out_of_range():
    """SMF encodes denominators as 2**byte (any power up to 2**255); the
    MeterEvent bound stops at 64th notes."""
    events = track(
        (0, mido.MetaMessage("time_signature", numerator=4, denominator=128)),
        (0, note_on(60)), (480, note_off(60)),
    )
    with pytest.raises(MidiImportError) as exc:
        parse_smf(make_midi([events]))
    assert exc.value.code == "MIDI_VALUE_OUT_OF_RANGE"


# --- document shape / compat -------------------------------------------------


def test_document_is_v2_midi_source_without_asset():
    doc = parse_smf(make_midi([track((0, note_on(60)), (480, note_off(60)))])).document
    assert doc.schema_version == "2"
    assert doc.source == "midi-file"
    assert doc.asset is None
    assert doc.notes[0].id == "pn_0000000001"
    assert doc.notes[0].confidence is None  # exact performer data, not estimated


def test_document_round_trips_and_loads_through_registry():
    doc = parse_smf(make_midi([track((0, note_on(60)), (480, note_off(60)))])).document
    loaded = load_performance_document(doc.model_dump_json(by_alias=True, exclude_none=True))
    assert loaded.notes == doc.notes
    assert loaded.source == "midi-file"
