"""Header parsing for PCM and IEEE float WAV files."""

import struct
from pathlib import Path

import pytest

from engines.adapters.wav_info import wav_info


def make_wav_bytes(fmt_tag: int, channels: int, sample_rate: int, frames: int) -> bytes:
    bits = 16 if fmt_tag == 1 else 32
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    data = b"\x00" * (frames * block_align)
    fmt_chunk = struct.pack(
        "<HHIIHH", fmt_tag, channels, sample_rate, byte_rate, block_align, bits
    )
    riff_size = 4 + (8 + len(fmt_chunk)) + (8 + len(data))
    return (
        b"RIFF" + struct.pack("<I", riff_size) + b"WAVE"
        + b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk
        + b"data" + struct.pack("<I", len(data)) + data
    )


def test_reads_pcm16(tmp_path: Path):
    p = tmp_path / "pcm.wav"
    p.write_bytes(make_wav_bytes(1, 2, 44100, 44100))
    info = wav_info(p)
    assert info["channels"] == 2 and info["sample_rate"] == 44100
    assert info["duration_sec"] == 1.0 and info["format_tag"] == 1


def test_reads_ieee_float32(tmp_path: Path):
    p = tmp_path / "float.wav"
    p.write_bytes(make_wav_bytes(3, 2, 44100, 66150))
    info = wav_info(p)
    assert info["format_tag"] == 3
    assert info["duration_sec"] == 1.5
    assert info["sample_rate"] == 44100


def test_missing_file_raises_cleanly():
    with pytest.raises((ValueError, OSError)):
        wav_info(Path("/nonexistent/wat.wav"))


def test_truncated_container_detected():
    p = Path("/tmp/truncated.wav")
    p.write_bytes(make_wav_bytes(3, 2, 44100, 66150)[:80])
    with pytest.raises(ValueError, match="truncated|fmt"):
        wav_info(p)
