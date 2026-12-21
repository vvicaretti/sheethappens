"""Static web serving: SPA fallback, API precedence, dist gating."""

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config

SPA_SHELL = "<!doctype html><html><body>spa shell</body></html>"


@pytest.fixture()
def fake_dist(tmp_path: Path) -> Path:
    # Minimal stand-in for `npm run build --workspace @sheethappens/web` output;
    # pytest must not require a real node build.
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(SPA_SHELL)
    (dist / "assets" / "app.js").write_text("// bundle")
    return dist


@pytest.fixture()
def client(fake_dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHEETRIGHT_ENGINE", "fake")
    cfg = Config.from_env(
        env={
            "SHEETRIGHT_DATA_DIR": str(tmp_path / "data"),
            "SHEETRIGHT_WEB_DIST": str(fake_dist),
        }
    )
    return AsyncClient(transport=ASGITransport(app=create_app(cfg)), base_url="http://test")


async def test_root_serves_index_html(client: AsyncClient):
    response = await client.get("/")
    assert response.status_code == 200
    assert "spa shell" in response.text


async def test_unknown_path_falls_back_to_spa(client: AsyncClient):
    response = await client.get("/some/client-side/route")
    assert response.status_code == 200
    assert "spa shell" in response.text


async def test_known_static_asset_is_served(client: AsyncClient):
    response = await client.get("/assets/app.js")
    assert response.status_code == 200
    assert response.text == "// bundle"


async def test_api_routes_keep_precedence(client: AsyncClient):
    response = await client.get("/api/v1/system/capabilities")
    assert response.status_code == 200
    body = response.json()
    # SHEETRIGHT_ENGINE=fake (client fixture): name+version must both come
    # from the fake engine itself, not the basic-pitch fallback
    assert body["defaultEngine"] == {"name": "fake-engine", "version": "0.0-test"}
    assert response.headers["content-type"].startswith("application/json")


async def test_unknown_api_path_stays_404_not_spa(client: AsyncClient):
    response = await client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    assert "spa shell" not in response.text


async def test_healthz_unaffected(client: AsyncClient):
    response = await client.get("/healthz")
    assert response.status_code == 200 and response.json()["ok"] is True


async def test_mount_inactive_without_dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Default SHEETRIGHT_WEB_DIST points at apps/web/dist relative to cwd;
    # with an empty working dir the mount must not activate.
    monkeypatch.setenv("SHEETRIGHT_ENGINE", "fake")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    cfg = Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})
    assert cfg.web_dist is not None and not cfg.web_dist.exists()
    app = create_app(cfg)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/missing")
        assert response.status_code == 404
