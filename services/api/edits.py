"""Apply typed edits against a parent canonical score without mutating it.

Edit bounds mirror the canonical-score-1 schema. Moves, resizes and inserts
must fit within a measure. Overlapping notes on the same staff are allowed
only when they share an onset. Duration edits preserve later notes' onsets.
Pitch edits preserve the source note IDs used for playback, and accidental
edits change the written spelling while preserving the sounding pitch.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from engines.score import CanonicalScore, ScoreNote

Staff = Literal[1, 2]
Voice = Literal[1]
Accidental = Literal["sharp", "flat", "natural"]


class EditOpError(Exception):
    """Structured edit failure: stable code + message, optional
    note id for the UI. Surfaces as 422 EDIT_VALIDATION_FAILED."""

    def __init__(self, code: str, message: str, note_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.note_id = note_id


# Structured codes: stable, additive.
NOTE_NOT_FOUND = "NOTE_NOT_FOUND"
MEASURE_NOT_FOUND = "MEASURE_NOT_FOUND"
DUPLICATE_NOTE_ID = "DUPLICATE_NOTE_ID"
COLLISION = "COLLISION"
NOTE_OUTSIDE_MEASURE = "NOTE_OUTSIDE_MEASURE"
ACCIDENTAL_NOT_SPELLABLE = "ACCIDENTAL_NOT_SPELLABLE"

# pitch classes a printed accidental can name without contradicting the note's
# MIDI pitch: sharps/flats exist only for the black keys, naturals only for the
# white keys (there is no double-accidental in the canonical enum)
_BLACK_KEY_PITCH_CLASSES = {1, 3, 6, 8, 10}
_NATURAL_PITCH_CLASSES = {0, 2, 4, 5, 7, 9, 11}


class SetPitch(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["setPitch"]
    note_id: str = Field(alias="noteId", pattern=r"^sn_[0-9a-z]{10,}$")
    pitch: int = Field(ge=0, le=127)
    accidental: Accidental | None = None


class SetOnset(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["setOnset"]
    note_id: str = Field(alias="noteId", pattern=r"^sn_[0-9a-z]{10,}$")
    onset_tick: int = Field(alias="onsetTick", ge=0)


class SetDuration(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["setDuration"]
    note_id: str = Field(alias="noteId", pattern=r"^sn_[0-9a-z]{10,}$")
    duration_ticks: int = Field(alias="durationTicks", ge=1)


class InsertNote(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["insertNote"]
    note_id: str = Field(alias="noteId", pattern=r"^sn_[0-9a-z]{10,}$")
    measure_id: str = Field(alias="measureId", pattern=r"^m_[0-9]{4,}$")
    staff: Staff
    voice: Voice
    onset_tick: int = Field(alias="onsetTick", ge=0)
    duration_ticks: int = Field(alias="durationTicks", ge=1)
    pitch: int = Field(ge=0, le=127)
    accidental: Accidental | None = None


class SetStaff(BaseModel):
    """Move a note between the two staves of the grand-staff layout.

    Staff existence needs no lookup: canonical-score-1 fixes the part as a
    two-staff grand staff (the exporter always writes <staves>2</staves>), so
    the staff enum IS the staff layout — there is no per-part staffLayout
    table to validate against.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["setStaff"]
    note_id: str = Field(alias="noteId", pattern=r"^sn_[0-9a-z]{10,}$")
    staff: Staff


