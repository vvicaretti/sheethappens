"""Durable worker: claim/lease/heartbeat/recovery."""

import subprocess
import time

import pytest

from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from services.api.config import Config
from services.api.db import connect, migrate
from services.pipeline.worker import Worker

requires_ffmpeg = pytest.mark.skipif(
    subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0,
    reason="ffmpeg not installed",
)


class FakeEngine:
    name = "fake-engine"
    version = "0.0-test"

    def __init__(self, fail_at: str | None = None):
        self.calls = 0
        self.fail_at = fail_at

    def capabilities(self):
        return {"devices": ["cpu"], "version": self.version}

    def transcribe(self, wav_path, settings):
        self.calls += 1
        if self.fail_at == "detect":
            raise RuntimeError("engine boom")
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


def seed_run(cfg, status="queued", stage="queued"):
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("INSERT OR IGNORE INTO projects (id, title) VALUES ('p_1', 'T')")
        original = cfg.data_dir / "projects/p_1/assets/a_1/original.wav"
        original.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
             "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav", str(original)],
            capture_output=True, check=True,
        )
        conn.execute(
            "INSERT OR IGNORE INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_1', 'p_1', 'original', 'projects/p_1/assets/a_1/original.wav', 'ab' * 32)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO runs (id, project_id, asset_id, status, stage,"
            " engine_name, engine_version, settings_json)"
            " VALUES ('r_1', 'p_1', 'a_1', ?, ?, 'fake-engine', '0.0-test', '{\"bpm\": 120}')",
            (status, stage),
        )


def run_row(cfg, run_id="r_1"):
    with connect(cfg) as conn:
        migrate(conn)
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row)


@requires_ffmpeg
def test_claim_is_single_winner(cfg):
    seed_run(cfg)
    w1 = Worker(cfg, engine=FakeEngine(), owner="w1")
    w2 = Worker(cfg, engine=FakeEngine(), owner="w2")
    claimed1 = w1.claim()
    claimed2 = w2.claim()
    assert claimed1 == "r_1" and claimed2 is None


@requires_ffmpeg
def test_full_run_succeeds_and_publishes(cfg):
    seed_run(cfg)
    worker = Worker(cfg, engine=FakeEngine(), owner="w1")
    assert worker.claim() == "r_1"
    worker.execute()
    row = run_row(cfg)
    assert row["status"] == "succeeded"
    assert row["stage"] == "publish"


@requires_ffmpeg
def test_heartbeat_extends_lease(cfg):
    seed_run(cfg)
    clock = {"now": 1000.0}
    worker = Worker(cfg, engine=FakeEngine(), owner="w1", clock=lambda: clock["now"], lease_seconds=60)
    worker.claim()
    with connect(cfg) as conn:
        before = conn.execute("SELECT lease_expires_at FROM runs WHERE id='r_1'").fetchone()[0]
    clock["now"] += 30
    worker.heartbeat()
    with connect(cfg) as conn:
        after = conn.execute("SELECT lease_expires_at FROM runs WHERE id='r_1'").fetchone()[0]
    assert after > before


@requires_ffmpeg
def test_expired_lease_is_recovered_then_retried(cfg):
    seed_run(cfg)
    clock = {"now": 1000.0}
    engine = FakeEngine()
    worker = Worker(cfg, engine=engine, owner="w1", clock=lambda: clock["now"], lease_seconds=60)
    worker.claim()
    clock["now"] += 120  # lease expired while "running"
    recovered = worker.recover()
    assert recovered == ["r_1"]
    row = run_row(cfg)
    assert row["status"] == "queued"
    assert row["attempts"] == 1  # counted for retry policy
    # a fresh claim + execute completes the pipeline from the recorded stage
    worker2 = Worker(cfg, engine=engine, owner="w2", clock=lambda: clock["now"], lease_seconds=60)
    assert worker2.claim() == "r_1"
    worker2.execute()
    assert engine.calls == 1  # detection NOT re-run (checkpointed at normalise)
    assert run_row(cfg)["status"] == "succeeded"


