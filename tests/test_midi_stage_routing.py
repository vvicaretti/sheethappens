"""Stage routing for MIDI-sourced runs: the audio stages
(probe/normalise/detect) are skipped, the importer feeds the existing
performance path, and the byte-exact source rides along as 'midi_source'."""

import hashlib
import io
import json

import mido
import pytest

from services.api.config import Config
from services.api.db import connect, migrate
from services.pipeline.stages import (
    MIDI_STAGE_ORDER,
    STAGE_ORDER,
    PipelineContext,
    pipeline_stage_order,
    run_stage,
)


def make_midi_bytes() -> bytes:
    """Small deterministic take: two notes + a sustain pedal press."""
    bpm = 120
    mid = mido.MidiFile(type=1, ticks_per_beat=960)
    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=0))
    mid.tracks.append(meta)
    notes = mido.MidiTrack()
    for delta, msg in (
        (0, mido.Message("note_on", note=60, velocity=90)),
        (480, mido.Message("control_change", control=64, value=127)),
        (480, mido.Message("note_off", note=60, velocity=0)),
        (480, mido.Message("note_on", note=64, velocity=80)),
        (480, mido.Message("note_off", note=64, velocity=0)),
        (480, mido.Message("control_change", control=64, value=0)),
    ):
        notes.append(msg.copy(time=delta))
    mid.tracks.append(notes)
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def make_two_tempo_bytes() -> bytes:
    """Same fixture shape as test_tempo_change_retimes_later_events: one note at
    120 bpm, an explicit set_tempo to 60 at 0.5 s, then a note at 60 bpm. No
    set_tempo at tick 0 — segment 0 must come from the SMF default."""
    bpm_b = 60
    mid = mido.MidiFile(type=1, ticks_per_beat=960)
    events = mido.MidiTrack()
    prev = 0
    for abs_tick, msg in (
        (0, mido.Message("note_on", note=60, velocity=80)),
        (960, mido.Message("note_off", note=60)),  # 0.5 s at 120 bpm
        (960, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm_b))),
        (960 + 960, mido.Message("note_on", note=64, velocity=80)),  # +1.0 s at 60
        (960 + 1440, mido.Message("note_off", note=64)),
    ):
        events.append(msg.copy(time=abs_tick - prev))
        prev = abs_tick
    mid.tracks.append(events)
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


class FakeEngine:
    name = "fake-engine"
    version = "0.0-test"

    def __init__(self):
        self.calls = 0

    def capabilities(self):
        return {"devices": ["cpu"], "version": self.version}

    def transcribe(self, wav_path, settings):
        self.calls += 1
        raise AssertionError("MIDI-sourced runs must never run the audio engine")


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def make_context(cfg, engine, *, with_audio_pair=False, midi_bytes: bytes | None = None) -> PipelineContext:
    conn = connect(cfg)
    migrate(conn)
    conn.execute("INSERT OR IGNORE INTO projects (id, title) VALUES ('p_1', 'T')")
    data = make_midi_bytes() if midi_bytes is None else midi_bytes
    rel = "projects/p_1/assets/a_midi/original.mid"
    full = cfg.data_dir / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(data)
    conn.execute(
        "INSERT OR IGNORE INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
        " VALUES ('a_midi', 'p_1', 'midi', ?, ?)",
        (rel, hashlib.sha256(data).hexdigest()),
    )
    audio_id = None
    if with_audio_pair:
        audio_rel = "projects/p_1/assets/a_audio/original.wav"
        (cfg.data_dir / audio_rel).parent.mkdir(parents=True, exist_ok=True)
        (cfg.data_dir / audio_rel).write_bytes(b"RIFF-fake")
        conn.execute(
            "INSERT OR IGNORE INTO media_assets"
            " (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_audio', 'p_1', 'original', ?, 'ab' * 32)",
            (audio_rel,),
        )
        audio_id = "a_audio"
    conn.execute(
        "INSERT OR IGNORE INTO runs (id, project_id, asset_id, midi_asset_id, status,"
        " engine_name, engine_version, settings_json)"
        " VALUES ('r_1', 'p_1', ?, 'a_midi', 'claimed', 'fake-engine', '0.0-test',"
        " '{\"mode\": \"performance\"}')",
        (audio_id,),
    )
    return PipelineContext(cfg=cfg, conn=conn, run_id="r_1", engine=engine)


