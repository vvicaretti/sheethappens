"""Security defaults: optional bearer token on mutating
API routes, restrictive security headers on API + SPA responses, and the
audit guarantees that motivated them."""

import logging
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config
from services.api.middleware import SECURITY_HEADERS, is_loopback_bind

SHELL = "<!doctype html><html><body>spa shell</body></html>"


@pytest.fixture()
def dist(tmp_path: Path) -> Path:
    # Minimal stand-in for the built web UI (pytest must not need node).
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text(SHELL)
    (d / "assets" / "app.js").write_text("// bundle")
    return d


def _cfg(tmp_path: Path, dist: Path, bind_host: str = "127.0.0.1") -> Config:
    return Config.from_env(
        env={
            "SHEETRIGHT_DATA_DIR": str(tmp_path / "data"),
            "SHEETRIGHT_WEB_DIST": str(dist),
            "SHEETRIGHT_BIND_HOST": bind_host,
            "SHEETRIGHT_ENGINE": "fake",
        }
    )


async def _post_project(client: AsyncClient, token: str | None = None) -> object:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return await client.post("/api/v1/projects", json={}, headers=headers)


async def test_token_off_by_default_local_behaviour_unchanged(tmp_path, dist):
    # No SHEETRIGHT_API_TOKEN -> no middleware installed, POSTs just work.
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await _post_project(c)
    assert response.status_code == 201
    assert "www-authenticate" not in response.headers


async def test_token_missing_gets_401_problem(tmp_path, dist, monkeypatch):
    monkeypatch.setenv("SHEETRIGHT_API_TOKEN", "s3cret")
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await _post_project(c)
    assert response.status_code == 401
    assert response.json() == {
        "code": "AUTH_REQUIRED",
        "message": "missing or invalid bearer token",
    }
    assert response.headers["www-authenticate"] == "Bearer"


async def test_token_wrong_scheme_and_wrong_value_get_401(tmp_path, dist, monkeypatch):
    monkeypatch.setenv("SHEETRIGHT_API_TOKEN", "s3cret")
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        for headers in ({"Authorization": "Basic s3cret"}, {"Authorization": "Bearer nope"}):
            response = await c.post("/api/v1/projects", json={}, headers=headers)
            assert response.status_code == 401


async def test_token_correct_allows_and_reads_stay_open(tmp_path, dist, monkeypatch):
    monkeypatch.setenv("SHEETRIGHT_API_TOKEN", "s3cret")
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await _post_project(c, token="s3cret")).status_code == 201
        # GET routes (capabilities, healthz) and static SPA stay readable:
        # the token only guards mutating API routes.
        assert (await c.get("/api/v1/system/capabilities")).status_code == 200
        assert (await c.get("/healthz")).status_code == 200
        assert (await c.get("/assets/app.js")).status_code == 200


async def test_security_headers_on_api_and_spa_responses(tmp_path, dist):
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        for url in ("/api/v1/system/capabilities", "/", "/assets/app.js"):
            response = await c.get(url)
            for name, value in SECURITY_HEADERS:
                assert response.headers[name] == value, url


async def test_headers_cover_auth_failures_too(tmp_path, dist, monkeypatch):
    monkeypatch.setenv("SHEETRIGHT_API_TOKEN", "s3cret")
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await _post_project(c)
        assert response.status_code == 401
        assert response.headers["x-frame-options"] == "DENY"


async def test_vite_proxy_dev_flow_unaffected(tmp_path, dist):
    # The vite dev proxy forwards browser Origin / Referer headers verbatim;
    # the middlewares must not reject or block such requests in any way.
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post(
            "/api/v1/projects",
            json={},
            headers={
                "Origin": "http://127.0.0.1:53012",
                "Referer": "http://127.0.0.1:53012/",
            },
        )
        assert response.status_code == 201
        # The proxied API response carries our CSP, but vite's own dev page
        # is served by vite, not this app — nothing here can break it.
        assert "content-security-policy" in response.headers


async def test_non_loopback_bind_without_token_warns(tmp_path, dist, caplog):
    cfg = _cfg(tmp_path, dist, bind_host="0.0.0.0")
    with caplog.at_level(logging.WARNING, logger="sheethappens.api"):
        create_app(cfg)
    assert any("without SHEETRIGHT_API_TOKEN" in r.message for r in caplog.records)


async def test_loopback_binds_never_warn(tmp_path, dist, caplog):
    for host in ("127.0.0.1", "::1", "localhost"):
        with caplog.at_level(logging.WARNING, logger="sheethappens.api"):
            create_app(_cfg(tmp_path, dist, bind_host=host))
        assert caplog.records == []


async def test_is_loopback_bind_rejects_unknown_hosts():
    assert is_loopback_bind("127.0.0.1") and is_loopback_bind("::1")
    assert is_loopback_bind("localhost")
    assert not is_loopback_bind("0.0.0.0") and not is_loopback_bind("192.168.1.10")
    # unresolvable hostnames must NOT be treated as safe
    assert not is_loopback_bind("somehost.example")


async def test_problem_payloads_never_leak_paths(tmp_path, dist):
    # Audit guarantee: user-facing errors carry only the stable code + message,
    # never host paths or tracebacks.
    app = create_app(_cfg(tmp_path, dist))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        for url in ("/api/v1/projects/p_missing/revisions", "/api/v1/does-not-exist"):
            response = await c.get(url)
            body = response.text
            assert str(tmp_path) not in body and "Traceback" not in body
            assert response.headers["x-content-type-options"] == "nosniff"
