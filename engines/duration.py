"""Duration shape model: which tick durations
are expressible as a dotted base note type. Shared by the deterministic
builder (representability warnings) and the MusicXML exporter (type/dots)."""

from __future__ import annotations

TICKS_PER_QUARTER = 960

_BASE_LENGTHS: tuple[tuple[int, str], ...] = (
    (3840, "whole"),
    (1920, "half"),
    (960, "quarter"),
    (480, "eighth"),
    (240, "16th"),
    (120, "32nd"),
    (60, "64th"),
)
_DOTTED_MULT: dict[int, float] = {0: 1.0, 1: 1.5, 2: 1.75, 3: 1.875}
_MAX_DOTS = 3


def duration_shape(duration_ticks: int) -> tuple[str, int]:
    """(type_name, dots) for durations expressible as base + ≤3 dots.

    Raise ValueError for unsupported durations, including tuplets.
    """
    for base, type_name in _BASE_LENGTHS:
        for dots in range(_MAX_DOTS, -1, -1):
            if int(base * _DOTTED_MULT[dots]) == duration_ticks:
                return type_name, dots
    raise ValueError(
        f"duration {duration_ticks} ticks not representable as a dotted base type "
        "(tuplets are unsupported)"
    )


def best_effort_type(duration_ticks: int) -> tuple[str, int]:
    """Nearest base type downward for unrepresentable durations (exporter
    fallback; always paired with an UNREPRESENTABLE_DURATION warning)."""
    for base, type_name in reversed(_BASE_LENGTHS):
        if base < duration_ticks:
            return type_name, 0
    return "64th", 0
