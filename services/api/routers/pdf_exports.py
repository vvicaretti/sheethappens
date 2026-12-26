"""On-demand PDF export of a saved revision.

Serves ``GET /runs/{run_id}/revisions/{revision_id}/exports/pdf`` from the
revision's canonical JSON, mirroring the MusicXML/MIDI regeneration contract in
services/api/routers/revisions.py (lazy per-request derivation; the artefact
namespace stays keyed by run, revisions only ever derive on read).

This is a separate literal-path router registered BEFORE the revisions router
so it wins over that router's generic ``exports/{kind}`` match without touching
the revision-editing code. There is no publish-time pdf artefact: publish must
not depend on an external notation binary, and the artefact would freeze the
original score instead of the saved revision.

With no MuseScore CLI on the server the route answers 404 EXPORT_UNAVAILABLE —
the same story /system/capabilities tells via ``pdfExport: false``, so the
client never shows the button in the first place.
"""

from __future__ import annotations

import hashlib
import sqlite3

from fastapi import APIRouter
from fastapi.responses import Response

from engines.score import CanonicalScore
from exporters import pdf as pdf_export
from exporters.musicxml import export as export_musicxml
from services.api.config import Config
from services.api.db import connect
from services.api.errors import ProblemError
from services.api.routers.runs import _run_row

PDF_MEDIA_TYPE = "application/pdf"
PDF_FOOTER_CREDIT = "Generated with Sheet Happens"


def router(cfg: Config) -> APIRouter:
    r = APIRouter()

    @r.get("/runs/{run_id}/revisions/{revision_id}/exports/pdf")
    def revision_pdf_export(run_id: str, revision_id: str) -> Response:
        row = _revision_row(cfg, run_id, revision_id)
        if not pdf_export.backend_available():
            # matches the capabilities story: pdfExport false → the client
            # hides the button; a direct hit still gets a structured 404
            raise ProblemError(
                404,
                "EXPORT_UNAVAILABLE",
                "pdf export unavailable: no MuseScore CLI on the server"
                " (capabilities report pdfExport false)",
            )
        try:
            score = CanonicalScore.model_validate_json(row["canonical_json"])
            # route-level ceiling: the conversion subprocess
            # is killed at the configured timeout instead of hanging the
            # request/worker; the structured 504 replaces the raw expiry
            payload = pdf_export.export_pdf(
                export_musicxml(score, footer_credit=PDF_FOOTER_CREDIT),
                timeout_sec=cfg.export_timeout_sec,
            )
        except pdf_export.PdfExportTimeout as exc:
            raise ProblemError(
                504, "EXPORT_TIMEOUT", "pdf export timed out", detail=str(exc)
            ) from exc
        except ProblemError:
            raise
        except Exception as exc:
            raise ProblemError(500, "EXPORT_FAILED", "revision export failed") from exc
        return Response(
            content=payload,
            media_type=PDF_MEDIA_TYPE,
            headers={"X-Checksum-Sha256": hashlib.sha256(payload).hexdigest()},
        )

    return r


def _revision_row(cfg: Config, run_id: str, revision_id: str) -> sqlite3.Row:
    """Same lookup semantics as revisions.py (no lazy seed: the list route
    seeds the run's 'original'; direct reads of unknown revisions stay 404)."""
    if _run_row(cfg, run_id) is None:
        raise ProblemError(404, "NOT_FOUND", "run not found")
    with connect(cfg) as conn:
        row = conn.execute(
            "SELECT canonical_json FROM score_revisions WHERE id = ? AND run_id = ?",
            (revision_id, run_id),
        ).fetchone()
    if row is None:
        raise ProblemError(404, "NOT_FOUND", "revision not found")
    return row
