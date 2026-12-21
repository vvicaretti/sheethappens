"""FFmpeg probe/normalise. Internal format: WAV PCM16 44.1 kHz mono."""

import shutil

import pytest

from engines.adapters.wav_info import wav_info
from services.api.config import Config
from services.pipeline.ffmpeg import (
    FfmpegUnavailable,
    normalise_wav,
    probe_media,
)

requires_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)

CHECKSUM = "ab" * 32


def make_wav(path, seconds=0.5, rate=48000, channels=2, fmt_tag=1):
    import struct

    bits = 16 if fmt_tag == 1 else 32
    frames = int(seconds * rate)
    block_align = channels * bits // 8
    byte_rate = rate * block_align
    fmt_chunk = struct.pack("<HHIIHH", fmt_tag, channels, rate, byte_rate, block_align, bits)
    data = b"\x00" * (frames * block_align)
    riff = (
        b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt_chunk) + 8 + len(data)) + b"WAVE"
        + b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk
        + b"data" + struct.pack("<I", len(data)) + data
    )
    path.write_bytes(riff)


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


@requires_ffmpeg
def test_probe_reports_truth_not_browser_mime(cfg, tmp_path):
    src = tmp_path / "in.wav"
    make_wav(src, seconds=1.0, rate=48000, channels=2)
    info = probe_media(src)
    assert info["duration_sec"] == pytest.approx(1.0, abs=0.05)
    assert info["sample_rate"] == 48000
    assert info["channels"] == 2
    assert info["container"] == "wav"


@requires_ffmpeg
def test_normalise_produces_documented_internal_format(cfg, tmp_path):
    src = tmp_path / "in.wav"
    make_wav(src, seconds=1.0, rate=48000, channels=2, fmt_tag=3)  # float32 stereo 48k
    out = normalise_wav(cfg, src, "projects/p_1/assets/a_1/normalised.wav")
    full = cfg.data_dir / out
    info = wav_info(full)
    assert info["format_tag"] == 1  # PCM16
    assert info["channels"] == 1  # mono
    assert info["sample_rate"] == 44100
    assert info["duration_sec"] == pytest.approx(1.0, abs=0.1)


@requires_ffmpeg
def test_normalise_leaves_original_untouched(cfg, tmp_path):
    src = tmp_path / "in.wav"
    make_wav(src, seconds=1.0, rate=48000, channels=2)
    before = src.read_bytes()
    normalise_wav(cfg, src, "projects/p_1/assets/a_1/normalised.wav")
    assert src.read_bytes() == before


@requires_ffmpeg
def test_corrupt_input_raises_decode_failed(cfg, tmp_path):
    src = tmp_path / "bad.wav"
    src.write_bytes(b"not an audio file at all" * 10)
    with pytest.raises(Exception) as excinfo:
        probe_media(src)
    assert "decode" in str(excinfo.value).lower()


def test_ffmpeg_unavailable_typed_error(monkeypatch, cfg, tmp_path):
    monkeypatch.setattr("shutil.which", lambda _: None)
    src = tmp_path / "x.wav"
    make_wav(src)
    with pytest.raises(FfmpegUnavailable):
        probe_media(src)