class SetAccidental(BaseModel):
    """Respell a note's pitch spelling without changing its sounding pitch
    (C#/Db): sets writtenAccidental, the canonical spelling hint the exporter
    spells from. `sharp`/`flat` are only meaningful on a black-key pitch class
    and `natural` only on a natural one — anything else would print an
    accidental that names a different MIDI pitch, so _apply_set_accidental
    rejects it.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["setAccidental"]
    note_id: str = Field(alias="noteId", pattern=r"^sn_[0-9a-z]{10,}$")
    accidental: Accidental | None


class DeleteNotes(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["deleteNotes"]
    note_ids: list[str] = Field(alias="noteIds", min_length=1)


EditOperation = SetPitch | SetOnset | SetDuration | SetStaff | SetAccidental | InsertNote | DeleteNotes

_OP_TYPES: dict[str, type[BaseModel]] = {
    "setPitch": SetPitch,
    "setOnset": SetOnset,
    "setDuration": SetDuration,
    "setStaff": SetStaff,
    "setAccidental": SetAccidental,
    "insertNote": InsertNote,
    "deleteNotes": DeleteNotes,
}


def parse_operation(raw: dict[str, Any]) -> EditOperation:
    """Validate one raw op dict (extra keys rejected) → typed model."""
    kind = raw.get("type")
    model = _OP_TYPES.get(kind) if isinstance(kind, str) else None
    if model is None:
        raise EditOpError("INVALID_OPERATION", f"unknown edit operation type: {kind!r}")
    try:
        return model.model_validate(raw)  # type: ignore[arg-type,return-value]
    except ValidationError as exc:
        first = exc.errors()[0]
        raise EditOpError(
            "INVALID_OPERATION",
            f"invalid {kind} operation: {first.get('msg', 'invalid input')}",
        ) from exc


def parse_operations(raw_ops: list[dict[str, Any]]) -> list[EditOperation]:
    return [parse_operation(raw) for raw in raw_ops]


def _check_containment(
    score: CanonicalScore,
    op: str,
    measure_id: str,
    onset: int,
    duration: int,
    note_id: str | None,
) -> None:
    """Note stays inside its measure. No op changes measures, so the input
    score's measure table is authoritative for every op in the batch."""
    measure = next((m for m in score.measures if m.id == measure_id), None)
    if measure is None:
        raise EditOpError(MEASURE_NOT_FOUND, f"measure {measure_id} not found")
    start, length = measure.start_tick, measure.duration_ticks
    end = onset + duration
    if onset < start or end > start + length:
        raise EditOpError(
            NOTE_OUTSIDE_MEASURE,
            f"{op}: note {note_id or ''} [{onset}, {end}) lies outside measure "
            f"{measure_id} [{start}, {start + length})",
            note_id,
        )


def _check_collision(
    notes: list[ScoreNote],
    *,
    op: str,
    staff: int,
    onset: int,
    duration: int,
    ignore_id: str | None,
    note_id: str | None,
) -> None:
    """No partial overlap with a same-staff note. Notes that share an onset form a chord."""
    end = onset + duration
    for other in notes:
        if other.staff != staff or other.id == ignore_id:
            continue
        other_end = other.onset_tick + other.duration_ticks
        if onset < other_end and other.onset_tick < end and onset != other.onset_tick:
            raise EditOpError(
                COLLISION,
                f"{op}: note {note_id or ''} [{onset}, {end}) overlaps {other.id} "
                f"[{other.onset_tick}, {other_end}) on staff {staff}",
                note_id or other.id,
            )


def _manual(note: ScoreNote) -> ScoreNote:
    """A touched note is a manual correction; back-links stay resolvable."""
    return note.model_copy(update={"provenance": "manual"})


