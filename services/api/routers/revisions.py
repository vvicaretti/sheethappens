"""Serve saved canonical score revisions with optimistic concurrency.

Listing revisions seeds the original from the published score artefact.
Edits apply against the newest revision and return REVISION_CONFLICT when
the parent or base version is stale. MusicXML and MIDI exports derive from
the requested revision on demand.

A repeated (run_id, client_op_id) returns the saved revision before checking
staleness, so retries still succeed after later saves advance the base.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import sqlite3
import uuid
import xml.etree.ElementTree as ET
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from engines.score import CanonicalScore
from exporters.midi import export_midi
from exporters.musicxml import export as export_musicxml
from services.api.config import Config
from services.api.db import connect
from services.api.edits import (
    EditOpError,
    apply_operations,
    parse_operations,
)
from services.api.errors import ProblemError
from services.api.musicxml_import import import_musicxml
from services.api.routers.runs import _run_row
from services.api.storage import artefact_path

_MEDIA = {
    "musicxml": "application/vnd.recordare.musicxml+xml",
    "midi": "audio/midi",
}

# Bounded export execution: the MusicXML/MIDI exporters are
# pure in-process functions, but the route still carries a hard ceiling so a
# pathological document cannot hang the request. A thread future cannot
# interrupt a running function — the timeout abandons it — which is safe for
# pure functions: they hold no locks and their result is discarded. The
# subprocess-backed PDF path (routers/pdf_exports.py) gets a real kill via
# subprocess.run(timeout=...) → PdfExportTimeout; both surface the same
# structured EXPORT_TIMEOUT problem response.
_EXPORT_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2)


def _bounded(fn, timeout_sec: float):
    try:
        return _EXPORT_POOL.submit(fn).result(timeout=timeout_sec)
    except concurrent.futures.TimeoutError as exc:  # == TimeoutError on 3.11+
        raise ProblemError(504, "EXPORT_TIMEOUT", "revision export timed out") from exc


def _revision_id() -> str:
    return f"sv_{uuid.uuid4().hex[:16]}"


class RevisionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    parent_revision_id: str = Field(alias="parentRevisionId", min_length=1)
    base_version: int = Field(alias="baseVersion", ge=1)
    operations: list[dict[str, Any]] = Field(min_length=1)
    # autosave retry key: one per pending batch,
    # reused verbatim on retry so the server replays instead of duplicating.
    # Optional — explicit (non-autosave) saves and the seeded original stay
    # key-less.
    client_op_id: str | None = Field(
        None, alias="clientOpId", pattern=r"^co_[0-9a-z]{8,}$"
    )


class RevisionRename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=100)


class RevisionOut(BaseModel):
    id: str
    runId: str
    parentRevisionId: str | None
    kind: str
    baseVersion: int
    schemaVersion: str
    createdAt: str
    name: str | None = None


class RevisionDetail(RevisionOut):
    canonical: dict[str, Any]


def _public(row: sqlite3.Row) -> RevisionOut:
    return RevisionOut(
        id=row["id"],
        runId=row["run_id"],
        parentRevisionId=row["parent_revision_id"],
        kind=row["kind"],
        baseVersion=row["base_version"],
        schemaVersion=row["schema_version"],
        createdAt=row["created_at"],
        name=row["name"],
    )


def _seed_original(cfg: Config, conn: sqlite3.Connection, run_id: str) -> None:
    """Create the run's 'original' revision from its published score artefact.

    Lazy (first revisions read), race-safe: the partial unique index on
    (run_id) WHERE kind='original' loses the race with a clear conscience.
    """
    row = conn.execute(
        "SELECT rel_path FROM artefacts WHERE run_id = ? AND kind = 'score'",
        (run_id,),
    ).fetchone()
    if row is None:
        raise ProblemError(
            409, "VALIDATION_FAILED", "run has no published score yet"
        )
    try:
        full = artefact_path(cfg, row["rel_path"])
        payload = full.read_text()
    except (ValueError, OSError) as exc:
        raise ProblemError(409, "VALIDATION_FAILED", "run score artefact unreadable") from exc
    try:
        doc = json.loads(payload)
        schema_version = str(doc["schemaVersion"])
    except (json.JSONDecodeError, KeyError) as exc:
        raise ProblemError(409, "VALIDATION_FAILED", "run score artefact invalid") from exc
    # the artefact was validated by the pipeline; CanonicalScore re-checks the
    # invariants before this document becomes a revision's baseline
    try:
        CanonicalScore.model_validate(doc)
    except Exception as exc:
        raise ProblemError(409, "VALIDATION_FAILED", "run score artefact invalid") from exc
    try:
        conn.execute(
            "INSERT INTO score_revisions (id, run_id, parent_revision_id, kind,"
            " canonical_json, base_version, schema_version)"
            " VALUES (?, ?, NULL, 'original', ?, 1, ?)",
            (_revision_id(), run_id, json.dumps(doc, indent=1), schema_version),
        )
    except sqlite3.IntegrityError:
        # concurrent seed won; its row is the original — nothing to do
        pass


def router(cfg: Config) -> APIRouter:
    r = APIRouter()

    @r.get("/runs/{run_id}/revisions", response_model=list[RevisionOut])
    def list_revisions(run_id: str) -> list[RevisionOut]:
        if _run_row(cfg, run_id) is None:
            raise ProblemError(404, "NOT_FOUND", "run not found")
        with connect(cfg) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                has_original = conn.execute(
                    "SELECT 1 FROM score_revisions WHERE run_id = ? AND kind = 'original'",
                    (run_id,),
                ).fetchone()
                if has_original is None:
                    _seed_original(cfg, conn, run_id)
                rows = conn.execute(
                    "SELECT * FROM score_revisions WHERE run_id = ?"
                    " ORDER BY base_version DESC",
                    (run_id,),
                ).fetchall()
                conn.execute("COMMIT")
            except ProblemError:
                conn.execute("ROLLBACK")
                raise
            except sqlite3.Error:
                conn.execute("ROLLBACK")
                raise
        return [_public(row) for row in rows]

    @r.post(
        "/runs/{run_id}/revisions",
        status_code=201,
        response_model=RevisionDetail,
        responses={
            200: {
                "model": None,
                "description": "Idempotent clientOpId hit: the stored revision is replayed",
            },
            409: {
                "model": None,
                "description": "REVISION_CONFLICT: stale baseVersion or parent no longer newest",
            },
        },
    )
    def create_revision(run_id: str, body: RevisionCreate, response: Response) -> RevisionDetail:
        if _run_row(cfg, run_id) is None:
            raise ProblemError(404, "NOT_FOUND", "run not found")
        try:
            ops = parse_operations(body.operations)
        except EditOpError as exc:
            raise ProblemError(422, "EDIT_VALIDATION_FAILED", exc.message) from exc
        with connect(cfg) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # idempotent autosave retry: the key decides BEFORE
                # the staleness checks — a lost-response retry re-validated
                # against a moved base would 409 a save that actually landed
                if body.client_op_id is not None:
                    replay = _replay_or_none(conn, run_id, body.client_op_id)
                    if replay is not None:
                        conn.execute("ROLLBACK")
                        response.status_code = 200
                        return replay
                parent = conn.execute(
                    "SELECT * FROM score_revisions WHERE id = ? AND run_id = ?",
                    (body.parent_revision_id, run_id),
                ).fetchone()
                if parent is None:
                    raise ProblemError(404, "NOT_FOUND", "parent revision not found")
                newest = conn.execute(
                    "SELECT MAX(base_version) FROM score_revisions WHERE run_id = ?",
                    (run_id,),
                ).fetchone()[0] or 0
                # optimistic concurrency: the client names the base
                # it edited against, and that base must still be the newest
                # revision — a concurrent save makes this save stale, 409, and
                # the client reloads instead of overwriting (never LWW)
                if parent["base_version"] != body.base_version:
                    raise ProblemError(
                        409,
                        "REVISION_CONFLICT",
                        f"stale baseVersion: revision {parent['id']} is base "
                        f"{parent['base_version']}, request named {body.base_version}",
                    )
                if newest != parent["base_version"]:
                    raise ProblemError(
                        409,
                        "REVISION_CONFLICT",
                        f"revision {parent['id']} is no longer the newest (base "
                        f"{newest} exists); reload before editing",
                    )
                try:
                    parent_score = CanonicalScore.model_validate_json(parent["canonical_json"])
                except Exception as exc:
                    raise ProblemError(
                        409, "VALIDATION_FAILED", "parent revision document invalid"
                    ) from exc
                try:
                    edited, _inverses = apply_operations(parent_score, ops)
                except EditOpError as exc:
                    raise ProblemError(422, "EDIT_VALIDATION_FAILED", exc.message) from exc
                canonical_json = json.dumps(
                    json.loads(edited.model_dump_json(by_alias=True, exclude_none=True)),
                    indent=1,
                )
                revision_id = _revision_id()
                try:
                    conn.execute(
                        "INSERT INTO score_revisions (id, run_id, parent_revision_id, kind,"
                        " canonical_json, base_version, schema_version, client_op_id)"
                        " VALUES (?, ?, ?, 'edit', ?, ?, ?, ?)",
                        (
                            revision_id,
                            run_id,
                            parent["id"],
                            canonical_json,
                            newest + 1,
                            parent["schema_version"],
                            body.client_op_id,
                        ),
                    )
                except sqlite3.IntegrityError:
                    # a concurrent duplicate of the SAME clientOpId won the
                    # unique-index race — replay its row (its ops are already
                    # applied; ours must not apply twice)
                    if body.client_op_id is None:
                        raise
                    conn.execute("ROLLBACK")
                    replay = _replay_or_none(conn, run_id, body.client_op_id)
                    if replay is None:
                        raise
                    response.status_code = 200
                    return replay
                row = conn.execute(
                    "SELECT * FROM score_revisions WHERE id = ?", (revision_id,)
                ).fetchone()
                conn.execute("COMMIT")
            except ProblemError:
                conn.execute("ROLLBACK")
                raise
            except sqlite3.Error:
                conn.execute("ROLLBACK")
                raise
        return RevisionDetail(
            **_public(row).model_dump(),
            canonical=json.loads(row["canonical_json"]),
        )

    @r.post("/runs/{run_id}/revisions/{parent_id}/musicxml", status_code=201,
            response_model=RevisionOut)
    async def upload_musicxml(run_id: str, parent_id: str, request: Request) -> RevisionOut:
        parent = await run_in_threadpool(_revision, cfg, run_id, parent_id)
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > min(cfg.max_upload_mb, 5) * 1024 * 1024:
                raise ProblemError(413, "AUDIO_LIMIT_EXCEEDED", "MusicXML exceeds the upload limit")
            payload.extend(chunk)
        return await run_in_threadpool(save_import, run_id, parent, bytes(payload))

    def save_import(run_id: str, parent: sqlite3.Row, payload: bytes) -> RevisionOut:
        previous = CanonicalScore.model_validate_json(parent["canonical_json"])
        try:
            score = import_musicxml(payload, previous)
        except (ValueError, ET.ParseError, OverflowError, ZeroDivisionError) as exc:
            raise ProblemError(422, "VALIDATION_FAILED", f"Could not import MusicXML: {exc}") from exc
        with connect(cfg) as conn:
            rows = conn.execute(
                "INSERT INTO score_revisions (id, run_id, parent_revision_id, kind,"
                " canonical_json, base_version, schema_version, name)"
                " SELECT ?, run_id, id, 'edit', ?, base_version + 1, schema_version, ?"
                " FROM score_revisions WHERE id = ? AND run_id = ?"
                " AND base_version = (SELECT MAX(base_version) FROM score_revisions WHERE run_id = ?)"
                " RETURNING *",
                (_revision_id(), score.model_dump_json(by_alias=True), "MuseScore import",
                 parent["id"], run_id, run_id),
            ).fetchall()
        if not rows:
            raise ProblemError(409, "REVISION_CONFLICT", "Reload the latest revision before importing.")
        return _public(rows[0])

    @r.patch("/runs/{run_id}/revisions/{revision_id}", response_model=RevisionOut)
    def rename_revision(run_id: str, revision_id: str, body: RevisionRename) -> RevisionOut:
        with connect(cfg) as conn:
            row = conn.execute(
                "UPDATE score_revisions SET name = ? WHERE run_id = ? AND id = ? RETURNING *",
                (body.name.strip() or None, run_id, revision_id),
            ).fetchall()
        if not row:
            raise ProblemError(404, "NOT_FOUND", "revision not found")
        return _public(row[0])

    @r.get("/runs/{run_id}/revisions/{revision_id}/document")
    def revision_document(run_id: str, revision_id: str) -> Response:
        row = _revision(cfg, run_id, revision_id)
        return Response(
            content=row["canonical_json"], media_type="application/json"
        )

    @r.get("/runs/{run_id}/revisions/{revision_id}/exports/{kind}")
    def revision_export(run_id: str, revision_id: str, kind: str) -> Response:
        row = _revision(cfg, run_id, revision_id)
        if kind not in _MEDIA:
            raise ProblemError(404, "NOT_FOUND", "export kind not found")
        try:
            score = CanonicalScore.model_validate_json(row["canonical_json"])
            payload = _bounded(
                lambda: (
                    export_musicxml(score).encode()
                    if kind == "musicxml"
                    else export_midi(score)
                ),
                cfg.export_timeout_sec,
            )
        except ProblemError:
            raise
        except Exception as exc:
            raise ProblemError(500, "EXPORT_FAILED", "revision export failed") from exc

        return Response(
            content=payload,
            media_type=_MEDIA[kind],
            headers={"X-Checksum-Sha256": hashlib.sha256(payload).hexdigest()},
        )

    def _replay_or_none(
        conn: sqlite3.Connection, run_id: str, client_op_id: str
    ) -> RevisionDetail | None:
        row = conn.execute(
            "SELECT * FROM score_revisions WHERE run_id = ? AND client_op_id = ?",
            (run_id, client_op_id),
        ).fetchone()
        if row is None:
            return None
        return RevisionDetail(
            **_public(row).model_dump(),
            canonical=json.loads(row["canonical_json"]),
        )

    def _revision(cfg_: Config, run_id: str, revision_id: str) -> sqlite3.Row:
        if _run_row(cfg_, run_id) is None:
            raise ProblemError(404, "NOT_FOUND", "run not found")
        with connect(cfg_) as conn:
            row = conn.execute(
                "SELECT * FROM score_revisions WHERE id = ? AND run_id = ?",
                (revision_id, run_id),
            ).fetchone()
        if row is None:
            raise ProblemError(404, "NOT_FOUND", "revision not found")
        return row

    return r
