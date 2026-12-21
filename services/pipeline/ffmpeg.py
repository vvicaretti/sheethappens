"""FFmpeg probe + normalise.

Probe reads the container and codec from the file. Normalise
produces the documented internal format — WAV PCM16, 44.1 kHz, mono — and
never modifies the original.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from services.api.config import Config

INTERNAL_RATE = 44100
INTERNAL_CHANNELS = 1  # mono


class FfmpegUnavailable(RuntimeError):
    pass


class AudioDecodeFailed(RuntimeError):
    """Maps to problem code AUDIO_DECODE_FAILED."""


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise FfmpegUnavailable("ffmpeg/ffprobe not installed")


def probe_media(path: Path) -> dict:
    """ffprobe the real container: duration, sample rate, channels, codec name."""
    _require_ffmpeg()
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-print_format", "json",
                "-show_format", "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise AudioDecodeFailed(f"probe decode failed: {exc.stderr[-200:]}") from exc
    payload = json.loads(out.stdout)
    audio = next(s for s in payload["streams"] if s.get("codec_type") == "audio")
    duration = float(payload["format"].get("duration") or audio.get("duration") or 0)
    return {
        "duration_sec": duration,
        "sample_rate": int(audio["sample_rate"]),
        "channels": int(audio["channels"]),
        "codec": audio["codec_name"],
        "container": payload["format"].get("format_name", "unknown"),
    }


def normalise_wav(cfg: Config, src: Path, rel_out: str) -> str:
    """Decode + resample to the internal format; write atomically to the
    artefact path; return the relative path."""
    _require_ffmpeg()
    from services.api.storage import artefact_path

    out_full = artefact_path(cfg, rel_out)
    out_full.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_full.with_suffix(out_full.suffix + ".part")
    try:
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(src),
                "-ar", str(INTERNAL_RATE),
                "-ac", str(INTERNAL_CHANNELS),
                "-c:a", "pcm_s16le",
                "-f", "wav",  # .part extension can't hint the muxer
                str(tmp),
            ],
            capture_output=True,
            text=True,
            timeout=600,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        tmp.unlink(missing_ok=True)
        raise AudioDecodeFailed(f"decode/normalise failed: {exc.stderr[-200:]}") from exc
    tmp.replace(out_full)  # atomic promotion
    return rel_out
