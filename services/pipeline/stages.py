"""Pipeline stages: probe → normalise → detect → build_score →
publish. Each stage is restartable: artefacts exist before `runs.stage`
advances, so a retry re-enters at the recorded stage and never re-runs
detection when the performance artefact already exists."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Protocol

from engines.performance import MusicalSettings, PerformanceDocument
from engines.score import CanonicalScore
from exporters.midi import export_midi
from exporters.musicxml import export as export_musicxml
from services.api.config import Config
from services.api.storage import enforce_run_retention, store_bytes
from services.pipeline.audio_tempo import estimate_audio_bpm, estimate_audio_phase
from services.pipeline.ffmpeg import normalise_wav, probe_media
from services.pipeline.midi_import import parse_smf

STAGE_ORDER: tuple[str, ...] = ("probe", "normalise", "detect", "build_score", "publish")
# MIDI-sourced runs skip the audio stages entirely: a .mid has no
# container to probe and minimal structural validation lives in the importer.
MIDI_STAGE_ORDER: tuple[str, ...] = ("midi_import", "build_score", "publish")


def pipeline_stage_order(midi_sourced: bool) -> tuple[str, ...]:
    """Stage vocabulary + restart checkpoints for one run."""
    return MIDI_STAGE_ORDER if midi_sourced else STAGE_ORDER

_DEFAULT_BPM = 120


class AudioToPerformanceLike(Protocol):
    name: str
    version: str

    def transcribe(self, wav_path: str, settings: MusicalSettings) -> PerformanceDocument: ...


@dataclass
class PipelineContext:
    cfg: Config
    conn: sqlite3.Connection
    run_id: str
    engine: AudioToPerformanceLike
    score: CanonicalScore | None = field(default=None)

    def settings(self) -> dict:
        row = self.conn.execute(
            "SELECT settings_json FROM runs WHERE id = ?", (self.run_id,)
        ).fetchone()
        return (json.loads(row["settings_json"]) if row else {}) or {}

    def run_project(self) -> str:
        row = self.conn.execute(
            "SELECT project_id FROM runs WHERE id = ?", (self.run_id,)
        ).fetchone()
        assert row is not None, "run row missing"
        return row["project_id"]

    def asset_id(self) -> str:
        row = self.conn.execute(
            "SELECT asset_id FROM runs WHERE id = ?", (self.run_id,)
        ).fetchone()
        assert row is not None, "run row missing"
        return row["asset_id"]

    def asset_rel_path(self) -> str:
        row = self.conn.execute(
            "SELECT a.rel_path FROM runs r JOIN media_assets a ON a.id = r.asset_id"
            " WHERE r.id = ?",
            (self.run_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"run {self.run_id}: asset missing")
        return row["rel_path"]

    def midi_asset_id(self) -> str | None:
        row = self.conn.execute(
            "SELECT midi_asset_id FROM runs WHERE id = ?", (self.run_id,)
        ).fetchone()
        assert row is not None, "run row missing"
        return row["midi_asset_id"]

    def is_midi_sourced(self) -> bool:
        return self.midi_asset_id() is not None

    def midi_source_rel_path(self) -> str:
        row = self.conn.execute(
            "SELECT a.rel_path FROM runs r JOIN media_assets a ON a.id = r.midi_asset_id"
            " WHERE r.id = ?",
            (self.run_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"run {self.run_id}: midi note source missing")
        return row["rel_path"]

    def audio_pair_rel_path(self) -> str | None:
        """Paired audio for a MIDI take (runs.asset_id); None when MIDI-only."""
        if not self.is_midi_sourced() or self.asset_id() is None:
            return None
        return self.asset_rel_path()

    def note_source_rel_path(self) -> str:
        """Pipeline input: the MIDI note source when bound, else the audio asset."""
        if self.is_midi_sourced():
            return self.midi_source_rel_path()
        return self.asset_rel_path()

    def artefact_rel(self, kind: str) -> str | None:
        row = self.conn.execute(
            "SELECT rel_path FROM artefacts WHERE run_id = ? AND kind = ?",
            (self.run_id, kind),
        ).fetchone()
        return row["rel_path"] if row else None

    def has_artefact(self, kind: str) -> bool:
        rel = self.artefact_rel(kind)
        return rel is not None and (self.cfg.data_dir / rel).exists()

    def record_artefact(self, kind: str, rel: str) -> None:
        with (self.cfg.data_dir / rel).open("rb") as artefact:
            sha = hashlib.file_digest(artefact, "sha256").hexdigest()
        self.conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(run_id, kind) DO UPDATE SET rel_path = excluded.rel_path,"
            " checksum_sha256 = excluded.checksum_sha256",
            (f"art_{self.run_id}_{kind}", self.run_id, kind, rel, sha),
        )

    def advance_stage(self, stage: str) -> None:
        self.conn.execute(
            "UPDATE runs SET stage = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            " WHERE id = ?",
            (stage, self.run_id),
        )
        record_event(self.conn, self.run_id, "stage", {"stage": stage})


def _probe(ctx: PipelineContext) -> None:
    src = ctx.cfg.data_dir / ctx.asset_rel_path()
    info = probe_media(src)
    ctx.conn.execute(
        "UPDATE media_assets SET duration_sec = ?, channels = ?, sample_rate = ?,"
        " probe_json = ? WHERE id = ?",
        (info["duration_sec"], info["channels"], info["sample_rate"],
         json.dumps(info), ctx.asset_id()),
    )


def _normalise(ctx: PipelineContext) -> None:
    if ctx.has_artefact("normalised"):
        return
    src = ctx.cfg.data_dir / ctx.asset_rel_path()
    rel = normalise_wav(
        ctx.cfg,
        src,
        f"projects/{ctx.run_project()}/assets/{ctx.asset_id()}/normalised.wav",
    )
    ctx.record_artefact("normalised", rel)


def _detect(ctx: PipelineContext) -> PerformanceDocument:
    """Restart-safety: skip detection when the performance artefact exists."""
    existing = ctx.artefact_rel("performance")
    if existing:
        payload = json.loads((ctx.cfg.data_dir / existing).read_text())
        return PerformanceDocument.model_validate(payload)
    normalised = ctx.artefact_rel("normalised")
    if not normalised:
        raise RuntimeError(f"detect: normalised artefact missing for run {ctx.run_id}")
    settings = ctx.settings()
    requested = settings.get("bpm")
    musical = MusicalSettings(mode="composition", metre="4/4", bpm=requested or _DEFAULT_BPM)
    document = ctx.engine.transcribe(str(ctx.cfg.data_dir / normalised), musical)
    if requested is None:
        detected = estimate_audio_bpm(document.notes)
        if detected is None:
            detected = musical.bpm
            _append_warnings(ctx, [
                "TEMPO_UNCERTAIN No clear pulse detected. Using 120 BPM."
            ])
        document = document.model_copy(update={"tempo_hint": musical.model_copy(update={"bpm": detected})})
    rel = f"projects/{ctx.run_project()}/runs/{ctx.run_id}/performance.json"
    store_bytes(ctx.cfg, rel, document.model_dump_json(by_alias=True, exclude_none=True).encode())
    ctx.record_artefact("performance", rel)
    return document


def _midi_import(ctx: PipelineContext) -> None:
    """MIDI note source → performance document. The importer owns
    structural validation; the engine never runs. Restart-safety mirrors
    _detect: artefacts exist before the stage marker advances. BOTH artefacts
    must exist to skip: a crash between the `performance` and `midi_source`
    stores must not permanently lose the byte-exact passthrough, so the retry
    re-reads the source asset and re-records what is missing (idempotent —
    same rel paths, upsert semantics)."""
    perf_recorded = ctx.has_artefact("performance")
    source_recorded = ctx.has_artefact("midi_source")
    if perf_recorded and source_recorded:
        return
    data = (ctx.cfg.data_dir / ctx.midi_source_rel_path()).read_bytes()
    base = f"projects/{ctx.run_project()}/runs/{ctx.run_id}"
    if not perf_recorded:
        document = parse_smf(data).document
        perf_rel = f"{base}/performance.json"
        store_bytes(
            ctx.cfg, perf_rel,
            document.model_dump_json(by_alias=True, exclude_none=True).encode(),
        )
        ctx.record_artefact("performance", perf_rel)
    if not source_recorded:
        # passthrough: the run's input MIDI preserved byte-exact ('midi' stays
        # the EXPORTED score MIDI — the two kinds must not collide)
        source_rel = f"{base}/source.mid"
        store_bytes(ctx.cfg, source_rel, data)
        ctx.record_artefact("midi_source", source_rel)


class PipelineInputError(Exception):
    """User-input rejection at a stage boundary. Carries a stable ``code`` the
    worker records on the run row (same contract as MidiImportError) so a bad
    override surfaces as a structured failure, never a bare 500."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _first_beat(document: PerformanceDocument, settings: dict) -> tuple[PerformanceDocument, list[str]]:
    """First-beat override: ``firstBeat`` names the performance-seconds
    timestamp where the score's beat 1 sits. Anything notated EARLIER is a
    lead-in (pickup into silence, wrong start, false starts) and is dropped
    from notation — counted and reported as FIRST_BEAT_DROPPED, never silent.

    Deliberate limitation (documented, not hidden): a true anacrusis measure
    (pickup notated BEFORE barline 1) needs anacrusis measure support in the
    canonical model, which does not exist yet — so a pickup set ending before
    ``firstBeat`` is dropped rather than re-barred. Pedal evidence is
    untouched: it is recorded evidence, not notation.

    Returns the (possibly filtered) document and the warnings to append."""
    raw = settings.get("firstBeat")
    if raw is None:
        return document, []
    first_beat = float(raw)
    kept = [n for n in document.notes if n.onset_sec >= first_beat]
    dropped = len(document.notes) - len(kept)
    if not kept:
        raise PipelineInputError(
            "FIRST_BEAT_DROPS_ALL",
            f"firstBeat {first_beat}s drops every note ({dropped}) — "
            "the override would leave an empty score",
        )
    if dropped == 0:
        return document, []
    warnings = [
        (
            f"FIRST_BEAT_DROPPED {dropped} note(s) before {first_beat}s: "
            "lead-in not notated (firstBeat override)"
        )
    ]
    return document.model_copy(update={"notes": kept}), warnings


