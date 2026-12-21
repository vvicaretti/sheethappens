"""Basic Pitch inference CLI: wav in -> JSON note events out.

Contract with the main project's ``engines/adapters/basic_pitch_engine.py``:
``python -m basicpitch_cli <input.wav> <output.json>`` writes
``[{"start": s, "end": s, "pitch": n, "velocity": n, "confidence": f}, ...]``
sorted by (start, pitch). No other output on stdout. Errors exit non-zero
with a message on stderr.
"""

from __future__ import annotations

import contextlib
import json
import struct
import sys

from basic_pitch import ICASSP_2022_MODEL_PATH
from basic_pitch.inference import predict


def _wav_info(path: str) -> tuple[int, int]:
    with open(path, "rb") as stream:
        header = stream.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError(f"not a RIFF/WAVE container: {path}")
        while len(chunk := stream.read(8)) == 8:
            kind, size = struct.unpack("<4sI", chunk)
            if kind == b"fmt " and size >= 16:
                _, channels, rate = struct.unpack("<HHI", stream.read(8))
                return rate, channels
            stream.seek(size + size % 2, 1)
    raise ValueError(f"no fmt chunk in {path}")


def transcribe(wav_path: str, json_path: str) -> None:
    sample_rate, channels = _wav_info(wav_path)
    # 0.4.0 signature: predict(audio_path, model_or_model_path=...) — CPU is
    # the only backend tflite-runtime provides; no device kwarg exists.
    # predict() prints progress to stdout: redirect to stderr so the JSON
    # channel stays clean (CLI contract).
    with contextlib.redirect_stdout(sys.stderr):
        _model_output, _midi_data, note_events = predict(
            wav_path,
            ICASSP_2022_MODEL_PATH,
        )
    events = []
    for event in note_events:
        start, end, pitch, amplitude = event[0], event[1], event[2], event[3]
        if isinstance(amplitude, (list, tuple)):
            amplitude = float(sum(amplitude)) / max(len(amplitude), 1)
        amplitude = float(amplitude)
        velocity = max(1, min(127, round(amplitude * 127)))
        events.append(
            {
                "start": float(start),
                "end": float(end),
                "pitch": int(pitch),
                "velocity": velocity,
                "confidence": amplitude,
            }
        )
    events.sort(key=lambda e: (e["start"], e["pitch"]))
    with open(json_path, "w") as f:
        json.dump(
            {
                "sampleRate": sample_rate,
                "channels": channels,
                "runtime": "basic-pitch-0.4.0-tflite",
                "notes": events,
            },
            f,
            indent=1,
        )


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: python -m basicpitch_cli <input.wav> <output.json>", file=sys.stderr)
        raise SystemExit(2)
    try:
        transcribe(sys.argv[1], sys.argv[2])
    except Exception as exc:  # noqa: BLE001 - CLI boundary: message only
        print(f"basicpitch_cli failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
