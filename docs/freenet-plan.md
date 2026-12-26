# Sheet Happens on Docker Compose and Freenet

Support two builds from one React application. Docker Compose keeps serving the UI and FastAPI together and running the Python transcription worker against the shared SQLite and media volume. The Freenet build runs transcription on the user's device and uses a Freenet delegate for private project storage on a local node. Both builds use the same project, transcription, score editing, and library screens.

## Runtime design

| Capability | Docker Compose | Freenet |
| --- | --- | --- |
| App delivery | Existing API container serves Vite output | Freenet gateway serves a signed bundle of UI, worker code, and model assets |
| Recording | Existing browser capture and playback, then upload on submit | Same capture and playback, then read the local audio on submit |
| Processing | Existing queued Python worker and FFmpeg pipeline | Web Worker for note detection and score building, with progress and cancellation |
| Project library | SQLite and media on the shared Docker volume | Delegate storage for project records, scores, and revisions. Use portable project files for recordings until large payloads and backup behavior are verified. |
| Exports and import | Existing endpoints, including MuseScore MusicXML round trips | Browser-generated MusicXML and MIDI, and local MusicXML import. Report PDF availability according to the deployed runtime. |

Choose the runtime at build time with an explicit web build target. Keep the existing Docker target as the default. Start by wrapping the existing API client behind a typed runtime interface for projects, takes, run status, revisions, and exports. Keep those operations independent of React components. Give the Freenet target a browser implementation with the same domain types. Use the existing progress and warning UI with status updates supplied by each implementation.

A Freenet gateway retrieves the signed bundle from the network and serves it to the browser. The browser then starts the bundled worker when the user submits a take. The worker receives audio or MIDI and run settings, emits progress and warnings, and returns a score and exportable artifacts. The browser commits the completed run and its artifacts together. Interrupted work should reopen with an explicit interrupted status and be retryable from its retained take. Opening the app on another device creates a separate local library. A project export/import format can carry projects between devices and, once both targets support it, between Docker and Freenet.

## Implementation order

