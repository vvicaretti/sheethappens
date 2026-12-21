"""Engine boundary contracts.

Two pipeline stages, each swappable:

- ``AudioToPerformanceEngine``: normalised audio -> PerformanceDocument
- ``PerformanceToScoreEngine``: PerformanceDocument -> canonical score

"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from engines.performance import MusicalSettings, PerformanceDocument
from engines.score import ScoreResult


@runtime_checkable
class AudioToPerformanceEngine(Protocol):
    name: str

    def capabilities(self) -> dict:
        """Device support, confidence support, pedal support, input formats."""
        ...

    def transcribe(
        self, wav_path: str, settings: MusicalSettings
    ) -> PerformanceDocument:
        """``wav_path`` is a normalised render of the source asset."""
        ...


@runtime_checkable
class PerformanceToScoreEngine(Protocol):
    name: str

    def capabilities(self) -> dict:
        """Modes supported, rhythmic subset, staff-splitting strategy."""
        ...

    def build_score(
        self, performance: PerformanceDocument, settings: MusicalSettings
    ) -> ScoreResult:
        """Pure computation: same input document + settings -> same ScoreResult."""
        ...
