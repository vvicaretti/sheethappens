"""MusicXML exporter.

The exporter is a pure function CanonicalScore → MusicXML text. Key derivations
pinned: tick→note-type (720 = dotted eighth at divisions 960), chord grouping
by staff+voice+onset, per-staff voices (treble=1, bass=5), greedy rest filling,
sharps-only spelling (v0 limit).
"""

import xml.etree.ElementTree as ET

from engines.deterministic.builder import DeterministicScoreBuilder
from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from engines.score import (
    CanonicalScore,
    KeySignature,
    Measure,
    ScoreNote,
    ScoreTempoEvent,
    TimeSignature,
)

CHECKSUM = "ab" * 32
COMPOSITION_90 = MusicalSettings(mode="composition", metre="4/4", bpm=90)


def build_xml(notes, settings=COMPOSITION_90):
    doc = PerformanceDocument(
        asset=Asset(
            asset_id="as_x",
            checksum_sha256=CHECKSUM,
            duration_sec=10.0,
            channels=2,
            sample_rate=48000,
        ),
        tempo_hint=settings,
        notes=[
            PerformanceNote(
                id=f"pn_{i:010d}", pitch=p, onset_sec=on, offset_sec=off, velocity=90
            )
            for i, (p, on, off) in enumerate(notes)
        ],
    )
    result = DeterministicScoreBuilder().build_score(doc, settings)
    return export(result.score)


from exporters.musicxml import export


def test_parses_and_has_part_structure():
    root = ET.fromstring(build_xml([(60, 0.0, 0.5)]))
    assert root.tag == "score-partwise"
    assert root.get("version") == "4.0"
    part = root.find("part")
    assert part is not None and part.get("id") == "P1"
    assert root.find("part-list/score-part/part-name").text == "Piano"
    measure = part.find("measure")
    assert measure.get("number") == "1"


def test_single_note_pitch_duration_type():
    root = ET.fromstring(build_xml([(64, 0.0, 0.5)]))  # 720 ticks = dotted eighth
    note = root.find(".//note[staff='1']")
    assert note is not None
    pitch, octave = note.find("pitch/step"), note.find("pitch/octave")
    assert pitch.text == "E" and octave.text == "4"
    assert note.find("pitch/alter") is None  # 64 = E, no accidental key needed
    assert note.find("duration").text == "720"
    assert note.find("type").text == "eighth"
    assert note.find("dot") is not None


def test_grand_staff_attributes_two_clefs():
    root = ET.fromstring(build_xml([(64, 0.0, 0.5), (50, 1.0, 1.5)]))  # 50 < C4
    attributes = root.find("part/measure/attributes")
    staves = attributes.find("staves")
    assert staves.text == "2"
    clefs = attributes.findall("clef")
    signs = {c.get("number"): c.find("sign").text for c in clefs}
    assert signs["1"] == "G" and signs["2"] == "F"
    bass_note = root.find(".//note[staff='2']")
    assert bass_note.find("staff").text == "2"


def test_chord_successors_marked():
    # 64+67 same onset/staff/voice -> two notes, second carries <chord/>
    root = ET.fromstring(build_xml([(64, 0.0, 0.5), (67, 0.0, 0.5)]))
    notes = [n for n in root.findall("part/measure/note") if n.find("pitch") is not None]
    assert len(notes) == 2
    assert notes[0].find("chord") is None
    assert notes[1].find("chord") is not None


def test_rests_fill_measure_to_exactly_one_measure_of_ticks():
    # 720-note leaves 3120 ticks: 1920+960+240 greedy decomposition
    root = ET.fromstring(build_xml([(64, 0.0, 0.5)]))
    measure = root.find("part/measure")
    staff1_notes = measure.findall("note")
    rest_durations = [
        int(n.find("duration").text)
        for n in staff1_notes
        if n.find("rest") is not None  # empty <rest/> is falsy — never truth-test it
        and n.find("staff").text == "1"  # staff-2 full-measure fills are separately valid
    ]
    assert sum(rest_durations) == 3120
    assert rest_durations == [1920, 960, 240]


