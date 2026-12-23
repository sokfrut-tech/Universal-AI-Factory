-- Preserve exact legacy UPKB index records and their source provenance.
-- This is an append-only import archive; normalized projections are separate.
CREATE TABLE legacy_records (
    record_type TEXT NOT NULL
        CHECK(record_type IN (
            'project','agent','document','task','research','experiment',
            'environment','checkpoint','pull_request'
        )),
    record_id TEXT NOT NULL,
    project_id TEXT REFERENCES projects(project_id) ON DELETE RESTRICT,
    source_index_path TEXT NOT NULL,
    source_index_sha256 TEXT NOT NULL CHECK(length(source_index_sha256) = 64),
    record_sha256 TEXT NOT NULL CHECK(length(record_sha256) = 64),
    import_batch_id TEXT NOT NULL CHECK(length(import_batch_id) = 64),
    record_json TEXT NOT NULL CHECK(json_valid(record_json)),
    imported_at TEXT NOT NULL,
    PRIMARY KEY(record_type, record_id, source_index_sha256)
);

CREATE INDEX idx_legacy_records_project_type
    ON legacy_records(project_id, record_type);
CREATE INDEX idx_legacy_records_type_id
    ON legacy_records(record_type, record_id);
CREATE INDEX idx_legacy_records_batch
    ON legacy_records(import_batch_id);
