"""Performance document: schema validation + typed mirror."""

import json
import pathlib

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError
from pydantic import ValidationError

from engines.performance import PerformanceDocument, load_performance_document

SCHEMA = json.loads(
    (pathlib.Path("contracts/schemas/performance-document-1.schema.json")).read_text()
)

CHECKSUM = "ab" * 32


def validator():
    return Draft202012Validator(SCHEMA)


@pytest.fixture()
def valid_doc():
    return {
        "schemaVersion": "1",
        "asset": {
            "assetId": "as_abc",
            "checksumSha256": CHECKSUM,
            "durationSec": 10.0,
            "channels": 2,
            "sampleRate": 48000,
        },
        "tempoHint": {"mode": "composition", "metre": "4/4", "bpm": 90},
        "notes": [
            {
                "id": "pn_01abcd2345",
                "pitch": 64,
                "onsetSec": 0.0,
                "offsetSec": 0.5,
                "velocity": 80,
                "confidence": 0.9,
            },
            {
                "id": "pn_02abcd2345",
                "pitch": 60,
                "onsetSec": 0.5,
                "offsetSec": 1.0,
                "velocity": 70,
            },
        ],
    }


def test_schema_validates_valid_doc(valid_doc):
    validator().validate(valid_doc)


def test_schema_rejects_bad_pitch(valid_doc):
    valid_doc["notes"][0]["pitch"] = 128
    with pytest.raises(SchemaValidationError):
        validator().validate(valid_doc)


def test_schema_rejects_unknown_field(valid_doc):
    valid_doc["notes"][0]["svgKey"] = 1  # renderer concerns must never leak in
    with pytest.raises(SchemaValidationError):
        validator().validate(valid_doc)


def test_schema_rejects_bad_checksum(valid_doc):
    valid_doc["asset"]["checksumSha256"] = "not-a-checksum"
    with pytest.raises(SchemaValidationError):
        validator().validate(valid_doc)


def test_schema_undefined_offset_before_zero(valid_doc):
    valid_doc["notes"][0]["offsetSec"] = -1.0
    with pytest.raises(SchemaValidationError):
        validator().validate(valid_doc)


def test_model_accepts_document(valid_doc):
    doc = PerformanceDocument.model_validate(valid_doc)
    assert doc.notes[0].confidence == 0.9
    assert doc.notes[1].confidence is None  # missing confidence stays None, never invented


def test_model_rejects_offset_at_or_before_onset(valid_doc):
    valid_doc["notes"][0]["offsetSec"] = valid_doc["notes"][0]["onsetSec"]
    with pytest.raises(ValidationError):
        PerformanceDocument.model_validate(valid_doc)


def test_model_dump_round_trips_through_schema(valid_doc):
    doc = PerformanceDocument.model_validate(valid_doc)
    # exclude_none is the production serializer rule: unknown/absent optional values
    # (confidence) are omitted, never null
    validator().validate(json.loads(doc.model_dump_json(by_alias=True, exclude_none=True)))


def test_model_dump_omits_absent_confidence(valid_doc):
    doc = PerformanceDocument.model_validate(valid_doc)
    payload = json.loads(doc.model_dump_json(by_alias=True, exclude_none=True))
    assert "confidence" not in payload["notes"][1]
    assert payload["notes"][0]["confidence"] == 0.9


# --- v2: MIDI-file note sources + pedal/tempo/meter evidence ------


def v2_doc() -> dict:
    return {
        "schemaVersion": "2",
        "source": "midi-file",
        "notes": [
            {"id": "pn_01abcd2345", "pitch": 64, "onsetSec": 0.0,
             "offsetSec": 0.5, "velocity": 80},
        ],
        "pedalEvents": [{"cc": 64, "value": 127, "sec": 0.1}],
        "tempoEvents": [{"bpm": 96, "sec": 0.0}],
        "meterEvents": [{"numerator": 4, "denominator": 4, "sec": 0.0}],
    }


def test_v2_schema_validates_midi_document():
    v2_schema = json.loads(
        (pathlib.Path("contracts/schemas/performance-document-2.schema.json")).read_text()
    )
    Draft202012Validator(v2_schema).validate(v2_doc())


def test_v2_schema_rejects_audio_doc_with_asset_and_wrong_source():
    v2_schema = json.loads(
        (pathlib.Path("contracts/schemas/performance-document-2.schema.json")).read_text()
    )
    bad = v2_doc()
    bad["source"] = "midi-file"
    bad["asset"] = {  # midi-file docs omit asset (run row provenance)
        "assetId": "as_abc", "checksumSha256": CHECKSUM, "durationSec": 10.0,
        "channels": 2, "sampleRate": 48000,
    }
    with pytest.raises(SchemaValidationError):
        Draft202012Validator(v2_schema).validate(bad)


def test_model_accepts_v2_and_defaults_source_for_v1(valid_doc):
    loaded = PerformanceDocument.model_validate(v2_doc())
    assert loaded.source == "midi-file"
    assert loaded.pedal_events[0].cc == 64
    # v1 documents default to the audio-engine source, no v2 fields
    v1 = PerformanceDocument.model_validate(valid_doc)
    assert v1.source == "audio-engine"
    assert v1.pedal_events == []


def test_model_rejects_midi_doc_with_asset():
    bad = v2_doc()
    bad["asset"] = {
        "assetId": "as_abc", "checksumSha256": CHECKSUM, "durationSec": 10.0,
        "channels": 2, "sampleRate": 48000,
    }
    with pytest.raises(ValidationError):
        PerformanceDocument.model_validate(bad)


def test_model_rejects_v1_doc_carrying_v2_fields(valid_doc):
    bad = dict(valid_doc)
    bad["pedalEvents"] = [{"cc": 64, "value": 127, "sec": 0.0}]
    with pytest.raises(ValidationError):
        PerformanceDocument.model_validate(bad)


def test_v2_dump_round_trips_through_v2_schema():
    loaded = PerformanceDocument.model_validate(v2_doc())
    schema = json.loads(
        (pathlib.Path("contracts/schemas/performance-document-2.schema.json")).read_text()
    )
    Draft202012Validator(schema).validate(
        json.loads(loaded.model_dump_json(by_alias=True, exclude_none=True))
    )


def test_registry_accepts_v1_and_v2(valid_doc):
    assert load_performance_document(valid_doc).schema_version == "1"
    assert load_performance_document(v2_doc()).schema_version == "2"
    assert load_performance_document(json.dumps(valid_doc)).asset is not None
