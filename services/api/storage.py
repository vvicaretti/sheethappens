"""Artefact storage: relative paths in the DB, generated file
names, atomic promotion, traversal-proof resolution."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from collections.abc import AsyncIterable, Iterable
from dataclasses import dataclass
from pathlib import Path

from services.api.config import Config


def artefact_path(cfg: Config, rel_path: str) -> Path:
    """Resolve a DB-relative path under the data dir; refuse traversal."""
    root = cfg.data_dir.resolve()
    candidate = (root / rel_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"path traversal rejected: {rel_path!r}")
    return candidate


def referenced_rel_paths(
    conn: sqlite3.Connection, project_id: str | None = None
) -> list[str]:
    """Every file path the DB references, deduplicated.

    Covers the three write surfaces — media_assets, artefacts, and the runs
    manifest pointer (same file as the 'manifest' artefact, UNION dedupes).
    Scoped to one project for delete-time file cleanup (routers/projects.py);
    scope=None returns all referenced paths for backup (scripts/backup.py).
    """
    if project_id is None:
        rows = conn.execute(
            "SELECT rel_path FROM media_assets"
            " UNION SELECT a.rel_path FROM artefacts a"
            " UNION SELECT r.manifest_rel_path FROM runs r"
            " WHERE r.manifest_rel_path IS NOT NULL"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT rel_path FROM media_assets WHERE project_id = ?"
            " UNION SELECT a.rel_path FROM artefacts a"
            " JOIN runs r ON r.id = a.run_id WHERE r.project_id = ?"
            " UNION SELECT r.manifest_rel_path FROM runs r"
            " WHERE r.project_id = ? AND r.manifest_rel_path IS NOT NULL",
            (project_id, project_id, project_id),
        ).fetchall()
    return sorted(row["rel_path"] for row in rows)


def checksum_stream(chunks: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class StagedUpload:
    path: Path
    size: int
    checksum: str


async def stage_upload(
    cfg: Config, chunks: Iterable[bytes] | AsyncIterable[bytes], max_bytes: int
) -> StagedUpload:
    """Stream chunks to data/tmp/, enforcing the size cap; caller promotes.

    Accepts sync or async chunk iterables (the API streams request bodies)."""
    tmp_dir = cfg.data_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"upload-{os.getpid()}-{os.urandom(6).hex()}"
    digest = hashlib.sha256()
    size = 0
    try:
        with tmp.open("wb") as f:
            if hasattr(chunks, "__aiter__"):
                async for chunk in chunks:  # type: ignore[union-attr]
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"upload exceeds limit of {max_bytes} bytes")
                    digest.update(chunk)
                    f.write(chunk)
            else:
                for chunk in chunks:
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"upload exceeds limit of {max_bytes} bytes")
                    digest.update(chunk)
                    f.write(chunk)
    except BaseException:
        # every failure path must clean up: a size-cap ValueError, a client
        # disconnect mid-stream (ClientDisconnect / cancelled iteration), or
        # anything else — otherwise the staged tmp file leaks on disk
        tmp.unlink(missing_ok=True)
        raise
    return StagedUpload(path=tmp, size=size, checksum=digest.hexdigest())


def promote(cfg: Config, staged: StagedUpload, rel_path: str) -> str:
    """Atomically move a staged upload to its final artefact path."""
    full = artefact_path(cfg, rel_path)
    full.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staged.path, full)  # same filesystem: atomic
    return rel_path


def store_bytes(cfg: Config, rel_path: str, payload: bytes) -> str:
    """Small-artefact convenience: write via temp + atomic rename."""
    full = artefact_path(cfg, rel_path)
    full.parent.mkdir(parents=True, exist_ok=True)
    tmp = full.with_suffix(full.suffix + ".part")
    tmp.write_bytes(payload)
    os.replace(tmp, full)
    return rel_path


def sweep_stale_tmp(cfg: Config, ttl_sec: float, now: float | None = None) -> list[str]:
    """Delete ``data/tmp/upload-*`` files older than ``ttl_sec``.

    stage_upload unlinks its temp file on every in-process failure path, but a
    SIGKILL mid-upload leaves the file behind with no owner — only a sweep
    reclaims it. The sweep matches exactly the stage_upload naming scheme
    (``upload-*``): promoted artefacts live under ``projects/``, never in
    ``tmp/``, and any other tmp content is left alone. Returns the removed
    file names. Best-effort: a file that vanishes or cannot be unlinked mid
    sweep (a live writer racing us) is skipped, never raised.
    """
    tmp_dir = cfg.data_dir / "tmp"
    if not tmp_dir.is_dir():
        return []
    now = time.time() if now is None else now
    removed: list[str] = []
    for candidate in tmp_dir.glob("upload-*"):
        try:
            if not candidate.is_file():
                continue
            if now - candidate.stat().st_mtime <= ttl_sec:
                continue  # young file: in-flight or recently staged upload
            candidate.unlink()
            removed.append(candidate.name)
        except OSError:  # raced with a live writer; the next sweep retries
            continue
    return removed


def run_rel_paths(conn: sqlite3.Connection, run_id: str) -> list[str]:
    """File paths one run owns: its artefacts plus the manifest pointer
    (runs.manifest_rel_path is the same file as the 'manifest' artefact;
    media assets are project-scoped and possibly shared across runs, so they
    are intentionally excluded here)."""
    rels = {
        row["rel_path"]
        for row in conn.execute("SELECT rel_path FROM artefacts WHERE run_id = ?", (run_id,))
    }
    row = conn.execute(
        "SELECT manifest_rel_path FROM runs WHERE id = ?", (run_id,)
    ).fetchone()
    if row is not None and row["manifest_rel_path"]:
        rels.add(row["manifest_rel_path"])
    return sorted(rels)


def enforce_run_retention(
    cfg: Config, conn: sqlite3.Connection, project_id: str, keep: int
) -> list[str]:
    """Artefact retention: keep at most ``keep`` completed
    runs per project, pruning the oldest ones with their artefacts.

    Rules:
    - ``keep <= 0`` means unlimited — the knob only ever shrinks, never grows.
    - Only runs in a terminal status ('succeeded' / 'failed' / 'cancelled')
      are counted and pruned; queued/claimed/running runs are never touched.
    - Runs are ordered by COALESCE(finished_at, created_at) DESC, id DESC, so
      the just-completed run is the newest and always survives (a project's
      LATEST run is never pruned, regardless of ``keep``).
    - A run with unresolved edits is never pruned: any score_revisions row
      created at or after the run's finish is user work layered on the
      published score (revisions can only be seeded after publish; the
      inclusive comparison absorbs same-second clock ties), so pruning the
      run would destroy revisions the user can still open. Such a run stays
      and simply does not count toward the quota.

    Deletion order reuses the project-deletion hardening's contract
    (routers/projects.py): files first, then rows — a failed unlink aborts
    before the run row is removed, so a retry tolerates already-removed
    files (unlink with missing_ok). The row delete cascades to the run's
    artefacts, run_events and score_revisions (FK ON DELETE CASCADE).
    Returns the pruned run ids.
    """
    if keep <= 0:
        return []
    rows = conn.execute(
        "SELECT r.id,"
        " (SELECT COUNT(*) FROM score_revisions sv WHERE sv.run_id = r.id"
        "  AND sv.created_at >= COALESCE(r.finished_at, r.created_at)) AS unresolved"
        " FROM runs r WHERE r.project_id = ?"
        " AND r.status IN ('succeeded', 'failed', 'cancelled')"
        " ORDER BY COALESCE(r.finished_at, r.created_at) DESC, r.id DESC",
        (project_id,),
    ).fetchall()
    pruned: list[str] = []
    for row in rows[keep:]:
        if row["unresolved"]:
            continue
        run_id = row["id"]
        for rel in run_rel_paths(conn, run_id):
            artefact_path(cfg, rel).unlink(missing_ok=True)
        conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        pruned.append(run_id)
    return pruned
