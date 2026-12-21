"""Semantic MusicXML reader: parse notes into beat-space tuples.

Deliberately stdlib (ElementTree) and tiny — this is a probe/validation tool,
not a general MusicXML model. It reads
only what semantic comparison needs: pitch (MIDI), onset + duration in
quarter-note beats, staff, voice. Chord notes (<chord/>) inherit the running
onset; backups rewind it.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

_STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _divisions(measure: ET.Element, default: int) -> int:
    attributes = measure.find("attributes")
    if attributes is not None:
        d = attributes.find("divisions")
        if d is not None and d.text:
            return int(d.text)
    return default


def _pitch_midi(note_el: ET.Element) -> int | None:
    pitch = note_el.find("pitch")
    if pitch is None:
        return None
    step = pitch.findtext("step", default="C")
    octave = int(pitch.findtext("octave", default="4"))
    alter = int(pitch.findtext("alter", default="0"))
    return (octave + 1) * 12 + _STEPS.get(step, 0) + alter


def read_notes(musicxml: str) -> list[dict]:
    """All notes: [{pitch_midi, onset_beat, duration_beats, staff, voice, rest}]."""
    root = ET.fromstring(musicxml)
    notes: list[dict] = []
    for part in root.findall("part"):
        divisions = 960
        cursor = 0.0  # quarter-note beats within the part
        for measure in part.findall("measure"):
            divisions = _divisions(measure, divisions)
            for child in measure:
                if child.tag == "backup":
                    cursor -= int(child.findtext("duration", "0")) / divisions
                elif child.tag == "forward":
                    cursor += int(child.findtext("duration", "0")) / divisions
                elif child.tag == "note":
                    duration = int(child.findtext("duration", "0"))
                    onset = cursor
                    is_chord = child.find("chord") is not None
                    if not is_chord:
                        pass  # onset is the running cursor
                    else:
                        onset = notes[-1]["onset_beat"] if notes else cursor
                    is_rest = child.find("rest") is not None
                    notes.append(
                        {
                            "pitch_midi": _pitch_midi(child),
                            "onset_beat": onset,
                            "duration_beats": duration / divisions,
                            "staff": int(child.findtext("staff", default="1")),
                            "voice": child.findtext("voice", default="1"),
                            "rest": is_rest,
                        }
                    )
                    if not is_chord:
                        cursor += duration / divisions
    return notes


def notes_from_canonical(canonical_json: str) -> list[dict]:
    doc = json.loads(canonical_json)
    tpq = doc["ticksPerQuarter"]
    out = []
    for note in doc["notes"]:
        out.append(
            {
                "pitch": note["pitch"],
                "onset_beat": note["onsetTick"] / tpq,
                "duration_beats": note["durationTicks"] / tpq,
                "staff": note["staff"],
                "voice": note["voice"],
            }
        )
    return out


__all__ = ["notes_from_canonical", "read_notes"]
