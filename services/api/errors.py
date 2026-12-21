"""Structured problem responses: stable codes, no tracebacks or
host paths in user-facing output. Diagnostic detail stays in server logs."""

from __future__ import annotations

import logging

from fastapi import Request
from fastapi.responses import JSONResponse

log = logging.getLogger("sheethappens.api")

# Stable error codes. Extending is additive; codes are contracts.
AUDIO_DECODE_FAILED = "AUDIO_DECODE_FAILED"
AUDIO_LIMIT_EXCEEDED = "AUDIO_LIMIT_EXCEEDED"
MODEL_NOT_INSTALLED = "MODEL_NOT_INSTALLED"
ENGINE_UNAVAILABLE = "ENGINE_UNAVAILABLE"
EDIT_VALIDATION_FAILED = "EDIT_VALIDATION_FAILED"
REVISION_CONFLICT = "REVISION_CONFLICT"
EXPORT_FAILED = "EXPORT_FAILED"
EXPORT_TIMEOUT = "EXPORT_TIMEOUT"
NOT_FOUND = "NOT_FOUND"
VALIDATION_FAILED = "VALIDATION_FAILED"
DELETE_INCOMPLETE = "DELETE_INCOMPLETE"
INTERNAL = "INTERNAL_ERROR"


class ProblemError(Exception):
    def __init__(self, status: int, code: str, message: str, *, detail: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail  # logged server-side, never returned


def problem_response(exc: ProblemError) -> JSONResponse:
    if exc.detail:
        log.warning("problem code=%s detail=%s", exc.code, exc.detail)
    return JSONResponse(
        status_code=exc.status,
        content={"code": exc.code, "message": exc.message},
    )


async def problem_handler(_request: Request, exc: ProblemError) -> JSONResponse:
    return problem_response(exc)
