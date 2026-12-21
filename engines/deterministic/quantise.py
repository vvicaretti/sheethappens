"""Deterministic performance→score quantisation arithmetic.

Pure exact-rational conversion between performance seconds and notation ticks
(960 ticks per quarter). No floats ever cross a notation boundary —
inputs are converted via ``Fraction(str(x))`` so decimal literals survive
exactly.
"""

from __future__ import annotations

from fractions import Fraction

TICKS_PER_QUARTER = 960

TimeValue = float | Fraction


def _exact(value: TimeValue) -> Fraction:
    """Parse a performance-time value exactly.

    Floats arrive as JSON decimal literals and are read through ``str``;
    anything already rational is kept as-is. This is the only place floats
    touch the conversion, and they never survive it.
    """
    return value if isinstance(value, Fraction) else Fraction(str(value))


def seconds_to_ticks_exact(
    seconds: TimeValue, bpm: TimeValue, ticks_per_quarter: int = TICKS_PER_QUARTER
) -> Fraction:
    """Exact ticks for a performance-time offset under a constant tempo."""
    seconds = _exact(seconds)
    if seconds < 0:
        raise ValueError("seconds must be >= 0")
    quarter_len_sec = Fraction(60, 1) / _exact(bpm)
    return seconds / quarter_len_sec * ticks_per_quarter


def snap_tick(tick: Fraction, grid_step_ticks: int) -> tuple[int, Fraction]:
    """Snap an exact tick position to the nearest grid multiple.

    Returns (snapped_tick, signed_error) where signed_error is
    ``snapped - tick``. Exact hits report error 0; ties (error exactly half a
    step) round *up* so that downbeat-adjacent early notes attach to the beat
    ahead.
    """
    if grid_step_ticks <= 0:
        raise ValueError("grid_step_ticks must be positive")
    lower = tick // grid_step_ticks * grid_step_ticks
    upper = lower + grid_step_ticks
    diff = tick - lower
    half = Fraction(grid_step_ticks, 2)
    if diff > half:
        return int(upper), upper - tick
    if diff == half:
        return int(upper), upper - tick
    return int(lower), lower - tick


def duration_ticks(
    exact_onset: Fraction, exact_offset: Fraction, grid_step_ticks: int
) -> tuple[int, int, Fraction]:
    """Quantised (onset, duration) from exact onset/offset positions.

    Returns (duration_ticks, onset_snapped, onset_error). The duration is the
    distance between the *snapped* onset and the snapped offset zone of the
    offset position — i.e. notation length never depends on float residue of
    the onset.
    """
    onset_snapped, onset_error = snap_tick(exact_onset, grid_step_ticks)
    offset_zone = snap_tick(exact_offset, grid_step_ticks)[0]
    if offset_zone - onset_snapped <= 0:
        # Offset collapsed onto the onset's grid cell: the note is shorter than
        # half a grid step. Give it exactly one step so it still exists, but
        # the caller receives the onset error to turn into a warning.
        offset_zone = onset_snapped + grid_step_ticks
    return (offset_zone - onset_snapped, onset_snapped, onset_error)
