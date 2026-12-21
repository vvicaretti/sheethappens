"""Typed mirror of contracts/schemas/canonical-score-1.schema.json.

Carries cross-field invariants JSON Schema cannot express:
measures are consecutive and non-overlapping; notes lie within their measure;
measure ids referenced by notes exist. Tick values are plain ints (960 per
quarter).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TICKS_PER_QUARTER = 960
Staff = Literal[1, 2]  # 1 = treble, 2 = bass
Voice = Literal[1]
Provenance = Literal["transcribed", "manual"]
Accidental = Literal["sharp", "flat", "natural"]


class ScoreMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    title: str | None = None
    composer: str | None = None


class TimeSignature(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    beats: int = Field(ge=1, le=12)
    beat_unit: Literal[2, 4, 8] = Field(alias="beatUnit")


class KeySignature(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    fifths: int = Field(ge=-7, le=7)
    mode: Literal["major", "minor"]


class Measure(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str = Field(pattern=r"^m_[0-9]{4,}$")
    index: int = Field(ge=0)
    start_tick: int = Field(alias="startTick", ge=0)
    duration_ticks: int = Field(alias="durationTicks", ge=1)


class ScoreNote(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str = Field(pattern=r"^sn_[0-9a-z]{10,}$")
    measure_id: str = Field(alias="measureId", pattern=r"^m_[0-9]{4,}$")
    staff: Staff
    voice: Voice
    onset_tick: int = Field(alias="onsetTick", ge=0)
    duration_ticks: int = Field(alias="durationTicks", ge=1)
    pitch: int = Field(ge=0, le=127)
    written_accidental: Accidental | None = Field(default=None, alias="writtenAccidental")
    source_performance_note_ids: list[str] = Field(
        default_factory=list,
        alias="sourcePerformanceNoteIds",
    )
    provenance: Provenance


class ScoreTempoEvent(BaseModel):
    """One canonical tempo breakpoint: from
    ``tick`` onward the score plays at ``bpm``. Populated by the
    performance-mode builder from the published tempo map (segment origins on
    the canonical tick timeline); composition scores carry none and stay on
    the single ``tempoMark``. This is the shared domain contract the
    exporters consume: MIDI set_tempo meta events at these ticks, so playback
    (which parses the exported MIDI) follows the same timeline automatically.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    tick: int = Field(ge=0)
    bpm: float = Field(gt=0)


class CanonicalScore(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_version: str = Field(default="1", alias="schemaVersion")
    metadata: ScoreMetadata | None = None
    ticks_per_quarter: Literal[960] = Field(default=960, alias="ticksPerQuarter")
    time_signature: TimeSignature = Field(alias="timeSignature")
    key_signature: KeySignature = Field(alias="keySignature")
    tempo_mark: float = Field(alias="tempoMark", ge=20, le=400)
    measures: list[Measure]
    notes: list[ScoreNote]
    # canonical tempo breakpoints; empty = fixed tempo_mark throughout
    tempo_events: list[ScoreTempoEvent] = Field(default_factory=list, alias="tempoEvents")

    @model_validator(mode="after")
    def _tempo_events_sorted_and_unique(self) -> CanonicalScore:
        for prev, cur in zip(self.tempo_events, self.tempo_events[1:], strict=False):
            if cur.tick <= prev.tick:
                raise ValueError(
                    "tempoEvents must have strictly increasing ticks: "
                    f"{prev.tick} followed by {cur.tick}"
                )
        return self

    @model_validator(mode="after")
    def _measures_consecutive_and_notes_contained(self) -> CanonicalScore:
        by_id = {m.id: m for m in self.measures}
        if len(by_id) != len(self.measures):
            raise ValueError("measure ids must be unique")
        for i, measure in enumerate(self.measures):
            if measure.index != i:
                raise ValueError(f"measure {measure.id}: index must equal list position")
        for prev, cur in zip(self.measures, self.measures[1:], strict=False):
            if cur.start_tick != prev.start_tick + prev.duration_ticks:
                raise ValueError(
                    f"measures must be consecutive: {prev.id} ends at "
                    f"{prev.start_tick + prev.duration_ticks}, {cur.id} starts at {cur.start_tick}"
                )
        for note in self.notes:
            measure_of = by_id.get(note.measure_id)
            if measure_of is None:
                raise ValueError(f"note {note.id}: unknown measureId {note.measure_id}")
            end = note.onset_tick + note.duration_ticks
            if (
                note.onset_tick < measure_of.start_tick
                or end > measure_of.start_tick + measure_of.duration_ticks
            ):
                raise ValueError(
                    f"note {note.id} [{note.onset_tick}, {end}) lies outside "
                    f"measure {measure_of.id} [{measure_of.start_tick}, "
                    f"{measure_of.start_tick + measure_of.duration_ticks})"
                )
        return self


class ScoreResult(BaseModel):
    """Engine build output: score plus diagnostics. Never partial-arithmetic."""

    score: CanonicalScore
    warnings: list[str] = Field(default_factory=list)
