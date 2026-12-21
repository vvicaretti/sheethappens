"""Artefact storage: safe paths, atomic promotion, checksums.

Also covers the stale-tmp sweep and
per-project run retention.
"""

import hashlib
import os
import time

import pytest

from services.api.config import Config
from services.api.db import connect, migrate
from services.api.storage import (
    artefact_path,
    checksum_stream,
    enforce_run_retention,
    promote,
    stage_upload,
    store_bytes,
    sweep_stale_tmp,
)


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def test_store_bytes_and_checksum(cfg):
    rel = store_bytes(cfg, "projects/p_1/keep.bin", b"payload")
    assert rel == "projects/p_1/keep.bin"
    full = artefact_path(cfg, rel)
    assert full.read_bytes() == b"payload"
    assert (
        hashlib.sha256(b"payload").hexdigest()
        == hashlib.sha256(full.read_bytes()).hexdigest()
    )


def test_artefact_path_rejects_traversal(cfg):
    with pytest.raises(ValueError, match="traversal"):
        artefact_path(cfg, "../../etc/passwd")
    with pytest.raises(ValueError, match="traversal"):
        artefact_path(cfg, "projects/../../escape")


async def test_stage_upload_streams_and_sums_checksum(cfg):
    payload = b"x" * 1000

    def stream():
        for _ in range(10):
            yield payload

    staged = await stage_upload(cfg, stream(), max_bytes=20_000)
    assert staged.size == 10_000
    assert staged.checksum == hashlib.sha256(payload * 10).hexdigest()
    assert staged.path.exists() and staged.path.parent.name == "tmp"


async def test_stage_upload_enforces_limit(cfg):
    def stream():
        yield b"y" * 30_000

    with pytest.raises(ValueError, match="limit"):
        await stage_upload(cfg, stream(), max_bytes=10_000)


class _Boom(Exception):
    pass


async def test_stage_upload_unlinks_tmp_when_sync_stream_fails(cfg):
    """Any mid-stream failure (client disconnect maps to a raised exception)
    must not leak the staged upload file."""

    def stream():
        yield b"hello"
        raise _Boom()

    with pytest.raises(_Boom):
        await stage_upload(cfg, stream(), max_bytes=10_000)
    assert list((cfg.data_dir / "tmp").glob("upload-*")) == []


async def test_stage_upload_unlinks_tmp_when_async_stream_fails(cfg):
    async def stream():
        yield b"hello"
        raise _Boom()

    with pytest.raises(_Boom):
        await stage_upload(cfg, stream(), max_bytes=10_000)
    assert list((cfg.data_dir / "tmp").glob("upload-*")) == []


async def test_promote_is_atomic(cfg):
    staged = await stage_upload(cfg, iter([b"hello"]), max_bytes=100)
    rel = promote(cfg, staged, "projects/p_1/assets/a_1/original.wav")
    full = artefact_path(cfg, rel)
    assert full.read_bytes() == b"hello"
    assert not staged.path.exists()  # temp consumed


def test_checksum_stream_matches_chunked_content(cfg):
    content = b"abcdef"
    checksum = checksum_stream(iter([content[:2], content[2:]]))
    assert checksum == hashlib.sha256(content).hexdigest()


# -- tmp sweep -------------------------------------------


def test_sweep_removes_stale_tmp_only(cfg):
    tmp = cfg.data_dir / "tmp"
    tmp.mkdir(parents=True)
    stale = tmp / "upload-stale"
    stale.write_bytes(b"x")
    fresh = tmp / "upload-fresh"
    fresh.write_bytes(b"y")  # current mtime: an in-flight upload
    other = tmp / "not-an-upload"
    other.write_bytes(b"z")
    past = time.time() - 1000
    for f in (stale, other):
        os.utime(f, (past, past))

    removed = sweep_stale_tmp(cfg, ttl_sec=100)

    assert removed == ["upload-stale"]
    assert not stale.exists()
    assert fresh.exists()  # young: in-flight or recent upload survives
    assert other.exists()  # sweep matches only the stage_upload naming scheme


def test_sweep_is_noop_without_tmp_dir(cfg):
    assert sweep_stale_tmp(cfg, ttl_sec=100) == []


# -- run retention ----------------------------------------


def _seed_project(cfg, pid="p_1"):
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("INSERT INTO projects (id, title) VALUES (?, 'T')", (pid,))


def _seed_completed_run(
    cfg, run_id, finished_at, pid="p_1", status="succeeded", revisions=False
):
    """A terminal run with one published artefact on disk + in the DB."""
    rel = store_bytes(cfg, f"projects/{pid}/runs/{run_id}/score.json", b"{}")
    manifest_rel = f"projects/{pid}/runs/{run_id}/manifest.json"
    store_bytes(cfg, manifest_rel, b"{}")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, stage,"
            " engine_name, engine_version, settings_json, manifest_rel_path,"
            " finished_at) VALUES (?, ?, NULL, ?, 'publish', 'fake-engine',"
            " '0.0-test', '{}', ?, ?)",
            (run_id, pid, status, manifest_rel, finished_at),
        )
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES (?, ?, 'score', ?, 'ab' * 32)",
            (run_id + "-art", run_id, rel),
        )
        if revisions:  # an edit revision created AFTER the run finished
            conn.execute(
                "INSERT INTO score_revisions (id, run_id, parent_revision_id,"
                " kind, canonical_json, base_version, schema_version, created_at)"
                " VALUES (?, ?, NULL, 'original', '{}', 1, '1', ?)",
                (run_id + "-rev", run_id, finished_at),
            )


