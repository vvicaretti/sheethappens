"""Runs routes: create/inspect runs, SSE stage events, artefact
content. SSE polls the runs table;
the API never executes the pipeline — the durable worker does."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.api.config import Config
from services.api.db import connect
from services.api.errors import ProblemError
from services.api.routers.projects import fetch_project
from services.api.storage import artefact_path

_SSE_POLL_SEC = 0.25
_SSE_MAX_SEC = 300.0  # safety bound; clients reconnect anyway


def _run_id() -> str:
    return f"r_{uuid.uuid4().hex[:16]}"


def _run_row(cfg: Config, run_id: str) -> dict | None:
    with connect(cfg) as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        keys = row.keys()
        return {k: row[k] for k in keys}


def _latest_asset(conn: sqlite3.Connection, pid: str, kind: str) -> dict | None:
    row = conn.execute(
        "SELECT id FROM media_assets WHERE project_id = ? AND kind = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (pid, kind),
    ).fetchone()
    return {"id": row["id"]} if row else None


def _public(row: dict) -> RunOut:
    return RunOut(
        id=row["id"],
        projectId=row["project_id"],
        assetId=row["asset_id"],
        midiAssetId=row["midi_asset_id"],
        status=row["status"],
        stage=row["stage"],
        attempts=row["attempts"],
        engine={"name": row["engine_name"], "version": row["engine_version"]},
        settings=json.loads(row["settings_json"]),
        errorCode=row["error_code"],
        errorMessage=row["error_message"],
        createdAt=row["created_at"],
        finishedAt=row["finished_at"],
    )


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    mode: str = Field(default="composition")
    bpm: float | None = Field(default=None, ge=20, le=400)
    grid_subdivision: int | None = Field(default=None, alias="gridSubdivision", ge=1, le=64)
    # first-beat override: performance-seconds timestamp
    # of the score's beat 1 — anything notated earlier is a lead-in and is
    # dropped (counted in a FIRST_BEAT_DROPPED warning, never silently).
    # Consumed by the pipeline's tempo/score builders (services/pipeline/
    # stages.py _first_beat); dropping EVERY note fails the run with
    # FIRST_BEAT_DROPS_ALL. The 1 h ceiling is a sanity bound, not musical.
    first_beat: float | None = Field(default=None, alias="firstBeat", ge=0, le=3600)

    @model_validator(mode="after")
    def _mode_known(self) -> RunCreate:
        if self.mode not in ("composition", "performance"):
            raise ValueError(f"unknown mode: {self.mode}")
        return self

    @model_validator(mode="after")
    def _grid_divides_tpq(self) -> RunCreate:
        if self.grid_subdivision is not None and 960 % self.grid_subdivision != 0:
            raise ValueError(f"gridSubdivision {self.grid_subdivision} must divide 960")
        return self


class RunCreated(BaseModel):
    id: str
    projectId: str
    status: str


class RunOut(BaseModel):
    id: str
    projectId: str
    assetId: str | None  # paired audio asset; None for MIDI-only takes (#22)
    midiAssetId: str | None  # MIDI note source; None for audio-only runs (#22)
    status: str
    stage: str
    attempts: int
    engine: dict[str, str | None]
    # persisted creation settings (mode/bpm/gridSubdivision) so clients can
    # reconstruct faithful retries and display what was requested
    settings: dict
    errorCode: str | None
    errorMessage: str | None
    createdAt: str
    finishedAt: str | None


def router(cfg: Config) -> APIRouter:
    r = APIRouter()

    @r.post(
        "/projects/{pid}/runs",
        status_code=201,
        response_model=RunCreated,
        responses={
            200: {
                "model": RunCreated,
                "description": "Idempotency-key hit: the stored run is replayed",
            },
        },
    )
    async def create_run(pid: str, body: RunCreate, response: Response) -> RunCreated:
        """Create a run; idempotent per (project, assets, settings).

        Binding rule: composition mode transcribes the latest
        `original` audio asset (409 when absent). Performance mode transcribes
        the latest `midi` asset as the note source (409 when absent) and, when
        the project also has an `original` audio asset, binds it as the PAIRED
        audio take for playback — `asset_id` keeps the audio semantics,
        `midi_asset_id` carries the note source. A MIDI-only performance run
        has a NULL asset_id.

        The idempotency key is UNIQUE on runs and covers BOTH asset ids plus
        settings, so a duplicate POST returns the already-stored run instead
        of erroring: fresh creation responds 201, a key hit responds 200 with
        the existing run's id/status (same body shape). This holds for every
        run state — a terminal run's stored response is replayed, per standard
        idempotency-key semantics. Uploading a new MIDI/audio asset changes
        the latest binding and therefore creates a genuinely new run.
        """
        with connect(cfg) as conn:
            if fetch_project(conn, pid) is None:
                raise ProblemError(404, "NOT_FOUND", "project not found")
            midi = _latest_asset(conn, pid, "midi") if body.mode == "performance" else None
            if body.mode == "performance" and midi is None:
                raise ProblemError(409, "VALIDATION_FAILED", "project has no uploaded MIDI asset")
            audio = _latest_asset(conn, pid, "original")
            if audio is None and body.mode == "composition":
                raise ProblemError(409, "VALIDATION_FAILED", "project has no uploaded asset")
            settings = {
                "mode": body.mode,
                "bpm": body.bpm,
                "gridSubdivision": body.grid_subdivision,
                "firstBeat": body.first_beat,
            }
            audio_id = audio["id"] if audio else "-"
            midi_id = midi["id"] if midi else "-"
            key = f"{pid}:{midi_id}:{audio_id}:{json.dumps(settings, sort_keys=True)}"

            def _existing() -> RunCreated | None:
                row = conn.execute(
                    "SELECT id, project_id, status FROM runs WHERE idempotency_key = ?",
                    (key,),
                ).fetchone()
                if row is None:
                    return None
                return RunCreated(id=row["id"], projectId=row["project_id"], status=row["status"])

            hit = _existing()
            if hit is not None:
                response.status_code = 200
                return hit
            run_id = _run_id()
            from engines.adapters.basic_pitch_engine import BasicPitchEngine

            engine = BasicPitchEngine()
            try:
                conn.execute(
                    "INSERT INTO runs (id, project_id, asset_id, midi_asset_id, status,"
                    " engine_name, engine_version, settings_json, idempotency_key)"
                    " VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                    (run_id, pid,
                     audio["id"] if audio else None,
                     midi["id"] if midi else None,
                     engine.name, engine.capabilities().get("version"),
                     json.dumps(settings), key),
                )
            except sqlite3.IntegrityError:
                # concurrent duplicate won the UNIQUE race — replay its row
                hit = _existing()
                if hit is None:
                    raise
                response.status_code = 200
                return hit
        return RunCreated(id=run_id, projectId=pid, status="queued")

    @r.get("/projects/{pid}/runs", response_model=list[RunOut])
    def list_runs(pid: str) -> list[RunOut]:
        with connect(cfg) as conn:
            if fetch_project(conn, pid) is None:
                raise ProblemError(404, "NOT_FOUND", "project not found")
            rows = conn.execute(
                "SELECT * FROM runs WHERE project_id = ? ORDER BY created_at DESC, id DESC",
                (pid,),
            ).fetchall()
            return [_public(row) for row in rows]

    @r.get("/runs/{run_id}", response_model=RunOut)
    def get_run(run_id: str) -> RunOut:
        row = _run_row(cfg, run_id)
        if row is None:
            raise ProblemError(404, "NOT_FOUND", "run not found")
        return _public(row)

    @r.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request) -> StreamingResponse:
        if _run_row(cfg, run_id) is None:
            raise ProblemError(404, "NOT_FOUND", "run not found")

        async def stream():
            last_event_id = 0
            elapsed = 0.0
            yield f"data: {json.dumps({'event': 'open', 'runId': run_id})}\n\n"
            while elapsed < _SSE_MAX_SEC:
                if await request.is_disconnected():
                    return
                with connect(cfg) as conn:
                    rows = conn.execute(
                        "SELECT id, event, payload_json FROM run_events"
                        " WHERE run_id = ? AND id > ? ORDER BY id",
                        (run_id, last_event_id),
                    ).fetchall()
                for row in rows:
                    last_event_id = row["id"]
                    payload = json.loads(row["payload_json"])
                    payload["event"] = row["event"]
                    yield f"data: {json.dumps(payload)}\n\n"
                    if row["event"] in ("succeeded", "failed", "cancelled"):
                        return
                await asyncio.sleep(_SSE_POLL_SEC)
                elapsed += _SSE_POLL_SEC
            yield f"data: {json.dumps({'event': 'timeout'})}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @r.get("/runs/{run_id}/artefacts/{kind}")
    def artefact(run_id: str, kind: str) -> Response:
        row = _run_row(cfg, run_id)
        if row is None:
            raise ProblemError(404, "NOT_FOUND", "run not found")
        with connect(cfg) as conn:
            art = conn.execute(
                "SELECT rel_path, checksum_sha256 FROM artefacts WHERE run_id = ? AND kind = ?",
                (run_id, kind),
            ).fetchone()
        if art is None:
            raise ProblemError(404, "NOT_FOUND", "artefact not found")
        try:
            full = artefact_path(cfg, art["rel_path"])
        except ValueError as exc:
            raise ProblemError(404, "NOT_FOUND", "artefact not found") from exc
        if not full.exists():
            raise ProblemError(404, "NOT_FOUND", "artefact not found")
        media = {
            "musicxml": "application/vnd.recordare.musicxml+xml",
            "midi": "audio/midi",  # exported score MIDI
            "midi_source": "audio/midi",  # byte-exact run input copy
            "normalised": "audio/wav",  # ffmpeg normalise output: WAV PCM16
            "pdf": "application/pdf",  # only served if an exporter profile recorded one
        }.get(kind, "application/json")
        return Response(
            content=full.read_bytes(),
            media_type=media,
            headers={"X-Checksum-Sha256": art["checksum_sha256"]},
        )

    return r
