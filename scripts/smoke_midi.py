"""Generate a small deterministic MIDI fixture for the smoke/e2e gates.

Usage:
    uv run --python 3.12 python -m scripts.smoke_midi <output.mid>

Pure mido synthesis — no RNG, no network, no binary fixture in Git.
Yamaha-like take shape: a two-tempo piece (set_tempo changes), a sustain
pedal (CC64) sweep with soft (CC67) touches, repeated notes (same pitch
struck twice), and a 4/4 time signature. Byte-identical output every run.
"""

from __future__ import annotations

import argparse
import io
import pathlib

import mido

PPQ = 960

# piece plan: 2 bars at 96 bpm, then 2 bars at 120 bpm (tempo change mid-take)
TEMPO_BPM = (96, 120)
TEMPO_CHANGE_BEAT = 4.0  # the 120-bpm section opens at this beat
TOTAL_BEATS = 8

# (beat, pitch, velocity): C-major arpeggio up, back down; beat 3 re-strikes
# the same C (repeated note), TEMPO_CHANGE_BEAT opens the 120-bpm half
NOTES: tuple[tuple[float, int, int], ...] = (
    (0.0, 60, 90),
    (1.0, 64, 85),
    (2.0, 67, 85),
    (2.5, 60, 70),  # repeated note: same pitch, softer re-strike
    (3.0, 72, 95),
    (4.0, 74, 90),  # tempo now 120 bpm
    (4.5, 76, 85),
    (5.0, 79, 85),
    (6.0, 81, 90),
)

# (beat, cc, value): sustain pedal sweep — down before the first phrase,
# half-lift, full lift — then soft pedal touches inside the fast section
# (CC67 = una corda)
CONTROLLERS: tuple[tuple[float, int, int], ...] = (
    (0.1, 64, 127),
    (3.5, 64, 64),
    (3.9, 64, 0),
    (4.2, 67, 45),
    (7.5, 67, 0),
)


def _tick(beat: float) -> int:
    return round(beat * PPQ)


def sec_at(beat: float) -> float:
    """Absolute seconds for a beat of the plan: before TEMPO_CHANGE_BEAT the
    take runs at TEMPO_BPM[0], after at TEMPO_BPM[1]."""
    if beat < TEMPO_CHANGE_BEAT:
        return beat * 60.0 / TEMPO_BPM[0]
    change_sec = TEMPO_CHANGE_BEAT * 60.0 / TEMPO_BPM[0]
    return change_sec + (beat - TEMPO_CHANGE_BEAT) * 60.0 / TEMPO_BPM[1]


def ground_truth() -> dict:
    """The declared take in seconds — what build_midi() renders, as derived
    from the same plan: note onsets and raw controller evidence. The
    regression gate uses this as its independent reference for the MIDI run."""
    return {
        "notes": [(pitch, sec_at(beat)) for beat, pitch, _velocity in NOTES],
        "pedalEvents": [(cc, value, sec_at(beat)) for beat, cc, value in CONTROLLERS],
    }


def build_midi() -> bytes:
    """Deterministic SMF bytes: meta track + one piano track."""
    mid = mido.MidiFile(type=1, ticks_per_beat=PPQ)

    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    meta.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(TEMPO_BPM[0]), time=0))
    # tempo change at beat 4 (2 s into the 96-bpm section)
    meta.append(mido.MetaMessage(
        "set_tempo", tempo=mido.bpm2tempo(TEMPO_BPM[1]), time=_tick(4.0)))
    mid.tracks.append(meta)

    note_length = 0.45  # beats; leaves small gaps between strikes

    piano = mido.MidiTrack()
    events: list[tuple[int, mido.Message]] = []
    for beat, pitch, velocity in NOTES:
        events.append((_tick(beat), mido.Message(
            "note_on", note=pitch, velocity=velocity)))
        events.append((_tick(beat + note_length), mido.Message(
            "note_off", note=pitch, velocity=0)))
    # pedal sweep + soft touches, per the CONTROLLERS plan
    for beat, control, value in CONTROLLERS:
        events.append((_tick(beat), mido.Message(
            "control_change", control=control, value=value)))
    events.sort(key=lambda e: e[0])
    prev = 0
    for tick, msg in events:
        piano.append(msg.copy(time=tick - prev))
        prev = tick
    mid.tracks.append(piano)

    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(prog="scripts.smoke_midi")
    parser.add_argument("output", type=pathlib.Path, help="MIDI file to write")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(build_midi())
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
