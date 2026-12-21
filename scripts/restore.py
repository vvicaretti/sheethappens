"""Restore a sheethappens backup archive into a (empty) data dir.

Usage:
    uv run python -m scripts.restore --backup sheethappens.tar.gz --data-dir data/restored

Safety rules:
- every manifest checksum is verified BEFORE anything is written; a mismatch
  aborts with the offending archive path named (exit 2, target untouched)
- an existing non-empty target data dir is refused without --force — restore
  over the live DB of a running instance would corrupt state mid-flight
- the DB is restored via the sqlite3 backup API into the target path (valid
  SQLite file on disk; -wal/-shm regenerate on next open), then
  integrity-checked
- file entries restore under the data dir with the same traversal-proof
  resolution the API enforces (storage.artefact_path semantics) — an archive
  member whose rel path escapes the target is refused

Members are read one-by-one from the tar (never extractall), so archive
traversal tricks (`../`, absolute paths, symlinks) cannot write outside the
staging dir even before the manifest check runs. Stop the API/worker pointing
at the target before restoring; afterwards point SHEETRIGHT_DATA_DIR at the
restored dir and start them — migrations are already applied in the snapshot.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

from scripts.backup_common import (
    ARCHIVE_DB,
    ARCHIVE_FILES_PREFIX,
    ARCHIVE_MANIFEST,
    BackupError,
    load_manifest,
    sha256_file,
)


def _hash_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _read_members(archive: Path) -> dict[str, bytes]:
    """Read every archive member into memory (backups are audio-scale, not
    video-scale). Refuses non-regular/escaping members outright."""
    members: dict[str, bytes] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.isreg():
                raise BackupError(f"archive member is not a regular file: {member.name}")
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise BackupError(f"archive member escapes the archive root: {member.name}")
            f = tar.extractfile(member)
            if f is None:
                raise BackupError(f"archive member unreadable: {member.name}")
            members[member.name] = f.read()
    return members


def _expected_prefixes(members: dict[str, bytes]) -> None:
    known = {ARCHIVE_DB, ARCHIVE_MANIFEST}
    for name in members:
        if name not in known and not name.startswith(ARCHIVE_FILES_PREFIX):
            raise BackupError(f"unexpected archive member: {name}")


def restore_backup(archive: Path, data_dir: Path, force: bool = False) -> dict:
    """Verify + restore; returns the manifest. Raises BackupError on refusal."""
    if not archive.is_file():
        raise BackupError(f"backup archive not found: {archive}")
    members = _read_members(archive)
    if ARCHIVE_MANIFEST not in members:
        raise BackupError(f"archive has no {ARCHIVE_MANIFEST} member")
    _expected_prefixes(members)
    manifest = load_manifest(members[ARCHIVE_MANIFEST])

    if ARCHIVE_DB not in members:
        raise BackupError(f"archive has no {ARCHIVE_DB} member")
    expected_db = manifest["database"].get("sha256")
    if not isinstance(expected_db, str):
        raise BackupError("manifest database entry has no sha256")

    # ---- verify EVERYTHING before writing anything -------------------------
    data_dir = data_dir.resolve()
    if data_dir.exists() and any(data_dir.iterdir()) and not force:
        raise BackupError(
            f"target data dir is not empty: {data_dir} — pass --force to overwrite"
        )

    files: list[dict] = manifest["files"] if isinstance(manifest["files"], list) else []
    for entry in files:
        rel = entry.get("relPath") if isinstance(entry, dict) else None
        if not isinstance(rel, str) or not rel:
            raise BackupError("manifest file entry has no relPath")
        arcname = ARCHIVE_FILES_PREFIX + rel
        if arcname not in members:
            raise BackupError(f"archive missing referenced file: {rel} ({arcname})")

    with tempfile.TemporaryDirectory(prefix="sheetright-restore-") as tmp:
        tmp_dir = Path(tmp)
        db_src = tmp_dir / "db.sqlite3"
        db_src.write_bytes(members[ARCHIVE_DB])
        actual = sha256_file(db_src)
        if actual != expected_db:
            raise BackupError(
                f"checksum mismatch for {ARCHIVE_DB}: manifest {expected_db}, archive {actual}"
            )
        for entry in files:
            arcname = ARCHIVE_FILES_PREFIX + entry["relPath"]
            actual = _hash_bytes(members[arcname])
            if actual != entry.get("sha256"):
                raise BackupError(
                    f"checksum mismatch for {entry['relPath']}: manifest"
                    f" {entry.get('sha256')}, archive {actual}"
                )

        # ---- write phase: all checks passed --------------------------------
        data_dir.mkdir(parents=True, exist_ok=True)
        target_db = data_dir / manifest["database"].get("name", "app.sqlite3")
        src = sqlite3.connect(db_src)
        try:
            dst = sqlite3.connect(target_db)
            try:
                src.backup(dst)  # type: ignore[arg-type]
            finally:
                dst.close()
        finally:
            src.close()
        restored = sqlite3.connect(target_db)
        try:
            broken = restored.execute("PRAGMA integrity_check").fetchone()[0]
            if broken != "ok":
                raise BackupError(f"restored database failed integrity_check: {broken}")
        finally:
            restored.close()

        for entry in files:
            rel = entry["relPath"]
            candidate = (data_dir / rel).resolve()
            if not candidate.is_relative_to(data_dir):
                raise BackupError(f"manifest rel path escapes the data dir: {rel}")
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_bytes(members[ARCHIVE_FILES_PREFIX + rel])
            written = sha256_file(candidate)
            if written != entry["sha256"]:
                raise BackupError(f"restored file failed post-write checksum: {rel}")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.restore")
    parser.add_argument("--backup", required=True, help="archive produced by scripts.backup")
    parser.add_argument("--data-dir", required=True, help="target data dir (must be empty without --force)")
    parser.add_argument("--force", action="store_true", help="overwrite an existing non-empty data dir")
    args = parser.parse_args(argv)
    try:
        manifest = restore_backup(Path(args.backup), Path(args.data_dir), force=args.force)
    except BackupError as exc:
        print(f"restore refused: {exc}", file=sys.stderr)
        return 2
    print(
        f"restored {args.data_dir} (schema v{manifest['schemaVersion']},"
        f" {len(manifest['files'])} files) — point SHEETRIGHT_DATA_DIR here and restart"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