1. **Validate the gateway before refactoring.** Build a minimal Vite page with bundled model files, a worker, and relative asset URLs. Publish to a local Freenet node. Exercise the local gateway first, then smoke test the intended public gateway with an explicitly published disposable build. Use desktop browsers and actual iPad Safari for device checks. Record and replay a short take, import a captured WebM or the browser's actual recording format, initialize the worker, detect notes, download MIDI, and check storage after reload and across a website update. Record gateway version, origin and iframe behavior, compressed bundle size, cold load, inference time, and failures. The static publishing guide documents sandbox restrictions and a 50 MB archive ceiling, with a much smaller practical target. If the gateway blocks an operation or storage is unstable, resolve that constraint before committing to the browser implementation. [Freenet publishing guide](https://freenet.org/build/manual/publish-a-website/) · [Freenet development guide](https://freenet.org/build/#ai-assisted-development)
2. **Introduce the runtime interface in Docker first.** Route the current UI through the API implementation and run the existing web E2E suite. Check microphone preview and download, project creation, MIDI import, run progress, warning display, revisions, exports, and persistence across a Compose restart.
3. **Implement delegate storage and the MIDI path.** Define a versioned project schema and a dedicated Sheet Happens delegate and share the repository's performance and score formats across runtimes. Start with MIDI to validate the editor and export loop before adding audio inference. Compare notation, warnings, and exports against the existing Python pipeline using the same fixtures. Add a versioned project archive with schema validation and an import preview. Test quota failures, partial imports, and retries.
4. **Implement audio inference and score parity.** Evaluate Spotify's TypeScript Basic Pitch with a bundled model. Port or reuse the logic for normalization, note events, tempo and phase, quantization, and export in small steps. Preserve run settings, source intervals for note previews, both notation modes, and MusicXML round trips. Compare note timings and false positives on the same recordings, and test responsiveness and memory on iPad. Establish acceptance thresholds from the Docker baseline before promoting the build. [Basic Pitch TypeScript](https://github.com/spotify/basic-pitch-ts)
5. **Package both targets.** Build the Docker and Freenet targets independently in CI. Keep the release and commit visible in both. Configure relative assets and verify routing on direct links and reloads under a Freenet contract path. Verify that transcription and the private library work after the Freenet bundle loads, with external network requests disabled. Document the browser storage and backup behavior before release.
6. **Add score sharing separately.** Allow explicit publication of one selected score revision, then add a single-owner contract if stable links need updates. Keep recordings, drafts, and revision history in the private library. Define limits and permissions for any published data. Use River for contract subscription patterns and Raven for the Vite SDK integration. [River](https://github.com/freenet/river) · [Raven](https://github.com/freenet/raven)

The first deliverable is the gateway prototype and its results. The first release milestone is the same capture-to-score workflow in both targets, with local backups and clear capability differences. Private cross-device sync and collaborative editing are separate design decisions.

## Freenet development and testing

- **Vite for daily development.** Run the browser target with local fixtures and use Playwright for the capture, transcription, storage, and editor flows. Run the existing Docker E2E suite independently. River's example mode follows the same pattern of developing the UI with fixture data before connecting to Freenet. [River development guide](https://github.com/freenet/river#building-from-source)
- **Single-node integration in CI.** Start `freenet local` with a dedicated API port and separate config, data, and log directories. Use `fdev -p <port> website publish` with a disposable signing key and point Playwright at the URL that node returns. Check app and model loading, routing, browser permissions, storage, and download through the gateway. This exercises the real delivery path on one node without joining the public network. Keep an actual iPad Safari check for device-specific behavior. [Freenet tutorial](https://freenet.org/build/manual/tutorial/#8-building-and-testing)
- **Multiple isolated peers for shared state.** When score sharing is implemented, stand up a private test network with separate peer and browser state. Explicitly configure its test gateway and verify peers are connected to the test network. Publish from one peer and retrieve from another. Exercise subscription updates, reconnects, and rejection of unauthorized revisions. Test the contract's merge behavior separately with reordered and repeated updates. [River development instructions](https://github.com/freenet/river/blob/main/AGENTS.md) · [Freenet local development tooling](https://github.com/freenet/freenet-agent-skills)
- **Public gateway smoke test before release.** Use synthetic inputs and a disposable build to check retrieval from a fresh device and the target gateway on desktop and iPad. This covers the actual public distribution path. Keep repeatable CI on isolated nodes. [Freenet website publishing](https://freenet.org/build/manual/publish-a-website/)

## Prototype status

The [gateway prototype](../experiments/freenet/README.md) passed WAV import, local inference, and MIDI download in desktop Chromium and WebKit through an isolated Freenet node. The same gateway denied IndexedDB in both engines and disallowed microphone access in Chromium. A follow-up probe saved a sample project record in a Freenet delegate and reloaded it after closing and reopening the tab in both engines. This validates local-node persistence for small records. Microphone capture, public gateway storage isolation, and recording storage remain open.

The production web UI now calls its project, take, run, and revision operations through `WorkspaceRuntime`. The current implementation is the existing Compose API client. The Freenet prototype remains separate while the browser runtime is implemented and its storage behavior is validated.

The Freenet prototype now supports MIDI import using the shared web MIDI parser and explicit project download/import with byte-preserving audio and MIDI. This validates portable storage in the gateway sandbox without requiring public gateway identity. The next score milestone is to turn imported MIDI into the canonical score and surface it in the shared editor. The prototype archive is separate from Docker backups.

The MIDI score milestone now uses the shared editor with a browser runtime.
Imported MIDI is converted to the canonical format and supports note edits,
in-memory revisions, and MusicXML/MIDI exports. This was verified on the
isolated gateway in Chromium and desktop WebKit.

Version 2 portable projects now include canonical note snapshots, names, and
revision dates. Both desktop engines passed a named revision round trip after
closing the tab. Version 1 archives still open. Dedicated delegate storage for
the full library, public gateway identity isolation, and musical parity with
the Python pipeline remain open.

## Main web build

`npm run build:freenet --workspace @sheethappens/web` builds the file-based
workspace from the main React entry and emits `apps/web/dist-freenet`. CI
builds both targets. The Freenet bundle includes the model, worker, notation
fonts, and their notices. The default `dist` build continues to serve the
Compose workspace and excludes the browser model and Freenet workspace chunk.
The browser pipeline and project format are shared with the isolated prototype.

On the local gateway, production Chromium and desktop WebKit passed WAV
inference and project reopening, MIDI-only project reopening, and score
rendering and MusicXML download. The trial bundle was approximately 1.17 MB
compressed. Public gateway and physical iPad checks are separate from this
local result.

The file-only beta was also published on the public network. A second peer
with fresh storage retrieved the bundle and passed the WAV transcription and
project reopening flow in Chromium and desktop WebKit. The hosted gateway
returned HTTP 503 with a capacity message during the initial checks. It and
physical iPad Safari are still release checks.

## Composition timing and audio preview

The main Freenet workspace now offers fixed tempo and a notation grid before
opening the score. It uses the MIDI tempo timeline to recover source seconds,
then snaps onsets and offsets independently as the Python composition builder
does. It reports collapsed, clipped, overlapping, and approximate durations.
The browser still shortens overlapping notes to fit one voice per staff.
Detected notes retain their source intervals so the shared editor can preview
the matching passage of imported audio. Version 3 archives retain tempo,
grid, and source references. Version 1 and 2 archives remain readable.

A synthetic MIDI with a tempo change matched the Python composition builder
on pitch, staff, onset, and duration at 120 BPM with a sixteenth-note grid and
96 BPM with a thirty-second-note grid. On an original synthetic WAV with
three pitches, browser Basic Pitch and the existing Python Basic Pitch CLI
found the same notes. Onset and offset differences were under 0.6 ms in
Chromium and desktop WebKit. Both browsers passed source preview and a
named revision round trip through the isolated gateway.

Performance mode, automatic tempo and phase estimation, first-beat placement,
and evaluation on real piano recordings remain open.

Both builds now use the same landing hero. Freenet opens its file workspace
from **New project** and can restore a portable project directly from the
landing page. Its file cards and in-app Home navigation were verified in
desktop Chromium and mobile-sized WebKit through the isolated gateway.

CI now serves the built Freenet bundle from a loopback Vite preview and runs
its browser smoke in Chromium and WebKit. It checks WAV transcription,
MusicXML export, and project restore without API traffic. The isolated-node
smoke still covers the Freenet gateway sandbox separately.
