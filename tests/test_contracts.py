"""Engine contracts: Protocol conformance."""

from engines.contracts import AudioToPerformanceEngine, PerformanceToScoreEngine
from engines.performance import MusicalSettings, PerformanceDocument


class StubEngine:
    name = "stub"

    def capabilities(self) -> dict:
        return {"devices": ["cpu"], "supports_confidence": False}

    def transcribe(self, wav_path: str, settings: MusicalSettings) -> PerformanceDocument:
        raise NotImplementedError

    def build_score(
        self, performance: PerformanceDocument, settings: MusicalSettings
    ) -> object:
        raise NotImplementedError


class NoCapabilities:
    name = "broken"


def test_stub_satisfies_audio_to_performance():
    assert isinstance(StubEngine(), AudioToPerformanceEngine)


def test_stub_satisfies_performance_to_score():
    assert isinstance(StubEngine(), PerformanceToScoreEngine)


def test_missing_capabilities_does_not_satisfy():
    assert not isinstance(NoCapabilities(), AudioToPerformanceEngine)
    assert not isinstance(NoCapabilities(), PerformanceToScoreEngine)


def test_signature_names_are_engine_facing():
    # The contract uses audio-asset vocabulary: a normalised WAV path in,
    # a performance document out.
    import inspect

    sig = inspect.signature(StubEngine.transcribe)
    assert "wav_path" in sig.parameters and "settings" in sig.parameters
