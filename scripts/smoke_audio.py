"""Generate deterministic mono piano audio long enough for playback and seeking."""

from __future__ import annotations

import argparse
import pathlib
import wave

import numpy as np

SAMPLE_RATE = 44_100  # matches services.pipeline.ffmpeg.INTERNAL_RATE
MIN_SECONDS = 2.0
DEFAULT_SECONDS = 3.0

# (start_sec, midi_pitch, gain): short piano-like arpeggio in the engine's
# register. Fixed sequence + fixed phase ⇒ byte-identical output every run.
_NOTES: tuple[tuple[float, int, float], ...] = (
    (0.00, 57, 0.9),
    (0.55, 64, 0.8),
    (1.10, 69, 0.8),
    (1.65, 72, 0.7),
)
_NOTE_SECONDS = 0.9
_DECAY_PER_SEC = 4.0
_PARTIALS: tuple[tuple[float, float], ...] = ((1.0, 1.0), (2.0, 0.4), (3.0, 0.15))


def _note(start_sec: float, midi_pitch: int, gain: float, total: int) -> np.ndarray:
    freq = 440.0 * 2.0 ** ((midi_pitch - 69) / 12.0)
    length = min(int(_NOTE_SECONDS * SAMPLE_RATE), total - int(start_sec * SAMPLE_RATE))
    if length <= 0:
        return np.zeros(0)
    t = np.arange(length) / SAMPLE_RATE
    tone = np.zeros(length)
    for ratio, amp in _PARTIALS:
        tone += amp * np.sin(2.0 * np.pi * freq * ratio * t)
    return gain * tone * np.exp(-_DECAY_PER_SEC * t)


def generate(seconds: float = DEFAULT_SECONDS) -> np.ndarray:
    """Synthesise the fixture waveform as float samples in [-1, 1]."""
    if seconds < MIN_SECONDS:
        raise ValueError(f"duration must be >= {MIN_SECONDS}s (fake-engine bounds)")
    total = round(seconds * SAMPLE_RATE)
    mix = np.zeros(total)
    for start, pitch, gain in _NOTES:
        begin = int(start * SAMPLE_RATE)
        tone = _note(start, pitch, gain, total)
        mix[begin : begin + tone.size] += tone
    peak = float(np.max(np.abs(mix)))
    if peak > 0:
        mix *= 0.9 / peak
    return mix


def write_wav(path: pathlib.Path, samples: np.ndarray) -> None:
    pcm = np.clip(np.round(samples * 32767.0), -32768, 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(pcm.tobytes())


def main() -> None:
    parser = argparse.ArgumentParser(prog="scripts.smoke_audio")
    parser.add_argument("output", type=pathlib.Path, help="WAV file to write")
    parser.add_argument(
        "--seconds",
        type=float,
        default=DEFAULT_SECONDS,
        help=f"media length (>= {MIN_SECONDS}s, default {DEFAULT_SECONDS}s)",
    )
    args = parser.parse_args()
    write_wav(args.output, generate(args.seconds))
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
