"""Canonical score: schema validation + typed mirror invariants."""

import json
import pathlib

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError
from pydantic import ValidationError

from engines.score import CanonicalScore

SCHEMA = json.loads((pathlib.Path("contracts/schemas/canonical-score-1.schema.json")).read_text())


def validator():
    return Draft202012Validator(SCHEMA)


def make_score(**overrides):
    doc = {
        "schemaVersion": "1",
        "metadata": {"title": "Etude", "composer": "X. Y."},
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
                "id": "sn_01abcd2345",
                "measureId": "m_0001",
                "staff": 1,
                "voice": 1,
                "onsetTick": 0,
                "durationTicks": 480,
                "pitch": 64,
                "sourcePerformanceNoteIds": ["pn_01abcd2345"],
                "provenance": "transcribed",
            }
        ],
    }
    doc.update(overrides)
    return doc


def make_invalid(mutator):
    doc = make_score()
    mutator(doc)
    return doc


def test_schema_validates_valid_doc():
    validator().validate(make_score())


def test_schema_rejects_zero_duration():
    def set_zero(doc):
        doc["notes"][0]["durationTicks"] = 0

    with pytest.raises(SchemaValidationError):
        validator().validate(make_invalid(set_zero))


def test_schema_rejects_staff_3():
    def set_staff(doc):
        doc["notes"][0]["staff"] = 3

    with pytest.raises(SchemaValidationError):
        validator().validate(make_invalid(set_staff))


def test_schema_rejects_wrong_ticks_per_quarter():
    def set_tpq(doc):
        doc["ticksPerQuarter"] = 480

    with pytest.raises(SchemaValidationError):
        validator().validate(make_invalid(set_tpq))


def test_model_rejects_note_outside_measure():
    def push_out(doc):
        doc["notes"][0]["onsetTick"] = 4000  # beyond m_0001 end 3840

    doc = make_invalid(push_out)
    with pytest.raises(ValidationError):
        CanonicalScore.model_validate(doc)


def test_model_rejects_gap_between_measures():
    def make_gap(doc):
        doc["measures"][1]["startTick"] = 3900

    doc = make_invalid(make_gap)
    with pytest.raises(ValidationError):
        CanonicalScore.model_validate(doc)


def test_model_rejects_unknown_measure_reference():
    def bad_ref(doc):
        doc["notes"][0]["measureId"] = "m_0009"

    doc = make_invalid(bad_ref)
    with pytest.raises(ValidationError):
        CanonicalScore.model_validate(doc)


def test_model_rejects_wrong_measure_index():
    def bad_index(doc):
        doc["measures"][1]["index"] = 0

    doc = make_invalid(bad_index)
    with pytest.raises(ValidationError):
        CanonicalScore.model_validate(doc)


def test_model_dump_round_trips_through_schema():
    doc = CanonicalScore.model_validate(make_score())
    payload = json.loads(doc.model_dump_json(by_alias=True, exclude_none=True))
    validator().validate(payload)
