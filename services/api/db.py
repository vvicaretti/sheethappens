"""SQLite connections and schema migrations."""

from __future__ import annotations

import sqlite3
from importlib import resources

from services.api.config import Config

_MIGRATIONS_PKG = "services.api.migrations"


def connect(cfg: Config) -> sqlite3.Connection:
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cfg.db_path, isolation_level=None)  # explicit transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """Serialize API and worker startup and commit schema changes with their versions."""
    if conn.in_transaction:
        raise RuntimeError("migrations require an idle connection")
    previous = conn.autocommit
    # In legacy mode executescript commits any open transaction before running.
    conn.autocommit = True
    try:
        # Some migrations rebuild tables referenced by foreign keys.
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            )
        """)
        applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        files = resources.files(_MIGRATIONS_PKG).iterdir()
        for file in sorted(files, key=lambda item: item.name):
            if not file.name.endswith(".sql"):
                continue
            version = int(file.name.split("-", 1)[0])
            if version not in applied:
                conn.executescript(file.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.autocommit = previous
