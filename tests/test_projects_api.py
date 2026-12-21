"""Projects CRUD + capabilities via the ASGI app."""

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


@pytest.fixture()
def client(cfg):
    app = create_app(cfg)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture()
async def created(client):
    response = await client.post("/api/v1/projects", json={"title": "Etude op. 10"})
    assert response.status_code == 201
    return response.json()


async def test_healthz_and_capabilities(client):
    health = await client.get("/healthz")
    assert health.status_code == 200 and health.json()["ok"] is True
    caps = await client.get("/api/v1/system/capabilities")
    body = caps.json()
    assert body["defaultEngine"]["name"] == "basic-pitch"
    assert body["defaultEngine"]["version"] == "0.4.0"
    assert body["limits"]["maxUploadMb"] == 200
    assert body["limits"]["maxDurationSec"] == 900
    # MIDI import support; pedal support stays engine-gated
    assert body["midiImport"] == {
        "enabled": True, "formats": ["mid", "midi"], "pedalEvidenceCc": [64, 66, 67],
    }
    assert body["pedalSupported"] is False  # basic-pitch reports supports_pedal: False


async def test_capabilities_fake_engine_reports_matching_name_and_version(cfg, monkeypatch):
    """defaultEngine name+version must come from the SAME
    engine object — FakeEngine.capabilities() has no `name`, so the old
    caps.get("name", "basic-pitch") fallback mixed engines under
    SHEETRIGHT_ENGINE=fake."""
    monkeypatch.setenv("SHEETRIGHT_ENGINE", "fake")
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    body = (await client.get("/api/v1/system/capabilities")).json()
    assert body["defaultEngine"] == {"name": "fake-engine", "version": "0.0-test"}


async def test_project_round_trip(client, created):
    pid = created["id"]
    assert pid.startswith("p_")
    got = await client.get(f"/api/v1/projects/{pid}")
    assert got.status_code == 200
    assert got.json()["title"] == "Etude op. 10"
    assert got.json()["createdAt"].endswith("Z")

    listed = await client.get("/api/v1/projects")
    assert [p["id"] for p in listed.json()] == [pid]

    deleted = await client.delete(f"/api/v1/projects/{pid}")
    assert deleted.status_code == 204
    assert (await client.get(f"/api/v1/projects/{pid}")).status_code == 404


async def test_unknown_project_is_structured_404(client):
    response = await client.get("/api/v1/projects/p_does_not_exist")
    assert response.status_code == 404
    assert response.json() == {"code": "NOT_FOUND", "message": "project not found"}


async def test_create_validates_title(client):
    response = await client.post("/api/v1/projects", json={"title": "x" * 300})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_FAILED"


async def test_delete_removes_artefact_dir(client, created, cfg):
    pid = created["id"]
    project_dir = cfg.data_dir / "projects" / pid
    project_dir.mkdir(parents=True)
    (project_dir / "keep.txt").write_text("x")
    assert (await client.delete(f"/api/v1/projects/{pid}")).status_code == 204
    assert not project_dir.exists()
