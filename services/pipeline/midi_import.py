"""MIDI file → PerformanceDocument v2 importer.

Parses Standard MIDI Files with mido and converts them into the same typed
document the audio path produces, so `_build_score_performance` (tempo-map
estimator + performance builder) consumes it unchanged.

Contract:
- timing is tempo-map aware: ticks → elapsed seconds via `set_tempo` meta
  events (merged across tracks, deterministic (tick, track, index) order);
- note on/off keep velocity; note-on with velocity 0 IS a key release;
- CC 64/66/67 are recorded as raw pedal evidence and deliberately NOT merged
  with note on/off (a pedal-up is never a key release);
- malformed files raise MidiImportError with a stable error code (the worker
  records it on the run row) — never a bare 500;
- extreme-but-valid SMF values beyond the document's musical bounds (set_tempo
  above 1000 bpm, time_signature denominator above 64) raise
  MIDI_VALUE_OUT_OF_RANGE; the model bounds are deliberately NOT widened — the
  canonical score cannot represent them;
- multi-track files merge deterministically: notes are ordered by
  (onsetSec, pitch, trackIndex, messageIndex); equal position breaks on
  message order within the track. Repeated notes pair FIFO per
  (channel, pitch) — each note_on meets the earliest later release.
"""

from __future__ import annotations

import bisect
import io
from dataclasses import dataclass

import mido
from pydantic import BaseModel

from engines.performance import (
    MeterEvent,
    PedalEvent,
    PerformanceDocument,
    PerformanceNote,
    TempoEvent,
)

DEFAULT_TEMPO_BPM = 120.0  # SMF default: 500000 µs per quarter note
PEDAL_CCS = (64, 66, 67)  # sustain / sostenuto / soft
_MIN_NOTE_SEC = 1e-3  # zero-length key presses become the minimal note
# SMF permits any 3-byte tempo and any denominator power (2**0..2**255), but the
# PerformanceDocument bounds are musical: 1000 bpm ceiling (TempoEvent.bpm le=1000)
# and 64th-note denominators (MeterEvent.denominator le=64). Extreme-but-valid
# SMF values must surface as structured MidiImportErrors, not pydantic 500s.
_MIN_TEMPO_US = 60_000_000 // 1000  # 60000 µs/quarter == exactly 1000 bpm
_MAX_METER_DENOMINATOR = 64