def test_midi_stage_order_skips_audio_stages():
    assert STAGE_ORDER == ("probe", "normalise", "detect", "build_score", "publish")
    assert MIDI_STAGE_ORDER == ("midi_import", "build_score", "publish")
    assert pipeline_stage_order(False) is STAGE_ORDER
    assert pipeline_stage_order(True) is MIDI_STAGE_ORDER


def test_midi_run_imports_without_engine_and_publishes_passthrough(cfg):
    engine = FakeEngine()
    ctx = make_context(cfg, engine)
    for stage in pipeline_stage_order(True):
        run_stage(ctx, stage)
    assert engine.calls == 0  # the audio engine never runs for a .mid input

    kinds = {r["kind"] for r in ctx.conn.execute(
        "SELECT kind FROM artefacts WHERE run_id='r_1'")}
    assert {"performance", "midi_source", "score", "musicxml", "midi", "manifest"} <= kinds

    # the passthrough is byte-exact (checksum equals the source asset's)
    src = ctx.conn.execute(
        "SELECT a.rel_path FROM media_assets a WHERE a.id = 'a_midi'"
    ).fetchone()
    source_bytes = (cfg.data_dir / src["rel_path"]).read_bytes()
    passthrough = ctx.conn.execute(
        "SELECT rel_path, checksum_sha256 FROM artefacts"
        " WHERE run_id='r_1' AND kind='midi_source'"
    ).fetchone()
    assert (cfg.data_dir / passthrough["rel_path"]).read_bytes() == source_bytes
    assert passthrough["checksum_sha256"] == hashlib.sha256(source_bytes).hexdigest()

    # the performance document is v2 midi-file provenance
    perf_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='performance'"
    ).fetchone()["rel_path"]
    payload = json.loads((cfg.data_dir / perf_rel).read_text())
    assert payload["schemaVersion"] == "2"
    assert payload["source"] == "midi-file"
    assert "asset" not in payload
    assert [n["pitch"] for n in payload["notes"]] == [60, 64]
    assert [p["cc"] for p in payload["pedalEvents"]] == [64, 64]


def test_midi_run_manifest_records_note_source_and_paired_audio(cfg):
    ctx = make_context(cfg, FakeEngine(), with_audio_pair=True)
    for stage in pipeline_stage_order(True):
        run_stage(ctx, stage)
    manifest_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='manifest'"
    ).fetchone()["rel_path"]
    manifest = json.loads((cfg.data_dir / manifest_rel).read_text())
    assert manifest["input"]["assetKind"] == "midi"
    assert manifest["input"]["assetRelPath"].endswith("original.mid")
    assert manifest["input"]["pairedAudioRelPath"].endswith("original.wav")


def test_midi_only_run_manifest_has_no_paired_audio(cfg):
    ctx = make_context(cfg, FakeEngine(), with_audio_pair=False)
    for stage in pipeline_stage_order(True):
        run_stage(ctx, stage)
    manifest_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='manifest'"
    ).fetchone()["rel_path"]
    manifest = json.loads((cfg.data_dir / manifest_rel).read_text())
    assert "pairedAudioRelPath" not in manifest["input"]


def test_midi_import_is_restart_safe(cfg):
    """Crash before build_score: retry reuses the imported artefacts."""
    ctx = make_context(cfg, FakeEngine())
    run_stage(ctx, "midi_import")
    perf_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='performance'"
    ).fetchone()["rel_path"]
    before = (cfg.data_dir / perf_rel).read_bytes()

    run_stage(ctx, "midi_import")  # retry: artefact exists → no re-parse
    assert (cfg.data_dir / perf_rel).read_bytes() == before
    # the source passthrough is not duplicated either (UNIQUE(run_id, kind))
    count = ctx.conn.execute(
        "SELECT COUNT(*) FROM artefacts WHERE run_id='r_1' AND kind='midi_source'"
    ).fetchone()[0]
    assert count == 1


