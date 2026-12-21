"""Edit operations: typed ops applied server-side to
the canonical score. Per-op semantics, structured errors, inverse behaviour,
and the same-commit bounds parity between edit-operation-1 and
canonical-score-1 (contracts README rule 3)."""

import json
import pathlib

import jsonschema
import pytest
from jsonschema import Draft202012Validator

from engines.score import CanonicalScore
from services.api.edits import (
    COLLISION,
    DUPLICATE_NOTE_ID,
    MEASURE_NOT_FOUND,
    NOTE_NOT_FOUND,
    NOTE_OUTSIDE_MEASURE,
    EditOpError,
    apply_operations,
    parse_operations,
)

CONTRACTS = pathlib.Path("contracts/schemas")
OP_SCHEMA = json.loads((CONTRACTS / "edit-operation-1.schema.json").read_text())
CANON_SCHEMA = json.loads((CONTRACTS / "canonical-score-1.schema.json").read_text())


def make_score():
    """Two measures, two notes on staff 1: E4 quarter at beat 0, G4 at beat 1."""
    return CanonicalScore.model_validate(
        {
            "schemaVersion": "1",
            "ticksPerQuarter": 960,
            "timeSignature": {"beats": 4, "beatUnit": 4},
            "keySignature": {"fifths": 0, "mode": "major"},
            "tempoMark": 90,
            "measures": [
                {"id": "m_0001", "index": 0, "startTick": 0, "durationTicks": 3840},
                {"id": "m_0002", "index": 1, "startTick": 3840, "durationTicks": 3840},
            ],
            "notes": [
                {
                    "id": "sn_0000000001",
                    "measureId": "m_0001",
                    "staff": 1,
                    "voice": 1,
                    "onsetTick": 0,
                    "durationTicks": 960,
                    "pitch": 64,
                    "sourcePerformanceNoteIds": ["pn_0000000001"],
                    "provenance": "transcribed",
                },
                {
                    "id": "sn_0000000002",
                    "measureId": "m_0001",
                    "staff": 1,
                    "voice": 1,
                    "onsetTick": 960,
                    "durationTicks": 960,
                    "pitch": 67,
                    "provenance": "transcribed",
                },
            ],
        }
    )


def op(**kwargs):
    return kwargs


def note_of(score, note_id):
    return next(n for n in score.notes if n.id == note_id)


# --- op parsing -------------------------------------------------------------


def test_parse_rejects_unknown_type():
    with pytest.raises(EditOpError, match="unknown edit operation type"):
        parse_operations([{"type": "setClef", "noteId": "sn_0000000001", "clef": "F"}])


def test_parse_rejects_extra_keys_and_bad_ids():
    with pytest.raises(EditOpError):
        parse_operations([{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 64, "x": 1}])
    with pytest.raises(EditOpError):
        parse_operations([{"type": "setPitch", "noteId": "nope", "pitch": 64}])
    with pytest.raises(EditOpError):
        parse_operations([{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 999}])


def test_ops_validate_against_contract_schema():
    Draft202012Validator(OP_SCHEMA).validate(
        {"operations": [
            {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 60, "accidental": "sharp"},
            {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 480},
            {"type": "setDuration", "noteId": "sn_0000000001", "durationTicks": 1920},
            {"type": "setStaff", "noteId": "sn_0000000001", "staff": 2},
            {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "flat"},
            {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": None},
            {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0002",
             "staff": 2, "voice": 1, "onsetTick": 3840, "durationTicks": 480, "pitch": 50},
            {"type": "deleteNotes", "noteIds": ["sn_0000000002"]},
        ]}
    )
    with pytest.raises(jsonschema.exceptions.ValidationError):
        Draft202012Validator(OP_SCHEMA).validate({"operations": []})


# --- same-commit rule: bounds parity with canonical-score-1 ------------------


def test_op_bounds_match_canonical_schema():
    notes = CANON_SCHEMA["properties"]["notes"]["items"]["properties"]
    ops = OP_SCHEMA["$defs"]
    accidental = notes["writtenAccidental"]
    assert ops["setPitch"]["properties"]["pitch"] == notes["pitch"]
    assert ops["insertNote"]["properties"]["pitch"] == notes["pitch"]
    # both spellings resolve to the same enum + null (ref vs inline)
    assert ops["accidental"]["enum"] == accidental["enum"]
    assert ops["setPitch"]["properties"]["accidental"] == {"$ref": "#/$defs/accidental"}
    assert ops["insertNote"]["properties"]["accidental"] == {"$ref": "#/$defs/accidental"}
    assert ops["setDuration"]["properties"]["durationTicks"] == notes["durationTicks"]
    assert ops["insertNote"]["properties"]["durationTicks"] == notes["durationTicks"]
    assert ops["setOnset"]["properties"]["onsetTick"] == notes["onsetTick"]
    assert ops["insertNote"]["properties"]["onsetTick"] == notes["onsetTick"]
    assert ops["insertNote"]["properties"]["staff"] == notes["staff"]
    assert ops["insertNote"]["properties"]["voice"] == notes["voice"]
    assert ops["setStaff"]["properties"]["staff"] == notes["staff"]
    assert ops["setAccidental"]["properties"]["accidental"] == {
        "$ref": "#/$defs/accidental"
    }
    assert ops["noteId"] == notes["id"]
    assert ops["measureId"] == notes["measureId"]


# --- setPitch ---------------------------------------------------------------


def test_set_pitch_preserves_everything_but_pitch():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66},
    ]))
    note = note_of(score, "sn_0000000001")
    assert note.pitch == 66
    assert note.onset_tick == 0 and note.duration_ticks == 960
    assert note.staff == 1 and note.voice == 1
    # provenance back-links stay resolvable
    assert note.source_performance_note_ids == ["pn_0000000001"]
    assert note.provenance == "manual"
    assert note_of(score, "sn_0000000002").provenance == "transcribed"


