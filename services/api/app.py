"""FastAPI app factory."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.types import Scope

from exporters import pdf as pdf_export
from services.api.config import Config
from services.api.db import connect, migrate
from services.api.errors import ProblemError, problem_handler
from services.api.middleware import (
    SecurityHeadersMiddleware,
    TokenAuthMiddleware,
    is_loopback_bind,
)
from services.api.routers import assets, pdf_exports, projects, revisions, runs

log = logging.getLogger("sheethappens.api")


class SPAStaticFiles(StaticFiles):
    """Static files for the built web app with SPA fallback.

    Unknown GET paths serve the SPA shell (`index.html`); paths under the API
    (and `/healthz`) are excluded so API routes keep their structured 404s
    instead of silently returning HTML.
    """

    def __init__(self, dist: Path) -> None:
        super().__init__(directory=dist, html=True)
        self.index_file = dist / "index.html"

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            # Mounted at "/", so `path` is the request path relative to root.
            if exc.status_code != 404 or path.startswith("api/") or path == "healthz":
                raise
            return await super().get_response("index.html", scope)


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config.from_env()
    with connect(cfg) as conn:
        migrate(conn)
    app = FastAPI(title="sheethappens", version="0.2.0", docs_url=None, redoc_url=None)
    app.state.config = cfg
    # Security defaults. Optional shared-secret token: when
    # SHEETRIGHT_API_TOKEN is set, mutating API routes require Bearer auth.
    # When unset, auth stays off — and a non-loopback bind is warned about at
    # startup.
    api_token = os.environ.get("SHEETRIGHT_API_TOKEN", "").strip()
    if api_token:
        app.add_middleware(TokenAuthMiddleware, token=api_token)
        log.info("API token auth enabled for mutating routes (SHEETRIGHT_API_TOKEN)")
    elif not is_loopback_bind(cfg.bind_host):
        log.warning(
            "API binds %s without SHEETRIGHT_API_TOKEN — mutating routes are "
            "reachable from the network. Bind 127.0.0.1 or set a token.",
            cfg.bind_host,
        )
    # Added last => outermost, so the headers also cover token-401 responses.
    app.add_middleware(SecurityHeadersMiddleware)
    # The API holds an engine handle for capabilities + inline-test driving;
    # the durable WORKER process builds its own engine instance.
    # SHEETRIGHT_ENGINE=fake selects the deterministic end-to-end test engine.
    if os.environ.get("SHEETRIGHT_ENGINE") == "fake":
        from services.api.testing import FakeEngine

        app.state.engine = FakeEngine()
    else:
        from engines.adapters.basic_pitch_engine import BasicPitchEngine

        app.state.engine = BasicPitchEngine()
    app.add_exception_handler(ProblemError, problem_handler)  # type: ignore[arg-type]

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # pydantic's 422s must speak the structured problem shape too
        first = exc.errors()[0] if exc.errors() else {}
        message = f"validation failed: {first.get('msg', 'invalid input')}"
        return JSONResponse(
            status_code=422,
            content={"code": "VALIDATION_FAILED", "message": message},
        )

    app.include_router(projects.router(cfg), prefix="/api/v1")
    app.include_router(assets.router(cfg), prefix="/api/v1")
    app.include_router(runs.router(cfg), prefix="/api/v1")
    # Register exports/pdf before the generic exports/{kind} route.
    app.include_router(pdf_exports.router(cfg), prefix="/api/v1")
    app.include_router(revisions.router(cfg), prefix="/api/v1")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/api/v1/system/capabilities")
    def capabilities() -> dict:
        engine = app.state.engine
        caps = engine.capabilities()
        # name comes from the engine OBJECT (every adapter carries a `name`
        # attribute) so it always matches the engine the version came from —
        # caps dicts don't reliably include it.
        return {
            "defaultEngine": {"name": engine.name, "version": caps.get("version")},
            "formats": caps.get("formats", []),
            "pedalSupported": bool(caps.get("supports_pedal", False)),
            # MIDI file import: note source for performance takes,
            # with sustain/soft/legato pedal evidence as raw CC events.
            "midiImport": {
                "enabled": True,
                "formats": ["mid", "midi"],
                "pedalEvidenceCc": [64, 66, 67],
            },
            # The client shows Download PDF when the MuseScore CLI is available.
            "pdfExport": pdf_export.backend_available(),
            "limits": {
                "maxUploadMb": cfg.max_upload_mb,
                "maxDurationSec": cfg.max_duration_sec,
            },
        }

    # Built web app serving. Mounted last so the API routers and
    # /healthz registered above keep precedence. Gated on the dist existing:
    # with no build present (or SHEETRIGHT_WEB_DIST pointed elsewhere) the
    # dev path stays vite on :53012 and unknown paths stay plain 404s.
    if cfg.web_dist is not None and (cfg.web_dist / "index.html").is_file():
        app.mount("/", SPAStaticFiles(cfg.web_dist), name="web")

    return app
