"""Deterministic performance→score baseline.

Composition mode with a declared tempo: quantises onsets to the grid, splits
staves at C4, emits consecutive 4/4 measures, clamps barline-crossing
durations, and keeps every snapped collision instead of
rewriting neighbours. Pure: same input → same ScoreResult.
"""

from __future__ import annotations

import itertools

from engines.deterministic.quantise import TICKS_PER_QUARTER, seconds_to_ticks_exact, snap_tick
from engines.duration import best_effort_type, duration_shape
from engines.performance import MusicalSettings, PerformanceDocument, PerformanceNote
from engines.score import (
    CanonicalScore,
    KeySignature,
    Measure,
    ScoreNote,
    ScoreResult,
    Staff,
    TimeSignature,
)

C4 = 60  # MIDI 60 == C4; >= C4 -> staff 1 (treble), < C4 -> staff 2 (bass)
_STAFF_TREBLE: Staff = 1
_STAFF_BASS: Staff = 2
MEASURES_AS_BEATS = 4


def _staff_for(pitch: int) -> Staff:
    return _STAFF_TREBLE if pitch >= C4 else _STAFF_BASS


class _Placed:
    """A note in notation space: snapped onset, initial duration, provenance."""

    __slots__ = ("collapse_warning", "duration_ticks", "onset_tick", "pitch", "source_ids")

    def __init__(
        self,
        pitch: int,
        onset_tick: int,
        duration_ticks: int,
        source_ids: list[str],
        collapse_warning: str | None = None,
    ):
        self.pitch = pitch
        self.onset_tick = onset_tick
        self.duration_ticks = duration_ticks
        self.source_ids = source_ids
        self.collapse_warning = collapse_warning


