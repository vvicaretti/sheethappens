"""Asset routes: streamed upload + content serving.

Upload is binary multipart, streamed to disk with a size cap;
checksums and relative paths only; content endpoint is traversal-proof.
"""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Request, Response

from services.api.config import Config
from services.api.db import connect
from services.api.errors import ProblemError
from services.api.routers.projects import fetch_project
from services.api.storage import artefact_path, promote, stage_upload

_SAFE_EXT = re.compile(r"^[A-Za-z0-9]{1,8}$")
_MIDI_EXTS = frozenset({"mid", "midi"})


def _asset_id() -> str:
    return f"a_{uuid.uuid4().hex[:16]}"


def _classify(filename: str | None) -> tuple[str, str]:
    """(extension, asset kind) from the server-side allowlist context; browser
    MIME types are never trusted — for audio the probe and
    for MIDI the importer decide the real container. A `.mid`/`.midi` upload is
    a `midi` asset; everything else stays a permissive `original`
    audio upload whose kind is confirmed downstream."""
    name = (filename or "").rsplit(".", 1)[-1].lower()
    if name and _SAFE_EXT.fullmatch(name):
        return name, ("midi" if name in _MIDI_EXTS else "original")
    return "bin", "original"


def router(cfg: Config) -> APIRouter:
    r = APIRouter()

    @r.post("/projects/{pid}/assets", status_code=201)
    async def upload_asset(pid: str, request: Request) -> dict:
        with connect(cfg) as conn:
            if fetch_project(conn, pid) is None:
                raise ProblemError(404, "NOT_FOUND", "project not found")

        filename = request.headers.get("x-filename")
        ext, kind = _classify(filename)
        max_bytes = cfg.max_upload_mb * 1024 * 1024

        async def chunks():
            async for chunk in request.stream():
                yield chunk

        try:
            staged = await stage_upload(cfg, chunks(), max_bytes)
        except ValueError as exc:
            raise ProblemError(413, "AUDIO_LIMIT_EXCEEDED", str(exc)) from exc

        aid = _asset_id()
        rel = promote(
            cfg,
            staged,
            f"projects/{pid}/assets/{aid}/original.{ext}",
        )
        with connect(cfg) as conn:
            conn.execute(
                "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
                " VALUES (?, ?, ?, ?, ?)",
                (aid, pid, kind, rel, staged.checksum),
            )
        return {
            "id": aid,
            "projectId": pid,
            "kind": kind,
            "checksumSha256": staged.checksum,
            "sizeBytes": staged.size,
        }

    @r.get("/assets/{aid}/content")
    def asset_content(aid: str) -> Response:
        with connect(cfg) as conn:
            row = conn.execute(
                "SELECT rel_path, checksum_sha256 FROM media_assets WHERE id = ?", (aid,)
            ).fetchone()
        if row is None:
            raise ProblemError(404, "NOT_FOUND", "asset not found")
        try:
            full = artefact_path(cfg, row["rel_path"])
        except ValueError as exc:
            raise ProblemError(500, "INTERNAL_ERROR", "artefact path invalid") from exc
        if not full.exists():
            raise ProblemError(404, "NOT_FOUND", "asset content missing")
        return Response(
            content=full.read_bytes(),
            media_type="application/octet-stream",
            headers={"X-Checksum-Sha256": row["checksum_sha256"]},
        )

    return r
