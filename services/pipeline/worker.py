"""Claim queued runs and resume expired leases from the last completed stage."""

from __future__ import annotations

import sqlite3
import time
import uuid
from collections.abc import Callable

from services.api.config import Config
from services.api.db import connect, migrate
from services.api.errors import ProblemError
from services.pipeline.stages import PipelineContext, pipeline_stage_order, record_event, run_stage

_ATTEMPTS_CAP = 3
_LEASE_SECONDS = 60.0


def make_context(cfg: Config, conn: sqlite3.Connection, run_id: str, engine) -> PipelineContext:
    return PipelineContext(cfg=cfg, conn=conn, run_id=run_id, engine=engine)


class Worker:
    def __init__(
        self,
        cfg: Config,
        engine,
        owner: str | None = None,
        clock: Callable[[], float] | None = None,
        lease_seconds: float = _LEASE_SECONDS,
        attempts_cap: int = _ATTEMPTS_CAP,
    ):
        with connect(cfg) as conn:
            migrate(conn)
        self.cfg = cfg
        self.engine = engine
        self.owner = owner or f"worker-{uuid.uuid4().hex[:8]}"
        self.clock = clock or time.time
        self.lease_seconds = lease_seconds
        self.attempts_cap = attempts_cap
        self.current_run: str | None = None

    # -- claim ---------------------------------------------------------------

    def claim(self) -> str | None:
        """Atomically claim the oldest queued run; None when nothing is claimable."""
        return self.claim_run(None)

    def claim_run(self, run_id: str | None) -> str | None:
        """Atomically claim a specific run, or the oldest queued one when None."""
        now = self.clock()
        expires = now + self.lease_seconds
        with connect(self.cfg) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if run_id is None:
                row = conn.execute(
                    "SELECT id FROM runs WHERE status = 'queued'"
                    " ORDER BY created_at, id LIMIT 1"  # id: deterministic tiebreak
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id FROM runs WHERE id = ? AND status = 'queued'", (run_id,)
                ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return None
            run_id = row["id"]
            attempts = conn.execute(
                "SELECT attempts FROM runs WHERE id = ?", (run_id,)
            ).fetchone()["attempts"]
            if attempts >= self.attempts_cap:
                conn.execute(
                    "UPDATE runs SET status = 'failed', error_code = ?,"
                    " error_message = ?, finished_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                    " WHERE id = ?",
                    ("ENGINE_UNAVAILABLE", f"attempts cap {self.attempts_cap} reached", run_id),
                )
                # terminal event for SSE clients — without it they never see
                # the run end (same contract as the _fail() stage path)
                record_event(
                    conn, run_id, "failed",
                    {"errorCode": "ENGINE_UNAVAILABLE",
                     "message": f"attempts cap {self.attempts_cap} reached"},
                )
                conn.execute("COMMIT")
                return None
            conn.execute(
                "UPDATE runs SET status = 'claimed', lease_owner = ?,"
                " lease_expires_at = ?, heartbeat_at = ?, attempts = attempts + 1"
                " WHERE id = ? AND status = 'queued'",
                (self.owner, f"{expires:.3f}", f"{now:.3f}", run_id),
            )
            conn.execute("COMMIT")
        self.current_run = run_id
        return run_id

    # -- execution -----------------------------------------------------------

    def execute(self, max_stages: int | None = None) -> None:
        """Run stages from the recorded checkpoint. `max_stages` simulates a
        crash mid-pipeline in tests."""
        assert self.current_run is not None, "claim() first"
        run_id = self.current_run
        with connect(self.cfg) as conn:
            ctx = make_context(self.cfg, conn, run_id, self.engine)
            stage_row = conn.execute(
                "SELECT stage, status, midi_asset_id FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            stage = stage_row["stage"]
            order = pipeline_stage_order(stage_row["midi_asset_id"] is not None)
            try:
                if stage not in order or stage == "publish":
                    stage = order[0] if stage == "queued" else stage
                index = order.index(stage) if stage in order else 0
                for done, next_stage in enumerate(order[index:]):
                    if max_stages is not None and done >= max_stages:
                        return  # simulated crash: stage checkpoint stays
                    run_stage(ctx, next_stage)
            except Exception as exc:  # noqa: BLE001 - worker boundary: record + continue
                self._fail(conn, run_id, exc)
            finally:
                self.current_run = None

    def _fail(self, conn: sqlite3.Connection, run_id: str, exc: Exception) -> None:
        code = getattr(exc, "code", None) or (
            "ENGINE_UNAVAILABLE"
            if isinstance(exc, ProblemError) and exc.code == "ENGINE_UNAVAILABLE"
            else "ENGINE_UNAVAILABLE"
            if "engine" in str(exc).lower()
            else "INTERNAL_ERROR"
        )
        conn.execute(
            "UPDATE runs SET status = 'failed', error_code = ?, error_message = ?,"
            " finished_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
            (code, str(exc)[:300], run_id),
        )
        record_event(conn, run_id, "failed", {"errorCode": code, "message": str(exc)[:300]})

    # -- lease maintenance ---------------------------------------------------

    def heartbeat(self) -> None:
        assert self.current_run is not None, "claim() first"
        now = self.clock()
        with connect(self.cfg) as conn:
            conn.execute(
                "UPDATE runs SET heartbeat_at = ?,"
                " lease_expires_at = ? WHERE id = ? AND lease_owner = ?",
                (f"{now:.3f}", f"{now + self.lease_seconds:.3f}",
                 self.current_run, self.owner),
            )

    # -- recovery ------------------------------------------------------------

    def recover(self) -> list[str]:
        """Re-queue runs whose leases expired; count an attempt for the retry
        policy. Returns the recovered run ids."""
        now = self.clock()
        with connect(self.cfg) as conn:
            rows = conn.execute(
                "SELECT id FROM runs WHERE status IN ('claimed', 'running')"
                " AND CAST(lease_expires_at AS REAL) < ?",
                (now,),
            ).fetchall()
            recovered = [row["id"] for row in rows]
            conn.execute(
                "UPDATE runs SET status = 'queued', lease_owner = NULL,"
                " lease_expires_at = NULL WHERE status IN ('claimed', 'running')"
                " AND CAST(lease_expires_at AS REAL) < ?",
                (now,),
            )
        return recovered
