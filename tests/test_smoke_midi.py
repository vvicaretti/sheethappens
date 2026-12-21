"""smoke_midi fixture gate: deterministic bytes + importer sanity."""

import io

import mido
import pytest

from scripts.smoke_midi import build_midi
from services.pipeline.midi_import import parse_smf


def test_smoke_midi_is_byte_deterministic():
    assert build_midi() == build_midi()


def test_smoke_midi_is_valid_smf_type_1():
    mid = mido.MidiFile(file=io.BytesIO(build_midi()))
    assert mid.type == 1
    assert mid.ticks_per_beat == 960
    assert len(mid.tracks) == 2


def test_smoke_midi_imports_with_expected_evidence():
    facts = parse_smf(build_midi())
    doc = facts.document
    # 9 strikes; the repeated C (beat 3) is a distinct note
    assert len(doc.notes) == 9
    repeated = [n for n in doc.notes if n.pitch == 60]
    assert [n.velocity for n in repeated] == [90, 70]
    assert doc.notes[1].onset_sec < doc.notes[3].onset_sec  # FIFO pairing order
    # tempo change lands mid-take; both set_tempo events recorded
    assert [t.bpm for t in doc.tempo_events] == pytest.approx([96.0, 120.0], abs=1e-6)
    assert doc.tempo_events[0].sec == pytest.approx(0.0, abs=1e-6)
    assert 1.5 < doc.tempo_events[1].sec < 3.0  # beat 4 of the 96-bpm section
    # pedal sweep: sustain down/half/full-lift + soft pedal touch/lift
    assert [p.cc for p in doc.pedal_events] == [64, 64, 64, 67, 67]
    sustain = [p.value for p in doc.pedal_events if p.cc == 64]
    assert sustain == [127, 64, 0]
    assert [(m.numerator, m.denominator) for m in doc.meter_events] == [(4, 4)]
    # every note closed: offset strictly after onset (document invariant)
    assert all(n.offset_sec > n.onset_sec for n in doc.notes)


def test_smoke_midi_imports_as_v2_midi_source():
    facts = parse_smf(build_midi())
    assert facts.document.schema_version == "2"
    assert facts.document.source == "midi-file"
    assert facts.document.asset is None
    assert facts.smf_format == 1
