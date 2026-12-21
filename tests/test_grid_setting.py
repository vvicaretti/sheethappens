"""Grid subdivision setting: RunCreate → settings → builder.

Also carries the first-beat override plumbing:
RunCreate → settings_json → the pipeline's note filtering."""

import json

import pytest
from pydantic import ValidationError

from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from services.api.config import Config
from services.api.db import connect, migrate
from services.api.storage import store_bytes
from services.pipeline.stages import PipelineContext, run_stage


def test_run_create_validates_grid_subdivision():
    from services.api.routers.runs import RunCreate

    assert RunCreate(bpm=120, gridSubdivision=8).grid_subdivision == 8
    with pytest.raises(ValidationError):
        RunCreate(bpm=120, gridSubdivision=7)  # must divide 960
    with pytest.raises(ValidationError):
        RunCreate(bpm=120, gridSubdivision=0)


def test_builder_receives_subdivision_from_settings(tmp_path):
    cfg = Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})
    doc = PerformanceDocument(
        asset=Asset(asset_id="a", checksum_sha256="ab" * 32, duration_sec=2.0,
                    channels=1, sample_rate=44100),
        tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=120),
        notes=[PerformanceNote(id="pn_0000000000", pitch=60, onset_sec=0.0,
                               offset_sec=1 / 6, velocity=90)],
    )
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("INSERT INTO projects (id, title) VALUES ('p_1', 'T')")
        conn.execute(
            "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_1', 'p_1', 'original', 'x.wav', 'ab' * 32)"
        )
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, settings_json)"
            " VALUES ('r_1', 'p_1', 'a_1', 'claimed', '{\"bpm\": 120, \"gridSubdivision\": 6}')"
        )

        ctx = PipelineContext(cfg=cfg, conn=conn, run_id="r_1",
                              engine=type("E", (), {"name": "e", "version": "0"})())
        # performance artefact hand-seeded: builder grid = 6 → 160-tick steps
        rel = "projects/p_1/runs/r_1/performance.json"
        store_bytes(cfg, rel, doc.model_dump_json(by_alias=True, exclude_none=True).encode())
        ctx.record_artefact("performance", rel)
        run_stage(ctx, "build_score")
        note = ctx.score.notes[0]
        # grid 6 → 160-tick steps: 320-tick offset lands on the grid (vs 240 default)
        assert note.duration_ticks == 320


# -- first-beat override ------------


def test_run_create_validates_first_beat():
    from services.api.routers.runs import RunCreate

    assert RunCreate(mode="performance", firstBeat=1.5).first_beat == 1.5
    assert RunCreate(mode="performance").first_beat is None
    with pytest.raises(ValidationError):
        RunCreate(mode="performance", firstBeat=-0.1)  # negative: not a time
    with pytest.raises(ValidationError):
        RunCreate(mode="performance", firstBeat=3601)  # sanity ceiling


def test_first_beat_travels_settings_json_into_the_pipeline(tmp_path):
    cfg = Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})
    doc = PerformanceDocument(
        asset=Asset(asset_id="a", checksum_sha256="ab" * 32, duration_sec=10.0,
                    channels=1, sample_rate=44100),
        tempo_hint=MusicalSettings(mode="composition", metre="4/4", bpm=120),
        notes=[
            PerformanceNote(id=f"pn_{i:010d}", pitch=60 + i * 4, onset_sec=float(i),
                            offset_sec=float(i) + 0.4, velocity=90)
            for i in range(5)
        ],
    )
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("INSERT INTO projects (id, title) VALUES ('p_1', 'T')")
        conn.execute(
            "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_1', 'p_1', 'original', 'x.wav', 'ab' * 32)"
        )
        settings = {"mode": "composition", "bpm": 120, "firstBeat": 2.0}
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, settings_json)"
            " VALUES ('r_1', 'p_1', 'a_1', 'claimed', ?)",
            (json.dumps(settings),),
        )
        # pre-seed the performance artefact: the pipeline's detect stage would
        # need ffmpeg + an engine; this check is about the SETTINGS plumbing
        rel = "projects/p_1/runs/r_1/performance.json"
        (cfg.data_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (cfg.data_dir / rel).write_text(
            doc.model_dump_json(by_alias=True, exclude_none=True)
        )
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES ('art_r_1_performance', 'r_1', 'performance', ?, 'x')",
            (rel,),
        )
        ctx = PipelineContext(
            cfg=cfg, conn=conn, run_id="r_1",
            engine=type("E", (), {"name": "fake", "version": "0"})(),
        )
        run_stage(ctx, "build_score")
        run_stage(ctx, "publish")

    score = ctx.score
    # the two notes before the 2.0 s first beat are dropped, counted in a warning
    assert len(score.notes) == 3
    manifest = json.loads(
        (cfg.data_dir / "projects/p_1/runs/r_1/manifest.json").read_text()
    )
    assert any("FIRST_BEAT_DROPPED 2" in w for w in manifest["warnings"])
