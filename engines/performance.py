"""Typed mirror of contracts/schemas/performance-document-{1,2}.schema.json.

The JSON Schemas are the interop boundary artifacts; these pydantic models carry
the cross-field invariants JSON Schema cannot express (offsetSec > onsetSec).
Any field added here must be added to the schema in the same change, and vice
versa (see contracts/README.md).

Versions:
- v1: audio-engine transcription, `asset` required.
- v2: adds `source` (required), MIDI-file provenance via an OPTIONAL `asset`
  (an SMF has no sample rate/channels), and pedal/tempo/meter evidence lists.
  Every consumer loads documents through `load_performance_document`, which
  accepts v1 and v2.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator


class Asset(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    asset_id: str = Field(alias="assetId")
    checksum_sha256: str = Field(alias="checksumSha256", pattern=r"^[0-9a-f]{64}$")
    duration_sec: float = Field(alias="durationSec", ge=0)
    channels: int
    sample_rate: int = Field(alias="sampleRate", ge=8000, le=192000)


class MusicalSettings(BaseModel):
    """User-declared musical context. Composition mode implies a
    known tempo/metre; performance mode leaves timing inference to the engine."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    mode: str  # "composition" | "performance"
    metre: str = "4/4"  # v0: 4/4 only (deterministic path)
    bpm: float | None = Field(default=None, ge=20, le=400)


class PerformanceNote(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str = Field(pattern=r"^pn_[0-9a-z]{10,}$")
    pitch: int = Field(ge=0, le=127)
    onset_sec: float = Field(alias="onsetSec", ge=0)
    offset_sec: float = Field(alias="offsetSec", gt=0)
    velocity: int = Field(ge=0, le=127)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _offset_after_onset(self) -> PerformanceNote:
        if self.offset_sec <= self.onset_sec:
            raise ValueError(f"offsetSec must be strictly after onsetSec (note {self.id})")
        return self


class PedalEvent(BaseModel):
    """Raw MIDI controller evidence. CC 64 = sustain, 66 =
    sostenuto, 67 = soft. Deliberately NOT merged with note on/off: a pedal-up
    is never a key release and vice versa."""

    model_config = ConfigDict(extra="forbid")

    cc: Literal[64, 66, 67]
    value: int = Field(ge=0, le=127)
    sec: float = Field(ge=0)


class TempoEvent(BaseModel):
    """A `set_tempo` SMF meta event, seconds absolute."""

    model_config = ConfigDict(extra="forbid")

    bpm: float = Field(gt=0, le=1000)
    sec: float = Field(ge=0)


class MeterEvent(BaseModel):
    """A `time_signature` SMF meta event, seconds absolute."""

    model_config = ConfigDict(extra="forbid")

    numerator: int = Field(ge=1, le=255)
    denominator: int = Field(ge=1, le=64)
    sec: float = Field(ge=0)


class PerformanceDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_version: str = Field(default="1", alias="schemaVersion")
    source: Literal["audio-engine", "midi-file"] = "audio-engine"
    asset: Asset | None = None  # audio docs require it; midi-file docs omit it
    tempo_hint: MusicalSettings | None = Field(default=None, alias="tempoHint")
    notes: list[PerformanceNote]
    pedal_events: list[PedalEvent] = Field(default_factory=list, alias="pedalEvents")
    tempo_events: list[TempoEvent] = Field(default_factory=list, alias="tempoEvents")
    meter_events: list[MeterEvent] = Field(default_factory=list, alias="meterEvents")

    @model_validator(mode="after")
    def _version_shape(self) -> PerformanceDocument:
        if self.schema_version not in ("1", "2"):
            raise ValueError(f"unsupported schemaVersion: {self.schema_version}")
        if self.schema_version == "1":
            # v1 documents carry no v2 fields: strict older-readers would reject
            # them, so the typed mirror rejects them too (round-trip honesty).
            if self.asset is None:
                raise ValueError("v1 performance document requires asset")
            if self.source != "audio-engine" or self.pedal_events or self.tempo_events \
                    or self.meter_events:
                raise ValueError("v1 performance document must not carry v2 fields")
        elif self.source == "midi-file" and self.asset is not None:
            raise ValueError("midi-file documents carry provenance on the run row, not asset")
        elif self.source == "audio-engine" and self.asset is None:
            raise ValueError("audio-engine documents require asset")
        return self

    @model_serializer(mode="wrap")
    def _version_clean_dump(self, handler) -> dict:
        """v1-tagged documents never serialize v2-only keys, so a v1 dump stays
        byte-compatible with the strict v1 schema (additionalProperties: false)."""
        data = handler(self)
        if self.schema_version == "1":
            for key in ("source", "pedalEvents", "tempoEvents", "meterEvents"):
                data.pop(key, None)
        return data


def load_performance_document(payload: Any) -> PerformanceDocument:
    """Versioned entry point: accepts v1 AND v2 documents, so every
    consumer (worker reload, score builder, API serialisation) has one loader
    that stays forward-compatible."""
    if isinstance(payload, (str, bytes)):
        import json

        payload = json.loads(payload)
    return PerformanceDocument.model_validate(payload)
