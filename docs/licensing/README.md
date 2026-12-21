# Third-party software and assets

The project licence applies to original code. The following components retain their own terms.

## Register

| Artefact | Kind | Source | SHA-256 or lock | License | Distribution | Production |
|---|---|---|---|---|---|---|
| basic-pitch icassp-2022 (nmp.tflite) | model | [Spotify Basic Pitch 0.4.0](https://github.com/spotify/basic-pitch) | 3db297d54af8e01c6e5618245c956b1d71b6a2b978cb2dedb527173186552676 | [Apache-2.0](texts/basic-pitch-Apache-2.0.txt) | installed separately | default |
| Bravura.woff2 | notation font | [Steinberg](https://github.com/steinbergmedia/bravura) | 5c25278c208ca455dc7c3c0c95d833e134aca6d740a023767af50d0dfa06ef82 | [OFL-1.1](texts/Bravura-OFL.txt) | bundled | yes |
| BravuraCommon.woff2 | notation font | Steinberg | 80820e73f1b56169405e3aa8b71d6cc21610d9d73fa806d6a53fbcd21205cf14 | [OFL-1.1](texts/Bravura-OFL.txt) | bundled | yes |
| FluidR3_GM-acoustic_grand_piano-mp3.js | Frank Wen piano samples | [MIDI.js soundfonts](https://github.com/gleitz/midi-js-soundfonts/tree/044fab8e1456bfafc5776e86dfd6bb8697149aef) | 00eebe0214c12ff8f32c47c2f7ac92ef352800e868ab0f883b80854486ac4ca6 | [Fluid R3 MIT](texts/FluidR3-MIT.txt), [MIDI.js MIT](texts/midi-js-soundfonts-MIT.txt), see attribution below | bundled | yes |
| musescore3 | PDF converter | Debian | deploy/exporter.Dockerfile | GPL-2.0-or-later | separate CLI | optional |
| Leland | MuseScore font | MuseScore | system package | OFL-1.1 | external | optional |

## Distribution notes

- The unmodified piano sample bank is credited to Frank Wen and gleitz/midi-js-soundfonts.
  The sample repository also identifies FluidR3_GM as [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).
  Retain both the attribution and the included notices.
- The web build generates dependencies.md. Keep it with the bundle and include the
  [mdom source](https://github.com/stringsync/mdom) corresponding to the installed version
  or a working source offer for its [MPL-2.0](https://www.mozilla.org/MPL/2.0/) portions.
- The Basic Pitch environment includes soxr (LGPL-2.1-or-later), certifi (MPL-2.0) and
  tqdm (MPL-2.0 AND MIT). Preserve applicable notices and source availability when
  redistributing these packages. The lockfile describes packages installed on demand.
- FFmpeg and MuseScore are invoked as separate programs. Check the actual binary builds
  and corresponding source requirements before redistributing any container images.

## Dependency checks

Run "uv run python -m scripts.licence_report" after installing the development environment.
It checks root Python and npm metadata and required asset entries. The separate Python 3.10
environment is checked against the [reviewed version inventory](basic-pitch.json).
The inventory records PyPI metadata and upstream terms for Basic Pitch. BSD labels
without a clause count reflect generic declarations. Check bundled files in each wheel
before redistributing binaries. The report does not certify external binaries.

### Machine-gate exceptions

- sax uses BlueOak-1.0.0.
- pako uses MIT AND Zlib.
- numpy includes Zlib-licensed code.
- caniuse-lite uses CC-BY-4.0 for browser compatibility data.