def _build_score(ctx: PipelineContext, document: PerformanceDocument) -> CanonicalScore:
    settings = ctx.settings()
    document, first_beat_warnings = _first_beat(document, settings)
    _append_warnings(ctx, first_beat_warnings)
    mode = settings.get("mode", "composition")
    if mode == "performance":
        return _build_score_performance(ctx, document)
    from engines.deterministic.builder import DeterministicScoreBuilder

    bpm = settings.get("bpm")
    if bpm is None and document.tempo_hint is not None:
        bpm = document.tempo_hint.bpm
    if bpm is None:
        bpm = _DEFAULT_BPM
        _append_warnings(ctx, ["TEMPO_UNCERTAIN No clear pulse detected. Using 120 BPM."])
    if (
        document.source == "audio-engine"
        and settings.get("firstBeat") is None
        and document.notes
    ):
        phase = estimate_audio_phase(document.notes, float(bpm))
        if phase is not None:
            origin = min(note.onset_sec for note in document.notes)
            period = 60.0 / float(bpm)
            phase_error = (origin - phase + period / 2) % period - period / 2
            # A stray first attack or an upbeat can precede the dominant pulse.
            # Keep the original placement in that case; shifting it would make
            # later notes negative or silently redefine the pickup as beat one.
            if abs(phase_error) <= min(0.05, period * 0.07):
                document = document.model_copy(update={
                    "notes": [
                        note.model_copy(update={
                            "onset_sec": note.onset_sec - origin,
                            "offset_sec": note.offset_sec - origin,
                        })
                        for note in document.notes
                    ]
                })
    grid = settings.get("gridSubdivision") or 4
    builder = DeterministicScoreBuilder(grid_subdivision=int(grid))
    result = builder.build_score(
        document, MusicalSettings(mode="composition", metre="4/4", bpm=bpm)
    )
    _append_warnings(ctx, result.warnings)
    return result.score


