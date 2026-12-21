"""Performance-mode pipeline plumb: settings mode → estimator →
performance builder → tempo_map artefact + weak warnings in manifest."""

import json
import subprocess

import pytest

from engines.performance import Asset, MusicalSettings, PerformanceDocument, PerformanceNote
from services.api.config import Config
from services.api.db import connect, migrate
from services.api.testing import FakeEngine
from services.pipeline.stages import STAGE_ORDER, run_stage

requires_ffmpeg = pytest.mark.skipif(
    subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0,
    reason="ffmpeg not installed",
)


class PerfFakeEngine(FakeEngine):
    """Fake engine whose document is a two-tempo performance (feeds estimator)."""

    def transcribe(self, wav_path, settings):
        return PerformanceDocument(
            asset=Asset(asset_id="a", checksum_sha256="ab" * 32, duration_sec=30.0,
                        channels=1, sample_rate=44100),
            tempo_hint=MusicalSettings(mode="performance", metre="4/4"),
            notes=[
                PerformanceNote(id=f"pn_{i:010d}", pitch=60 + (i % 12), onset_sec=i * 0.5,
                                offset_sec=i * 0.5 + 0.3, velocity=90, confidence=0.9)
                for i in range(8)
            ]
            + [
                PerformanceNote(id="pn_0000000016", pitch=55, onset_sec=6.0,
                                offset_sec=6.5, velocity=90, confidence=0.9),
                PerformanceNote(id="pn_0000000017", pitch=55, onset_sec=7.0,
                                offset_sec=7.5, velocity=90, confidence=0.9),
            ],
        )


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def make_context(cfg, settings_override=None, engine=None) -> tuple:
    conn = connect(cfg)
    migrate(conn)
    conn.execute("INSERT INTO projects (id, title) VALUES ('p_1', 'T')")
    original = cfg.data_dir / "projects/p_1/assets/a_1/original.wav"
    original.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav", str(original)],
        capture_output=True, check=True,
    )
    conn.execute(
        "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
        " VALUES ('a_1', 'p_1', 'original', 'projects/p_1/assets/a_1/original.wav', 'ab' * 32)"
    )
    settings = {"mode": "performance", **(settings_override or {})}
    conn.execute(
        "INSERT INTO runs (id, project_id, asset_id, status, settings_json)"
        " VALUES ('r_1', 'p_1', 'a_1', 'claimed', ?)",
        (json.dumps(settings),),
    )
    from services.pipeline.stages import PipelineContext

    return PipelineContext(cfg=cfg, conn=conn, run_id="r_1", engine=engine or PerfFakeEngine())


@requires_ffmpeg
def test_performance_mode_publishes_tempo_map_and_weak_warnings(cfg):
    ctx = make_context(cfg)
    for stage in STAGE_ORDER:
        run_stage(ctx, stage)
    kinds = {r["kind"] for r in ctx.conn.execute(
        "SELECT kind FROM artefacts WHERE run_id='r_1'")}
    assert "tempo_map" in kinds
    tempo_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='tempo_map'"
    ).fetchone()["rel_path"]
    tempo_map = json.loads((cfg.data_dir / tempo_rel).read_text())
    segments = tempo_map["segments"]
    assert len(segments) == 2
    assert segments[0]["bpm"] == pytest.approx(120, rel=0.05)
    assert segments[1]["bpm"] == pytest.approx(60, rel=0.05)
    assert segments[1]["weak"] is True  # sparse segment flagged

    manifest_rel = ctx.conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id='r_1' AND kind='manifest'"
    ).fetchone()["rel_path"]
    manifest = json.loads((cfg.data_dir / manifest_rel).read_text())
    assert any("TEMPO_ESTIMATE_WEAK" in w for w in manifest["warnings"])


# -- tempo map in playback/exports -----------------------


def _artefact(cfg, run_id, kind):
    rel = ctx_artefact_rel(cfg, run_id, kind)
    return json.loads((cfg.data_dir / rel).read_text())


def ctx_artefact_rel(cfg, run_id, kind):
    with connect(cfg) as conn:
        migrate(conn)
        row = conn.execute(
            "SELECT rel_path FROM artefacts WHERE run_id=? AND kind=?", (run_id, kind)
        ).fetchone()
    assert row is not None, f"{kind} artefact missing"
    return row["rel_path"]


