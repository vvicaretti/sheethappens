"""PDF export via the MuseScore CLI.

Hermetic unit tests drive exporters.pdf through a fake PATH (stub `mscore`/
`xvfb-run` executables), so the subprocess plumbing, arg order, magic check
and capability detection are covered without any real notation engine. The
real-CLI smoke is skipped automatically wherever no MuseScore binary exists
(e.g. CI) — on a host with one installed it proves a genuine engraved PDF.
"""

import json
import pathlib
import stat

import pytest

from engines.score import CanonicalScore
from exporters import pdf
from exporters.musicxml import export as export_musicxml
from services.api.config import Config

FIXTURE = pathlib.Path("tests/fixtures/c-major-4bar.canonical.json")


def _write_exec(path: pathlib.Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# MuseScore CLI contract: mscore -o <out> <in> ($1=-o, $2=out, $3=in). The
# stub resets PATH first: the tests restrict PATH to the stub dir only, so
# external tools the script itself needs (cp) would not be found otherwise.
FAKE_MSCORE = """#!/bin/sh
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH
if [ -n "$FAKE_MSCORE_CAPTURE" ]; then
  cp "$3" "$FAKE_MSCORE_CAPTURE"
fi
printf '%%PDF-1.4 fake' > "$2"
"""

# fake xvfb-run: drop the -a flag, run the wrapped command
FAKE_XVFB_RUN = """#!/bin/sh
shift
exec "$@"
"""


@pytest.fixture()
def fake_path(monkeypatch, tmp_path):
    """PATH containing only tmp_path — deterministic backend discovery.
    Well-known bundle locations are stubbed out so the detection result
    depends only on the fake PATH, on every machine (this host may carry a
    real MuseScore.app whose binary would otherwise be found)."""
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(pdf, "WELL_KNOWN_BACKEND_PATHS", ())
    return tmp_path


def test_backend_none_when_no_cli_on_path(fake_path):
    assert pdf.pdf_backend() is None
    assert pdf.backend_available() is False


def test_backend_found_in_candidate_order(fake_path):
    # both present: the first candidate in BACKEND_CANDIDATES wins
    _write_exec(fake_path / "musescore3", "#!/bin/sh\n")
    _write_exec(fake_path / "mscore", "#!/bin/sh\n")
    assert pdf.pdf_backend() == "mscore"


def test_backend_finds_package_specific_names(fake_path):
    # Debian musescore3 ships `mscore3`, not `mscore`
    _write_exec(fake_path / "mscore3", "#!/bin/sh\n")
    assert pdf.pdf_backend() == "mscore3"


def test_backend_finds_macos_app_bundle(fake_path, monkeypatch):
    # macOS installs live outside PATH (WELL_KNOWN_BACKEND_PATHS fallback)
    bundle = fake_path / "MuseScore 4.app" / "Contents" / "MacOS"
    bundle.mkdir(parents=True)
    _write_exec(bundle / "mscore", "#!/bin/sh\n")
    monkeypatch.setattr(pdf, "WELL_KNOWN_BACKEND_PATHS", (bundle / "mscore",))
    assert pdf.pdf_backend() == str(bundle / "mscore")


def test_export_pdf_runs_cli_and_returns_pdf(fake_path):
    _write_exec(fake_path / "mscore", FAKE_MSCORE)
    out = pdf.export_pdf("<score-partwise/>")
    assert out.startswith(pdf.PDF_MAGIC)


def test_export_pdf_passes_musicxml_as_conversion_source(fake_path, tmp_path, monkeypatch):
    _write_exec(fake_path / "mscore", FAKE_MSCORE)
    capture = tmp_path / "received.musicxml"
    # the fake backend copies its MusicXML argument ($3 = the source path) out
    # for inspection: proves the CLI arg order and the pass-through content
    monkeypatch.setenv("FAKE_MSCORE_CAPTURE", str(capture))
    pdf.export_pdf("<score-partwise version='4.0'/>")
    assert capture.read_text() == "<score-partwise version='4.0'/>"


def test_export_pdf_wraps_xvfb_run_when_present(fake_path):
    # headless Linux recipe (deploy/exporter.Dockerfile): xvfb-run -a mscore
    _write_exec(fake_path / "xvfb-run", FAKE_XVFB_RUN)
    _write_exec(fake_path / "mscore3", FAKE_MSCORE)
    assert pdf.pdf_backend() == "mscore3"
    assert pdf.export_pdf("<score-partwise/>").startswith(pdf.PDF_MAGIC)


def test_export_pdf_rejects_non_pdf_output(fake_path):
    # a backend that echoes the MusicXML through must not be served as a PDF
    _write_exec(
        fake_path / "mscore",
        "#!/bin/sh\nPATH=/usr/bin:/bin\ncp \"$3\" \"$2\"\n",
    )
    with pytest.raises(pdf.PdfExportFailed):
        pdf.export_pdf("<score-partwise/>")


def test_export_pdf_raises_when_backend_fails(fake_path):
    _write_exec(fake_path / "mscore", "#!/bin/sh\nexit 3\n")
    with pytest.raises(pdf.PdfExportFailed):
        pdf.export_pdf("<score-partwise/>")


def test_export_pdf_raises_when_backend_writes_nothing(fake_path):
    _write_exec(fake_path / "mscore", "#!/bin/sh\nexit 0\n")
    with pytest.raises(pdf.PdfExportFailed):
        pdf.export_pdf("<score-partwise/>")


def test_export_pdf_unavailable_without_backend(fake_path):
    with pytest.raises(pdf.PdfExportUnavailable):
        pdf.export_pdf("<score-partwise/>")


@pytest.mark.skipif(
    not pdf.backend_available(),
    reason="real MuseScore CLI smoke; runs only where a backend is installed",
)
def test_real_cli_renders_generated_fixture():
    """Canonical → MusicXML → MuseScore CLI → a real engraved PDF."""
    doc = json.loads(FIXTURE.read_text())
    xml = export_musicxml(CanonicalScore.model_validate(doc))
    data = pdf.export_pdf(xml)
    assert data[:5] == b"%PDF-" and len(data) > 5_000


# -- export timeout ---------------------------------------


def test_export_pdf_timeout_kills_slow_backend(fake_path):
    # a slow fake exporter: the conversion subprocess must be killed at the
    # caller's timeout and surface as a typed error, never a hang
    _write_exec(fake_path / "mscore", "#!/bin/sh\nPATH=/usr/bin:/bin\nsleep 30\n")
    with pytest.raises(pdf.PdfExportTimeout):
        pdf.export_pdf("<score-partwise/>", timeout_sec=0.2)


async def test_revision_pdf_route_times_out_with_export_timeout(tmp_path, monkeypatch):
    """The route carries SHEETRIGHT_EXPORT_TIMEOUT_SEC as a hard ceiling and
    answers a slow exporter with a structured EXPORT_TIMEOUT, not a hang."""
    from httpx import ASGITransport, AsyncClient
    from test_revisions_api import seed_run_with_score

    from services.api.app import create_app

    cfg = Config.from_env(env={
        "SHEETRIGHT_DATA_DIR": str(tmp_path / "data"),
        "SHEETRIGHT_EXPORT_TIMEOUT_SEC": "0.1",
    })
    seed_run_with_score(cfg)
    monkeypatch.setattr(pdf, "backend_available", lambda: True)

    def killed_export(musicxml, timeout_sec=None):
        # what export_pdf does when the conversion subprocess outlives
        # timeout_sec: the backend is killed and a typed error surfaces
        raise pdf.PdfExportTimeout("fake backend killed after timeout")

    monkeypatch.setattr(pdf, "export_pdf", killed_export)
    app = create_app(cfg)
    http = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    response = await http.get(
        f"/api/v1/runs/r_seed/revisions/{revisions[0]['id']}/exports/pdf"
    )
    assert response.status_code == 504
    assert response.json()["code"] == "EXPORT_TIMEOUT"
