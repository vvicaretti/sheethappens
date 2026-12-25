# User guide

sheethappens turns a solo-piano performance — an uploaded audio file, an
imported MIDI file, or a live MIDI/microphone capture — into an editable
grand-staff score you can correct while listening and export as MusicXML,
MIDI, and (when MuseScore is installed in the API environment) PDF. It is a local,
single-user app: audio processing runs locally. Initial setup may download dependencies.

For development setup, see the [README](https://github.com/vvicaretti/sheethappens#development).

## Before you start

Boot the stack once (three terminals, or Docker):

```bash
# dev path: API :8000, worker, web UI :53012
uv run uvicorn services.api.app:create_app --factory --host 127.0.0.1 --port 8000
uv run python -m services.worker.main --health-port 8100
npm run dev --workspace @sheethappens/web

# …or docker compose up -d app worker   (UI + API served together on :8000)
```

Fastest first contact — let the sample-project generator create a demo
project for you against the running stack (idempotent by title; re-running
reuses the project and its run):

```bash
uv run python -m scripts.make_sample_project --api http://127.0.0.1:8000
```

It synthesises a small deterministic piano-arpeggio WAV, uploads it, submits a transcription run, and waits until
the run has `succeeded`. The sample generation is stamped in the project
title (`sample-version 1`); a future sample update bumps that version, so
old and new sample projects are easy to tell apart in the library.

## First run walkthrough

1. **Open the app** (`http://127.0.0.1:53012` in dev, `http://127.0.0.1:8000`
   with Docker or a built web bundle).
2. **Create a project** in the library: type a title and press
   **New project**. A project is a container for takes and their runs.
3. **Choose a take** on the project page: pick an audio file (WAV/MP3/…,
   up to the 200 MB upload cap). Picking a file only *stages* it — nothing
   uploads until you submit.
4. **Set run settings** (optional). Leave BPM blank to estimate a steady tempo
   to the nearest tenth of a beat per minute. The score shows the BPM used.
   Short or irregular takes may fall back to 120 BPM. If the estimate sounds
   twice or half as fast as you played, enter a tempo such as 92.75 BPM.
   MIDI and MusicXML exports preserve fractional tempos. Grid subdivision is
   optional and must divide 960.
5. **Submit**. The take uploads with a progress indicator, then a run is
   created and the worker picks it up.
6. **Watch progress** in place: the page follows the run's stages
   (`probe → normalise → detect → build_score → publish`) via server-sent
   events, with a snapshot fallback after a reload. A failed run shows its
   error and offers **Retry**, which replays the same run (idempotency key)
   rather than starting a fresh attempt — a genuinely new run comes from a
   new submission with a fresh upload on the project page.
7. **Open the score**: a succeeded run turns the workspace read-only and
   links into the score view (a succeeded run owns the project until you
   delete it; re-submission is only offered after a failed/cancelled run).

## The screens

- **Library** (`/`): all projects with titles, timestamps, and the latest
  run's status per project (kept visible even briefly offline via a small
  browser cache). Rows open the project; delete removes the project *and*
  its data-dir artefacts.
- **Project page** (`/projects/:id`): submission form (take picker, paired
  audio picker for MIDI takes, run settings), live run progress, and the
  capture panels (below). Re-opening the URL re-attaches to the latest run
  your browser observed.
- **Score workspace**: the rendered grand-staff score, a transport, the
  note inspector, undo/redo/autosave, and download buttons. See the next
  sections.
- **Correction inspector** (part of the score workspace): all per-note
  operations for the selected note — pitch ±1, move between staves,
  enharmonic respelling, notated duration, onset with grid snapping, plus
  insert/delete of the selected note.
- **Exports**: download buttons in the score workspace (MusicXML, MIDI, and
  — for MIDI-sourced runs — the byte-exact original MIDI; PDF when the host
  has a MuseScore CLI). Exports of a *saved revision* carry the revision id
  in the filename so edited exports are never confused with the run's
  original artefacts.

## Correcting notes

Click a note in the rendered score to select it; the note inspector shows
its id, sounding pitch, onset/duration in ticks, and provenance
(`transcribed` vs `manual`).

