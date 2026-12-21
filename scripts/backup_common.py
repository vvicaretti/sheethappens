"""Shared backup-archive contract.

One archive format, two tools (scripts/backup.py writes, scripts/restore.py
reads). Layout inside the tar.gz:

    manifest.json          # written LAST; describes everything else
    db/app.sqlite3         # consistent online snapshot (sqlite3 backup API)
    files/<rel_path>       # every DB-referenced artefact/media file, in its
                           # data-dir relative layout under the files/ root

The `files/` prefix keeps artefact paths from ever colliding with the `db/`
and manifest entries even if a future rel path reaches the archive root.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

FORMAT = "sheetright-backup-1"
ARCHIVE_DB = "db/app.sqlite3"
ARCHIVE_MANIFEST = "manifest.json"
ARCHIVE_FILES_PREFIX = "files/"


class BackupError(Exception):
    """Refusal-grade failure: bad archive, corrupt checksum, unsafe target."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(member_bytes: bytes) -> dict:
    """Parse + validate the manifest member; raise BackupError on anything
    that is not a manifest of the current archive format."""
    try:
        manifest = json.loads(member_bytes.decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError(f"{ARCHIVE_MANIFEST} is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError(
            f"unsupported archive format: expected {FORMAT!r},"
            f" got {manifest.get('format') if isinstance(manifest, dict) else type(manifest)}"
        )
    for key in ("schemaVersion", "database", "files"):
        if key not in manifest:
            raise BackupError(f"manifest missing required key: {key}")
    return manifest