class MidiImportError(Exception):
    """Structured rejection (stable codes, recorded on the run row)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class MidiFacts:
    """Import result beyond the document (manifest / passthrough provenance)."""

    document: PerformanceDocument
    duration_sec: float
    track_count: int
    ticks_per_quarter: int
    smf_format: int


class _TempoMap:
    """Absolute tick → elapsed seconds, honouring set_tempo breakpoints."""

    def __init__(self, ticks_per_quarter: int):
        self._ppq = ticks_per_quarter
        # breakpoints: (tick, tempo_us_per_quarter, seconds elapsed AT tick)
        self._points: list[tuple[int, int, float]] = [
            (0, mido.bpm2tempo(DEFAULT_TEMPO_BPM), 0.0)
        ]

    def add(self, tick: int, tempo_us: int) -> None:
        last_tick, last_tempo, last_sec = self._points[-1]
        if tick <= last_tick:
            # same-position tempo change: the later event in deterministic merge
            # order wins; elapsed seconds at the breakpoint are unchanged
            self._points[-1] = (tick, tempo_us, last_sec)
            return
        sec = last_sec + (tick - last_tick) * last_tempo / (self._ppq * 1_000_000)
        self._points.append((tick, tempo_us, sec))

    def seconds_at(self, tick: int) -> float:
        ticks = [p[0] for p in self._points]
        i = bisect.bisect_right(ticks, tick) - 1
        point_tick, point_tempo, point_sec = self._points[i]
        return point_sec + (tick - point_tick) * point_tempo / (self._ppq * 1_000_000)


class _OpenNote(BaseModel):
    """A sounding note_on awaiting its release (per channel+pitch FIFO)."""

    pitch: int
    onset_sec: float
    velocity: int
    track: int
    msg_index: int


@dataclass
class _CompletedNote:
    pitch: int
    onset_sec: float
    offset_sec: float
    velocity: int
    track: int
    msg_index: int


def _absolute_events(mid: mido.MidiFile) -> list[list[tuple[int, mido.Message]]]:
    """Per-track (absolute_tick, message) lists — mido gives delta ticks only."""
    per_track: list[list[tuple[int, mido.Message]]] = []
    for track in mid.tracks:
        tick = 0
        events: list[tuple[int, mido.Message]] = []
        for msg in track:
            tick += msg.time
            events.append((tick, msg))
        per_track.append(events)
    return per_track


def parse_smf(data: bytes) -> MidiFacts:
    """Parse + validate raw SMF bytes into a v2 PerformanceDocument."""
    try:
        mid = mido.MidiFile(file=io.BytesIO(data))
    except Exception as exc:  # mido raises OSError/EOFError/ValueError on junk
        raise MidiImportError("MIDI_MALFORMED", f"not a parsable MIDI file: {exc}") from exc
    if mid.type == 2:
        raise MidiImportError(
            "MIDI_FORMAT_UNSUPPORTED",
            "SMF format 2 (independent track sequences) is not supported",
        )

    per_track = _absolute_events(mid)

    # global tempo map: set_tempo is a piece-level (not per-track) timeline
    tempo_events_raw: list[tuple[int, int, int]] = []  # (tick, track, tempo_us)
    for track_index, events in enumerate(per_track):
        for msg_index, (tick, msg) in enumerate(events):
            if msg.type == "set_tempo":
                if msg.tempo < _MIN_TEMPO_US:
                    raise MidiImportError(
                        "MIDI_VALUE_OUT_OF_RANGE",
                        f"set_tempo {msg.tempo} µs/quarter is above the 1000 bpm "
                        f"document bound (track {track_index})",
                    )
                tempo_events_raw.append((tick, track_index, msg.tempo))
    tempo_map = _TempoMap(mid.ticks_per_beat)
    for tick, _track, tempo_us in sorted(tempo_events_raw):
        tempo_map.add(tick, tempo_us)

    pedal_events: list[PedalEvent] = []
    tempo_events: list[TempoEvent] = []
    meter_events: list[MeterEvent] = []
    completed: list[_CompletedNote] = []
    # per (channel, pitch) FIFO of open note-ons; repeated notes pair in order
    open_notes: dict[tuple[int, int], list[_OpenNote]] = {}
    last_event_sec = 0.0

    for track_index, events in enumerate(per_track):
        for msg_index, (tick, msg) in enumerate(events):
            sec = tempo_map.seconds_at(tick)
            last_event_sec = max(last_event_sec, sec)
            if msg.type == "time_signature":
                if msg.denominator > _MAX_METER_DENOMINATOR:
                    raise MidiImportError(
                        "MIDI_VALUE_OUT_OF_RANGE",
                        f"time_signature denominator {msg.denominator} exceeds the "
                        f"document bound {_MAX_METER_DENOMINATOR} (track {track_index})",
                    )
                meter_events.append(
                    MeterEvent(numerator=msg.numerator, denominator=msg.denominator, sec=sec)
                )
            elif msg.type == "control_change" and msg.control in PEDAL_CCS:
                pedal_events.append(PedalEvent(cc=msg.control, value=msg.value, sec=sec))
            elif msg.type == "note_on" and msg.velocity > 0:
                open_notes.setdefault((msg.channel, msg.note), []).append(
                    _OpenNote(pitch=msg.note, onset_sec=sec, velocity=msg.velocity,
                              track=track_index, msg_index=msg_index)
                )
            elif msg.type in ("note_off", "note_on"):  # note_on vel 0 = key release
                queue = open_notes.get((msg.channel, msg.note))
                if not queue:
                    raise MidiImportError(
                        "MIDI_INVALID_NOTES",
                        f"note release without matching note_on (pitch {msg.note}, "
                        f"channel {msg.channel}, track {track_index})",
                    )
                opened = queue.pop(0)  # FIFO: earliest open onset closes first
                # a zero-length key press still violates the document invariant
                # (offsetSec > onsetSec): notate it as the minimal 1 ms note
                offset = max(sec, opened.onset_sec + _MIN_NOTE_SEC)
                completed.append(
                    _CompletedNote(
                        pitch=opened.pitch, onset_sec=opened.onset_sec, offset_sec=offset,
                        velocity=opened.velocity, track=opened.track,
                        msg_index=opened.msg_index,
                    )
                )

    dangling = next(((key, q) for key, q in open_notes.items() if q), None)
    if dangling:
        (channel, note), queue = dangling
        raise MidiImportError(
            "MIDI_INVALID_NOTES",
            f"note_on without matching release (pitch {note}, channel {channel}, "
            f"track {queue[0].track})",
        )

    # deterministic multi-track merge order (documented tiebreak)
    completed.sort(key=lambda n: (n.onset_sec, n.pitch, n.track, n.msg_index))
    performance_notes = [
        PerformanceNote(
            id=f"pn_{i:010d}",
            pitch=n.pitch,
            onset_sec=n.onset_sec,
            offset_sec=n.offset_sec,
            velocity=n.velocity,
            # MIDI velocity is exact performer data, not an estimate
            confidence=None,
        )
        for i, n in enumerate(completed, start=1)
    ]
    tempo_events = [
        TempoEvent(bpm=mido.tempo2bpm(tempo_us), sec=tempo_map.seconds_at(tick))
        for tick, _track, tempo_us in sorted(tempo_events_raw)
    ]

    document = PerformanceDocument(
        schema_version="2",
        source="midi-file",
        tempo_hint=None,  # the file speaks for itself
        notes=performance_notes,
        pedal_events=pedal_events,
        tempo_events=tempo_events,
        meter_events=meter_events,
    )
    duration = max(
        last_event_sec, max((n.offset_sec for n in performance_notes), default=0.0)
    )
    return MidiFacts(
        document=document,
        duration_sec=duration,
        track_count=len(mid.tracks),
        ticks_per_quarter=mid.ticks_per_beat,
        smf_format=mid.type,
    )


def import_document(data: bytes) -> PerformanceDocument:
    """Convenience entry: SMF bytes → v2 document (raises MidiImportError)."""
    return parse_smf(data).document
