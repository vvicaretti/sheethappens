"""Render MusicXML with a locally installed MuseScore CLI."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# MuseScore 3 (Debian `musescore3`) and MuseScore 4 both expose a `mscore`
# CLI; the package names differ per distro, the binary name is what matters.
BACKEND_CANDIDATES: tuple[str, ...] = ("mscore", "mscore3", "musescore3", "musescore4")

# macOS application bundles may be absent from PATH.
WELL_KNOWN_BACKEND_PATHS: tuple[Path, ...] = (
    Path("/Applications/MuseScore 4.app/Contents/MacOS/mscore"),
    Path("/Applications/MuseScore 3.app/Contents/MacOS/mscore"),
)

# The API can override this timeout for interactive exports.
CONVERT_TIMEOUT_SEC = 120

PDF_MAGIC = b"%PDF-"


class PdfExportError(Exception):
    """Base: PDF conversion could not produce a usable document."""


class PdfExportUnavailable(PdfExportError):
    """No MuseScore CLI on PATH — capability-gated off."""


class PdfExportFailed(PdfExportError):
    """The backend ran but failed or produced non-PDF output."""


class PdfExportTimeout(PdfExportError):
    """The backend exceeded the conversion timeout and was killed."""


def pdf_backend() -> str | None:
    """First usable MuseScore CLI (PATH, then well-known bundle locations)."""
    for candidate in BACKEND_CANDIDATES:
        if shutil.which(candidate):
            return candidate
    for known in WELL_KNOWN_BACKEND_PATHS:
        if known.is_file() and os.access(known, os.X_OK):
            return str(known)
    return None


def backend_available() -> bool:
    return pdf_backend() is not None


def export_pdf(musicxml: str, timeout_sec: float | None = None) -> bytes:
    """Convert MusicXML to PDF bytes via the MuseScore CLI.

    Raises PdfExportUnavailable when no backend is installed (capability off),
    PdfExportFailed when the backend fails or emits a non-PDF file, and
    PdfExportTimeout when the backend exceeds ``timeout_sec`` (default:
    CONVERT_TIMEOUT_SEC).
    """
    backend = pdf_backend()
    if backend is None:
        raise PdfExportUnavailable("no MuseScore CLI on PATH (pdfExport capability is false)")
    # xvfb-run -a on headless Linux: MuseScore still wants an X display for
    # font/layout setup (deploy/exporter.Dockerfile recipe). Absent on macOS,
    # where the CLI runs without one.
    if shutil.which("xvfb-run"):
        command: list[str] = ["xvfb-run", "-a", backend]
    else:
        command = [backend]
    with tempfile.TemporaryDirectory(prefix="sheetright-pdf-") as work:
        workdir = Path(work)
        source = workdir / "score.musicxml"
        source.write_text(musicxml)
        out = workdir / "score.pdf"
        # stdin stays empty: an existing target makes MuseScore wait for an
        # overwrite confirmation
        try:
            result = subprocess.run(
                [*command, "-o", str(out), str(source)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=CONVERT_TIMEOUT_SEC if timeout_sec is None else timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            # subprocess.run killed the backend: surface a typed error instead
            # of letting the raw TimeoutExpired escape to the route
            raise PdfExportTimeout(
                f"{backend} timed out after "
                f"{CONVERT_TIMEOUT_SEC if timeout_sec is None else timeout_sec}s"
            ) from exc
        if result.returncode != 0 or not out.exists():
            raise PdfExportFailed(
                f"{backend} -o failed (rc={result.returncode}):"
                f" {result.stderr.decode(errors='replace')[-400:]}"
            )
        payload = out.read_bytes()
    # never hand a stray MusicXML/error page to a client expecting a PDF
    if not payload.startswith(PDF_MAGIC):
        raise PdfExportFailed(f"{backend} produced non-PDF output")
    return payload