def _build_score_performance(ctx: PipelineContext, document: PerformanceDocument) -> CanonicalScore:
    from engines.deterministic.performance_builder import build_score_from_tempo_map
    from services.pipeline.tempo import (
        estimate_tempo_map,
        exact_tempo_map,
        tempo_map_quality,
    )

    if document.tempo_events:
        # Use the MIDI file’s explicit tempo timeline when available.
        segments = exact_tempo_map(document)
    else:
        segments = estimate_tempo_map(document)
    # the auto-tempo gate decides whether the canonical
    # score carries tempoEvents (map-driven playback/exports) or falls back to
    # the fixed tempoMark; the verdict is published beside the map so the UI
    # mirrors the same decision instead of re-deriving it
    quality = tempo_map_quality(segments)
    if not quality.ok:
        _append_warnings(
            ctx,
            [f"TEMPO_MAP_UNTRUSTED automatic tempo disabled — {quality.reasons[0]}"],
        )
    result = build_score_from_tempo_map(
        document, segments, include_tempo_events=quality.ok
    )
    _append_warnings(ctx, result.warnings)
    # publish the tempo map as a first-class artefact
    base = f"projects/{ctx.run_project()}/runs/{ctx.run_id}"
    rel = f"{base}/tempo-map.json"
    store_bytes(ctx.cfg, rel, json.dumps(
        {"segments": [s.as_dict() for s in segments],
         "quality": quality.as_dict()},
        indent=1,
    ).encode())
    ctx.record_artefact("tempo_map", rel)
    return result.score


