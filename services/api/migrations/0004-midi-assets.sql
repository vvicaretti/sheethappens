-- MIDI file assets + paired-take run bindings.
-- SQLite can't alter CHECK constraints or relax NOT NULL: rebuild + copy + rename
-- (same pattern as 0002). The migration runner (db.py) disables foreign_keys
-- around each script so parent tables (media_assets, runs) can be rebuilt while
-- child tables still reference them by name.

CREATE TABLE media_assets_new (
    id TEXT PRIMARY KEY,              -- a_<…>
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('original', 'normalised', 'midi')),
    rel_path TEXT NOT NULL,           -- relative to data dir; never absolute
    checksum_sha256 TEXT NOT NULL,
    duration_sec REAL,
    channels INTEGER,
    sample_rate INTEGER,
    probe_json TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
INSERT INTO media_assets_new (id, project_id, kind, rel_path, checksum_sha256,
        duration_sec, channels, sample_rate, probe_json, created_at)
    SELECT id, project_id, kind, rel_path, checksum_sha256, duration_sec,
           channels, sample_rate, probe_json, created_at FROM media_assets;
DROP TABLE media_assets;
ALTER TABLE media_assets_new RENAME TO media_assets;

-- runs.asset_id becomes the OPTIONAL paired audio asset: a performance-mode MIDI
-- take binds the note source in midi_asset_id and (when the project has audio)
-- keeps the audio take in asset_id for playback. Composition runs keep both
-- semantics unchanged (asset_id = the only/primary asset, midi_asset_id NULL).
CREATE TABLE runs_new (
    id TEXT PRIMARY KEY,              -- r_<…>
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    asset_id TEXT REFERENCES media_assets(id) ON DELETE CASCADE,
    midi_asset_id TEXT REFERENCES media_assets(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN
        ('queued', 'claimed', 'running', 'succeeded', 'failed', 'cancelled')),
    stage TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    engine_name TEXT,
    engine_version TEXT,
    settings_json TEXT NOT NULL DEFAULT '{}',
    manifest_rel_path TEXT,
    lease_owner TEXT,
    lease_expires_at TEXT,
    heartbeat_at TEXT,
    idempotency_key TEXT UNIQUE,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
INSERT INTO runs_new (id, project_id, asset_id, midi_asset_id, status, stage,
        attempts, engine_name, engine_version, settings_json, manifest_rel_path,
        lease_owner, lease_expires_at, heartbeat_at, idempotency_key, error_code,
        error_message, created_at, started_at, finished_at, updated_at)
    SELECT id, project_id, asset_id, NULL, status, stage, attempts, engine_name,
           engine_version, settings_json, manifest_rel_path, lease_owner,
           lease_expires_at, heartbeat_at, idempotency_key, error_code,
           error_message, created_at, started_at, finished_at, updated_at
        FROM runs;
DROP TABLE runs;
ALTER TABLE runs_new RENAME TO runs;

-- artefacts gain the 'midi_source' kind: byte-exact copy of the run's input
-- MIDI ('midi' stays the EXPORTED score MIDI — the two must not collide on the
-- UNIQUE(run_id, kind) index).
CREATE TABLE artefacts_new (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN
        ('normalised', 'midi_source', 'performance', 'tempo_map', 'score',
         'musicxml', 'midi', 'pdf', 'manifest')),
    rel_path TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (run_id, kind)
);
INSERT INTO artefacts_new (id, run_id, kind, rel_path, checksum_sha256, created_at)
    SELECT id, run_id, kind, rel_path, checksum_sha256, created_at FROM artefacts;
DROP TABLE artefacts;
ALTER TABLE artefacts_new RENAME TO artefacts;
