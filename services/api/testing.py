"""Documented test double for the engine contract (e2e hooks only).

Used when SHEETRIGHT_ENGINE=fake to provide deterministic three-note output.
"""

from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote


class FakeEngine:
    name = "fake-engine"
    version = "0.0-test"

    def capabilities(self) -> dict:
        return {"devices": ["cpu"], "version": self.version, "test_double": True}

    def transcribe(self, wav_path: str, settings: MusicalSettings) -> PerformanceDocument:
        return PerformanceDocument(
            asset=Asset(asset_id="fake", checksum_sha256="ab" * 32, duration_sec=2.0,
                        channels=1, sample_rate=44100),
            tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=120),
            notes=[
                PerformanceNote(id=f"pn_{i:010d}", pitch=p, onset_sec=i * 0.5,
                                offset_sec=i * 0.5 + 0.4, velocity=90, confidence=0.9)
                for i, p in enumerate((64, 67, 55))
            ],
        )
