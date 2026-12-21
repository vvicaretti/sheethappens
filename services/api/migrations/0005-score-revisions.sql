-- Store canonical score revisions inline so each edit batch and revision save share a transaction.

CREATE TABLE score_revisions (
    id TEXT PRIMARY KEY,                -- sv_<hex16>
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    parent_revision_id TEXT REFERENCES score_revisions(id),
    kind TEXT NOT NULL CHECK (kind IN ('original', 'edit')),
    canonical_json TEXT NOT NULL,
    base_version INTEGER NOT NULL CHECK (base_version >= 1),
    schema_version TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Optimistic concurrency: base_version is monotonic per run and
-- every save names the base it was cut from; a stale save 409s, never LWW.
CREATE UNIQUE INDEX idx_score_revisions_run_base
    ON score_revisions(run_id, base_version);

-- Exactly one original per run (the lazy seed target; edits fan out from it).
CREATE UNIQUE INDEX idx_score_revisions_original
    ON score_revisions(run_id) WHERE kind = 'original';