def test_midi_import_crash_window_recovers_passthrough(cfg):
    """SIGKILL between the `performance` and `midi_source` stores: the retry
    must not skip — it re-records the byte-exact passthrough from the source
    asset while leaving the already-imported performance untouched."""
    ctx = make_context(cfg, FakeEngine())
    run_stage(ctx, "midi_import")

    # simulate the crash window: keep `performance`, forget `midi_source`
    perf_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='performance'"
    ).fetchone()["rel_path"]
    perf_before = (cfg.data_dir / perf_rel).read_bytes()
    src_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='midi_source'"
    ).fetchone()["rel_path"]
    (cfg.data_dir / src_rel).unlink()
    ctx.conn.execute("DELETE FROM artefacts WHERE run_id='r_1' AND kind='midi_source'")

    run_stage(ctx, "midi_import")  # retry: performance exists, passthrough lost
    row = ctx.conn.execute(
        "SELECT rel_path, checksum_sha256 FROM artefacts"
        " WHERE run_id='r_1' AND kind='midi_source'"
    ).fetchone()
    source_bytes = (cfg.data_dir / ctx.midi_source_rel_path()).read_bytes()
    assert (cfg.data_dir / row["rel_path"]).read_bytes() == source_bytes
    assert row["checksum_sha256"] == hashlib.sha256(source_bytes).hexdigest()
    # the performance artefact was NOT re-parsed/replaced
    assert (cfg.data_dir / perf_rel).read_bytes() == perf_before


def test_midi_run_publishes_exact_tempo_map(cfg):
    """MIDI-sourced runs publish the exact tempo timeline from
    the file's set_tempo events — not an IOI estimate. The SMF default (120 bpm)
    opens segment 0; the explicit 60 bpm event at 0.5 s opens segment 1."""
    ctx = make_context(cfg, FakeEngine(), midi_bytes=make_two_tempo_bytes())
    for stage in pipeline_stage_order(True):
        run_stage(ctx, stage)
    rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='tempo_map'"
    ).fetchone()["rel_path"]
    payload = json.loads((cfg.data_dir / rel).read_text())
    assert payload["segments"] == [
        {"startSec": 0.0, "endSec": 0.5, "bpm": 120.0, "noteCount": 1, "weak": False},
        {"startSec": 0.5, "endSec": 1.5, "bpm": 60.0, "noteCount": 1, "weak": False},
    ]


def test_worker_executes_midi_run_end_to_end(cfg):
    from services.pipeline.worker import Worker

    engine = FakeEngine()
    ctx = make_context(cfg, engine)  # seeds run as 'claimed' — requeue for the worker
    ctx.conn.execute("UPDATE runs SET status = 'queued', stage = 'queued' WHERE id = 'r_1'")

    worker = Worker(cfg, engine=engine, owner="test", lease_seconds=60)
    assert worker.claim() == "r_1"
    worker.execute()

    row = ctx.conn.execute(
        "SELECT status, stage, error_code FROM runs WHERE id='r_1'"
    ).fetchone()
    assert row["status"] == "succeeded"
    assert row["stage"] == "publish"
    # stage events, in MIDI order
    stage_events = [
        json.loads(r["payload_json"])["stage"]
        for r in ctx.conn.execute(
            "SELECT payload_json FROM run_events WHERE run_id='r_1' AND event='stage' ORDER BY id"
        )
    ]
    assert stage_events == ["midi_import", "build_score", "publish"]


def test_worker_fails_malformed_midi_with_structured_code(cfg):
    from services.pipeline.worker import Worker

    engine = FakeEngine()
    make_context(cfg, engine, midi_bytes=b"MThd-truncated-garbage")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("UPDATE runs SET status = 'queued', stage = 'queued' WHERE id = 'r_1'")

    worker = Worker(cfg, engine=engine, owner="test", lease_seconds=60)
    assert worker.claim() == "r_1"
    worker.execute()

    row = ctx_row(cfg)
    assert row["status"] == "failed"
    assert row["error_code"] == "MIDI_MALFORMED"


def ctx_row(cfg):
    with connect(cfg) as conn:
        migrate(conn)
        row = conn.execute(
            "SELECT status, error_code FROM runs WHERE id='r_1'"
        ).fetchone()
        return dict(row)
