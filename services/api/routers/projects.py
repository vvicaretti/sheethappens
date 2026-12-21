"""Project CRUD routes."""

from __future__ import annotations

import shutil
import sqlite3
import uuid

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from services.api.config import Config
from services.api.db import connect
from services.api.errors import DELETE_INCOMPLETE, ProblemError
from services.api.storage import artefact_path, referenced_rel_paths

_MAX_TITLE = 200


class ProjectCreate(BaseModel):
    title: str | None = Field(default=None, max_length=_MAX_TITLE)


class ProjectOut(BaseModel):
    id: str
    title: str | None
    createdAt: str
    updatedAt: str


def _project_id() -> str:
    return f"p_{uuid.uuid4().hex[:16]}"


def _project(row: sqlite3.Row) -> ProjectOut:
    return ProjectOut(
        id=row["id"], title=row["title"],
        createdAt=row["created_at"], updatedAt=row["updated_at"],
    )


def fetch_project(conn: sqlite3.Connection, pid: str) -> ProjectOut | None:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return _project(row) if row is not None else None


def router(cfg: Config) -> APIRouter:
    r = APIRouter()

    @r.post("/projects", status_code=201, response_model=ProjectOut)
    def create_project(body: ProjectCreate) -> ProjectOut:
        with connect(cfg) as conn:
            pid = _project_id()
            conn.execute("INSERT INTO projects (id, title) VALUES (?, ?)", (pid, body.title))
            project = fetch_project(conn, pid)
        assert project is not None
        return project

    @r.get("/projects", response_model=list[ProjectOut])
    def list_projects() -> list[ProjectOut]:
        with connect(cfg) as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY created_at DESC"
            ).fetchall()
            return [_project(row) for row in rows]

    @r.get("/projects/{pid}", response_model=ProjectOut)
    def get_one(pid: str) -> ProjectOut:
        with connect(cfg) as conn:
            project = fetch_project(conn, pid)
        if project is None:
            raise ProblemError(404, "NOT_FOUND", "project not found")
        return project

    @r.delete("/projects/{pid}", status_code=204)
    def delete_project(pid: str) -> Response:
        """Delete referenced files before cascading the database delete.

        Keeping the row until unlink succeeds lets a retry find the remaining
        files. Sweep the directory afterwards to catch unreferenced uploads.
        """
        with connect(cfg) as conn:
            exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone()
            if exists is None:
                raise ProblemError(404, "NOT_FOUND", "project not found")
            try:
                for rel in referenced_rel_paths(conn, pid):
                    artefact_path(cfg, rel).unlink(missing_ok=True)
            except (OSError, ValueError) as exc:
                raise ProblemError(
                    500, "INTERNAL_ERROR", "project file cleanup failed", detail=str(exc)
                ) from exc
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
            if cur.rowcount == 0:  # raced away mid-cleanup
                raise ProblemError(404, "NOT_FOUND", "project not found")
        # outside the DB transaction: sweep the project dir itself — covers
        # unreferenced leftovers (crashed .part writes, orphan tmp uploads)
        # that no rel path in the DB points at
        project_dir = cfg.data_dir / "projects" / pid
        if project_dir.exists():
            shutil.rmtree(project_dir, ignore_errors=True)
        if project_dir.exists():
            raise ProblemError(
                500,
                DELETE_INCOMPLETE,
                "project deleted but its files could not be removed",
                detail=f"leftover directory: {project_dir}",
            )
        return Response(status_code=204)

    return r
