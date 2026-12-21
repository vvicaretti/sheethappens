"""Runs API + SSE: create/inspect runs, stage events stream,
artefact content."""

import json
import subprocess

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config
from services.api.db import connect, migrate

requires_ffmpeg = pytest.mark.skipif(
    subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0,
    reason="ffmpeg not installed",
)


class FakeEngine:
    name = "fake-engine"
    version = "0.0-test"

    def capabilities(self):
        return {"devices": ["cpu"], "version": self.version}

    def transcribe(self, wav_path, settings):
        from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote

        return PerformanceDocument(
            asset=Asset(asset_id="as_x", checksum_sha256="ab" * 32, duration_sec=2.0,
                        channels=1, sample_rate=44100),
            tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=120),
            notes=[
                PerformanceNote(id=f"pn_{i:010d}", pitch=p, onset_sec=i * 0.5,
                                offset_sec=i * 0.5 + 0.4, velocity=90, confidence=0.9)
                for i, p in enumerate((64, 67, 55))
            ],
        )


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


async def seed_real_wav(cfg, pid):
    import struct

    from services.api.db import connect, migrate
    from services.api.storage import store_bytes

    frames = 22050
    fmt = struct.pack("<HHIIHH", 1, 1, 44100, 44100 * 2, 2, 16)
    data = b"\x00" * (frames * 2)
    wav = (b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(data)) + b"WAVE"
           + b"fmt " + struct.pack("<I", len(fmt)) + fmt
           + b"data" + struct.pack("<I", len(data)) + data)
    rel = store_bytes(cfg, f"projects/{pid}/assets/a_seed/original.wav", wav)
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_seed', ?, 'original', ?, 'ab' * 32)",
            (pid, rel),
        )
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, engine_name,"
            " engine_version, settings_json)"
            " VALUES ('r_seed', ?, 'a_seed', 'queued', 'fake-engine', '0.0-test',"
            " '{\"bpm\": 120}')",
            (pid,),
        )
    return "r_seed"


@requires_ffmpeg
async def test_create_and_get_run(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    # a run needs an uploaded asset (pipeline input)
    await client.post(
        f"/api/v1/projects/{pid}/assets", content=b"x", headers={"X-Filename": "a.wav"}
    )
    response = await client.post(f"/api/v1/projects/{pid}/runs", json={"bpm": 120})
    assert response.status_code == 201
    body = response.json()
    assert body["id"].startswith("r_") and body["status"] == "queued"
    got = await client.get(f"/api/v1/runs/{body['id']}")
    assert got.json()["status"] == "queued"


@requires_ffmpeg
async def test_run_without_explicit_bpm_uses_default_and_succeeds(cfg):
    """POST /projects/{pid}/runs without bpm stores
    "bpm": null in settings_json; the composition run must still succeed
    end-to-end on _DEFAULT_BPM (the web UI's 120 prefill masked this)."""
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]

    import struct

    frames = 22050
    fmt = struct.pack("<HHIIHH", 1, 1, 44100, 44100 * 2, 2, 16)
    data = b"\x00" * (frames * 2)
    wav = (b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(data)) + b"WAVE"
           + b"fmt " + struct.pack("<I", len(fmt)) + fmt
           + b"data" + struct.pack("<I", len(data)) + data)
    await _upload(client, pid, "take.wav", content=wav)

    created = await client.post(f"/api/v1/projects/{pid}/runs", json={})
    assert created.status_code == 201
    run_id = created.json()["id"]
    got = (await client.get(f"/api/v1/runs/{run_id}")).json()
    assert got["settings"] == {
        "mode": "composition", "bpm": None, "gridSubdivision": None, "firstBeat": None,
    }

    class CapturingEngine(FakeEngine):
        seen_bpm: float | None = None

        def transcribe(self, wav_path, settings):
            self.seen_bpm = settings.bpm
            return super().transcribe(wav_path, settings)

    engine = CapturingEngine()
    app.state.engine = engine
    from services.pipeline.worker import Worker

    worker = Worker(cfg, engine=engine, owner="test", lease_seconds=60)
    assert worker.claim() == run_id
    worker.execute()

    finished = (await client.get(f"/api/v1/runs/{run_id}")).json()
    assert finished["status"] == "succeeded", finished
    assert engine.seen_bpm == 120
    # the published performance document carries the default tempo
    perf = await client.get(f"/api/v1/runs/{run_id}/artefacts/performance")
    assert perf.status_code == 200
    assert perf.json()["tempoHint"]["bpm"] == 120


