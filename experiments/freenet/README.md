# Freenet browser transcription prototype

This isolated Vite page accepts audio clips up to 30 seconds, previews them, and runs Basic Pitch in an inline CPU worker. It produces a MIDI download and can open and save its own portable project files. It can turn MIDI into an editable browser score using the shared Sheet Happens editor. It does not import Docker projects.

Run `npm ci` at the repository root for the shared web dependencies. From this directory, run `npm ci` and `npm run build`. The build copies the pinned dependency's model files into the published bundle. Run `npm run dev` to try the UI in an ordinary browser tab.

For the gateway check, launch `freenet local` with its own API port and empty config, data, and log directories. Create a disposable website key with `fdev website init`, then use `fdev -p <port> website publish dist --key <name>`. If the printed URL shows the default port, substitute the actual local node port before opening it.

## Local results

- The final archive published successfully to a loopback-only Freenet node. It compressed to 345,076 bytes.
- Playwright Chromium and desktop WebKit each detected one note from a synthetic one-second 440 Hz WAV and downloaded `take.mid`. Both passed through the Freenet gateway and through a direct Vite preview.
- The gateway iframe had an opaque origin. Chromium rejected a URL-based worker. The inline worker with the TensorFlow CPU backend passed with the bundled model.
- IndexedDB access was denied by both browser engines. Chromium also reported that the iframe's permissions policy disallowed microphone access. Desktop WebKit did not expose that policy query. Actual recording, physical iPad Safari, longer recordings, and the public gateway remain unverified.

An audio-file-to-MIDI demo is viable on this local gateway. The full workflow still needs a supported browser context that permits microphone capture and persistent storage, or a separately designed workflow for those capabilities. Verify that path before porting the project library or score pipeline.

## Local delegate storage probe

The storage controls exercise one disposable record on the local node. The
record contains a title, an empty score, and an empty revision list. They use
the published [River chat delegate](https://github.com/freenet/river) as a
reference implementation. Use a disposable node because every tab on that
node uses the same probe record. This does not implement a user library.

From this directory, prepare the optional test artifact before building:

```sh
mkdir -p public/models
curl -fsSL https://raw.githubusercontent.com/freenet/river/main/ui/public/contracts/chat_delegate.wasm \
  -o public/models/river-storage-probe.wasm
shasum -a 256 public/models/river-storage-probe.wasm
npm run build
```

The artifact tested had SHA-256
`248ca104ca4b814039a259492ccf166eaee878d699fdde38522ad704efac4f12`.
The upstream URL tracks River's main branch. The prototype does not vendor
the binary. Include it only in disposable local builds.

Through the local Freenet gateway, Playwright Chromium and desktop WebKit
each saved a distinct sample title, closed the tab, and loaded the same title
from a newly opened tab. IndexedDB was not used. Node restart, public gateway
identity and storage isolation, and large recordings were not tested.

## Portable project files

Use **Import MIDI** to stage an existing MIDI file, or transcribe a short
audio take. **Download project** writes a versioned JSON file with the title
and original audio and/or MIDI bytes, plus any saved score revisions. **Open project** restores those assets and revisions
without contacting a delegate. The format is specific to this experiment.
Each media item is limited to 16 MB and the complete archive to 24 MB.

The local gateway smoke checks passed in Chromium and desktop WebKit.
A WAV transcription round trip preserved both input and output bytes. A
MIDI-only round trip preserved byte-identical MIDI and restored the project
title. An invalid archive was rejected without replacing the open project.

## Browser score editor

Import a MIDI file or transcribe an audio take, then choose **Open score editor**.
The browser builds the canonical score and uses the same notation and note
editing UI as Docker. Save a revision or wait for autosave, then use
**Download project** to keep the edited score and revision names and history.
The project download is disabled while edits are pending. Use **Open project**
in a fresh tab to restore the workspace with the latest revision loaded.
MusicXML and MIDI remain available as standalone exports.

Version 2 files include score snapshots and retain the original audio and
MIDI. Version 1 files still open and start from the original MIDI. The
prototype supports up to 256 revisions, subject to the archive size limit.
Chromium and desktop WebKit passed the named revision round trip through
the local gateway. Both preserved the edited MusicXML, rejected malformed
revision data without replacing the open score, and opened a version 1 file.

The converter assumes 4/4, one voice per staff, a sixteenth-note import grid,
and the starting MIDI tempo. It splits the staves at middle C and shortens
notes at the next onset on the staff or at a bar line. Tempo changes, ties,
and advanced voice handling remain for parity work. The original MIDI stays
available as a separate download. Playback uses the editor's oscillator
fallback to keep the gateway bundle smaller.

On the isolated gateway, Chromium and WebKit rendered a MIDI note, changed
its pitch, saved an in-memory revision, and downloaded MusicXML containing
the edited pitch in a diagnostic build. Both also rendered and exported a
score in the production build. The Compose web build and the experiment's
TypeScript check passed.
