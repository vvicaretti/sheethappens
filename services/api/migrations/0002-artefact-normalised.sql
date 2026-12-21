-- artefacts gain the 'normalised' kind (pipeline intermediate).
-- SQLite can't alter a CHECK constraint: rebuild + copy + rename.
CREATE TABLE artefacts_new (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN
        ('normalised', 'performance', 'tempo_map', 'score', 'musicxml', 'midi', 'pdf', 'manifest')),
    rel_path TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (run_id, kind)
);
INSERT INTO artefacts_new (id, run_id, kind, rel_path, checksum_sha256, created_at)
    SELECT id, run_id, kind, rel_path, checksum_sha256, created_at FROM artefacts;
DROP TABLE artefacts;
ALTER TABLE artefacts_new RENAME TO artefacts;
