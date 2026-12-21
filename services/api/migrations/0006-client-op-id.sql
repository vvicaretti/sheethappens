-- Store a client operation ID to make autosave retries idempotent.

ALTER TABLE score_revisions ADD COLUMN client_op_id TEXT;

CREATE UNIQUE INDEX idx_score_revisions_client_op
    ON score_revisions(run_id, client_op_id) WHERE client_op_id IS NOT NULL;
