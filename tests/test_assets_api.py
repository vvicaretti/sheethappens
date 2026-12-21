"""Asset upload/content API."""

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


async def _make_project(client) -> str:
    return (await client.post("/api/v1/projects", json={"title": None})).json()["id"]


async def test_upload_round_trip(client, cfg):
    pid = await _make_project(client)
    payload = b"RIFF-fake-audio" * 10
    response = await client.post(
        f"/api/v1/projects/{pid}/assets",
        content=payload,
        headers={"X-Filename": "take1.wav", "Content-Type": "audio/wav"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["sizeBytes"] == len(payload)

    content = await client.get(f"/api/v1/assets/{body['id']}/content")
    assert content.status_code == 200
    assert content.content == payload
    assert content.headers["x-checksum-sha256"] == body["checksumSha256"]
    stored = list((cfg.data_dir / "projects" / pid / "assets").rglob("original.wav"))
    assert len(stored) == 1


async def test_upload_midi_file_gets_midi_kind(client, cfg):
    """`.mid`/`.midi` uploads become `midi` assets (bytes untouched;
    structural validation is the importer's job, not the upload path's)."""
    pid = await _make_project(client)
    payload = b"MThd\x00\x00\x00\x06\x00\x01\x03\xc0\x00\x01" * 4
    response = await client.post(
        f"/api/v1/projects/{pid}/assets",
        content=payload,
        headers={"X-Filename": "Take1.MIDI", "Content-Type": "audio/midi"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["kind"] == "midi"
    content = await client.get(f"/api/v1/assets/{body['id']}/content")
    assert content.content == payload  # byte-exact serving
    # the verbatim (case-insensitive) extension is preserved on disk
    stored = [p for p in (cfg.data_dir / "projects" / pid / "assets").rglob("original.*")
              if p.suffix.lower() == ".midi"]
    assert len(stored) == 1


async def test_upload_unknown_ext_stays_original_bin(client, cfg):
    pid = await _make_project(client)
    response = await client.post(
        f"/api/v1/projects/{pid}/assets",
        content=b"x",
        headers={"X-Filename": "mystery.xyz"},
    )
    assert response.status_code == 201
    assert response.json()["kind"] == "original"  # permissive, ffprobe is truth
    stored = list((cfg.data_dir / "projects" / pid / "assets").rglob("original.xyz"))
    assert len(stored) == 1


async def test_upload_unknown_project_404(client):
    response = await client.post(
        "/api/v1/projects/p_nope/assets", content=b"x", headers={"X-Filename": "a.wav"}
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


async def test_upload_oversize_with_small_cap(client):
    small = Config.from_env(
        env={"SHEETRIGHT_DATA_DIR": "data", "SHEETRIGHT_MAX_UPLOAD_MB": "0"}
    )
    small_app = create_app(small)
    small_client = AsyncClient(transport=ASGITransport(app=small_app), base_url="http://t")
    pid = (await small_client.post("/api/v1/projects", json={})).json()["id"]
    response = await small_client.post(
        f"/api/v1/projects/{pid}/assets", content=b"xx", headers={"X-Filename": "a.wav"}
    )
    assert response.status_code == 413
    assert response.json()["code"] == "AUDIO_LIMIT_EXCEEDED"


async def test_traversal_filename_is_neutralised(client, cfg):
    pid = await _make_project(client)
    response = await client.post(
        f"/api/v1/projects/{pid}/assets",
        content=b"x",
        headers={"X-Filename": "../../evil.sh"},
    )
    assert response.status_code == 201
    body = response.json()
    content = await client.get(f"/api/v1/assets/{body['id']}/content")
    assert content.content == b"x"  # bytes served, traversal never escaped
    files = list((cfg.data_dir / "projects" / pid / "assets").rglob("*"))
    assert all(".part" not in f.name for f in files)
    assert all(f.is_relative_to(cfg.data_dir / "projects" / pid / "assets") for f in files)


async def test_content_unknown_asset_404(client):
    response = await client.get("/api/v1/assets/a_nope/content")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