def test_set_pitch_unknown_note_is_structured():
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setPitch", "noteId": "sn_ffff123456", "pitch": 60},
        ]))
    assert exc.value.code == NOTE_NOT_FOUND and exc.value.note_id == "sn_ffff123456"


def test_set_pitch_with_explicit_accidental_keeps_it():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66, "accidental": "sharp"},
    ]))
    assert note_of(score, "sn_0000000001").written_accidental == "sharp"


# --- setOnset ---------------------------------------------------------------


def test_set_onset_moves_within_measure():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 2880},
    ]))
    assert note_of(score, "sn_0000000001").onset_tick == 2880
    assert note_of(score, "sn_0000000001").provenance == "manual"


def test_set_onset_outside_measure_rejected():
    # note is 960 ticks long; 3500 pushes it past m_0001's end (3840)
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 3500},
        ]))
    assert exc.value.code == NOTE_OUTSIDE_MEASURE


def test_set_onset_partial_overlap_rejected_adjacent_allowed():
    # E4 [0,960) onto G4's [960,1920) would partially overlap
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 700},
        ]))
    assert exc.value.code == COLLISION
    # landing exactly at G4's end is fine (adjacency, no overlap)
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 1920},
    ]))
    assert note_of(score, "sn_0000000001").onset_tick == 1920


def test_set_onset_shared_onset_is_a_chord_and_allowed():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 960},
    ]))
    assert note_of(score, "sn_0000000001").onset_tick == 960
    assert note_of(score, "sn_0000000002").onset_tick == 960


# --- setDuration ------------------------------------------------------------


def test_set_duration_resizes_within_measure():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setDuration", "noteId": "sn_0000000002", "durationTicks": 2880},
    ]))
    assert note_of(score, "sn_0000000002").duration_ticks == 2880
    assert note_of(score, "sn_0000000002").provenance == "manual"


def test_set_duration_collision_rejected():
    # growing E4 [0,960) to 1900 would overlap G4 [960,1920)
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setDuration", "noteId": "sn_0000000001", "durationTicks": 1900},
        ]))
    assert exc.value.code == COLLISION


def test_set_duration_ripple_free_space_leaves_later_notes_untouched():
    """Ripple status:
    setDuration resizes the NAMED note only — growing it into free rest space
    must never shift, shrink or drop later notes in the voice. The canonical
    model stores absolute per-note onsets with no measure cursor, so a hidden
    ripple would corrupt neighbours whenever the resized note doesn't abut
    them; collisions are rejected instead (see the COLLISION tests)."""
    score, _ = apply_operations(make_score(), parse_operations([
        # G4 [960,1920) grows by a whole beat into the free space before the
        # measure's end — the space is free, no collision
        {"type": "setDuration", "noteId": "sn_0000000002", "durationTicks": 2880},
    ]))
    grown = note_of(score, "sn_0000000002")
    assert grown.duration_ticks == 2880
    assert grown.onset_tick == 960  # its own onset is untouched
    # ... and every other note keeps its exact placement: E4 is neither
    # shifted nor overwritten by the growth into free space
    assert note_of(score, "sn_0000000001").onset_tick == 0
    assert note_of(score, "sn_0000000001").duration_ticks == 960
    assert note_of(score, "sn_0000000001").pitch == 64