def apply_operations(
    score: CanonicalScore, ops: list[EditOperation]
) -> tuple[CanonicalScore, list[dict[str, Any]]]:
    """Apply ops in order → (edited score, inverse batch).

    The inverse batch, applied to the EDITED score in its given order,
    restores the input score. Raises EditOpError on the first invalid op; the score input is
    never mutated.
    """
    notes: list[ScoreNote] = list(score.notes)
    inverses: list[dict[str, Any]] = []

    for op in ops:
        before = [n.model_copy() for n in notes]
        if isinstance(op, SetPitch):
            notes = _apply_set_pitch(score, notes, op)
            inverses.append(
                _set_pitch_op(op.note_id, _old_pitch(before, op.note_id), _old_accidental(before, op.note_id))
            )
        elif isinstance(op, SetOnset):
            notes = _apply_set_onset(score, notes, op)
            inverses.append(
                {"type": "setOnset", "noteId": op.note_id, "onsetTick": _old_note(before, op.note_id).onset_tick}
            )
        elif isinstance(op, SetDuration):
            notes = _apply_set_duration(score, notes, op)
            inverses.append(
                {"type": "setDuration", "noteId": op.note_id, "durationTicks": _old_note(before, op.note_id).duration_ticks}
            )
        elif isinstance(op, SetStaff):
            notes = _apply_set_staff(notes, op)
            inverses.append(
                {"type": "setStaff", "noteId": op.note_id, "staff": _old_note(before, op.note_id).staff}
            )
        elif isinstance(op, SetAccidental):
            notes = _apply_set_accidental(notes, op)
            inverses.append(
                {
                    "type": "setAccidental",
                    "noteId": op.note_id,
                    # explicit null is the op that CLEARS the hint, so the
                    # inverse always carries the key
                    "accidental": _old_note(before, op.note_id).written_accidental,
                }
            )
        elif isinstance(op, InsertNote):
            notes = _apply_insert(score, notes, op)
            inverses.append({"type": "deleteNotes", "noteIds": [op.note_id]})
        elif isinstance(op, DeleteNotes):
            deleted = [n for n in notes if n.id in set(op.note_ids)]
            notes = _apply_delete(notes, op)
            # re-insert in original document order
            inverses.extend(
                {
                    "type": "insertNote",
                    "noteId": n.id,
                    "measureId": n.measure_id,
                    "staff": n.staff,
                    "voice": n.voice,
                    "onsetTick": n.onset_tick,
                    "durationTicks": n.duration_ticks,
                    "pitch": n.pitch,
                    "accidental": n.written_accidental,
                }
                for n in deleted
            )
        else:  # pragma: no cover — parse_operation rejects unknown types
            raise EditOpError("INVALID_OPERATION", f"unknown edit operation type: {op!r}")

    edited = score.model_copy(update={"notes": notes})
    return edited, list(reversed(inverses))


def _old_note(before: list[ScoreNote], note_id: str) -> ScoreNote:
    for n in before:
        if n.id == note_id:
            return n
    raise EditOpError(NOTE_NOT_FOUND, f"note {note_id} not found", note_id)


def _old_pitch(before: list[ScoreNote], note_id: str) -> int:
    return _old_note(before, note_id).pitch


def _old_accidental(before: list[ScoreNote], note_id: str) -> Accidental | None:
    return _old_note(before, note_id).written_accidental


def _set_pitch_op(note_id: str, pitch: int, accidental: Accidental | None) -> dict[str, Any]:
    op = {"type": "setPitch", "noteId": note_id, "pitch": pitch}
    if accidental is not None:
        op["accidental"] = accidental
    return op


def _apply_set_pitch(
    score: CanonicalScore, notes: list[ScoreNote], op: SetPitch
) -> list[ScoreNote]:
    out: list[ScoreNote] = []
    found = False
    for n in notes:
        if n.id != op.note_id:
            out.append(n)
            continue
        found = True
        # a pitch change without an explicit accidental drops the stale
        # written accidental (the exporter spells from pitch + the hint)
        out.append(
            _manual(n.model_copy(update={"pitch": op.pitch, "written_accidental": op.accidental}))
        )
    if not found:
        raise EditOpError(NOTE_NOT_FOUND, f"note {op.note_id} not found", op.note_id)
    return out


def _apply_set_onset(
    score: CanonicalScore, notes: list[ScoreNote], op: SetOnset
) -> list[ScoreNote]:
    target = next((n for n in notes if n.id == op.note_id), None)
    if target is None:
        raise EditOpError(NOTE_NOT_FOUND, f"note {op.note_id} not found", op.note_id)
    _check_containment(
        score, "setOnset", target.measure_id, op.onset_tick, target.duration_ticks, target.id
    )
    _check_collision(
        notes, op="setOnset", staff=target.staff, onset=op.onset_tick,
        duration=target.duration_ticks, ignore_id=target.id, note_id=target.id,
    )
    return [
        _manual(n.model_copy(update={"onset_tick": op.onset_tick})) if n.id == op.note_id else n
        for n in notes
    ]


def _apply_set_duration(
    score: CanonicalScore, notes: list[ScoreNote], op: SetDuration
) -> list[ScoreNote]:
    target = next((n for n in notes if n.id == op.note_id), None)
    if target is None:
        raise EditOpError(NOTE_NOT_FOUND, f"note {op.note_id} not found", op.note_id)
    _check_containment(
        score, "setDuration", target.measure_id, target.onset_tick, op.duration_ticks, target.id
    )
    _check_collision(
        notes, op="setDuration", staff=target.staff, onset=target.onset_tick,
        duration=op.duration_ticks, ignore_id=target.id, note_id=target.id,
    )
    return [
        _manual(n.model_copy(update={"duration_ticks": op.duration_ticks})) if n.id == op.note_id else n
        for n in notes
    ]


