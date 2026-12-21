"""Backup a sheethappens data dir into a single tar.gz.

Usage:
    uv run python -m scripts.backup --data-dir data --out backups/sheethappens.tar.gz

The archive contains one consistent online snapshot of the SQLite DB (taken
with the sqlite3 backup API — safe while the API/worker keep the DB live in
WAL mode, no exclusive lock) plus every artefact/media file the DB references
(media_assets.rel_path, artefacts.rel_path, runs.manifest_rel_path) under the
archive's `files/` root, plus a manifest with the schema (migration) version
and a sha256 + size for the DB and every file. A referenced file that is
missing on disk aborts the backup loudly — an archive that silently omits a
referenced file would restore into a half-broken data dir.

Restore expectations: scripts/restore.py (checksums verified, DB restored via
the backup API into the target path, existing non-empty data dirs refused
without --force). Full procedure: docs/backup-restore.md.
"""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from scripts.backup_common import (
    ARCHIVE_DB,
    ARCHIVE_FILES_PREFIX,
    ARCHIVE_MANIFEST,
    FORMAT,
    BackupError,
    sha256_file,
)
from services.api.config import Config
from services.api.storage import artefact_path, referenced_rel_paths


def _schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _online_db_snapshot(db_path: Path, snapshot_path: Path) -> None:
    """Use SQLite backup to include committed data still in the WAL."""
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(snapshot_path)
        try:
            src.backup(dst)  # type: ignore[arg-type]
        finally:
            dst.close()
    finally:
        src.close()


def create_backup(data_dir: Path, db_path: Path, out_path: Path) -> dict:
    """Build the archive; returns the manifest written inside it."""
    data_dir = data_dir.resolve()
    if not db_path.is_file():
        raise BackupError(f"database not found: {db_path}")

    with tempfile.TemporaryDirectory(prefix="sheetright-backup-") as tmp:
        tmp_dir = Path(tmp)
        snapshot = tmp_dir / "snapshot.sqlite3"
        _online_db_snapshot(db_path, snapshot)

        snapshot_conn = sqlite3.connect(snapshot)
        snapshot_conn.row_factory = sqlite3.Row
        try:
            broken = snapshot_conn.execute("PRAGMA integrity_check").fetchone()[0]
            if broken != "ok":
                raise BackupError(f"source database failed integrity_check: {broken}")
            schema_version = _schema_version(snapshot_conn)
            rels = referenced_rel_paths(snapshot_conn)
        finally:
            snapshot_conn.close()

        cfg = Config(data_dir=data_dir, db_path=db_path, bind_host="127.0.0.1", port=0,
                     max_upload_mb=0, max_duration_sec=0, web_dist=None)
        entries: list[dict] = []
        for rel in rels:
            try:
                full = artefact_path(cfg, rel)
            except ValueError as exc:
                raise BackupError(str(exc)) from exc
            if not full.is_file():
                raise BackupError(f"referenced file missing on disk: {rel}")
            entries.append({
                "relPath": rel,
                "sha256": sha256_file(full),
                "sizeBytes": full.stat().st_size,
            })

        manifest = {
            "format": FORMAT,
            "schemaVersion": schema_version,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            # name: original DB filename, so a SHEETRIGHT_DB_PATH override
            # restores under its own name inside the data dir
            "database": {
                "name": db_path.name,
                "sha256": sha256_file(snapshot),
                "sizeBytes": snapshot.stat().st_size,
            },
            "files": entries,
        }

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out_path, "w:gz") as tar:
            tar.add(snapshot, arcname=ARCHIVE_DB)
            for entry in entries:
                tar.add(data_dir / entry["relPath"], arcname=ARCHIVE_FILES_PREFIX + entry["relPath"])
            payload = json.dumps(manifest, indent=1).encode()
            info = tarfile.TarInfo(ARCHIVE_MANIFEST)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.backup")
    parser.add_argument("--data-dir", default="data", help="sheethappens data dir")
    parser.add_argument("--db-path", default=None,
                        help="SQLite DB (default <data-dir>/app.sqlite3, SHEETRIGHT_DB_PATH)")
    parser.add_argument("--out", default=None, help="archive path (default sheethappens-backup-<ts>.tar.gz)")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    env = {"SHEETRIGHT_DATA_DIR": str(data_dir)}
    if args.db_path:
        env["SHEETRIGHT_DB_PATH"] = args.db_path
    cfg = Config.from_env(env=env)
    out_path = Path(args.out) if args.out else Path(f"sheethappens-backup-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.tar.gz")
    try:
        manifest = create_backup(data_dir, cfg.db_path, out_path)
    except BackupError as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 2
    print(
        f"backup written: {out_path} (schema v{manifest['schemaVersion']},"
        f" {len(manifest['files'])} files, db {manifest['database']['sizeBytes']} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
