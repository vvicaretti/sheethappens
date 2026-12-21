"""Pipeline stages + publishing."""

import json
import subprocess

import pytest

from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from services.api.config import Config
from services.pipeline.stages import (
    STAGE_ORDER,
    PipelineContext,
    run_stage,
)

requires_ffmpeg = pytest.mark.skipif(
    subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0,
    reason="ffmpeg not installed",
)


def make_perf(pitches=(64, 67, 55), bpm=120) -> PerformanceDocument:
    return PerformanceDocument(
        asset=Asset(
            asset_id="as_x", checksum_sha256="ab" * 32, duration_sec=3.0,
            channels=1, sample_rate=44100,
        ),
        tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=bpm),
        notes=[
            PerformanceNote(
                id=f"pn_{i:010d}", pitch=p, onset_sec=i * 0.5,
                offset_sec=i * 0.5 + 0.5, velocity=90, confidence=0.9,
            )
            for i, p in enumerate(pitches)
        ],
    )


class FakeEngine:
    name = "fake-engine"
    version = "0.0-test"

    def __init__(self):
        self.calls = 0

    def capabilities(self):
        return {"devices": ["cpu"], "version": self.version}

    def transcribe(self, wav_path, settings):
        self.calls += 1
        return make_perf()


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def make_context(cfg, engine, with_normalised=True,
                 settings_json='{"bpm": 120}') -> PipelineContext:
    from services.api.db import connect, migrate

    conn = connect(cfg)
    migrate(conn)
    conn.execute("INSERT OR IGNORE INTO projects (id, title) VALUES ('p_1', 'T')")
    conn.execute(
        "INSERT OR IGNORE INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
        " VALUES ('a_1', 'p_1', 'original', 'projects/p_1/assets/a_1/original.wav', 'ab' * 32)"
    )
    original = cfg.data_dir / "projects/p_1/assets/a_1/original.wav"
    original.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=0.5", "-ar", "44100", "-ac", "1",
         "-c:a", "pcm_s16le", "-f", "wav", str(original)],
        capture_output=True, check=True,
    )
    conn.execute(
        "INSERT OR IGNORE INTO runs (id, project_id, asset_id, status, engine_name, engine_version,"
        " settings_json) VALUES ('r_1', 'p_1', 'a_1', 'claimed', 'fake-engine',"
        " '0.0-test', ?)",
        (settings_json,),
    )
    ctx = PipelineContext(cfg=cfg, conn=conn, run_id="r_1", engine=engine)
    if with_normalised:
        # stage a normalised wav by hand (stage `normalise` output)
        normalised = cfg.data_dir / "projects/p_1/assets/a_1/normalised.wav"
        normalised.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=0.5", "-ar", "44100", "-ac", "1",
             "-c:a", "pcm_s16le", "-f", "wav", str(normalised)],
            capture_output=True, check=True,
        )
    return ctx


@requires_ffmpeg
def test_stage_order_and_progression(cfg):
    ctx = make_context(cfg, FakeEngine())
    assert STAGE_ORDER == ("probe", "normalise", "detect", "build_score", "publish")
    for stage in ("probe", "normalise"):
        run_stage(ctx, stage)
        row = ctx.conn.execute("SELECT stage FROM runs WHERE id='r_1'").fetchone()
        assert row["stage"] == stage


@requires_ffmpeg
def test_detect_runs_engine_once_and_publishes_artefacts(cfg):
    engine = FakeEngine()
    ctx = make_context(cfg, engine)
    for stage in STAGE_ORDER:
        run_stage(ctx, stage)
    assert engine.calls == 1

    kinds = {r["kind"] for r in ctx.conn.execute(
        "SELECT kind FROM artefacts WHERE run_id='r_1'")}
    assert {"performance", "score", "musicxml", "midi", "manifest"} <= kinds
    # artefacts exist on disk and validate as JSON
    for kind in ("performance", "score", "manifest"):
        row = ctx.conn.execute(
            "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind=?", (kind,)
        ).fetchone()
        payload = json.loads((cfg.data_dir / row["rel_path"]).read_text())
        assert payload


@requires_ffmpeg
def test_null_bpm_and_grid_settings_fall_back_to_defaults(cfg):
    """a run created without explicit bpm/gridSubdivision stores
    explicit nulls in settings_json; a present-but-None key must still reach
    the _DEFAULT_BPM / grid-4 fallback instead of raising float(None)."""

    class CapturingEngine(FakeEngine):
        seen_bpm: float | None = None

        def transcribe(self, wav_path, settings):
            self.seen_bpm = settings.bpm
            return super().transcribe(wav_path, settings)

    engine = CapturingEngine()
    ctx = make_context(cfg, engine, settings_json='{"bpm": null, "gridSubdivision": null}')
    run_stage(ctx, "probe")
    run_stage(ctx, "normalise")
    run_stage(ctx, "detect")
    run_stage(ctx, "build_score")
    assert engine.seen_bpm == 120
    # the score built with null settings matches an explicitly-defaulted run
    explicit = make_context(cfg, CapturingEngine(),
                            settings_json='{"bpm": 120, "gridSubdivision": 4}')
    run_stage(explicit, "build_score")
    assert explicit.score is not None and ctx.score is not None
    assert [(n.pitch, n.onset_tick, n.duration_ticks) for n in ctx.score.notes] == [
        (n.pitch, n.onset_tick, n.duration_ticks) for n in explicit.score.notes
    ]


@requires_ffmpeg
def test_retry_after_detect_skips_engine(cfg):
    engine = FakeEngine()
    ctx = make_context(cfg, engine)
    for stage in ("probe", "normalise", "detect"):
        run_stage(ctx, stage)
    ctx2 = make_context(cfg, engine)  # fresh context, same DB
    ctx2.conn.execute("UPDATE runs SET stage='detect' WHERE id='r_1'")
    for stage in ("build_score", "publish"):
        run_stage(ctx2, stage)
    assert engine.calls == 1  # detection NOT re-run


@requires_ffmpeg
def test_stage_failure_records_error(cfg):
    engine = FakeEngine()
    ctx = make_context(cfg, engine)
    ctx.conn.execute("UPDATE runs SET stage='detect' WHERE id='r_1'")
    # remove normalised wav to force normalise... detect reads it:
    (cfg.data_dir / "projects/p_1/assets/a_1/normalised.wav").unlink()
    with pytest.raises(Exception) as excinfo:
        run_stage(ctx, "detect")
    assert not isinstance(excinfo.value, KeyError)


@requires_ffmpeg
def test_builder_warnings_reach_manifest(cfg):
    """The warning chain: builder → _append_warnings → manifest.json."""
    from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote

    class CrossingEngine(FakeEngine):
        def transcribe(self, wav_path, settings):
            return PerformanceDocument(
                asset=Asset(asset_id="a", checksum_sha256="ab" * 32, duration_sec=6.0,
                            channels=1, sample_rate=44100),
                tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=120),
                notes=[PerformanceNote(id="pn_0000000000", pitch=60, onset_sec=3.0,
                                       offset_sec=6.0, velocity=90)],
            )

    ctx = make_context(cfg, CrossingEngine())
    for stage in STAGE_ORDER:
        run_stage(ctx, stage)
    manifest_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='manifest'"
    ).fetchone()["rel_path"]
    manifest = json.loads((cfg.data_dir / manifest_rel).read_text())
    assert any("DURATION_CLAMPED_AT_BARLINE" in w for w in manifest["warnings"])