async def test_run_unknown_404(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    response = await client.get("/api/v1/runs/r_nope")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


@requires_ffmpeg
async def test_sse_streams_stage_events_until_succeeded(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    # real wav + engine wiring for an inline worker pass
    run_id = await seed_real_wav(cfg, pid)

    app.state.engine = FakeEngine()
    from services.pipeline.worker import Worker

    worker = Worker(cfg, engine=app.state.engine, owner="test", lease_seconds=60)
    assert worker.claim() == run_id
    worker.execute()

    events = []
    async with client.stream("GET", f"/api/v1/runs/{run_id}/events") as stream:
        async for line in stream.aiter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
            if any(e.get("event") == "succeeded" for e in events):
                break
    stages = [e["stage"] for e in events if "stage" in e]
    assert stages == ["probe", "normalise", "detect", "build_score", "publish"]
    assert any(e.get("event") == "succeeded" for e in events)


@requires_ffmpeg
async def test_artefact_content_endpoint(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    run_id = await seed_real_wav(cfg, pid)
    app.state.engine = FakeEngine()
    from services.pipeline.worker import Worker

    worker = Worker(cfg, engine=app.state.engine, owner="test", lease_seconds=60)
    worker.claim()
    worker.execute()

    for kind in ("performance", "score", "musicxml", "midi", "manifest"):
        response = await client.get(f"/api/v1/runs/{run_id}/artefacts/{kind}")
        assert response.status_code == 200, kind
        assert response.headers.get("x-checksum-sha256")
    unknown = await client.get(f"/api/v1/runs/{run_id}/artefacts/tempo_map")
    assert unknown.status_code == 404


@requires_ffmpeg
async def test_artefact_broken_path_or_missing_file_is_404(cfg):
    """A DB rel_path that fails traversal resolution or points at a deleted
    file must 404 like the assets content route, not raise a bare 500."""
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    run_id = await seed_real_wav(cfg, pid)
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES ('art_trav', ?, 'score', '../../escape.json', 'ab' * 32)",
            (run_id,),
        )
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES ('art_gone', ?, 'midi', 'projects/nowhere/gone.mid', 'ab' * 32)",
            (run_id,),
        )
    traversal = await client.get(f"/api/v1/runs/{run_id}/artefacts/score")
    assert traversal.status_code == 404
    assert traversal.json()["code"] == "NOT_FOUND"
    missing = await client.get(f"/api/v1/runs/{run_id}/artefacts/midi")
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"


@requires_ffmpeg
async def test_duplicate_create_returns_existing_run_without_double_queue(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    await client.post(
        f"/api/v1/projects/{pid}/assets", content=b"x", headers={"X-Filename": "a.wav"}
    )
    body = {"mode": "composition", "bpm": 120, "gridSubdivision": 2}
    first = await client.post(f"/api/v1/projects/{pid}/runs", json=body)
    assert first.status_code == 201

    # identical settings replay the stored run (200) instead of erroring/queueing
    second = await client.post(f"/api/v1/projects/{pid}/runs", json=body)
    assert second.status_code == 200
    assert second.json() == first.json()

    # different settings are a genuinely new run (201)
    third = await client.post(f"/api/v1/projects/{pid}/runs", json={**body, "bpm": 132})
    assert third.status_code == 201
    assert third.json()["id"] != first.json()["id"]

    # id deterministic tiebreak: two runs with identical created_at list newest-id first
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "UPDATE runs SET created_at = '2026-01-01T00:00:00.000Z'"
            " WHERE id IN (?, ?)",
            (first.json()["id"], third.json()["id"]),
        )
    listed = await client.get(f"/api/v1/projects/{pid}/runs")
    ids = [r["id"] for r in listed.json() if r["id"] in (first.json()["id"], third.json()["id"])]
    assert ids == sorted(ids, reverse=True)

    # exactly the two created runs are queued; a worker claims each once, then none
    from services.pipeline.worker import Worker

    app.state.engine = FakeEngine()
    worker = Worker(cfg, engine=app.state.engine, owner="test", lease_seconds=60)
    claimed = {worker.claim(), worker.claim()}
    assert worker.claim() is None
    assert claimed == {first.json()["id"], third.json()["id"]}

    # terminal runs replay too: a duplicate POST after success returns the same
    # run (200) and still queues nothing new
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("UPDATE runs SET status = 'succeeded' WHERE id = ?", (first.json()["id"],))
    replay = await client.post(f"/api/v1/projects/{pid}/runs", json=body)
    assert replay.status_code == 200
    assert replay.json() == {**first.json(), "status": "succeeded"}
    with connect(cfg) as conn:
        migrate(conn)
        count = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE project_id = ?", (pid,)
        ).fetchone()[0]
    assert count == 2


async def test_run_out_exposes_settings_and_project_runs_list(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    run_id = await seed_real_wav(cfg, pid)

    got = await client.get(f"/api/v1/runs/{run_id}")
    assert got.status_code == 200
    assert got.json()["settings"] == {"bpm": 120}

    # newest first
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, engine_name,"
            " engine_version, settings_json, created_at)"
            " VALUES ('r_newer', ?, 'a_seed', 'queued', 'fake-engine', '0.0-test',"
            " '{}', '2099-01-01T00:00:00.000Z')",
            (pid,),
        )
    listed = await client.get(f"/api/v1/projects/{pid}/runs")
    assert listed.status_code == 200
    runs = listed.json()
    assert [r["id"] for r in runs] == ["r_newer", run_id]
    assert all("settings" in r for r in runs)

    unknown = await client.get("/api/v1/projects/p_does_not_exist/runs")
    assert unknown.status_code == 404
    assert unknown.json() == {"code": "NOT_FOUND", "message": "project not found"}


