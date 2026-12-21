"""Environment-driven configuration with safe local defaults.

Loopback bind by default; LAN exposure is an explicit act. Size/duration
limits are configurable and surfaced to the client before processing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_dir: Path
    db_path: Path
    bind_host: str
    port: int
    max_upload_mb: int
    max_duration_sec: int
    # Built web app root. The app factory mounts it for static
    # serving only when the directory exists; dev keeps using vite on :53012.
    web_dist: Path | None
    # Resource limits. tmp_ttl_sec bounds the periodic
    # sweep of orphaned stage_upload temp files (SIGKILL mid-upload leaks);
    # retention_runs caps completed runs per project (0 = keep all);
    # export_timeout_sec is the hard ceiling on on-demand revision exports.
    # Defaults mirror from_env so direct constructions (scripts/backup.py)
    # stay valid.
    tmp_ttl_sec: int = 86_400
    retention_runs: int = 0
    export_timeout_sec: float = 30.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        data_dir = Path(env.get("SHEETRIGHT_DATA_DIR", "data")).resolve()
        return cls(
            data_dir=data_dir,
            db_path=Path(env.get("SHEETRIGHT_DB_PATH", str(data_dir / "app.sqlite3"))),
            bind_host=env.get("SHEETRIGHT_BIND_HOST", "127.0.0.1"),
            port=int(env.get("SHEETRIGHT_PORT", "8000")),
            max_upload_mb=int(env.get("SHEETRIGHT_MAX_UPLOAD_MB", "200")),
            max_duration_sec=int(env.get("SHEETRIGHT_MAX_DURATION_SEC", "900")),
            tmp_ttl_sec=int(env.get("SHEETRIGHT_TMP_TTL_SEC", "86400")),
            retention_runs=int(env.get("SHEETRIGHT_RETENTION_RUNS", "0")),
            export_timeout_sec=float(env.get("SHEETRIGHT_EXPORT_TIMEOUT_SEC", "30")),
            web_dist=Path(env.get("SHEETRIGHT_WEB_DIST", "apps/web/dist")),
        )


def test_config_defaults_isolated(tmp_path=None):
    cfg = Config.from_env(env={})
    assert cfg.bind_host == "127.0.0.1"
    assert cfg.max_upload_mb == 200
    assert cfg.max_duration_sec == 900