def _append_warnings(ctx: PipelineContext, warnings: list[str]) -> None:
    if not warnings:
        return
    manifest_rel = f"projects/{ctx.run_project()}/runs/{ctx.run_id}/manifest.json"
    manifest_path = ctx.cfg.data_dir / manifest_rel
    manifest: dict = (
        json.loads(manifest_path.read_text()) if manifest_path.exists() else {"warnings": []}
    )
    manifest.setdefault("warnings", []).extend(warnings)
    store_bytes(ctx.cfg, manifest_rel, json.dumps(manifest, indent=1).encode())


def _publish(ctx: PipelineContext, document: PerformanceDocument) -> None:
    score = ctx.score
    assert score is not None, "build_score must run before publish"
    base = f"projects/{ctx.run_project()}/runs/{ctx.run_id}"
    for kind, payload, name in (
        ("score", json.dumps(
            json.loads(score.model_dump_json(by_alias=True, exclude_none=True)), indent=1
        ).encode(), "score.json"),
        ("musicxml", export_musicxml(score).encode(), "score.musicxml"),
        ("midi", export_midi(score), "score.mid"),
    ):
        rel = f"{base}/{name}"
        store_bytes(ctx.cfg, rel, payload)
        ctx.record_artefact(kind, rel)

    # preserve warnings written by earlier stages (builder clamps/collisions)
    existing: dict = {}
    manifest_rel = f"{base}/manifest.json"
    if (ctx.cfg.data_dir / manifest_rel).exists():
        existing = json.loads((ctx.cfg.data_dir / manifest_rel).read_text())
    midi_sourced = ctx.is_midi_sourced()
    input_payload: dict = {
        "assetRelPath": ctx.note_source_rel_path(),
        "assetKind": "midi" if midi_sourced else "original",
    }
    if midi_sourced and ctx.audio_pair_rel_path() is not None:
        input_payload["pairedAudioRelPath"] = ctx.audio_pair_rel_path()
    manifest = {
        "engine": {"name": ctx.engine.name, "version": getattr(ctx.engine, "version", "unknown")},
        "settings": ctx.settings(),
        "input": input_payload,
        "scoreNotes": len(score.notes),
        "performanceNotes": len(document.notes),
        "timings": {"publishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "warnings": existing.get("warnings", []),
    }
    manifest_rel = f"{base}/manifest.json"
    store_bytes(ctx.cfg, manifest_rel, json.dumps(manifest, indent=1).encode())
    ctx.record_artefact("manifest", manifest_rel)
    ctx.conn.execute(
        "UPDATE runs SET manifest_rel_path = ?, status = 'succeeded',"
        " finished_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
        (manifest_rel, ctx.run_id),
    )
    record_event(ctx.conn, ctx.run_id, "succeeded", {})
    # retention: housekeeping runs after the run is already
    # terminal — a failed prune never fails a completed publish; the next
    # completion retries it. Protected runs (latest, unresolved edits) are
    # documented in services.api.storage.enforce_run_retention.
    try:
        enforce_run_retention(ctx.cfg, ctx.conn, ctx.run_project(), ctx.cfg.retention_runs)
    except (OSError, ValueError, sqlite3.Error):
        # swallowed deliberately: retention is opportunistic cleanup, and the
        # structured run record must not be rewritten after "succeeded"
        pass


def record_event(conn: sqlite3.Connection, run_id: str, event: str, payload: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO run_events (run_id, event, payload_json) VALUES (?, ?, ?)",
        (run_id, event, json.dumps(payload or {})),
    )


def _load_performance(ctx: PipelineContext) -> PerformanceDocument:
    rel = ctx.artefact_rel("performance")
    if not rel:
        raise RuntimeError(f"performance artefact missing for run {ctx.run_id}")
    return PerformanceDocument.model_validate(json.loads((ctx.cfg.data_dir / rel).read_text()))


def run_stage(ctx: PipelineContext, stage: str) -> None:
    if stage not in pipeline_stage_order(ctx.is_midi_sourced()):
        raise ValueError(f"unknown stage {stage} for this run")
    if stage == "midi_import":
        _midi_import(ctx)
    elif stage == "probe":
        _probe(ctx)
    elif stage == "normalise":
        _normalise(ctx)
    elif stage == "detect":
        _detect(ctx)
    elif stage == "build_score":
        document = _load_performance(ctx)
        ctx.score = _build_score(ctx, document)
    elif stage == "publish":
        document = _load_performance(ctx)
        # the publish stage event must precede the terminal 'succeeded' event,
        # or SSE clients that stop on the terminal never see the last stage
        ctx.advance_stage("publish")
        _publish(ctx, document)
        return
    ctx.advance_stage(stage)
