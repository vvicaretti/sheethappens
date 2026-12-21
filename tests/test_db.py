"""DB layer: migrations, WAL, FK enforcement."""

import sqlite3

import pytest

from services.api.config import Config
from services.api.db import connect, migrate


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def test_migrate_creates_schema_and_is_idempotent(cfg):
    with connect(cfg) as conn:
        migrate(conn)
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"schema_migrations", "projects", "media_assets", "runs", "artefacts"} <= tables
        version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        assert version >= 1
        count = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    # second connect + migrate: no-op, no error, no duplicates
    with connect(cfg) as conn:
        migrate(conn)
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == count
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == version


def test_wal_mode_and_foreign_keys(cfg):
    with connect(cfg) as conn:
        migrate(conn)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_foreign_keys_enforced(cfg):
    with connect(cfg) as conn:
        migrate(conn)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
                " VALUES ('a_1', 'p_missing', 'original', 'x/y', 'ab' * 32)"
            )


def test_projects_row_round_trip(cfg):
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO projects (id, title) VALUES ('p_01abcd2345', 'Etude')"
        )
        row = conn.execute(
            "SELECT id, title FROM projects WHERE id = 'p_01abcd2345'"
        ).fetchone()
        assert row["title"] == "Etude"


def _apply_legacy_migrations(conn: sqlite3.Connection) -> None:
    """Rebuild a pre-#22 database (migrations 0001-0003 only, no 'midi' kind)."""
    from importlib import resources

    conn.executescript(
        "BEGIN;\n"
        "CREATE TABLE IF NOT EXISTS schema_migrations (\n"
        "    version INTEGER PRIMARY KEY,\n"
        "    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))\n"
        ");\n"
        "COMMIT;"
    )
    for version, name in (
        (1, "0001-init.sql"),
        (2, "0002-artefact-normalised.sql"),
        (3, "0003-run-events.sql"),
    ):
        sql = resources.files("services.api.migrations").joinpath(name).read_text()
        conn.executescript("BEGIN;\n" + sql + "\nCOMMIT;")
        conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))


def test_migration_0004_upgrades_pre_midi_database(cfg):
    """A pre-#22 DB upgrades in place: rows survive the table rebuilds, the
    'midi' asset kind is accepted, runs gain midi_asset_id, and FK enforcement
    is restored afterwards."""
    with connect(cfg) as conn:
        _apply_legacy_migrations(conn)
        conn.execute("INSERT INTO projects (id, title) VALUES ('p_1', 'legacy')")
        conn.execute(
            "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_1', 'p_1', 'original', 'projects/p_1/assets/a_1/original.wav', 'ab' * 32)"
        )
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, settings_json)"
            " VALUES ('r_1', 'p_1', 'a_1', 'queued', '{}')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            # legacy CHECK rejects the new kind before the upgrade
            conn.execute(
                "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
                " VALUES ('a_2', 'p_1', 'midi', 'projects/p_1/assets/a_2/original.mid', 'cd' * 32)"
            )

        migrate(conn)

        # legacy rows survived both rebuilds
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
        assert conn.execute(
            "SELECT kind FROM media_assets WHERE id = 'a_1'"
        ).fetchone()[0] == "original"
        assert tuple(conn.execute(
            "SELECT asset_id, midi_asset_id FROM runs WHERE id = 'r_1'"
        ).fetchone()) == ("a_1", None)

        # new shapes are accepted
        conn.execute(
            "INSERT INTO media_assets (id, project_id, kind, rel_path, checksum_sha256)"
            " VALUES ('a_2', 'p_1', 'midi', 'projects/p_1/assets/a_2/original.mid', 'cd' * 32)"
        )
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, midi_asset_id, status, settings_json)"
            " VALUES ('r_2', 'p_1', NULL, 'a_2', 'queued', '{}')"
        )
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES ('art_1', 'r_2', 'midi_source', 'x/source.mid', 'ef' * 32)"
        )
        # FK enforcement is back on after the rebuild batch
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO runs (id, project_id, asset_id, midi_asset_id, status, settings_json)"
                " VALUES ('r_3', 'p_1', NULL, 'a_missing', 'queued', '{}')"
            )

    # a later connection sees FKs enforced again (per-connection restore)
    with connect(cfg) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
