"""Canonical score → MIDI type-1 export (one track per staff, tempo, PPQ 960).

Tempo: a score carrying canonical ``tempoEvents`` (the
performance builder's map breakpoints, gate-passed) gets one set_tempo meta
event per breakpoint at its exact tick — playback parses this export, so the
map drives the clock with no second timing source. A score without events
(composition, or the weak-confidence fixed-tempo fallback) writes the single
``tempoMark`` set_tempo as before; composition-mode exports are unchanged.

MIDI export uses a fixed velocity of 90 because canonical scores omit velocity.
"""

from __future__ import annotations

import io

import mido

from engines.score import CanonicalScore

TICKS_PER_BEAT = 960  # Matches canonical score resolution
DEFAULT_VELOCITY = 90  # fixed velocity for canonical score export


def export_midi(score: CanonicalScore) -> bytes:
    mid = mido.MidiFile(type=1, ticks_per_beat=TICKS_PER_BEAT)

    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("time_signature", numerator=score.time_signature.beats,
                                 denominator=score.time_signature.beat_unit, time=0))
    if score.tempo_events:
        # map-driven: delta-encoded set_tempo at each breakpoint's tick (the
        # validator guarantees strictly increasing ticks). bpm2tempo takes the
        # float bpm directly; curve samples arrive as exact-at-the-edges steps
        # (engines/deterministic/performance_builder._segment_tempo_events)
        last = 0
        for event in score.tempo_events:
            meta.append(mido.MetaMessage(
                "set_tempo", tempo=mido.bpm2tempo(event.bpm), time=event.tick - last))
            last = event.tick
    else:
        meta.append(mido.MetaMessage(
            "set_tempo", tempo=mido.bpm2tempo(int(score.tempo_mark)), time=0))
    mid.tracks.append(meta)

    for staff in (1, 2):
        track = mido.MidiTrack()
        events: list[tuple[int, mido.Message]] = []
        for note in sorted(
            (n for n in score.notes if n.staff == staff),
            key=lambda n: (n.onset_tick, n.pitch),
        ):
            events.append((note.onset_tick, mido.Message(
                "note_on", note=note.pitch, velocity=DEFAULT_VELOCITY)))
            events.append((note.onset_tick + note.duration_ticks, mido.Message(
                "note_off", note=note.pitch, velocity=0)))
        events.sort(key=lambda e: e[0])
        last = 0
        for tick, msg in events:
            track.append(msg.copy(time=tick - last))
            last = tick
        mid.tracks.append(track)

    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()
