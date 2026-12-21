"""Bootstrap a demo project against a running sheethappens API.

Usage:
    uv run python -m scripts.make_sample_project [--api http://127.0.0.1:8000]

What it does (first-run companion of docs/user-guide.md):

1. Verifies the API is reachable (`GET /healthz`) and fails with a pointed
   message when it is not — this script never boots the stack itself.
2. Looks up the sample project BY TITLE and reuses it when present
   (idempotent: running the script twice never duplicates projects/runs).
3. Creates the project, synthesises the bundled WAV fixture via
   `scripts.smoke_audio` (pure numpy, deterministic, no licence questions),
   uploads it, and submits a composition run at 120 bpm.
4. Polls the run to a terminal state and, on success, sanity-checks the
   published MusicXML artefact.

Versioning: SAMPLE_VERSION is stamped into the project title, so a future
sample update (different fixture, different settings) bumps the constant and
becomes a detectably NEW project — old sample projects keep their stamp and
remain easy to spot and delete in the library.
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import tempfile
import time

import httpx

from scripts.smoke_audio import generate, write_wav

# Bump when the bundled fixture or the submitted settings change; users can
# then tell sample generations apart in the library by title.
SAMPLE_VERSION = 1
SAMPLE_TITLE = f"Sample: piano arpeggio (sample-version {SAMPLE_VERSION})"
SAMPLE_FILENAME = "sample.wav"
DEFAULT_BPM = 120
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
_POLL_SEC = 2.0
_START_HINT = (
    "Start the stack first — see README.md 'Running the app'"
    " (docker compose up -d app worker, or the three uv/npm dev terminals)."
)


def _fail(message: str) -> None:
    print(f"sample project failed: {message}", file=sys.stderr)
    raise SystemExit(1)


def _check(client: httpx.Client, response: httpx.Response, what: str) -> httpx.Response:
    if response.status_code >= 400:
        _fail(f"{what} -> HTTP {response.status_code}: {response.text[:300]}")
    return response


def _find_project(client: httpx.Client, base: str) -> dict | None:
    projects = _check(client, client.get(f"{base}/api/v1/projects"), "list projects").json()
    for project in projects:
        if project.get("title") == SAMPLE_TITLE:
            return project
    return None


def _latest_run(client: httpx.Client, base: str, pid: str) -> dict | None:
    runs = _check(client, client.get(f"{base}/api/v1/projects/{pid}/runs"), "list runs").json()
    return runs[0] if runs else None


def _submit(client: httpx.Client, base: str, pid: str, wav: pathlib.Path) -> str:
    with wav.open("rb") as handle:
        asset = _check(
            client,
            client.post(
                f"{base}/api/v1/projects/{pid}/assets",
                headers={"X-Filename": SAMPLE_FILENAME},
                content=handle.read(),
            ),
            "asset upload",
        ).json()
    run = _check(
        client,
        client.post(
            f"{base}/api/v1/projects/{pid}/runs",
            json={"bpm": DEFAULT_BPM},
        ),
        "run creation",
    ).json()
    print(f"uploaded asset {asset['id']}; run {run['id']} queued (bpm {DEFAULT_BPM})")
    return run["id"]


def _wait(client: httpx.Client, base: str, run_id: str, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    while True:
        run = _check(client, client.get(f"{base}/api/v1/runs/{run_id}"), "run status").json()
        status = run["status"]
        if status in _TERMINAL:
            return status
        if time.monotonic() >= deadline:
            _fail(f"run {run_id} did not finish within {timeout:.0f}s (status {status})")
        print(f"  run {run_id}: {status} / {run['stage']}")
        time.sleep(_POLL_SEC)


def main() -> None:
    parser = argparse.ArgumentParser(prog="scripts.make_sample_project")
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="base URL of the API")
    parser.add_argument(
        "--timeout", type=float, default=300.0,
        help="seconds to wait for the run (real engine inference on ~3 s audio)",
    )
    args = parser.parse_args()
    base = args.api.rstrip("/")

    client = httpx.Client(timeout=30.0)
    with client:
        try:
            health = client.get(f"{base}/healthz")
        except httpx.HTTPError as exc:
            _fail(f"{base} is not reachable ({exc.__class__.__name__}). {_START_HINT}")
        if health.status_code != 200:
            _fail(
                f"{base} is not a reachable sheethappens API (healthz -> "
                f"HTTP {health.status_code}). {_START_HINT}"
            )

        project = _find_project(client, base)
        if project is None:
            project = _check(
                client,
                client.post(f"{base}/api/v1/projects", json={"title": SAMPLE_TITLE}),
                "project creation",
            ).json()
            print(f"created project {project['id']}: {SAMPLE_TITLE}")
        else:
            print(f"reusing existing project {project['id']}: {SAMPLE_TITLE}")

        pid: str = project["id"]
        run = _latest_run(client, base, pid)
        if run is None:
            with tempfile.TemporaryDirectory(prefix="sheetright-sample-") as tmp:
                wav = pathlib.Path(tmp) / SAMPLE_FILENAME
                write_wav(wav, generate())
                run_id = _submit(client, base, pid, wav)
            status = _wait(client, base, run_id, args.timeout)
        else:
            run_id = run["id"]
            print(f"project already has run {run_id} (status {run['status']}) — joining it")
            status = (
                _wait(client, base, run_id, args.timeout)
                if run["status"] not in _TERMINAL
                else run["status"]
            )

        if status != "succeeded":
            _fail(f"run {run_id} ended as {status}; delete the project in the UI and re-run to retry")
        musicxml = client.get(f"{base}/api/v1/runs/{run_id}/artefacts/musicxml").text
        if "<score-partwise" not in musicxml:
            _fail(f"run {run_id} succeeded but its MusicXML artefact is malformed")
        print(f"SAMPLE OK — project {pid}, run {run_id} (title: {SAMPLE_TITLE})")
        print("Open the app, click the sample project, then open the score to start editing.")


if __name__ == "__main__":
    main()
