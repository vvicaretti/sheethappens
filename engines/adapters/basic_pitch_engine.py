"""Run Basic Pitch in an isolated subprocess.

The engine's Python 3.10 and TensorFlow Lite dependencies live in
`engines/basicpitch`, separate from the main Python 3.12 environment.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import tempfile

from engines.adapters.wav_info import wav_info
from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
ENGINE_ENV_DIR = PROJECT_ROOT / "engines" / "basicpitch"


class BasicPitchEngine:
    """Piano-range-capable polyphonic transcription (Spotify basic-pitch 0.4.0)."""

    name = "basic-pitch"

    def capabilities(self) -> dict:
        return {
            "devices": ["cpu"],
            "runtime": "tflite",
            "supports_confidence": True,  # amplitude proxy, see velocity note
            "supports_pedal": False,
            "formats": ["wav-pcm"],
            "version": "0.4.0",
        }

    def transcribe(
        self, wav_path: str, settings: MusicalSettings
    ) -> PerformanceDocument:
        path = pathlib.Path(wav_path)
        if not path.exists():
            raise FileNotFoundError(f"engine input not found: {path}")

        with tempfile.TemporaryDirectory() as tmp:
            out_json = pathlib.Path(tmp) / "notes.json"
            result = subprocess.run(
                [
                    "uv", "run", "--project", str(ENGINE_ENV_DIR),
                    # explicit pin: uv downloads the managed 3.10 on demand
                    # (fresh CI/dev machines have no pre-installed 3.10)
                    "--python", "3.10",
                    "python", "-m", "basicpitch_cli", str(path), str(out_json),
                ],
                capture_output=True,
                text=True,
                cwd=str(PROJECT_ROOT),
                timeout=600,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"basicpitch_cli failed (rc={result.returncode}): {result.stderr[-400:]}"
                )
            payload = json.loads(out_json.read_text())

        sample_rate, channels = payload["sampleRate"], payload["channels"]
        duration = wav_info(path)["duration_sec"]
        with path.open("rb") as audio:
            checksum = hashlib.file_digest(audio, "sha256").hexdigest()

        notes = [
            PerformanceNote(
                id=f"pn_{i:010d}",
                pitch=event["pitch"],
                onset_sec=event["start"],
                offset_sec=event["end"],
                velocity=event["velocity"],
                confidence=event["confidence"],
            )
            for i, event in enumerate(payload["notes"])
        ]
        return PerformanceDocument(
            asset=Asset(
                asset_id=f"engine-{path.stem}",
                checksum_sha256=checksum,
                duration_sec=duration,
                channels=channels,
                sample_rate=sample_rate,
            ),
            tempo_hint=MusicalSettings(
                mode=settings.mode, metre=settings.metre, bpm=settings.bpm
            ),
            notes=notes,
        )