@requires_ffmpeg
def test_score_and_midi_export_carry_the_tempo_map(cfg):
    ctx = make_context(cfg, engine=ConfidentTwoTempoEngine())
    for stage in STAGE_ORDER:
        run_stage(ctx, stage)
    score = _artefact(cfg, "r_1", "score")
    # both segments strong → the gate passes and the score carries the map
    assert len(score["tempoEvents"]) == 2
    assert score["tempoEvents"][0]["tick"] == 0

    import io

    import mido
    midi_rel = ctx_artefact_rel(cfg, "r_1", "midi")
    mid = mido.MidiFile(file=io.BytesIO((cfg.data_dir / midi_rel).read_bytes()))
    tempos = []
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                tempos.append((tick, msg.tempo))
    # segment origins on the canonical timeline drive the export clock
    assert len(tempos) == len(score["tempoEvents"])
    assert tempos[0][0] == 0

    tempo_map = _artefact(cfg, "r_1", "tempo_map")
    assert tempo_map["quality"]["ok"] is True
    assert tempo_map["quality"]["reasons"] == []


@requires_ffmpeg
def test_weak_map_falls_back_to_fixed_tempo(cfg):
    # the two-segment fixture take has a sparse second segment (weak) → the
    # gate fails → fixed tempoMark everywhere, with a one-line warning
    ctx = make_context(cfg, settings_override={"mode": "performance"})
    for stage in STAGE_ORDER:
        run_stage(ctx, stage)
    score = _artefact(cfg, "r_1", "score")
    assert score["tempoEvents"] == []
    manifest = _artefact(cfg, "r_1", "manifest")
    assert any("TEMPO_MAP_UNTRUSTED" in w for w in manifest["warnings"])
    tempo_map = _artefact(cfg, "r_1", "tempo_map")
    assert tempo_map["quality"]["ok"] is False
    assert any("weak" in r for r in tempo_map["quality"]["reasons"])


@requires_ffmpeg
def test_first_beat_override_drops_the_lead_in(cfg):
    # firstBeat 6.0 s drops the 8 notes of segment A (onsets < 6.0) and keeps
    # the two notes at 6.0/7.0 — counted in a FIRST_BEAT_DROPPED warning
    ctx = make_context(cfg, settings_override={"mode": "performance", "firstBeat": 6.0})
    for stage in STAGE_ORDER:
        run_stage(ctx, stage)
    manifest = _artefact(cfg, "r_1", "manifest")
    assert any("FIRST_BEAT_DROPPED 8" in w for w in manifest["warnings"])
    score = _artefact(cfg, "r_1", "score")
    assert len(score["notes"]) == 2
    # the remaining notes still quantise through the estimator on the kept map
    tempo_map = _artefact(cfg, "r_1", "tempo_map")
    assert tempo_map["quality"]["ok"] is False  # 2 notes < the evidence floor


@requires_ffmpeg
def test_first_beat_override_dropping_every_note_fails_the_run(cfg):
    ctx = make_context(cfg, settings_override={"mode": "performance", "firstBeat": 100.0})
    with pytest.raises(Exception) as excinfo:
        for stage in STAGE_ORDER:
            run_stage(ctx, stage)
    assert getattr(excinfo.value, "code", None) == "FIRST_BEAT_DROPS_ALL"


class ConfidentTwoTempoEngine(FakeEngine):
    """Two STRONG segments (8 + 8 notes) — a gate-passing take."""

    def transcribe(self, wav_path, settings):
        return PerformanceDocument(
            asset=Asset(asset_id="a", checksum_sha256="ab" * 32, duration_sec=30.0,
                        channels=1, sample_rate=44100),
            tempo_hint=MusicalSettings(mode="performance", metre="4/4"),
            notes=[
                PerformanceNote(id=f"pn_{i:010d}", pitch=60 + (i % 12),
                                onset_sec=i * 0.5, offset_sec=i * 0.5 + 0.3,
                                velocity=90, confidence=0.9)
                for i in range(8)
            ]
            + [
                PerformanceNote(id=f"pn_{16 + i:010d}", pitch=55,
                                onset_sec=6.0 + i * 1.0, offset_sec=6.5 + i * 1.0,
                                velocity=90, confidence=0.9)
                for i in range(8)
            ],
        )