def _run_ids(cfg, pid="p_1"):
    with connect(cfg) as conn:
        migrate(conn)
        return [r["id"] for r in conn.execute(
            "SELECT id FROM runs WHERE project_id = ?", (pid,)
        ).fetchall()]


def test_retention_prunes_oldest_completed_run_with_artefacts(cfg):
    _seed_project(cfg)
    _seed_completed_run(cfg, "r_old", finished_at="2026-01-01T00:00:00Z")
    _seed_completed_run(cfg, "r_new", finished_at="2026-01-02T00:00:00Z")
    old_score = artefact_path(cfg, "projects/p_1/runs/r_old/score.json")
    old_manifest = artefact_path(cfg, "projects/p_1/runs/r_old/manifest.json")

    with connect(cfg) as conn:
        migrate(conn)
        pruned = enforce_run_retention(cfg, conn, "p_1", keep=1)

    assert pruned == ["r_old"]  # newest completed run survives
    assert _run_ids(cfg) == ["r_new"]
    assert not old_score.exists() and not old_manifest.exists()  # artefacts go too
    with connect(cfg) as conn:
        migrate(conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM artefacts WHERE run_id = 'r_old'"
        ).fetchone()[0] == 0


def test_retention_never_prunes_latest_or_unresolved_edits(cfg):
    _seed_project(cfg)
    # the oldest run carries an edit revision created after it finished:
    # user work layered on the published score — it must survive the quota
    _seed_completed_run(
        cfg, "r_edited", finished_at="2026-01-01T00:00:00Z", revisions=True
    )
    _seed_completed_run(cfg, "r_mid", finished_at="2026-01-02T00:00:00Z")
    _seed_completed_run(cfg, "r_latest", finished_at="2026-01-03T00:00:00Z")

    with connect(cfg) as conn:
        migrate(conn)
        pruned = enforce_run_retention(cfg, conn, "p_1", keep=1)

    assert pruned == ["r_mid"]
    assert _run_ids(cfg) == ["r_edited", "r_latest"]
    with connect(cfg) as conn:
        migrate(conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM score_revisions WHERE run_id = 'r_edited'"
        ).fetchone()[0] == 1  # revisions cascade only with the run row


def test_retention_zero_or_negative_keeps_everything(cfg):
    _seed_project(cfg)
    for i, day in enumerate(("01", "02", "03")):
        _seed_completed_run(cfg, f"r_{i}", finished_at=f"2026-01-{day}T00:00:00Z")

    with connect(cfg) as conn:
        migrate(conn)
        assert enforce_run_retention(cfg, conn, "p_1", keep=0) == []
        assert enforce_run_retention(cfg, conn, "p_1", keep=-1) == []
    assert len(_run_ids(cfg)) == 3


def test_retention_ignores_non_terminal_runs(cfg):
    _seed_project(cfg)
    _seed_completed_run(cfg, "r_old", finished_at="2026-01-01T00:00:00Z")
    _seed_completed_run(cfg, "r_mid", finished_at="2026-01-02T00:00:00Z")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, stage,"
            " engine_name, engine_version, settings_json)"
            " VALUES ('r_running', 'p_1', NULL, 'running', 'detect',"
            " 'fake-engine', '0.0-test', '{}')"
        )

    with connect(cfg) as conn:
        migrate(conn)
        pruned = enforce_run_retention(cfg, conn, "p_1", keep=1)

    # the in-flight run is neither counted toward the quota nor pruned —
    # with keep=1 only the OLDEST terminal run goes
    assert pruned == ["r_old"]
    assert _run_ids(cfg) == ["r_mid", "r_running"]


def test_publish_enforces_retention_after_success(tmp_path):
    """End-to-end through the worker: SHEETRIGHT_RETENTION_RUNS=1 prunes the
    first run when the second one publishes."""
    import subprocess

    import pytest

    from services.pipeline.worker import Worker

    if subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0:
        pytest.skip("ffmpeg not installed")

    cfg = Config.from_env(env={
        "SHEETRIGHT_DATA_DIR": str(tmp_path / "data"),
        "SHEETRIGHT_RETENTION_RUNS": "1",
    })
    _seed_project(cfg)
    original = cfg.data_dir / "projects/p_1/assets/a_1/original.wav"
    original.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=0.5", "-ar", "44100", "-ac", "1",
         "-c:a", "pcm_s16le", "-f", "wav", str(original)],
        capture_output=True, check=True,
    )
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO media_assets (id, project_id, kind, rel_path,"
            " checksum_sha256) VALUES ('a_1', 'p_1', 'original',"
            " 'projects/p_1/assets/a_1/original.wav', 'ab' * 32)"
        )
    from test_worker import FakeEngine  # same deterministic double

    for run_id in ("r_1", "r_2"):
        with connect(cfg) as conn:
            migrate(conn)
            conn.execute(
                "INSERT INTO runs (id, project_id, asset_id, status, stage,"
                " engine_name, engine_version, settings_json)"
                " VALUES (?, 'p_1', 'a_1', 'queued', 'queued',"
                " 'fake-engine', '0.0-test', '{\"bpm\": 120}')",
                (run_id,),
            )
        worker = Worker(cfg, engine=FakeEngine(), owner="w1")
        assert worker.claim() == run_id
        worker.execute()

    assert _run_ids(cfg) == ["r_2"]  # the second publish pruned the first
