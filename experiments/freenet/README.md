# Freenet browser transcription prototype

This isolated Vite page accepts audio clips up to 30 seconds, previews them, and runs Basic Pitch in an inline CPU worker. It produces a MIDI download. It does not import projects or generate sheet music.

From this directory, run `npm ci` and `npm run build`. The build copies the pinned dependency's model files into the published bundle. Run `npm run dev` to try the UI in an ordinary browser tab.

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
