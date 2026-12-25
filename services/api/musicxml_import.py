"""Read the piano notation supported by the canonical score format."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction
from typing import Literal, cast

from engines.score import (
    TICKS_PER_QUARTER,
    CanonicalScore,
    KeySignature,
    Measure,
    ScoreMetadata,
    ScoreNote,
    ScoreTempoEvent,
    TimeSignature,
)

_PITCH_CLASSES = dict(zip("CDEFGAB", (0, 2, 4, 5, 7, 9, 11), strict=True))


def import_musicxml(data: bytes, previous: CanonicalScore) -> CanonicalScore:
    text = data.decode("utf-8-sig")
    if "<!ENTITY" in text:
        raise ValueError("MusicXML entity declarations are unsupported.")
    root = ET.fromstring(text)
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    parts = root.findall("part")
    if root.tag != "score-partwise" or len(parts) != 1:
        raise ValueError("Export uncompressed MusicXML with a single piano part from MuseScore.")

    metre = previous.time_signature
    key = previous.key_signature
    divisions = 1
    measures: list[Measure] = []
    notes: list[ScoreNote] = []
    tempos: dict[int, float] = {}
    start = 0

    for bar in parts[0].findall("measure"):
        cursor = Fraction(0)
        onset = Fraction(0)
        extent = Fraction(0)
        voices_by_staff: dict[int, str] = {}
        measure_id = f"m_{len(measures) + 1:04d}"
        for element in bar:
            if element.tag == "attributes":
                divisions = int(element.findtext("divisions", str(divisions)))
                if divisions <= 0 or int(element.findtext("staves", "1")) > 2:
                    raise ValueError("MusicXML must use positive divisions and at most two staves.")
                time = element.find("time")
                if time is not None:
                    beat_unit = int(time.findtext("beat-type", "4"))
                    if beat_unit not in (2, 4, 8):
                        raise ValueError(
                            "Only half, quarter and eighth note beat units are supported."
                        )
                    next_metre = TimeSignature(
                        beats=int(time.findtext("beats", "4")),
                        beat_unit=cast(Literal[2, 4, 8], beat_unit),
                    )
                    if measures and next_metre != metre:
                        raise ValueError("Time signature changes are unsupported.")
                    metre = next_metre
                signature = element.find("key")
                if signature is not None:
                    mode = signature.findtext("mode") or "major"
                    if mode not in ("major", "minor"):
                        raise ValueError("Only major and minor key signatures are supported.")
                    next_key = KeySignature(
                        fifths=int(signature.findtext("fifths", "0")),
                        mode=cast(Literal["major", "minor"], mode),
                    )
                    if measures and next_key != key:
                        raise ValueError("Key signature changes are unsupported.")
                    key = next_key
                continue
            if element.tag == "direction":
                sound = element.find("sound")
                if sound is not None and (tempo := sound.get("tempo")) is not None:
                    offset = Fraction(element.findtext("offset", "0")) / divisions
                    tick = start + round((cursor + offset) * TICKS_PER_QUARTER)
                    tempos[tick] = float(tempo)
                continue
            if element.tag not in {"backup", "forward", "note"}:
                continue
            if element.find("grace") is not None:
                raise ValueError("Grace notes are unsupported.")
            duration = Fraction(element.findtext("duration", "0")) / divisions
            if duration <= 0:
                raise ValueError("MusicXML contains a missing or invalid duration.")
            if element.tag == "backup":
                cursor -= duration
                if cursor < 0:
                    raise ValueError("MusicXML moves before the start of a measure.")
                continue
            if element.tag == "forward":
                cursor += duration
                extent = max(extent, cursor)
                continue
            if element.find("chord") is None:
                onset = cursor
                cursor += duration
            extent = max(extent, onset + duration)
            pitch = element.find("pitch")
            if pitch is None:
                if element.find("rest") is None:
                    raise ValueError("Only pitched piano notes and rests are supported.")
                continue
            if element.find("tie") is not None:
                raise ValueError("Tied notes are unsupported by the score editor.")
            step = pitch.findtext("step", "")
            if step not in _PITCH_CLASSES:
                raise ValueError("MusicXML contains an invalid pitch.")
            alteration = Fraction(pitch.findtext("alter", "0"))
            if alteration.denominator != 1 or abs(alteration) > 1:
                raise ValueError("Only natural, sharp and flat pitches are supported.")
            midi_pitch = 12 * (int(pitch.findtext("octave", "4")) + 1)
            midi_pitch += _PITCH_CLASSES[step] + int(alteration)
            onset_tick = start + round(onset * TICKS_PER_QUARTER)
            end_tick = start + round((onset + duration) * TICKS_PER_QUARTER)
            staff = int(element.findtext("staff", "1"))
            if staff not in (1, 2):
                raise ValueError("Only two piano staves are supported.")
            voice = element.findtext("voice", "1")
            if voices_by_staff.setdefault(staff, voice) != voice:
                raise ValueError("Only one voice per staff is supported.")
            notes.append(
                ScoreNote(
                    id=f"sn_{len(notes):010d}",
                    measure_id=measure_id,
                    staff=cast(Literal[1, 2], staff),
                    voice=1,
                    onset_tick=onset_tick,
                    duration_ticks=end_tick - onset_tick,
                    pitch=midi_pitch,
                    written_accidental="flat"
                    if alteration < 0
                    else "sharp"
                    if alteration > 0
                    else None,
                    provenance="manual",
                )
            )
        regular_length = Fraction(4 * metre.beats, metre.beat_unit)
        length = extent if bar.get("implicit") == "yes" and extent else max(extent, regular_length)
        duration_ticks = round(length * TICKS_PER_QUARTER)
        measures.append(
            Measure(
                id=measure_id,
                index=len(measures),
                start_tick=start,
                duration_ticks=duration_ticks,
            )
        )
        start += duration_ticks

    if not measures:
        raise ValueError("MusicXML contains no measures.")
    title = root.findtext("work/work-title") or root.findtext("movement-title")
    composer = root.findtext("identification/creator[@type='composer']")
    return CanonicalScore(
        metadata=ScoreMetadata(title=title, composer=composer)
        if title or composer
        else previous.metadata,
        time_signature=metre,
        key_signature=key,
        tempo_mark=tempos.get(0, previous.tempo_mark),
        tempo_events=[ScoreTempoEvent(tick=tick, bpm=bpm) for tick, bpm in sorted(tempos.items())],
        measures=measures,
        notes=notes,
    )