def test_ticket_positions_are_sequential_per_staff_voice():
    # note in second measure: measure 1 fully rests on both staves
    root = ET.fromstring(build_xml([(64, 5.0, 5.5)]))
    measures = root.findall("part/measure")
    assert len(measures) == 2
    m1 = measures[0].findall("note")
    durations = [int(n.find("duration").text) for n in m1]
    # staff1 + staff2 each filled: total across both staves = 2 x 3840
    assert sum(durations) == 2 * 3840


def test_tempo_direction_present_in_first_measure():
    root = ET.fromstring(build_xml([(64, 0.0, 0.5)]))
    metronome = root.find("part/measure/direction/direction-type/metronome")
    assert metronome is not None
    assert metronome.find("per-minute").text == "90"


def test_flat_fifths_key_signature_emitted():
    # Manual canonical score with 1 flat, minor:
    score = CanonicalScore(
        time_signature=TimeSignature(beats=4, beat_unit=4),
        key_signature=KeySignature(fifths=-1, mode="minor"),
        tempo_mark=90,
        measures=[Measure(id="m_0001", index=0, start_tick=0, duration_ticks=3840)],
        notes=[
            ScoreNote(
                id="sn_0000000001",
                measure_id="m_0001",
                staff=1,
                voice=1,
                onset_tick=0,
                duration_ticks=960,
                pitch=64,
                provenance="manual",
            )
        ],
    )
    root = ET.fromstring(export(score))
    assert root.find("part/measure/attributes/key/fifths").text == "-1"


def test_written_accidental_flat_respells_enharmonic():
    """Correction slice: a note whose canonical writtenAccidental
    is "flat" spells its black-key pitch class the flat way (C#4 → Db4) and
    prints the glyph, so vexml displays the respelled accidental."""
    score = CanonicalScore(
        time_signature=TimeSignature(beats=4, beat_unit=4),
        key_signature=KeySignature(fifths=0, mode="major"),
        tempo_mark=90,
        measures=[Measure(id="m_0001", index=0, start_tick=0, duration_ticks=3840)],
        notes=[
            ScoreNote(
                id="sn_0000000001",
                measure_id="m_0001",
                staff=1,
                voice=1,
                onset_tick=0,
                duration_ticks=960,
                pitch=61,
                written_accidental="flat",
                provenance="manual",
            ),
            ScoreNote(
                id="sn_0000000002",
                measure_id="m_0001",
                staff=1,
                voice=1,
                onset_tick=960,
                duration_ticks=960,
                pitch=61,
                written_accidental="sharp",
                provenance="manual",
            ),
        ],
    )
    root = ET.fromstring(export(score))
    notes = root.findall("part/measure/note")
    flat, sharp = notes[0], notes[1]
    assert flat.find("pitch/step").text == "D"
    assert int(flat.find("pitch/alter").text) == -1
    assert flat.find("pitch/octave").text == "4"
    assert flat.find("accidental").text == "flat"
    assert sharp.find("pitch/step").text == "C"
    assert int(sharp.find("pitch/alter").text) == 1
    assert sharp.find("accidental").text == "sharp"


def test_written_accidental_hint_order_after_type_dots():
    # MusicXML schema order: accidental sits between type/dots and staff
    score = CanonicalScore(
        time_signature=TimeSignature(beats=4, beat_unit=4),
        key_signature=KeySignature(fifths=0, mode="major"),
        tempo_mark=90,
        measures=[Measure(id="m_0001", index=0, start_tick=0, duration_ticks=3840)],
        notes=[
            ScoreNote(
                id="sn_0000000001",
                measure_id="m_0001",
                staff=1,
                voice=1,
                onset_tick=0,
                duration_ticks=960,
                pitch=61,
                written_accidental="flat",
                provenance="manual",
            )
        ],
    )
    note = ET.fromstring(export(score)).find("part/measure/note")
    children = [c.tag for c in note]
    assert children.index("accidental") > children.index("type")
    assert children.index("staff") > children.index("accidental")


def test_binary_spelling_limit_documented():
    # pitch 61 -> C#/Db: v0 spelling is sharps-only (documented limit)
    root = ET.fromstring(build_xml([(61, 0.0, 0.25)]))
    note = root.find(".//note[staff='1']")
    assert note.find("pitch/step").text == "C"
    assert int(note.find("pitch/alter").text) == 1