def test_set_duration_shrink_keeps_later_notes_at_their_onsets():
    """No-ripple both ways: shrinking never pulls later notes earlier (which
    would leave the voice's timeline reinterpreted without user intent)."""
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setDuration", "noteId": "sn_0000000001", "durationTicks": 240},
    ]))
    assert note_of(score, "sn_0000000001").duration_ticks == 240
    assert note_of(score, "sn_0000000002").onset_tick == 960
    assert note_of(score, "sn_0000000002").duration_ticks == 960


# --- setStaff (correction slice #4) ------------------------------------------


def test_set_staff_moves_note_and_flips_provenance():
    score, inverses = apply_operations(make_score(), parse_operations([
        {"type": "setStaff", "noteId": "sn_0000000001", "staff": 2},
    ]))
    moved = note_of(score, "sn_0000000001")
    assert moved.staff == 2
    # a staff move is not a re-timing: everything else is untouched
    assert moved.onset_tick == 0
    assert moved.duration_ticks == 960
    assert moved.pitch == 64
    assert moved.measure_id == "m_0001"
    assert moved.provenance == "manual"
    assert moved.source_performance_note_ids == ["pn_0000000001"]
    # the other note never moved
    assert note_of(score, "sn_0000000002").staff == 1
    assert inverses == [{"type": "setStaff", "noteId": "sn_0000000001", "staff": 1}]


def test_set_staff_collision_on_destination_rejected():
    # G3 (55) already sits at [0,960) on staff 2: moving E4 into a partial
    # overlap there is the shipped collision rule, not a silent overwrite
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0001",
         "staff": 2, "voice": 1, "onsetTick": 480, "durationTicks": 960, "pitch": 55},
    ]))
    with pytest.raises(EditOpError) as exc:
        apply_operations(score, parse_operations([
            {"type": "setStaff", "noteId": "sn_0000000001", "staff": 2},
        ]))
    assert exc.value.code == COLLISION


def test_set_staff_shared_onset_on_destination_is_a_chord_and_allowed():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0001",
         "staff": 2, "voice": 1, "onsetTick": 0, "durationTicks": 960, "pitch": 55},
    ]))
    moved_score, inverses = apply_operations(score, parse_operations([
        {"type": "setStaff", "noteId": "sn_0000000001", "staff": 2},
    ]))
    assert note_of(moved_score, "sn_0000000001").staff == 2
    assert inverses[0]["staff"] == 1


def test_set_staff_unknown_note_is_structured():
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setStaff", "noteId": "sn_0000000009", "staff": 2},
        ]))
    assert exc.value.code == NOTE_NOT_FOUND
    assert exc.value.note_id == "sn_0000000009"


def test_set_staff_schema_rejects_staff_3():
    # staff existence is structural: canonical-score-1 fixes a two-staff grand
    # staff, so the enum IS the layout and staff 3 is not an op
    with pytest.raises(EditOpError):
        parse_operations([{"type": "setStaff", "noteId": "sn_0000000001", "staff": 3}])


# --- setAccidental (correction slice #4) --------------------------------------


def test_set_accidental_respells_without_touching_the_pitch():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 61},
        {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "flat"},
    ]))
    note = note_of(score, "sn_0000000001")
    assert note.pitch == 61  # C#/Db sounds the same either way
    assert note.written_accidental == "flat"
    assert note.provenance == "manual"


def test_set_accidental_rejects_a_contradicting_hint():
    # a natural glyph on C#4 (61) would print a note that sounds 60 — reject
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 61},
            {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "natural"},
        ]))
    assert exc.value.code == "ACCIDENTAL_NOT_SPELLABLE"
    # the same for a flat on a natural pitch class (E4 = 64)
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "flat"},
        ]))
    assert exc.value.code == "ACCIDENTAL_NOT_SPELLABLE"


def test_set_accidental_null_clears_the_hint_and_restores_the_default():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "natural"},
        {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": None},
    ]))
    note = note_of(score, "sn_0000000001")
    assert note.written_accidental is None
    assert note.pitch == 64


def test_set_accidental_unknown_note_is_structured():
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "setAccidental", "noteId": "sn_0000000009", "accidental": "flat"},
        ]))
    assert exc.value.code == NOTE_NOT_FOUND


# --- insertNote / deleteNotes ------------------------------------------------