# --- MIDI paired-take bindings -----------------------------------


async def _upload(client, pid: str, filename: str, content: bytes = b"x") -> dict:
    response = await client.post(
        f"/api/v1/projects/{pid}/assets", content=content, headers={"X-Filename": filename}
    )
    assert response.status_code == 201
    return response.json()


@requires_ffmpeg
async def test_performance_run_binds_midi_note_source_and_pairs_audio(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    audio = await _upload(client, pid, "take.wav")
    midi = await _upload(client, pid, "take.mid")

    created = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert created.status_code == 201
    got = (await client.get(f"/api/v1/runs/{created.json()['id']}")).json()
    assert got["midiAssetId"] == midi["id"]  # note source
    assert got["assetId"] == audio["id"]  # paired audio for playback


@requires_ffmpeg
async def test_performance_run_midi_only_has_no_paired_audio(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    midi = await _upload(client, pid, "take.mid")

    created = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert created.status_code == 201
    got = (await client.get(f"/api/v1/runs/{created.json()['id']}")).json()
    assert got["midiAssetId"] == midi["id"]
    assert got["assetId"] is None


@requires_ffmpeg
async def test_performance_run_without_midi_is_409(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    await _upload(client, pid, "take.wav")
    response = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert response.status_code == 409
    assert response.json() == {
        "code": "VALIDATION_FAILED",
        "message": "project has no uploaded MIDI asset",
    }


@requires_ffmpeg
async def test_composition_run_ignores_midi_and_keeps_original_binding(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    await _upload(client, pid, "take.mid")
    audio = await _upload(client, pid, "take.wav")

    created = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "composition"})
    assert created.status_code == 201
    got = (await client.get(f"/api/v1/runs/{created.json()['id']}")).json()
    assert got["assetId"] == audio["id"]
    assert got["midiAssetId"] is None


@requires_ffmpeg
async def test_performance_idempotency_covers_both_assets(cfg):
    """A duplicate POST replays the stored run; a NEW midi or audio upload
    changes the latest binding and creates a genuinely new run."""
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    await _upload(client, pid, "take1.wav")
    midi1 = await _upload(client, pid, "take1.mid")

    first = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert first.status_code == 201
    replay = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert replay.status_code == 200
    assert replay.json() == first.json()

    # new paired audio asset → new run, same MIDI source
    audio2 = await _upload(client, pid, "take2.wav")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "UPDATE media_assets SET created_at = '2099-01-01T00:00:00.000Z' WHERE id = ?",
            (audio2["id"],),
        )
    second = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]
    got = (await client.get(f"/api/v1/runs/{second.json()['id']}")).json()
    assert got["assetId"] == audio2["id"]
    assert got["midiAssetId"] == midi1["id"]

    # new MIDI asset → new note source
    midi2 = await _upload(client, pid, "take2.mid")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "UPDATE media_assets SET created_at = '2099-01-02T00:00:00.000Z' WHERE id = ?",
            (midi2["id"],),
        )
    third = await client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "performance"})
    assert third.status_code == 201
    got = (await client.get(f"/api/v1/runs/{third.json()['id']}")).json()
    assert got["midiAssetId"] == midi2["id"]
    assert got["assetId"] == audio2["id"]


async def test_first_beat_setting_stored_and_idempotency_relevant(cfg):
    """firstBeat persists in the run's settings and is
    part of the idempotency key: the same take at a different firstBeat is a
    genuinely new run."""
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    await _upload(client, pid, "take.mid")

    first = await client.post(
        f"/api/v1/projects/{pid}/runs", json={"mode": "performance", "firstBeat": 0.5}
    )
    assert first.status_code == 201
    got = (await client.get(f"/api/v1/runs/{first.json()['id']}")).json()
    assert got["settings"]["firstBeat"] == 0.5

    replay = await client.post(
        f"/api/v1/projects/{pid}/runs", json={"mode": "performance", "firstBeat": 0.5}
    )
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]

    # different override → different idempotency key → new run
    second = await client.post(
        f"/api/v1/projects/{pid}/runs", json={"mode": "performance", "firstBeat": 1.0}
    )
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]


async def test_first_beat_validation_rejects_out_of_range(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    pid = (await client.post("/api/v1/projects", json={})).json()["id"]
    await _upload(client, pid, "take.mid")
    for bad in (-0.5, 3601):
        created = await client.post(
            f"/api/v1/projects/{pid}/runs", json={"mode": "performance", "firstBeat": bad}
        )
        assert created.status_code == 422
