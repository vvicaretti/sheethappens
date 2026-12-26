<div align="center">
  <img src="apps/web/public/brand/logo.svg#gh-light-mode-only" alt="sheethappens" width="285">
  <img src="apps/web/public/brand/logo-dark.svg#gh-dark-mode-only" alt="sheethappens" width="285">

  ### You play. We write.

  Turn a piano performance into editable sheet music on your own computer.

  [Website](https://vvicaretti.github.io/sheethappens/) · [Get started](#get-started) · [Freenet beta](#freenet-beta) · [User guide](https://vvicaretti.github.io/sheethappens/user-guide.html) · [Backup and restore](docs/backup-restore.md) · [Credits](#powered-by)

  <img src="docs/screenshots/landing-light.png#gh-light-mode-only" alt="Landing page in the light theme" width="920">
  <img src="docs/screenshots/landing-dark.png#gh-dark-mode-only" alt="Landing page in the dark theme" width="920">

  *Desktop landing page · light and dark themes*
</div>

## Get started

Sheet Happens shares a landing page and score editor across two variants.

| | Docker Compose | Freenet beta |
| --- | --- | --- |
| Run it | Local web app with a Python worker | Web app delivered by a Freenet node or gateway, with transcription in your browser |
| Inputs | Audio and MIDI files, microphone, and a compatible MIDI keyboard | Audio files up to 30 seconds and 16 MB, plus MIDI files |
| Save projects | Automatic library in SQLite and a Docker volume | Download and reopen portable project files |
| Export | MusicXML, MIDI, and optional PDF through MuseScore | MusicXML and MIDI |

### Docker Compose

From a checkout with Docker Compose installed, run

```sh
docker compose up -d --build app worker
```

Open [localhost:8000](http://localhost:8000), create a project, then choose an audio or MIDI file, record through a microphone, or connect a MIDI keyboard in a browser that supports Web MIDI. MIDI already contains the notes and timing, so you can go straight to reviewing the score.

Listen back, correct the notes and export MusicXML or MIDI. PDF export is available when the API can run MuseScore. The default Docker image does not include it.

The API and worker share a Docker volume named `app-data`. Run `docker compose down` to stop them and keep your projects. Adding `-v` removes the volume.

Audio stays on your computer. Setup and the first audio transcription may need network access to install the model and its Python environment. The default limits are 200 MB and 15 minutes per recording.

## Freenet beta

[Open the hosted beta](https://web.freenet.org/v1/contract/web/2zgPLVsc9hWo7QMem5m5b8g6DA78fQ3H7bdspFhXoBhU/) or
[open it through your own Freenet node](http://127.0.0.1:7509/v1/contract/web/2zgPLVsc9hWo7QMem5m5b8g6DA78fQ3H7bdspFhXoBhU/)
if it is running on the default port. The hosted gateway can be busy.
[Install Freenet](https://freenet.org/quickstart/) to use a node on your own computer.

Freenet delivers a bundle containing the UI, browser worker, and Basic Pitch model.
Your browser transcribes the audio on your device. Choose an audio or MIDI file,
adjust tempo and the notation grid, then open the score to make corrections.
The beta uses fixed-tempo 4/4 notation. Live microphone and MIDI keyboard capture
are available in the Docker variant.

Click **Download project** before closing the tab. The project file contains the
original media, score settings, and saved revisions. Use **Open project** to
continue where you left off. Edits autosave within the session, and downloading
the project keeps them between sessions. A Freenet project file is a different
format from a [Docker backup](docs/backup-restore.md).

### Publish your own Freenet deployment

Install Node.js 22 and [Freenet with `fdev`](https://freenet.org/quickstart/).
Start a Freenet node connected to the public network. From the repository root,
build the browser bundle and publish it:

```sh
npm ci
npm run build:freenet --workspace @sheethappens/web
fdev website init sheet-happens
fdev website publish apps/web/dist-freenet --key sheet-happens
```

Use the link printed by `fdev` to open the app through your node. If the node uses
a custom port, pass it before the subcommand, for example
`fdev -p 17512 website publish apps/web/dist-freenet --key sheet-happens`.
A node started with `freenet local` is suitable for testing the bundle on one
machine. Use a network-connected node for a public deployment.

To update an existing deployment, rebuild the bundle and use the original key
name with `update`. This preserves the app's public address.

```sh
npm run build:freenet --workspace @sheethappens/web
fdev website update apps/web/dist-freenet --key sheet-happens
```

Keep a private backup of the signing key file printed by `fdev website init`.
See [Freenet's publishing guide](https://freenet.org/build/manual/publish-a-website/)
and the [implementation plan](docs/freenet-plan.md) for deployment details and the rollout status.

## Powered by

| Component | Role | Licence |
| --- | --- | --- |
| [Basic Pitch](https://github.com/spotify/basic-pitch) | Detects notes in audio | Apache-2.0 |
| [FFmpeg](https://ffmpeg.org/legal.html) | Reads and converts recordings | LGPL or GPL, depending on build |
| [Mido](https://github.com/mido/mido) and [NumPy](https://numpy.org/) | MIDI events and numerical processing | MIT and BSD-3-Clause respectively |
| [FastAPI](https://fastapi.tiangolo.com/), [Pydantic](https://docs.pydantic.dev/) and [Uvicorn](https://www.uvicorn.org/) | Local API and validation | MIT, MIT and BSD-3-Clause |
| [SQLite](https://sqlite.org/) | Projects, runs and revisions | Public domain |
| [React](https://react.dev/) and [React Router](https://reactrouter.com/) | Browser interface | MIT |
| [vexml](https://github.com/stringsync/vexml), [mdom](https://github.com/stringsync/mdom) and [VexFlow](https://github.com/vexflow/vexflow) | Score rendering and editing | MIT, with MPL-2.0 portions in mdom |
| [Bravura](https://github.com/steinbergmedia/bravura) and [FluidR3](https://github.com/gleitz/midi-js-soundfonts) | Notation fonts and piano playback | [Font and sample notices](docs/licensing/README.md) |
| [MuseScore](https://musescore.org/) | Optional PDF conversion through an external CLI | GPL, version depends on installation |

## Development

Install Node.js 22, uv and FFmpeg. Run `uv sync --python 3.12` and `npm ci`, then start each process in a separate terminal from the repository root.

```sh
uv run uvicorn services.api.app:create_app --factory --host 127.0.0.1 --port 8000
uv run python -m services.worker.main --health-port 8100
npm run web:dev
```

Open [localhost:53012](http://localhost:53012). The API and worker must share the same data directory. Existing installations can keep using `SHEETRIGHT_DATA_DIR` and the other `SHEETRIGHT_*` environment variables.

## Licence

Original code is available under [0BSD](LICENSE). Third-party software, fonts, model files and samples retain their own licences. See the [third-party notices](docs/licensing/README.md) and run `uv run python -m scripts.licence_report` for the dependency inventory.
