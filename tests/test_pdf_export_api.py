"""PDF export route: on-demand PDF from a saved revision.

Covers the capabilities contract (pdfExport true/false), the happy path
(bytes with %PDF magic, application/pdf, checksum header), the reflects-the-
saved-revision contract, and the structured errors: 404 EXPORT_UNAVAILABLE
when no MuseScore CLI exists (also reported by the capabilities endpoint), 404 NOT_FOUND for unknown run/revision, 500 EXPORT_FAILED when the
backend fails. Backend availability is monkeypatched, so these pass on any
host; the real-CLI smoke lives in test_pdf_export.py.
"""

import json
import xml.etree.ElementTree as ET

import pytest
from httpx import ASGITransport, AsyncClient

from exporters import pdf as pdf_export
from exporters.pdf import PdfExportFailed
from services.api.app import create_app
from services.api.config import Config
from services.api.db import connect, migrate
from services.api.storage import store_bytes

SCORE = {
    "schemaVersion": "1",
    "ticksPerQuarter": 960,
    "timeSignature": {"beats": 4, "beatUnit": 4},
    "keySignature": {"fifths": 0, "mode": "major"},
    "tempoMark": 90,
    "measures": [
        {"id": "m_0001", "index": 0, "startTick": 0, "durationTicks": 3840},
    ],
    "notes": [
        {
            "id": "sn_0000000001",
            "measureId": "m_0001",
            "staff": 1,
            "voice": 1,
            "onsetTick": 0,
            "durationTicks": 960,
            "pitch": 64,
            "sourcePerformanceNoteIds": ["pn_0000000001"],
            "provenance": "transcribed",
        },
    ],
}


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def seed_run_with_score(cfg, pid="p_seed", run_id="r_seed", score=SCORE):
    rel = store_bytes(cfg, f"projects/{pid}/runs/{run_id}/score.json", json.dumps(score).encode())
    store_bytes(cfg, f"projects/{pid}/runs/{run_id}/score.musicxml", b"<score-partwise/>")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("INSERT INTO projects (id, title) VALUES (?, 'seed')", (pid,))
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, engine_name,"
            " engine_version, settings_json) VALUES (?, ?, NULL, 'succeeded',"
            " 'fake-engine', '0.0-test', '{}')",
            (run_id, pid),
        )
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES ('art_score', ?, 'score', ?, 'ab' * 32)",
            (run_id, rel),
        )


async def client(cfg):
    app = create_app(cfg)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.fixture()
def backend_present(monkeypatch):
    """Route the API at a fake backend: capability on, PDF bytes produced."""
    captured: list[str] = []

    def fake_export(musicxml: str, timeout_sec: float | None = None) -> bytes:
        captured.append(musicxml)
        return b"%PDF-1.4 fake-enough"

    monkeypatch.setattr(pdf_export, "backend_available", lambda: True)
    monkeypatch.setattr(pdf_export, "export_pdf", fake_export)
    return captured


@pytest.fixture()
def backend_absent(monkeypatch):
    monkeypatch.setattr(pdf_export, "backend_available", lambda: False)


async def test_pdf_export_serves_revision_bytes(cfg, backend_present):
    seed_run_with_score(cfg)
    http = await client(cfg)
    (await http.get("/api/v1/runs/r_seed/revisions")).json()  # seeds 'original'
    revision_id = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{revision_id}/exports/pdf")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.content[:5] == b"%PDF-"
    assert "x-checksum-sha256" in response.headers
    # the conversion source is the revision's regenerated MusicXML
    assert backend_present and "<step>" in backend_present[0]


async def test_footer_credit_is_added_only_to_the_pdf_conversion_source(cfg, backend_present):
    seed_run_with_score(cfg)
    async with await client(cfg) as http:
        revisions = await http.get("/api/v1/runs/r_seed/revisions")
        revision_id = revisions.json()[0]["id"]
        exports = f"/api/v1/runs/r_seed/revisions/{revision_id}/exports"

        pdf = await http.get(f"{exports}/pdf")
        assert pdf.status_code == 200
        assert len(backend_present) == 1
        assert [
            text.text for text in ET.fromstring(backend_present[0]).findall("./identification/rights")
        ] == ["Generated with Sheet Happens"]

        musicxml = await http.get(f"{exports}/musicxml")
        assert musicxml.status_code == 200
        assert ET.fromstring(musicxml.content).find("./identification/rights") is None


async def test_pdf_export_reflects_saved_revision(cfg, backend_present):
    seed_run_with_score(cfg)
    http = await client(cfg)
    (await http.get("/api/v1/runs/r_seed/revisions")).json()
    original_id = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]
    saved = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": original_id,
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 67}],
        },
    )
    assert saved.status_code == 201
    edit_id = saved.json()["id"]
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{edit_id}/exports/pdf")
    assert response.status_code == 200
    # the edited revision exports G (pitch 67), not the original E (pitch 64)
    xml = backend_present[-1]
    assert "<step>G</step>" in xml and "<step>E</step>" not in xml


async def test_pdf_export_unavailable_404(cfg, backend_absent):
    seed_run_with_score(cfg)
    http = await client(cfg)
    revision_id = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{revision_id}/exports/pdf")
    assert response.status_code == 404
    assert response.json()["code"] == "EXPORT_UNAVAILABLE"


async def test_pdf_export_unknown_run_and_revision_404(cfg, backend_present):
    http = await client(cfg)
    response = await http.get("/api/v1/runs/r_nope/revisions/sv_x/exports/pdf")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
    seed_run_with_score(cfg)
    (await http.get("/api/v1/runs/r_seed/revisions")).json()
    response = await http.get("/api/v1/runs/r_seed/revisions/sv_nope12345/exports/pdf")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


async def test_pdf_export_conversion_failure_500(cfg, backend_present, monkeypatch):
    def broken(musicxml: str, timeout_sec: float | None = None) -> bytes:
        raise PdfExportFailed("backend exploded")

    monkeypatch.setattr(pdf_export, "export_pdf", broken)
    seed_run_with_score(cfg)
    http = await client(cfg)
    revision_id = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{revision_id}/exports/pdf")
    assert response.status_code == 500
    assert response.json()["code"] == "EXPORT_FAILED"


async def test_capabilities_reports_pdf_export(cfg, backend_present):
    http = await client(cfg)
    assert (await http.get("/api/v1/system/capabilities")).json()["pdfExport"] is True


async def test_capabilities_reports_pdf_export_false_without_backend(cfg, backend_absent):
    http = await client(cfg)
    assert (await http.get("/api/v1/system/capabilities")).json()["pdfExport"] is False


async def test_pdf_route_wins_over_revisions_generic_kind(cfg, backend_present):
    """Route ordering contract: the literal exports/pdf route (registered
    before revisions.py) answers, not revisions.py's exports/{kind} 404."""
    seed_run_with_score(cfg)
    http = await client(cfg)
    revision_id = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{revision_id}/exports/pdf")
    assert response.status_code == 200
    # generic kinds still route through revisions.py unchanged
    other = await http.get(f"/api/v1/runs/r_seed/revisions/{revision_id}/exports/musicxml")
    assert other.status_code == 200