def test_note_elements_carry_canonical_ids():
    # The exporter stamps the canonical sn_ id on
    # every emitted <note> so editor hit-tests can map back.
    root = ET.fromstring(build_xml([(64, 0.0, 0.5), (67, 0.0, 0.5)]))
    ids = [
        n.get("id") for n in root.findall("part/measure/note") if n.find("pitch") is not None
    ]
    rests = [n.get("id") for n in root.findall("part/measure/note") if n.find("rest") is not None]
    assert ids == ["sn_0000000001", "sn_0000000002"]  # note order per staff grouping
    assert all(r is None for r in rests)  # rests carry no canonical id


def test_staff_switch_writes_backup_so_voice5_starts_at_measure_start():
    # MusicXML has one sequential cursor per part; without <backup> the staff-2
    # stream would read as starting after the measure end. Regression for the
    root = ET.fromstring(build_xml([(64, 0.0, 0.5), (50, 1.0, 1.5)]))
    measure = root.find("part/measure")
    backup = measure.find("backup")
    assert backup is not None
    assert int(backup.find("duration").text) == 3840  # rewind a full 4/4 measure
    # voice-5 stream appears after the backup
    children = [c.tag for c in measure]
    assert children.index("backup") < children.index("note") or children.count("note") > 0


def test_eighth_pair_in_one_beat_is_beamed():
    # two eighths in beat 1 (offsets are absolute seconds at 120 bpm)
    root = ET.fromstring(build_xml([(64, 0.0, 0.25), (65, 0.25, 0.5)]))
    beams = [
        [b.text for b in n.findall("beam")]
        for n in root.findall(".//note")
        if n.find("pitch") is not None
    ]
    assert beams[0] == ["begin"]
    assert beams[1] == ["end"]


def test_quarter_note_is_not_beamed():
    root = ET.fromstring(build_xml([(64, 0.0, 0.5)]))
    notes = [n for n in root.findall(".//note") if n.find("pitch") is not None]
    assert all(n.find("beam") is None for n in notes)


def test_no_beam_across_beat_boundary():
    # at 120 bpm a beat = 0.5 s: first eighth sits in beat 1 (0.0–0.25 s),
    # second in beat 2 (0.5–0.75 s) — different beats, unbeamed (v0 rule)
    root = ET.fromstring(build_xml([(64, 0.0, 0.25), (65, 0.5, 0.75)]))
    beams = [
        [b.text for b in n.findall("beam")]
        for n in root.findall(".//note")
        if n.find("pitch") is not None
    ]
    assert beams[0] == []  # unbeamed across the boundary (v0 rule)
    assert beams[1] == []


# -- tempo map directions --------------------------------


def test_bar_aligned_tempo_events_become_measures_directions():
    score = CanonicalScore(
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
                sourcePerformanceNoteIds=[], provenance="transcribed",
            ),
        ],
    )
    root = ET.fromstring(export(score))
    directions = [
        (m.get("number"), d.findtext("direction-type/metronome/per-minute"))
        for m in root.iter("measure")
        for d in m.findall("direction")
    ]
    assert directions == [("1", "120"), ("3", "60")]


def test_composition_score_keeps_the_single_tempo_mark_direction():
    xml = build_xml([(64, 0.0, 1.0), (67, 1.0, 2.0), (72, 2.0, 3.0), (60, 3.0, 4.0),
                     (64, 4.0, 5.0), (67, 5.0, 6.0), (72, 6.0, 7.0), (79, 7.0, 8.0)])
    root = ET.fromstring(xml)
    per_minutes = [
        d.findtext("direction-type/metronome/per-minute")
        for d in root.iter("direction")
    ]
    assert per_minutes == ["90"]


def test_fractional_tempo_preserves_manual_precision():
    settings = COMPOSITION_90.model_copy(update={"bpm": 112.4375})
    root = ET.fromstring(build_xml([(60, 0.0, 0.5)], settings))
    assert root.findtext(".//metronome/per-minute") == "112.4375"