- **Fix a pitch**: *Pitch −1 / +1* steps the sounding pitch; the spelling
  dropdown respells enharmonics (C#4 ↔ Db4) without changing the sounding
  pitch — a "natural on C#" style contradiction is rejected with a clear
  error.
- **Move between staves**: *Move to staff 1/2* relocates the note within
  the grand staff (the server re-checks collisions).
- **Duration & onset**: choose a notated length (values that would need
  tuplets are rejected — durations must be representable on the 960
  ticks/quarter grid) or set an exact onset; onsets snap to the
  selected grid (quarter / 16th) and the inspector previews the snapped
  value.
- **Multi-selection**: shift-click selects several notes; pitch-shift and
  delete buttons batch the whole gesture into one operation — one undo
  entry, one save.
- **Undo/redo**: local undo/redo over the current editing session; disabled
  during playback or a save in flight.
- **Autosave**: edits save automatically (debounced) as a *new revision* of
  the score, each save carrying a client operation id so a retry after a
  network failure replays idempotently instead of duplicating. A failed
  autosave shows a retriable banner — nothing is lost.
- **Conflict banner**: if the server reports your save was based on a stale
  revision (409 `REVISION_CONFLICT`), autosave stops and a banner offers
  **Reload** to re-attach to the current revision. The server never does
  last-write-wins; your in-flight edits are preserved until you reload.

Every save is a revision — you can always re-download the exact MusicXML of
any saved state, and exports regenerate from the saved revision on demand.

## MIDI import and paired audio takes

A `.mid`/`.midi` file as the primary take makes the submission a
*performance* run: the MIDI file is the note source (imported with pedal
evidence), and a second picker lets you pair the original audio recording
so review playback still works. MIDI-sourced runs keep a byte-exact copy of
the import — the **Download MIDI (original)** button — distinguishable from
the re-exported score MIDI. Transcription of MIDI is deterministic
(no inference); audio runs use the basic-pitch engine.

## Live capture (Web MIDI and microphone)

The project page has two capture panels:

- **MIDI capture**: connects to a USB-MIDI keyboard through the Web MIDI
  API and records a format-0 SMF take. Allow MIDI device access when prompted. If Web MIDI is unavailable, import a MIDI file instead.
- **Microphone capture**: records via getUserMedia/MediaRecorder with
  browser echo cancellation and noise suppression explicitly *off* — a
  piano take must be transcribed as played. The panel asks for microphone
  permission; if you denied it, the notice tells you to allow the site in
  the browser's settings and enable again. After stopping, use the audio
  player to listen to the take before submitting it.

Captured takes enter the same offline path as uploaded files: record,
review the take, submit. They are not transcribed live.

## Exports

- **MusicXML 4.0 / MIDI** — always available from the score workspace for a
  succeeded run, and per saved revision (revision exports are regenerated
  from the corrected canonical score, not the raw transcription).
- **PDF** — only when a MuseScore CLI (`mscore`/`musescore3`/`musescore4`)
  exists on the API host; the app checks `GET /api/v1/system/capabilities` and
  hides the **Download PDF** button when `pdfExport` is false. MuseScore is
  never bundled.
- Exported files are named `sheethappens-<runid>[-<revisionid>]…` so artefacts
  from different runs/revisions never overwrite each other in your
  Downloads folder.

## Backup and restore

For a native installation using the default data directory, run

```bash
uv run python -m scripts.backup  --data-dir data --out backups/sheethappens.tar.gz
uv run python -m scripts.restore --backup backups/sheethappens.tar.gz --data-dir restored-data
```

The backup is safe against live writers (sqlite3 backup API snapshot +
checksummed files); restore verifies every checksum before writing anything
and refuses a non-empty target without `--force`. Full procedure:
[Backup and restore](https://github.com/vvicaretti/sheethappens/blob/main/docs/backup-restore.md).

## Known limitations

- **Single-user, local.** One user at a time; the API binds loopback by
  default and ships **no authentication** — do not expose it to a network.
- **PDF needs MuseScore.** Without a MuseScore CLI in the API environment the button
  is simply absent (see above).
- **Accidental spelling on export.** The correction inspector respells
  sharps/flats per note, but the MusicXML exporter still spells
  black-key pitches by its key-aware default; per-note written accidentals
  flow through, key-wide spelling preferences are future work.
- **Timing fidelity.** Tempo estimates are curve-aware within segments
  — the performance model and score playback follow fitted rubato
  curves. Exported MIDI stays faithful to the standard MIDI file model —
  it is a straight rendering of the canonical score, not a re-synthesis of
  the performance's micro-timing.
- **Revision history.** The score view lists saved revisions, newest first.
