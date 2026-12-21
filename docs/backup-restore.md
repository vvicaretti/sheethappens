# Backup & restore

A sheethappens instance keeps all state in two places: the SQLite DB
(`<data-dir>/app.sqlite3`, WAL mode) and the artefact/media files the DB
references by relative path (`projects/<pid>/…`). A backup is a
single `tar.gz` holding a consistent snapshot of both.

## Docker Compose

Compose stores data in a named volume. To copy a backup out of the running app:

    docker compose exec -T app python -m scripts.backup --data-dir /app/data --out /tmp/backup.tar.gz
    docker compose cp app:/tmp/backup.tar.gz ./sheethappens.tar.gz

Restore into an empty directory first. The commands below use the native Python environment.

## Native backup

```bash
uv run python -m scripts.backup --data-dir data --out backups/sheethappens-20261215.tar.gz
# --db-path overrides the DB location (default <data-dir>/app.sqlite3, SHEETRIGHT_DB_PATH)
```

Archive layout:

```
manifest.json          # written LAST; sha256 + size for the DB and every file
db/app.sqlite3         # consistent online snapshot (sqlite3 backup API)
files/<rel_path>       # every DB-referenced file, in its data-dir relative layout
```

Guarantees:

- **Safe against live writers.** The DB snapshot is taken with the
  [sqlite3 backup API](https://www.sqlite.org/backup.html), which reads a
  committed snapshot — the API/worker can keep running in WAL mode during the
  backup (no exclusive lock, no checkpoint dance). Files are read individually
  after the snapshot; a file written between the two moments appears, one
  written-and-deleted races are refused (missing file) rather than silently
  archived half-present.
- **Complete.** Every path referenced by `media_assets`, `artefacts`, and
  `runs.manifest_rel_path` is included. A referenced file missing on disk
  aborts the backup loudly — an archive that omits a referenced file would
  restore into a half-broken data dir.
- **Self-describing.** The manifest records the archive format
  (`sheetright-backup-1`), the schema version (max applied migration), and a
  sha256 + size for the DB and every file entry.

Backups include only files referenced by the database. Temporary uploads are excluded.

## Restore

```bash
uv run python -m scripts.restore --backup backups/sheethappens-20261215.tar.gz --data-dir restored-data
# --force overwrites an existing non-empty target data dir
```

Restore expectations:

1. **Verify first, write second.** Every manifest checksum (DB + all files) is
   verified before anything touches the target; any mismatch aborts with the
   offending path named and the target untouched. Corrupt archive members and
   unknown member names are refused the same way.
2. **Empty target, or `--force`.** An existing non-empty target data dir is
   refused without `--force` — restoring over the live DB of a running
   instance would corrupt in-flight state.
3. **DB restored via the backup API** into `<target>/<db-name>` (valid SQLite
   file; `-wal`/`-shm` regenerate on next open), then
   `PRAGMA integrity_check` must pass. Migrations are already applied in the
   snapshot — the restored dir is ready for the API/worker as-is.
4. **Files restored under the data dir** with the same traversal-proof
   resolution the API enforces; members read from the tar individually (never
   `extractall`), so `../`-style members cannot escape before the checks run.

After restore: stop any API/worker pointed at the target, restore, then point
`SHEETRIGHT_DATA_DIR` at the restored dir and start them.

## Deletion contract

`DELETE /api/v1/projects/{pid}` removes everything a project owns:

- **DB**: one row delete on `projects`; foreign keys are enforced per
  connection, so runs, run_events, media_assets, artefacts, and score
  revisions (including the self-referencing `parent_revision_id` chain)
  cascade. Verified by `tests/test_projects_delete_zero_leak.py` against a
  full run lifecycle.
- **Files**: every DB-referenced path is unlinked explicitly (traversal-proof)
  *before* the row delete — the DB delete is the commit point, so a failed
  file cleanup retries safely — then the project's data-dir subtree is swept
  (covering unreferenced leftovers such as crashed `.part` writes). A final
  check reports `DELETE_INCOMPLETE` rather than silently leaking files.
