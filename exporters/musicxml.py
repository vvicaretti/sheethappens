"""MusicXML 4.0 export from the canonical score document.

Pure derived view: the canonical JSON is authoritative; this module
never mutates it and holds no state. v0 limits recorded here:
- barline-crossing notes were clamped upstream
- accidental spelling is sharps-only by default; a note's canonical
  writtenAccidental hint opts it into the flat respelling.
- voices: treble = MusicXML voice 1, bass = voice 5 (per-staff independence)
- overlapping same-voice notes (the builder's UNRESOLVED_COLLISION case)
  flatten into the running cursor — no <backup> handling yet
- durations not expressible as a dotted base type get a best-effort type
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass

from engines.duration import TICKS_PER_QUARTER, best_effort_type, duration_shape
from engines.score import Accidental, CanonicalScore, ScoreNote

DIVISIONS = TICKS_PER_QUARTER  # == ticksPerQuarter; no rescaling needed

# default pitch spelling (v0): MIDI pitch-class -> (step, alter), sharps only
_PITCH_SPELLING: dict[int, tuple[str, int]] = {
    0: ("C", 0),
    1: ("C", 1),
    2: ("D", 0),
    3: ("D", 1),
    4: ("E", 0),
    5: ("F", 0),
    6: ("F", 1),
    7: ("G", 0),
    8: ("G", 1),
    9: ("A", 0),
    10: ("A", 1),
    11: ("B", 0),
}

# flat respelling (correction slice): a note whose writtenAccidental
# is "flat" spells its black-key pitch class the flat way; white keys spell
# unchanged either way
_FLAT_SPELLING: dict[int, tuple[str, int]] = {
    1: ("D", -1),
    3: ("E", -1),
    6: ("G", -1),
    8: ("A", -1),
    10: ("B", -1),
}


@dataclass(frozen=True)
class _NoteEvent:
    """One renderable event inside a staff/voice stream."""

    onset: int
    duration: int
    pitch: int
    chord_successor: bool = False
    canonical_id: str | None = None  # MusicXML note @id
    written_accidental: Accidental | None = None  # canonical spelling hint (C#/Db)


def export(score: CanonicalScore, *, footer_credit: str | None = None) -> str:
    """Serialise a canonical score as MusicXML 4.0 text."""
    root = ET.Element("score-partwise", {"version": "4.0"})
    if footer_credit:
        # MuseScore reads identification/rights into its default print footer.
        identification = ET.SubElement(root, "identification")
        ET.SubElement(identification, "rights").text = footer_credit
    part_list = ET.SubElement(root, "part-list")
    score_part = ET.SubElement(part_list, "score-part", {"id": "P1"})
    ET.SubElement(score_part, "part-name").text = "Piano"

    part = ET.SubElement(root, "part", {"id": "P1"})
    per_staff = _notes_per_staff_measure(score)
    # bar-aligned tempo breakpoints (see the measure loop for the reasoning)
    tempo_at_measure_start = {e.tick: e.bpm for e in score.tempo_events}

    for number, measure in enumerate(score.measures, start=1):
        measure_el = ET.SubElement(part, "measure", {"number": str(number)})
        if number == 1:
            _attributes(measure_el, score)
            _direction_tempo(measure_el, score)
        else:
            # tempo changes: the performance builder's
            # segment origins are bar-aligned by construction (the cursor
            # rounds up to whole bars between segments), so an event sitting
            # exactly on a measure start becomes a direction at that measure.
            # Curve sub-steps fall mid-measure and are deliberately skipped
            # here — the MIDI export carries them; MusicXML gets only the
            # musically meaningful (bar-aligned) tempo changes.
            if measure.start_tick in tempo_at_measure_start:
                _direction_tempo(
                    measure_el, score, bpm=tempo_at_measure_start[measure.start_tick]
                )
        measure_len = measure.duration_ticks
        for staff in (1, 2):
            if staff > 1:
                # Both staves share a cursor. Rewind before writing the second staff.
                backup = ET.SubElement(measure_el, "backup")
                ET.SubElement(backup, "duration").text = str(measure_len)
            _write_staff_voice(
                measure_el,
                events=per_staff[staff].get(measure.id, []),
                measure_start=measure.start_tick,
                measure_end=measure.start_tick + measure.duration_ticks,
                staff=staff,
            )
    return ET.tostring(root, encoding="unicode")


# --- grouping ---------------------------------------------------------------

def _notes_per_staff_measure(
    score: CanonicalScore,
) -> dict[int, dict[str, list[_NoteEvent]]]:
    """Notes grouped per (staff, measure), chords = equal-onset runs."""
    grouped: dict[int, dict[str, list[_NoteEvent]]] = {1: {}, 2: {}}
    for staff in (1, 2):
        staff_notes = sorted(
            (n for n in score.notes if n.staff == staff),
            key=lambda n: (n.onset_tick, n.pitch),
        )
        by_measure: dict[str, list[ScoreNote]] = {}
        for note in staff_notes:
            by_measure.setdefault(note.measure_id, []).append(note)
        for measure_id, notes in by_measure.items():
            events: list[_NoteEvent] = []
            i = 0
            while i < len(notes):
                j = i
                while j + 1 < len(notes) and notes[j + 1].onset_tick == notes[i].onset_tick:
                    j += 1
                for k, note in enumerate(notes[i : j + 1]):
                    events.append(
                        _NoteEvent(
                            onset=note.onset_tick,
                            duration=note.duration_ticks,
                            pitch=note.pitch,
                            chord_successor=k > 0,
                            canonical_id=note.id,
                            written_accidental=note.written_accidental,
                        )
                    )
                i = j + 1
            grouped[staff][measure_id] = events
    return grouped


# --- header bits ------------------------------------------------------------

def _attributes(measure_el: ET.Element, score: CanonicalScore) -> None:
    attributes = ET.SubElement(measure_el, "attributes")
    ET.SubElement(attributes, "divisions").text = str(DIVISIONS)
    key = ET.SubElement(attributes, "key")
    ET.SubElement(key, "fifths").text = str(score.key_signature.fifths)
    ET.SubElement(key, "mode").text = score.key_signature.mode
    time_el = ET.SubElement(attributes, "time")
    ET.SubElement(time_el, "beats").text = str(score.time_signature.beats)
    ET.SubElement(time_el, "beat-type").text = str(score.time_signature.beat_unit)
    ET.SubElement(attributes, "staves").text = "2"
    clef1 = ET.SubElement(attributes, "clef", {"number": "1"})
    ET.SubElement(clef1, "sign").text = "G"
    ET.SubElement(clef1, "line").text = "2"
    clef2 = ET.SubElement(attributes, "clef", {"number": "2"})
    ET.SubElement(clef2, "sign").text = "F"
    ET.SubElement(clef2, "line").text = "4"


def _direction_tempo(measure_el: ET.Element, score: CanonicalScore, bpm: float | None = None) -> None:
    direction = ET.SubElement(measure_el, "direction", {"placement": "above"})
    direction_type = ET.SubElement(direction, "direction-type")
    metronome = ET.SubElement(direction_type, "metronome")
    ET.SubElement(metronome, "beat-unit").text = "quarter"
    # map-driven scores: measure 1 announces the FIRST breakpoint's tempo (the
    # map's own start), not the scalar average
    tempo = bpm if bpm is not None else (
        score.tempo_events[0].bpm if score.tempo_events else score.tempo_mark
    )
    ET.SubElement(metronome, "per-minute").text = str(tempo).removesuffix(".0")


# --- node emission ----------------------------------------------------------

def _pitch_element(note_el: ET.Element, event: _NoteEvent) -> None:
    """Spell the sounding pitch: default sharps-only, or the flat respelling
    when the canonical note's writtenAccidental says so (the server rejects
    hints that contradict the pitch, so this can never rename the note)."""
    pitch_class = event.pitch % 12
    if event.written_accidental == "flat" and pitch_class in _FLAT_SPELLING:
        step, alter = _FLAT_SPELLING[pitch_class]
    else:
        step, alter = _PITCH_SPELLING[pitch_class]
    octave = event.pitch // 12 - 1
    pitch = ET.SubElement(note_el, "pitch")
    ET.SubElement(pitch, "step").text = step
    if alter:
        ET.SubElement(pitch, "alter").text = str(alter)
    ET.SubElement(pitch, "octave").text = str(octave)


def _beam_texts(
    events: list[_NoteEvent], beat_len: int
) -> dict[int, list[str]]:
    """v0 beaming: consecutive short notes (duration < beat) inside ONE beat
    get begin/continue/end; groups of one stay unbeamed; rests/chords-successors
    inherit their lead's beam; anything crossing a beat boundary is unbeamed
    (conservative, documented — smarter grouping is future work)."""
    levels: dict[int, list[str]] = {}
    group: list[_NoteEvent] = []

    def flush(group: list[_NoteEvent]) -> None:
        if len(group) < 2:
            for ev in group:
                levels[id(ev)] = []
            return
        for i, ev in enumerate(group):
            levels[id(ev)] = (
                ["begin"] if i == 0
                else ["end"] if i == len(group) - 1
                else ["continue"]
            )

    last: _NoteEvent | None = None
    for event in events:
        if event.pitch is None or event.chord_successor:
            continue
        in_new_beat = last is None or event.onset // beat_len != last.onset // beat_len
        short = event.duration < beat_len
        contiguous = (
            last is not None
            and last.onset + last.duration == event.onset
        )
        if in_new_beat or not short or not contiguous:
            flush(group)
            group = []
        if short and contiguous and last is not None and last.onset // beat_len == event.onset // beat_len:
            group.append(event)
        else:
            flush(group)
            group = [event] if short else []
        last = event
    flush(group)
    return levels


def _write_staff_voice(
    measure_el: ET.Element,
    events: list[_NoteEvent],
    measure_start: int,
    measure_end: int,
    staff: int,
) -> None:
    musicxml_voice = "1" if staff == 1 else "5"
    beat_len = (measure_end - measure_start) // 4  # 4/4: beat = quarter (v0)
    beams = _beam_texts(events, beat_len)
    position = measure_start
    for event in events:
        if event.onset > position:
            position = _emit_rests(measure_el, position, event.onset, staff, musicxml_voice)
        _emit_note(measure_el, event, staff, musicxml_voice, event.canonical_id, beams.get(id(event), []))
        # chord successors do not advance the running cursor (MusicXML rule);
        # overlapping non-chord notes flatten — see module limits
        if not event.chord_successor:
            position = event.onset + event.duration
    if position < measure_end:
        _emit_rests(measure_el, position, measure_end, staff, musicxml_voice)


def _emit_note(
    measure_el: ET.Element,
    event: _NoteEvent,
    staff: int,
    musicxml_voice: str,
    note_id: str | None = None,
    beam: list[str] | None = None,
) -> None:
    attrs = {"id": note_id} if note_id else {}
    note_el = ET.SubElement(measure_el, "note", attrs)
    if event.chord_successor:
        ET.SubElement(note_el, "chord")
    _pitch_element(note_el, event)
    ET.SubElement(note_el, "duration").text = str(event.duration)
    ET.SubElement(note_el, "voice").text = musicxml_voice
    _type_with_dots(note_el, event.duration)
    # the printed glyph when the canonical note carries a spelling hint: vexml
    # renders <accidental> explicitly, and the round-trip keeps the respelled
    # spelling unambiguous for readers (MusicXML order: after type/dots)
    if event.written_accidental is not None:
        ET.SubElement(note_el, "accidental").text = event.written_accidental
    for level in beam or []:
        ET.SubElement(note_el, "beam", {"number": "1"}).text = level
    ET.SubElement(note_el, "staff").text = str(staff)


def _emit_rests(measure_el: ET.Element, start: int, end: int, staff: int, musicxml_voice: str) -> int:
    """Greedy plain-type rest decomposition; residue (<64th) folds into the
    last rest so the voice always ends exactly at the requested position."""
    position = start
    remaining = end - start
    last_duration_el: ET.Element | None = None
    while remaining >= 60:
        length, (type_name, dots) = _greedy_rest_shape(remaining)
        note_el = ET.SubElement(measure_el, "note")
        ET.SubElement(note_el, "rest")
        ET.SubElement(note_el, "duration").text = str(length)
        ET.SubElement(note_el, "voice").text = musicxml_voice
        ET.SubElement(note_el, "type").text = type_name
        for _ in range(dots):
            ET.SubElement(note_el, "dot")
        ET.SubElement(note_el, "staff").text = str(staff)
        last_duration_el = note_el.find("duration")
        position += length
        remaining -= length
    if remaining > 0 and last_duration_el is not None:
        held = int(last_duration_el.text or "0")
        last_duration_el.text = str(held + remaining)
        position += remaining
    return position


def _greedy_rest_shape(remaining: int) -> tuple[int, tuple[str, int]]:
    """(length, (type_name, dots)) — plain base types only, largest first."""
    from engines.duration import _BASE_LENGTHS  # shared table

    for base, type_name in _BASE_LENGTHS:
        if base <= remaining:
            return base, (type_name, 0)
    return 60, ("64th", 0)


def _dots_for_type(duration: int) -> tuple[str, int]:
    return duration_shape(duration)  # shared model (engines/duration.py)


def _type_with_dots(note_el: ET.Element, duration: int) -> None:
    try:
        type_name, dots = duration_shape(duration)
    except ValueError:
        # non-representable duration (documented v0 limit): nearest base downward
        type_name, dots = best_effort_type(duration)
    ET.SubElement(note_el, "type").text = type_name
    for _ in range(dots):
        ET.SubElement(note_el, "dot")