def _apply_set_staff(
    notes: list[ScoreNote], op: SetStaff
) -> list[ScoreNote]:
    """Move a note to another staff of the grand-staff layout. Measure/voice
    identity is untouched (a staff move is not a re-timing), and the move must
    obey the same no-partial-overlap rule as every other placement change.
    A same-staff setStaff is allowed and just flips provenance."""
    target = next((n for n in notes if n.id == op.note_id), None)
    if target is None:
        raise EditOpError(NOTE_NOT_FOUND, f"note {op.note_id} not found", op.note_id)
    _check_collision(
        notes, op="setStaff", staff=op.staff, onset=target.onset_tick,
        duration=target.duration_ticks, ignore_id=target.id, note_id=target.id,
    )
    return [
        _manual(n.model_copy(update={"staff": op.staff})) if n.id == op.note_id else n
        for n in notes
    ]


def _apply_set_accidental(
    notes: list[ScoreNote], op: SetAccidental
) -> list[ScoreNote]:
    """Set the spelling hint; the sounding pitch never changes."""
    target = next((n for n in notes if n.id == op.note_id), None)
    if target is None:
        raise EditOpError(NOTE_NOT_FOUND, f"note {op.note_id} not found", op.note_id)
    pitch_class = target.pitch % 12
    spellable = (
        _BLACK_KEY_PITCH_CLASSES if op.accidental in ("sharp", "flat")
        else _NATURAL_PITCH_CLASSES if op.accidental == "natural"
        else None  # null clears the hint — always allowed
    )
    if spellable is not None and pitch_class not in spellable:
        raise EditOpError(
            ACCIDENTAL_NOT_SPELLABLE,
            f"setAccidental: a {op.accidental} cannot name the sounding pitch "
            f"{target.pitch} of note {op.note_id} — respell it from a pitch "
            "class that has that accidental",
            op.note_id,
        )
    return [
        _manual(n.model_copy(update={"written_accidental": op.accidental}))
        if n.id == op.note_id else n
        for n in notes
    ]


def _apply_insert(
    score: CanonicalScore, notes: list[ScoreNote], op: InsertNote
) -> list[ScoreNote]:
    if any(n.id == op.note_id for n in notes):
        raise EditOpError(DUPLICATE_NOTE_ID, f"note id {op.note_id} already exists", op.note_id)
    _check_containment(
        score, "insertNote", op.measure_id, op.onset_tick, op.duration_ticks, op.note_id
    )
    _check_collision(
        notes, op="insertNote", staff=op.staff, onset=op.onset_tick,
        duration=op.duration_ticks, ignore_id=None, note_id=op.note_id,
    )
    note = ScoreNote(
        id=op.note_id,
        measure_id=op.measure_id,
        staff=op.staff,
        voice=op.voice,
        onset_tick=op.onset_tick,
        duration_ticks=op.duration_ticks,
        pitch=op.pitch,
        written_accidental=op.accidental,
        source_performance_note_ids=[],
        provenance="manual",  # an inserted note has no performance source
    )
    return [*notes, note]


def _apply_delete(notes: list[ScoreNote], op: DeleteNotes) -> list[ScoreNote]:
    ids = set(op.note_ids)
    if len(ids) != len(op.note_ids):
        raise EditOpError("INVALID_OPERATION", "deleteNotes repeats a note id")
    missing = ids - {n.id for n in notes}
    if missing:
        first_missing = min(missing)
        raise EditOpError(NOTE_NOT_FOUND, f"note {first_missing} not found", first_missing)
    return [n for n in notes if n.id not in ids]


def edits_module_version() -> str:
    return "1"


def canonical_json(score: CanonicalScore) -> str:
    """Serialise exactly the way the pipeline publishes (aliases, no Nones)."""
    return json.dumps(
        json.loads(score.model_dump_json(by_alias=True, exclude_none=True)), indent=1
    )