class DeterministicScoreBuilder:
    """Deterministic PerformanceToScoreEngine (composition mode, 4/4, v0)."""

    name = "deterministic-baseline-v0"

    def __init__(self, grid_subdivision: int = 4, ticks_per_quarter: int = TICKS_PER_QUARTER):
        if ticks_per_quarter != TICKS_PER_QUARTER:
            raise ValueError("ticksPerQuarter must be 960")
        if grid_subdivision <= 0 or ticks_per_quarter % grid_subdivision != 0:
            raise ValueError(
                f"grid subdivision {grid_subdivision} must divide {ticks_per_quarter}"
            )
        self.grid_subdivision = grid_subdivision
        self.ticks_per_quarter = ticks_per_quarter
        self.grid_step_ticks = ticks_per_quarter // grid_subdivision

    def build_score(
        self, performance: PerformanceDocument, settings: MusicalSettings
    ) -> ScoreResult:
        bpm = self._require_composition_settings(settings)
        warnings: list[str] = []

        placed = self._quantise_notes(performance.notes, bpm, warnings)
        self._clamp_to_bars(placed, warnings)
        placed.sort(key=lambda p: (p.onset_tick, p.pitch))

        measure_count = (
            max(p.onset_tick // self._measure_len() for p in placed) + 1 if placed else 0
        )
        measures = self._build_measures(measure_count)

        notes: list[ScoreNote] = []
        for i, p in enumerate(placed, start=1):
            measure = measures[p.onset_tick // self._measure_len()]
            notes.append(
                ScoreNote(
                    id=f"sn_{i:010d}",
                    measure_id=measure.id,
                    staff=_staff_for(p.pitch),
                    voice=1,
                    onset_tick=p.onset_tick,
                    duration_ticks=p.duration_ticks,
                    pitch=p.pitch,
                    source_performance_note_ids=list(p.source_ids),
                    provenance="transcribed",
                )
            )

        self._flag_collisions(notes, warnings)
        for note in notes:
            try:
                duration_shape(note.duration_ticks)
            except ValueError:
                best_effort_type(note.duration_ticks)  # shape for the exporter
                warnings.append(
                    f"UNREPRESENTABLE_DURATION note at tick {note.onset_tick}: "
                    f"{note.duration_ticks} ticks needs tuplets; "
                    "exported as nearest base type"
                )
        if not placed:
            warnings.append("NO_NOTES")

        return ScoreResult(
            score=CanonicalScore(
                time_signature=TimeSignature(beats=4, beat_unit=4),
                key_signature=KeySignature(fifths=0, mode="major"),
                tempo_mark=float(bpm),
                measures=measures,
                notes=notes,
            ),
            warnings=warnings,
        )

    def _require_composition_settings(self, settings: MusicalSettings) -> float:
        if settings.mode != "composition" or settings.bpm is None:
            raise ValueError(
                "deterministic baseline v0 only supports composition mode with an explicit bpm"
            )
        if settings.metre != "4/4":
            raise ValueError("the deterministic builder supports only 4/4 metre")
        return settings.bpm

    def _quantise_notes(
        self, notes: list[PerformanceNote], bpm: float, warnings: list[str]
    ) -> list[_Placed]:
        placed: list[_Placed] = []
        for note in notes:
            onset_exact = seconds_to_ticks_exact(
                note.onset_sec, bpm, self.ticks_per_quarter
            )
            offset_exact = seconds_to_ticks_exact(
                note.offset_sec, bpm, self.ticks_per_quarter
            )
            onset_tick, onset_err = snap_tick(onset_exact, self.grid_step_ticks)
            offset_tick, _ = snap_tick(offset_exact, self.grid_step_ticks)
            duration = offset_tick - onset_tick
            if duration <= 0:
                # Keep notes that collapse onto a single grid cell audible.
                warnings.append(
                    f"SNAP_COLLAPSED_DURATION note {note.id}: offset snapped into the "
                    f"onset's grid cell (onset error {onset_err} ticks); notated as one "
                    f"{self.grid_step_ticks}-tick step"
                )
                duration = self.grid_step_ticks
            placed.append(
                _Placed(
                    pitch=note.pitch,
                    onset_tick=onset_tick,
                    duration_ticks=duration,
                    source_ids=[note.id],
                )
            )
        return placed

    def _measure_len(self) -> int:
        return self.ticks_per_quarter * MEASURES_AS_BEATS

    def _build_measures(self, count: int) -> list[Measure]:
        m_len = self._measure_len()
        return [
            Measure(id=f"m_{i + 1:04d}", index=i, start_tick=i * m_len, duration_ticks=m_len)
            for i in range(count)
        ]

    def _clamp_to_bars(self, placed_notes: list[_Placed], warnings: list[str]) -> None:
        """Clamp durations to their containing 4/4 bar and determine the measure count."""
        m_len = self._measure_len()
        for p in placed_notes:
            measure_end = (p.onset_tick // m_len + 1) * m_len
            note_end = p.onset_tick + p.duration_ticks
            if note_end > measure_end:
                clamped = measure_end - p.onset_tick
                warnings.append(
                    f"DURATION_CLAMPED_AT_BARLINE note at tick {p.onset_tick}: "
                    f"{p.duration_ticks} -> {clamped} ticks (ties across barlines are unsupported)"
                )
                p.duration_ticks = clamped

    def _flag_collisions(self, notes: list[ScoreNote], warnings: list[str]) -> None:
        by_staff: dict[int, list[ScoreNote]] = {}
        for note in notes:
            by_staff.setdefault(note.staff, []).append(note)
        for staff, group in by_staff.items():
            group.sort(key=lambda n: (n.onset_tick, n.pitch))
            for prev, cur in itertools.pairwise(group):
                if cur.onset_tick < prev.onset_tick + prev.duration_ticks:
                    warnings.append(
                        f"UNRESOLVED_COLLISION staff {staff}: notes at ticks "
                        f"{prev.onset_tick} and {cur.onset_tick} overlap after quantisation; "
                        "both kept unchanged"
                    )
