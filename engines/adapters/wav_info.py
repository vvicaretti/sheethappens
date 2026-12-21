"""Read PCM and IEEE float WAV headers without decoding the audio."""

from __future__ import annotations

import struct
from pathlib import Path

_IEEE_FLOAT = 3
_FORMAT_NAMES = {1: "pcm16-ish", _IEEE_FLOAT: "ieee-float"}


def wav_info(path: str | Path) -> dict:
    """Return {channels, sample_rate, duration_sec, format_tag} from a WAVE header."""
    with Path(path).open("rb") as stream:
        length = stream.seek(0, 2)
        stream.seek(0)
        header = stream.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError(f"not a RIFF/WAVE container: {path}")
        fmt = None
        while stream.tell() + 8 <= length:
            chunk_id, size = struct.unpack("<4sI", stream.read(8))
            end = stream.tell() + size
            if end > length:
                raise ValueError(f"chunk {chunk_id!r} extends past end of {path} (truncated)")
            if chunk_id == b"fmt ":
                if size < 16:
                    raise ValueError(f"fmt chunk truncated in {path}")
                fmt = struct.unpack("<HHIIHH", stream.read(16))
            elif chunk_id == b"data":
                break
            stream.seek(end + size % 2)
        else:
            raise ValueError(f"no data chunk in {path}")
    if fmt is None:
        raise ValueError(f"no fmt chunk in {path}")
    tag, channels, rate, _, block_size, _ = fmt
    if not channels or not rate or not block_size:
        raise ValueError(f"invalid WAV format in {path}")
    return {
        "channels": channels,
        "sample_rate": rate,
        "duration_sec": (size // block_size) / rate,
        "format_tag": tag,
        "format": _FORMAT_NAMES.get(tag, f"unknown:{tag}"),
    }
