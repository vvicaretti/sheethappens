"""Shared test fixtures."""

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config

pytestmark = pytest.mark.slow


@pytest.fixture()
def cfg_factory(tmp_path):
    def make(env_extra: dict | None = None) -> Config:
        env = {"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")}
        env.update(env_extra or {})
        return Config.from_env(env=env)

    return make


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


@pytest.fixture()
def client(cfg):
    app = create_app(cfg)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
