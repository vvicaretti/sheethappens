"""Smoke-audio generator: deterministic, >= 2 s media, internal WAV format.

The browser/Compose gates generate this fixture per run on a clean checkout.
"""

import pathlib
import subprocess
import sys
import wave

import pytest

from scripts.smoke_audio import MIN_SECONDS, SAMPLE_RATE, generate


def _read_wav(path: pathlib.Path):
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        sample_width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.getnframes()
    return channels, sample_width, rate, frames


def test_generated_media_meets_format_and_time_bounds(tmp_path):
    out = tmp_path / "smoke.wav"
    subprocess.run(
        [sys.executable, "-m", "scripts.smoke_audio", str(out)],
        check=True,
        capture_output=True,
        text=True,
    )
    channels, sample_width, rate, frames = _read_wav(out)
    assert (channels, sample_width, rate) == (1, 2, SAMPLE_RATE)
    duration = frames / rate
    assert duration >= MIN_SECONDS  # fake-engine performance bounds (2.0 s)


def test_generation_is_deterministic(tmp_path):
    one = tmp_path / "one.wav"
    two = tmp_path / "two.wav"
    subprocess.run(
        [sys.executable, "-m", "scripts.smoke_audio", str(one)],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [sys.executable, "-m", "scripts.smoke_audio", str(two)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert one.read_bytes() == two.read_bytes()


def test_rejects_media_shorter_than_time_bounds():
    with pytest.raises(ValueError, match="2.0"):
        generate(seconds=MIN_SECONDS - 0.1)
