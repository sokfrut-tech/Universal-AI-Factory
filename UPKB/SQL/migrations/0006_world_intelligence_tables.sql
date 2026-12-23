-- UPKB SQL Core Migration 0006: World Intelligence tables (W0-W4)
-- Designed to apply cleanly on top of UPKB SQL Core v1 (PR #60, migrations 0001-0005).
-- Adds normalized, project-scoped epistemic world memory and clean-room Dual-Graph tables.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS world_assertions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    assertion_id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object_value TEXT NOT NULL,
    layer TEXT NOT NULL CHECK(layer IN (
        'physical','chemical','biological','cognitive',
        'social','technological','ecological','abstract'
    )),
    status TEXT NOT NULL CHECK(status IN (
        'observed','derived','inferred','predicted',
        'counterfactual','normative','disputed','retracted'
    )),
    knowledge_category TEXT NOT NULL CHECK(knowledge_category IN (
        'fact','hypothesis','prediction','normative_rule','retracted'
    )),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    confidence REAL NOT NULL CHECK(confidence >= 0.0 AND confidence <= 1.0),
    uncertainty REAL NOT NULL CHECK(uncertainty >= 0.0 AND uncertainty <= 1.0),
    source TEXT NOT NULL,
    method TEXT NOT NULL,
    valid_time TEXT NOT NULL,
    observed_time TEXT NOT NULL,
    superseded_by TEXT DEFAULT NULL REFERENCES world_assertions(assertion_id) ON DELETE RESTRICT,
    evidence_sha256 TEXT NOT NULL CHECK(
        length(evidence_sha256) = 64
        AND evidence_sha256 NOT GLOB '*[^0-9a-fA-F]*'
    )
);

CREATE TABLE IF NOT EXISTS world_events (
    sequence_no INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
    previous_hash TEXT NOT NULL CHECK(
        length(previous_hash) = 64
        AND previous_hash NOT GLOB '*[^0-9a-fA-F]*'
    ),
    event_hash TEXT NOT NULL CHECK(
        length(event_hash) = 64
        AND event_hash NOT GLOB '*[^0-9a-fA-F]*'
    )
);

CREATE TABLE IF NOT EXISTS asset_nodes (
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    asset_key TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(attributes_json)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, asset_key)
);

CREATE TABLE IF NOT EXISTS exploration_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    task_id TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    predicted_success REAL NOT NULL CHECK(predicted_success >= 0.0 AND predicted_success <= 1.0),
    actual_success INTEGER NOT NULL CHECK(actual_success IN (0, 1)),
    evidence_sha256 TEXT NOT NULL CHECK(
        length(evidence_sha256) = 64
        AND evidence_sha256 NOT GLOB '*[^0-9a-fA-F]*'
    ),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_world_assertions_proj_subj_pred
    ON world_assertions(project_id, subject, predicate);
CREATE INDEX IF NOT EXISTS idx_world_assertions_proj_cat
    ON world_assertions(project_id, knowledge_category, status);
CREATE INDEX IF NOT EXISTS idx_world_events_proj_seq
    ON world_events(project_id, sequence_no);
CREATE INDEX IF NOT EXISTS idx_exploration_edges_proj_task
    ON exploration_edges(project_id, task_id);

CREATE TRIGGER IF NOT EXISTS world_assertions_no_delete
BEFORE DELETE ON world_assertions BEGIN
    SELECT RAISE(ABORT, 'world_assertions history cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS world_assertions_only_retract_update
BEFORE UPDATE ON world_assertions
WHEN (
    NEW.assertion_id != OLD.assertion_id
    OR NEW.project_id != OLD.project_id
    OR NEW.subject != OLD.subject
    OR NEW.predicate != OLD.predicate
    OR NEW.object_value != OLD.object_value
    OR NEW.layer != OLD.layer
    OR NEW.version != OLD.version
    OR NEW.confidence != OLD.confidence
    OR NEW.uncertainty != OLD.uncertainty
    OR NEW.source != OLD.source
    OR NEW.method != OLD.method
    OR NEW.valid_time != OLD.valid_time
    OR NEW.observed_time != OLD.observed_time
    OR NEW.evidence_sha256 != OLD.evidence_sha256
    OR OLD.status = 'retracted'
    OR OLD.superseded_by IS NOT NULL
    OR NEW.status != 'retracted'
    OR NEW.knowledge_category != 'retracted'
    OR NEW.superseded_by IS NULL
)
BEGIN
    SELECT RAISE(ABORT, 'world_assertions are immutable except one-way retraction');
END;

CREATE TRIGGER IF NOT EXISTS world_events_no_update
BEFORE UPDATE ON world_events BEGIN
    SELECT RAISE(ABORT, 'world_events are append-only');
END;

CREATE TRIGGER IF NOT EXISTS world_events_no_delete
BEFORE DELETE ON world_events BEGIN
    SELECT RAISE(ABORT, 'world_events are append-only');
END;