@requires_ffmpeg
def test_attempts_cap_fails_run(cfg):
    seed_run(cfg, status="queued", stage="normalise")  # detect fails below
    clock = {"now": 1000.0}
    engine = FakeEngine(fail_at="detect")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("UPDATE runs SET attempts = 2 WHERE id='r_1'")
    worker = Worker(cfg, engine=engine, owner="w1", clock=lambda: clock["now"], lease_seconds=60)
    worker.claim()
    worker.execute()
    row = run_row(cfg)
    assert row["status"] == "failed"
    assert row["error_code"] == "ENGINE_UNAVAILABLE"
    # the cap path must emit the terminal event too, or SSE clients hang forever
    with connect(cfg) as conn:
        migrate(conn)
        events = [r["event"] for r in conn.execute(
            "SELECT event FROM run_events WHERE run_id = 'r_1'"
        ).fetchall()]
    assert "failed" in events


@requires_ffmpeg
def test_worker_main_recovers_expired_lease_run(cfg, monkeypatch):
    """The recovery pass must run in production: claim() only picks
    queued runs, so a SIGKILLed worker otherwise leaves its run claimed with an
    expired lease forever — no terminal event, UI reconnects indefinitely.
    main() must re-queue it on the idle poll and finish it."""
    seed_run(cfg, status="claimed", stage="normalise")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "UPDATE runs SET lease_owner = 'worker-dead',"
            " lease_expires_at = '2000-01-01T00:00:00.000Z' WHERE id = 'r_1'"
        )
    monkeypatch.setenv("SHEETRIGHT_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("SHEETRIGHT_ENGINE", "fake")
    from services.worker.main import main

    main(poll_sec=0.0, once=True)
    row = run_row(cfg)
    assert row["status"] == "succeeded"
    assert row["lease_owner"] != "worker-dead"  # re-claimed by the live worker


@requires_ffmpeg
def test_restart_mid_pipeline_resumes_without_rerunning_detection(cfg):
    seed_run(cfg)
    clock = {"now": 1000.0}
    engine = FakeEngine()
    worker = Worker(cfg, engine=engine, owner="w1", clock=lambda: clock["now"], lease_seconds=60)
    worker.claim()
    worker.execute(max_stages=2)  # "crash" after normalise
    assert run_row(cfg)["stage"] == "normalise"
    clock["now"] += 120  # lease expires while "crashed"
    assert worker.recover() == ["r_1"]  # recovery flips the stale claim
    worker2 = Worker(cfg, engine=engine, owner="w2", clock=lambda: clock["now"], lease_seconds=60)
    worker2.claim()
    worker2.execute()
    assert engine.calls == 1
    assert run_row(cfg)["status"] == "succeeded"


def test_worker_main_boots_without_health_port(tmp_path, monkeypatch):
    """Regression: the health-port branch re-imported `threading`
    locally, shadowing the module-level import for the whole `main()` function;
    without --health-port that left the local unbound and `main()` crashed with
    UnboundLocalError at `stopping = threading.Event()`."""
    import os
    import subprocess as sp
    import sys
    import urllib.request

    monkeypatch.setenv("SHEETRIGHT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SHEETRIGHT_ENGINE", "fake")
    from services.worker.main import main

    # crash path: no health port (previously UnboundLocalError)
    main(poll_sec=0.0, once=True, health_port=None)

    # health path: liveness endpoint must answer while the process runs
    # (signal handlers force this through a real subprocess, not a thread)
    env = {**os.environ,
           "SHEETRIGHT_DATA_DIR": str(tmp_path / "data"),
           "SHEETRIGHT_ENGINE": "fake"}
    proc = sp.Popen(
        [sys.executable, "-m", "services.worker.main",
         "--health-port", "8199", "--poll-sec", "0.5"],
        stdout=sp.DEVNULL, stderr=sp.DEVNULL, env=env,
    )
    try:
        body = None
        for _ in range(60):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8199/", timeout=1) as resp:
                    body = resp.read()
                    break
            except OSError:
                time.sleep(0.05)
        assert body == b'{"ok": true}'
    finally:
        proc.terminate()
        proc.wait(timeout=10)