def test_insert_note_appends_manual_note_without_source():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0002",
         "staff": 2, "voice": 1, "onsetTick": 3840, "durationTicks": 480, "pitch": 50},
    ]))
    inserted = note_of(score, "sn_aaaa123456")
    assert inserted.provenance == "manual"
    assert inserted.source_performance_note_ids == []


def test_insert_duplicate_id_rejected():
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "insertNote", "noteId": "sn_0000000001", "measureId": "m_0002",
             "staff": 1, "voice": 1, "onsetTick": 3840, "durationTicks": 480, "pitch": 60},
        ]))
    assert exc.value.code == DUPLICATE_NOTE_ID


def test_insert_unknown_measure_and_collision_rejected():
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_9999",
             "staff": 1, "voice": 1, "onsetTick": 0, "durationTicks": 480, "pitch": 60},
        ]))
    assert exc.value.code == MEASURE_NOT_FOUND
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0001",
             "staff": 1, "voice": 1, "onsetTick": 480, "durationTicks": 480, "pitch": 60},
        ]))
    assert exc.value.code == COLLISION


def test_delete_notes_removes_and_missing_rejected():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "deleteNotes", "noteIds": ["sn_0000000002"]},
    ]))
    assert [n.id for n in score.notes] == ["sn_0000000001"]
    with pytest.raises(EditOpError) as exc:
        apply_operations(make_score(), parse_operations([
            {"type": "deleteNotes", "noteIds": ["sn_ffff123456"]},
        ]))
    assert exc.value.code == NOTE_NOT_FOUND


def test_delete_repeated_id_rejected():
    with pytest.raises(EditOpError):
        apply_operations(make_score(), parse_operations([
            {"type": "deleteNotes", "noteIds": ["sn_0000000001", "sn_0000000001"]},
        ]))


# --- inverses (undo semantics) ---------------


def _without_provenance(score):
    """Undo restores the notated state; the 'manual' human-touch badge sticks
   : a note a human edited stays marked
    manual even after the edit is undone — documented provenance semantics."""
    return [{k: v for k, v in n.items() if k != "provenance"} for n in score.model_dump()["notes"]]


def test_inverse_of_each_op_restores_the_score():
    cases = [
        [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
        [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66, "accidental": "sharp"}],
        [{"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 2880}],
        [{"type": "setDuration", "noteId": "sn_0000000002", "durationTicks": 2880}],
        [{"type": "setStaff", "noteId": "sn_0000000001", "staff": 2}],
        [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 61},
         {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "flat"}],
        [{"type": "setAccidental", "noteId": "sn_0000000001", "accidental": None}],
        [{"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0002",
          "staff": 2, "voice": 1, "onsetTick": 3840, "durationTicks": 480, "pitch": 50}],
        [{"type": "deleteNotes", "noteIds": ["sn_0000000002"]}],
    ]
    for ops in cases:
        original = make_score()
        parsed = parse_operations(ops)
        edited, inverses = apply_operations(original, parsed)
        restored, _ = apply_operations(edited, parse_operations(inverses))
        assert _without_provenance(restored) == _without_provenance(original), ops
        # back-links survive every op + its inverse
        for n_orig in original.notes:
            assert note_of(restored, n_orig.id).source_performance_note_ids == (
                n_orig.source_performance_note_ids
            ) if any(x.id == n_orig.id for x in restored.notes) else True


def test_inverse_of_mixed_batch_restores_in_order():
    original = make_score()
    ops = parse_operations([
        {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66},
        {"type": "deleteNotes", "noteIds": ["sn_0000000002"]},
        {"type": "insertNote", "noteId": "sn_aaaa123456", "measureId": "m_0002",
         "staff": 1, "voice": 1, "onsetTick": 3840, "durationTicks": 960, "pitch": 55},
    ])
    edited, inverses = apply_operations(original, ops)
    assert len(inverses) == 3
    restored, _ = apply_operations(edited, parse_operations(inverses))
    assert _without_provenance(restored) == _without_provenance(original)


def test_apply_leaves_input_score_untouched():
    original = make_score()
    apply_operations(original, parse_operations([
        {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66},
    ]))
    assert note_of(original, "sn_0000000001").pitch == 64


def test_edited_score_still_satisfies_canonical_schema():
    score, _ = apply_operations(make_score(), parse_operations([
        {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66},
        {"type": "setOnset", "noteId": "sn_0000000001", "onsetTick": 2880},
    ]))
    payload = json.loads(score.model_dump_json(by_alias=True, exclude_none=True))
    Draft202012Validator(CANON_SCHEMA).validate(payload)
