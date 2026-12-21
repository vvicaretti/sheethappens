"""Performance-mode score builder: segment-local quantisation into a
continuous canonical timeline.

Each tempo segment quantises to its own grid (from the segment bpm) while the
canonical tick cursor continues from the previous segment's end. Notation
beats are musical, not seconds: a tempo change simply starts a new segment on
the map (which is published alongside the score)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from engines.deterministic.builder import (
    C4,
    MEASURES_AS_BEATS,
    _staff_for,
)
from engines.deterministic.quantise import TICKS_PER_QUARTER, seconds_to_ticks_exact, snap_tick
from engines.performance import PerformanceDocument
from engines.score import (
    CanonicalScore,
    KeySignature,
    Measure,
    ScoreNote,
    ScoreResult,
    ScoreTempoEvent,
    TimeSignature,
)
from services.pipeline.tempo import TempoSegment, beats_between

_GRID_PER_120 = 240  # default composition-grid step at 120 bpm for reference

# canonical set_tempo sampling of in-segment tempo curves: SMF can only carry piecewise-constant tempos, so a fitted linear curve
# is sampled into steps whose constant bpm reproduces the curve's elapsed
# beats EXACTLY at every step edge. Step bounds keep the event count sane
# while the within-step error stays far below notation resolution (the
# canonical ticks are themselves quantised).
_CURVE_STEP_SEC = 0.25   # target performance-seconds per sampled step
_CURVE_MAX_STEPS = 64    # cap per segment (a pathological curve still ends)


@dataclass
class _Placed:
    pitch: int
    onset_tick: int
    duration_ticks: int
    source_ids: list[str]
    collapse_warning: str | None = field(default=None)


def _segment_grid(bpm: float, ticks_per_quarter: int = TICKS_PER_QUARTER) -> int:
    subdivision = 4  # quarter grid at the segment tempo (16th-note resolution)
    return ticks_per_quarter // subdivision


def build_score_from_tempo_map(
    document: PerformanceDocument,
    segments: list[TempoSegment],
    grid_subdivision: int = 4,
    include_tempo_events: bool = True,
) -> ScoreResult:
    """Quantise each segment on its local grid; ticks continue across segments.

    ``include_tempo_events`` is the auto-tempo gate verdict. When True and no segment is weak, the result's score carries
    ``tempoEvents`` — one breakpoint per segment origin on the canonical tick
    timeline (curves sampled into exact-at-the-edges constant steps) — so the
    MIDI export and playback follow the map. When False (map absent/weak/
    out-of-gate) the score stays on the single ``tempoMark``: fixed-tempo
    fallback, and playback/exports are unchanged from the pre-map behavior.
    The weak flags are re-checked here regardless of the flag: a weak segment
    is the estimator's explicit "do not trust" verdict and must never drive
    the clock, even if a caller passes the flag carelessly."""
    warnings: list[dict | str] = []
    for segment in segments:
        if segment.weak:
            warnings.append(
                f"TEMPO_ESTIMATE_WEAK segment {segment.start_sec:.2f}-{segment.end_sec:.2f}s "
                f"({segment.note_count} notes, ~{segment.bpm:.0f} bpm): tempo estimate "
                "untrustworthy; notation may be approximate"
            )
    warnings_out: list[str] = [w for w in warnings if isinstance(w, str)]

    notes_by_time = sorted(document.notes, key=lambda n: n.onset_sec)
    placed: list[_Placed] = []
    tick_cursor = 0  # canonical ticks consumed so far
    # canonical tempo breakpoints (ScoreTempoEvent), in tick order; the first
    # segment's origin is tick 0, later segments' origins are the tick the
    # cursor reached after the previous segment's bar-rounding. The fallback
    # is whole-map: one weak segment disables the map entirely — a partial
    # map (strong segments only) would shift every following segment's
    # playback timing relative to the notation the weak estimate produced.
    tempo_events: list[tuple[int, float]] | None = (
        [] if include_tempo_events and all(not s.weak for s in segments) else None
    )

    for si, segment in enumerate(segments):
        # Each note is notated exactly once. When segments are contiguous, an
        # onset at the boundary belongs to the LATER segment only, matching
        # the tempo map's own half-open [start, next start) convention
        # (services/pipeline/tempo.py) — including it in both segments
        # notated the note twice. Across a segment GAP (next start > this
        # end) the boundary note has no later segment to live in, so it stays
        # here; the final segment is likewise always inclusive at its end.
        next_start = segments[si + 1].start_sec if si + 1 < len(segments) else None
        seg_notes = [
            n for n in notes_by_time
            if segment.start_sec <= n.onset_sec <= segment.end_sec
            and (next_start is None
                 or n.onset_sec < segment.end_sec
                 or n.onset_sec < next_start)
        ]
        grid_step = TICKS_PER_QUARTER // grid_subdivision
        local_bpm = segment.bpm
        seg_start = segment.start_sec

        segment_last_tick = tick_cursor
        for note in seg_notes:
            if segment.curve is None:
                # legacy constant-tempo path: local seconds relative to the
                # segment start, quantised locally (arithmetic unchanged —
                # curve-less maps must stay byte-identical)
                local_exact = seconds_to_ticks_exact(
                    note.onset_sec - seg_start, local_bpm, TICKS_PER_QUARTER
                )
                local_offset_exact = seconds_to_ticks_exact(
                    note.offset_sec - seg_start, local_bpm, TICKS_PER_QUARTER
                )
            else:
                # in-segment tempo curve: exact beats are the
                # integral of the interpolated bpm over absolute seconds, so
                # notes land on the beat the curve says they are at — scaling
                # by a single bpm would misplace them under sustained drift
                local_exact = beats_between(segment, seg_start, note.onset_sec) * TICKS_PER_QUARTER
                local_offset_exact = (
                    beats_between(segment, seg_start, note.offset_sec) * TICKS_PER_QUARTER
                )
            local_onset, _err = snap_tick(local_exact, grid_step)
            local_off, _ = snap_tick(local_offset_exact, grid_step)
            duration = local_off - local_onset
            if duration <= 0:
                duration = grid_step
                warnings_out.append(
                    f"SNAP_COLLAPSED_DURATION note {note.id}: notated as one "
                    f"{grid_step}-tick step (performance mode)"
                )
            onset_tick = tick_cursor + local_onset
            placed.append(
                _Placed(
                    pitch=note.pitch,
                    onset_tick=onset_tick,
                    duration_ticks=duration,
                    source_ids=[note.id],
                )
            )
            segment_last_tick = max(segment_last_tick, onset_tick + duration)
        if tempo_events is not None:
            for tick, bpm in _segment_tempo_events(segment, tick_cursor):
                if tempo_events and tempo_events[-1][0] == tick:
                    # an empty segment can hand back the same origin tick the
                    # previous segment started on; the later tempo wins — the
                    # same same-position rule the tempo map itself applies
                    tempo_events[-1] = (tick, bpm)
                else:
                    tempo_events.append((tick, bpm))
        # the cursor continues at the end of the segment's last note, rounded
        # up to the next bar to keep measures whole
        bar_len = TICKS_PER_QUARTER * MEASURES_AS_BEATS
        tick_cursor = ((segment_last_tick + bar_len - 1) // bar_len) * bar_len

    placed.sort(key=lambda p: (p.onset_tick, p.pitch))
    notes_out: list[ScoreNote] = []
    for i, p in enumerate(placed, start=1):
        notes_out.append(
            ScoreNote(
                id=f"sn_{i:010d}",
                measure_id="m_0001",  # fixed below with the measure map
                staff=_staff_for(p.pitch),
                voice=1,
                onset_tick=p.onset_tick,
                duration_ticks=p.duration_ticks,
                pitch=p.pitch,
                source_performance_note_ids=list(p.source_ids),
                provenance="transcribed",
            )
        )

    measures, notes_out = _assign_measures(notes_out)
    return ScoreResult(
        score=CanonicalScore(
            time_signature=TimeSignature(beats=4, beat_unit=4),
            key_signature=KeySignature(fifths=0, mode="major"),
            tempo_mark=_segment_bpm_average(segments),
            measures=measures,
            notes=notes_out,
            tempo_events=(
                [ScoreTempoEvent(tick=t, bpm=round(b, 2)) for t, b in tempo_events]
                if tempo_events
                else []
            ),
        ),
        warnings=warnings_out,
    )


def _segment_tempo_events(
    segment: TempoSegment, origin_tick: int
) -> list[tuple[int, float]]:
    """Canonical set_tempo breakpoints for one segment, starting at its
    canonical origin tick.

    A curve-less segment is one breakpoint: the segment's representative bpm
    from its origin onward — this is also what reproduces the timing the
    segment's notes were quantised with. A curved segment is sampled into
    steps of at most ``_CURVE_STEP_SEC`` performance seconds (capped at
    ``_CURVE_MAX_STEPS``): each step's constant bpm is chosen from the
    ROUNDED tick delta so playback integrates step-edge timing exactly like
    ``beats_between`` does; within a step a note can drift by at most one
    step's tempo slope — bounded, documented, far under the quantisation grid.
    """
    if segment.curve is None:
        return [(origin_tick, segment.bpm)]
    curve = segment.curve
    span = curve[-1][0] - curve[0][0]
    steps = max(2, min(_CURVE_MAX_STEPS, math.ceil(span / _CURVE_STEP_SEC)))
    events: list[tuple[int, float]] = []
    prev_tick = origin_tick
    prev_sec = curve[0][0]
    for i in range(1, steps + 1):
        t = curve[0][0] + span * i / steps
        if i == steps:
            t = curve[-1][0]  # land exactly on the segment end (float edge)
        tick = origin_tick + round(float(beats_between(segment, segment.start_sec, t))
                                   * TICKS_PER_QUARTER)
        if tick <= prev_tick:
            continue  # rounding collapsed the step; the next step covers it
        # constant bpm that makes the step's tick delta take exactly the same
        # real seconds the curve assigns: Δticks/TPQ·60/bpm = t − prev_sec
        bpm = (tick - prev_tick) * 60.0 / TICKS_PER_QUARTER / (t - prev_sec)
        events.append((prev_tick, round(bpm, 2)))
        prev_tick, prev_sec = tick, t
    # the tail beyond the curve's last control point (note offsets after the
    # final onset) rides the last step's bpm; the final edge is implicit
    return events or [(origin_tick, segment.bpm)]


def _segment_bpm_average(segments: list[TempoSegment]) -> float:
    if not segments:
        return 120.0
    weighted = sum(s.bpm * s.note_count for s in segments)
    total = sum(s.note_count for s in segments)
    return round(weighted / total, 2) if total else 120.0


def _assign_measures(notes: list[ScoreNote]) -> tuple[list[Measure], list[ScoreNote]]:
    """Assign notes to consecutive 4/4 measures covering their ticks."""
    bar_len = TICKS_PER_QUARTER * MEASURES_AS_BEATS
    max_end = max((n.onset_tick + n.duration_ticks for n in notes), default=0)
    count = (max_end + bar_len - 1) // bar_len
    measures = [
        Measure(id=f"m_{i + 1:04d}", index=i, start_tick=i * bar_len, duration_ticks=bar_len)
        for i in range(count)
    ]
    for note in notes:
        index = note.onset_tick // bar_len
        note.measure_id = measures[index].id
        # clamp into the measure
        measure_end = (index + 1) * bar_len
        if note.onset_tick + note.duration_ticks > measure_end:
            note.duration_ticks = measure_end - note.onset_tick
    return measures, notes


_ = C4  # re-export parity with the composition builder
