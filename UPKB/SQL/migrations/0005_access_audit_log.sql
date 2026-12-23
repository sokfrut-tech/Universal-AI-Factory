CREATE TABLE access_audit_log (
    sequence_no INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id TEXT NOT NULL UNIQUE,
    occurred_at TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    actor_kind TEXT NOT NULL CHECK(actor_kind IN ('human','agent','service')),
    action TEXT NOT NULL CHECK(action IN ('read_project_context','search_project')),
    project_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('allowed','denied','error')),
    request_id TEXT,
    query_sha256 TEXT CHECK(query_sha256 IS NULL OR length(query_sha256) = 64),
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json)),
    previous_hash TEXT NOT NULL CHECK(length(previous_hash) = 64),
    event_hash TEXT NOT NULL CHECK(length(event_hash) = 64)
);

CREATE INDEX idx_access_audit_project_time
ON access_audit_log(project_id, occurred_at DESC);

CREATE INDEX idx_access_audit_actor_time
ON access_audit_log(actor_id, occurred_at DESC);

CREATE TRIGGER access_audit_log_no_update
BEFORE UPDATE ON access_audit_log BEGIN
    SELECT RAISE(ABORT, 'access_audit_log is append-only');
END;

CREATE TRIGGER access_audit_log_no_delete
BEFORE DELETE ON access_audit_log BEGIN
    SELECT RAISE(ABORT, 'access_audit_log is append-only');
END;
