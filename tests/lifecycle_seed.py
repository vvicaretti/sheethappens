"""Shared full-lifecycle seeding for deletion and backup/restore tests.

Drives the REAL API + durable worker with the documented FakeEngine double
(services.api.testing) so every write surface is exercised: upload → probe →
normalise → detect → build_score → publish for an audio/composition run, plus
a MIDI-sourced performance run with paired audio (midi_import → … → publish),
plus a lazily-seeded original revision and a server-applied edit revision
(score_revisions with the self-referencing parent FK). That is the full set
of DB rows and on-disk files a project can own, which is exactly the state
deletion and backup must cover completely.
"""

from __future__ import annotations

import io
import json
import struct

import mido
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config
from services.api.db import connect, migrate
from services.api.testing import FakeEngine
from services.pipeline.worker import Worker

_PROJECT_TABLES = ("projects", "media_assets", "runs", "artefacts", "run_events", "score_revisions")


def wav_bytes() -> bytes:
    """Minimal valid PCM WAV (1 s of silence, 22.05 kHz mono) for the probe +
    normalise stages (same shape as the fixtures in tests/test_runs_api.py)."""
    frames = 22050
    fmt = struct.pack("<HHIIHH", 1, 1, 44100, 44100 * 2, 2, 16)
    data = b"\x00" * (frames * 2)
    return (b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(data)) + b"WAVE"
            + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", len(data)) + data)


def midi_bytes() -> bytes:
    """Small deterministic MIDI take (one note) for the midi-sourced run."""
    mid = mido.MidiFile(type=1, ticks_per_beat=960)
    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
    mid.tracks.append(meta)
    notes = mido.MidiTrack()
    for delta, msg in (
        (0, mido.Message("note_on", note=60, velocity=90)),
        (960, mido.Message("note_off", note=60, velocity=0)),
    ):
        notes.append(msg.copy(time=delta))
    mid.tracks.append(notes)
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


async def seed_full_lifecycle(cfg: Config) -> dict:
    """Populate a data dir through the real API + worker; returns a summary
    with the project id, both run ids, and every data-dir file created."""
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    try:
        return await _seed(cfg, client)
    finally:
        await client.aclose()


async def _seed(cfg: Config, client: AsyncClient) -> dict:
    pid = (await client.post("/api/v1/projects", json={"title": "hardening"})).json()["id"]

    r = await client.post(
        f"/api/v1/projects/{pid}/assets", content=wav_bytes(),
        headers={"X-Filename": "take.wav"},
    )
    assert r.status_code == 201, r.text

    r = await client.post(f"/api/v1/projects/{pid}/assets", content=midi_bytes(),
                          headers={"X-Filename": "take.mid"})
    assert r.status_code == 201, r.text

    r = await client.post(f"/api/v1/projects/{pid}/runs", json={"bpm": 120})
    assert r.status_code == 201, r.text
    audio_run = r.json()["id"]
    r = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert r.status_code == 201, r.text
    midi_run = r.json()["id"]

    worker = Worker(cfg, engine=FakeEngine(), owner="seed", lease_seconds=600)
    for _ in range(20):
        if worker.claim() is None:
            break
        worker.execute()

    # seed the 'original' revision lazily, then apply one edit revision so the
    # deletion must also clear score_revisions (incl. the parent-referencing child)
    revisions = (await client.get(f"/api/v1/runs/{audio_run}/revisions")).json()
    assert len(revisions) == 1 and revisions[0]["kind"] == "original"
    parent = revisions[0]
    with connect(cfg) as conn:
        migrate(conn)
        rel = conn.execute(
            "SELECT rel_path FROM artefacts WHERE run_id = ? AND kind = 'score'",
            (audio_run,),
        ).fetchone()["rel_path"]
    note_id = json.loads((cfg.data_dir / rel).read_text())["notes"][0]["id"]
    r = await client.post(
        f"/api/v1/runs/{audio_run}/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": note_id, "pitch": 66}],
        },
    )
    assert r.status_code == 201, r.text

    files = sorted(
        str(p.relative_to(cfg.data_dir))
        for p in cfg.data_dir.rglob("*") if p.is_file()
    )
    return {"projectId": pid, "audioRun": audio_run, "midiRun": midi_run, "files": files}


def project_db_state(cfg: Config, project_id: str) -> dict[str, list[dict]]:
    """Every project-scoped DB row, per table (zero-leak assertions)."""
    with connect(cfg) as conn:
        migrate(conn)
        state: dict[str, list[dict]] = {}
        for table in _PROJECT_TABLES:
            if table == "projects":
                rows = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,))
            elif table == "media_assets":
                rows = conn.execute(
                    "SELECT * FROM media_assets WHERE project_id = ?", (project_id,)
                )
            elif table == "runs":
                rows = conn.execute(
                    "SELECT * FROM runs WHERE project_id = ?", (project_id,)
                )
            else:  # artefacts / run_events / score_revisions hang off runs
                rows = conn.execute(
                    f"SELECT t.* FROM {table} t JOIN runs r ON r.id = t.run_id"
                    " WHERE r.project_id = ?",
                    (project_id,),
                )
            state[table] = [dict(row) for row in rows]
    return state


def all_db_state(cfg: Config) -> dict[str, list[dict]]:
    """Every row of every project table (backup round-trip assertions)."""
    with connect(cfg) as conn:
        migrate(conn)
        return {
            table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
            for table in _PROJECT_TABLES
        }


def data_dir_files(cfg: Config) -> list[str]:
    return sorted(
        str(p.relative_to(cfg.data_dir))
        for p in cfg.data_dir.rglob("*")
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))
    )
