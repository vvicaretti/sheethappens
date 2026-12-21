-- Initial schema
CREATE TABLE projects (
    id TEXT PRIMARY KEY,              -- p_<ulid-ish>
    title TEXT,
    settings_json TEXT NOT NULL DEFAULT '{}',
    active_revision TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE media_assets (
    id TEXT PRIMARY KEY,              -- a_<…>
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('original', 'normalised')),
    rel_path TEXT NOT NULL,           -- relative to data dir; never absolute
    checksum_sha256 TEXT NOT NULL,
    duration_sec REAL,
    channels INTEGER,
    sample_rate INTEGER,
    probe_json TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE runs (
    id TEXT PRIMARY KEY,              -- r_<…>
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES media_assets(id) ON DELETE CASCADE,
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

CREATE TABLE artefacts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN
        ('performance', 'tempo_map', 'score', 'musicxml', 'midi', 'pdf', 'manifest')),
    rel_path TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (run_id, kind)
);
