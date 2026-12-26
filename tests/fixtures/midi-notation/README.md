# MIDI-to-notation accuracy baseline

These three matched MIDI and PDF pairs are the historically sourced
public-domain editions distributed by PianoVera. The files under
`reference/` are unchanged. The PDFs under `generated/` are snapshots
rendered by Sheet Happens. They record the output before the notation
improvements tracked below.

| Fixture | Source edition | PianoVera downloads |
| --- | --- | --- |
| Bach, Prelude in C minor BWV 847 | [Mutopia 550 · Breitkopf & Härtel, 1866](https://www.mutopiaproject.org/cgibin/piece-info.cgi?id=550) | [MIDI](https://pianovera.com/midi/files/prelude-bwv-847.mid) · [PDF](https://pianovera.com/midi/files/prelude-bwv-847-piano-sheet.pdf) |
| Schumann, Träumerei, Op. 15 No. 7 | [Mutopia 504 · Leichte Stücke, 1900](https://www.mutopiaproject.org/cgibin/piece-info.cgi?id=504) | [MIDI](https://pianovera.com/midi/files/traumerei.mid) · [PDF](https://pianovera.com/midi/files/traumerei-piano-sheet.pdf) |
| Chopin, Prelude in E minor, Op. 28 No. 4 | [Mutopia 468 · Peters, 1879](https://www.mutopiaproject.org/cgibin/piece-info.cgi?id=468) | [MIDI](https://pianovera.com/midi/files/prelude-mi-mineur.mid) · [PDF](https://pianovera.com/midi/files/prelude-mi-mineur-piano-sheet.pdf) |

Mutopia marks all three transcriptions Public Domain. The Bach and Schumann
pairs were verified byte for byte against Mutopia. The Chopin PDF credits
Mutopia 468. PianoVera's current fingered editions are different files and
are not the inputs used for this baseline.

## Capture method

The Docker score path used the Python MIDI importer and deterministic
Composition builder, with the input MIDI's starting BPM supplied explicitly
and a sixteenth-note grid. The generated scores were rendered through the
app's MuseScore 4 PDF exporter with the first-page credit from [PR #18](https://github.com/vvicaretti/sheethappens/pull/18).
The Freenet Composition builder was run at the same BPM and grid and measured
through its canonical score. Freenet does not export PDF.

For a repeat run, import each reference MIDI, use the BPM below in
Composition mode with grid subdivision 4, and export the latest score as PDF.
Compare the source and canonical pitch multisets and record quantization
warnings. Note any changes to the first signatures and measure boundaries,
especially where notes continue through a bar line. This checks MIDI
import and notation. It does not measure audio note detection.

## Docker baseline

| Piece | BPM | MIDI → canonical notes | PDF pages, reference → generated | Overlap warnings | Notes shortened at bar lines |
| --- | ---: | ---: | ---: | ---: | ---: |
| Bach | 120 | 1090 → 1090 | 2 → 3 | 158 | 10 |
| Schumann | 60 | 339 → 339 | 2 → 2 | 140 | 99 |
| Chopin | 56 | 600 → 600 | 1 → 2 | 311 | 15 |

The canonical pitch multiset matches the input for each fixture. This
checks the count of each pitch, without checking its onset, duration,
spelling, or hand assignment. The generated scores use C major and 4/4.
The source files specify C minor, F major, and E minor respectively, and
Chopin specifies 2/2. Bach and Schumann carry tempo changes that the fixed
Composition tempo does not retain. Page count is a layout observation.

The same files retained 1090, 339, and 600 canonical notes in Freenet. The
browser shortened 6, 60, and 27 notes respectively to fit overlapping notes
into one voice per staff. These are counts of notes shortened by Freenet,
while the Docker column counts unresolved overlap warnings. See
[`results.json`](results.json) and [`freenet-results.json`](freenet-results.json)
for the remaining measurements. In `results.json`, `pianovera_midi_notes`
records the newer site's download for context. `historical_midi_notes`
counts the actual fixture used in the render.

## Follow-up priorities

1. [#19 Preserve MIDI key and meter](https://github.com/vvicaretti/sheethappens/issues/19). Carry the metadata through both runtimes and verify the resulting measure boundaries.
2. [#20 Preserve sustained notes across bar lines](https://github.com/vvicaretti/sheethappens/issues/20). Write ties in the score and keep continuous playback and exported MIDI.
3. [#21 Preserve overlapping voices and staff assignment](https://github.com/vvicaretti/sheethappens/issues/21). Retain independent melody and accompaniment timing instead of flattening or shortening overlaps.
