-- UPKB SQL Core v1
-- SQLite 3.35+; local-first, foreign keys enabled by the application.
-- This migration creates the normalized durable project knowledge store.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL CHECK(length(checksum_sha256) = 64)
);

CREATE TABLE projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    lifecycle_status TEXT NOT NULL DEFAULT 'active'
        CHECK(lifecycle_status IN ('active','paused','archived','blocked')),
    confidence_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK(confidence_status IN ('VERIFIED','REPORTED','PLANNED','UNKNOWN')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
);

CREATE TABLE repositories (
    repository_id INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    host TEXT NOT NULL DEFAULT 'github.com',
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    default_branch TEXT,
    visibility TEXT CHECK(visibility IN ('public','private','internal')),
    canonical_url TEXT NOT NULL,
    observed_commit TEXT,
    observed_at TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK(is_primary IN (0,1)),
    UNIQUE(host, owner, name)
);

CREATE TABLE agents (
    agent_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT,
    agent_kind TEXT NOT NULL DEFAULT 'assistant'
        CHECK(agent_kind IN ('assistant','critic','verifier','planner','executor','human','service')),
    trust_level TEXT NOT NULL DEFAULT 'unverified'
        CHECK(trust_level IN ('unverified','reported','verified')),
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
);

CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(project_id) ON DELETE RESTRICT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    channel TEXT NOT NULL,
    handoff_key TEXT,
    summary TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
);

CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    parent_task_id TEXT REFERENCES tasks(task_id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','claimed','running','blocked','verified','completed','failed','cancelled')),
    priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 0 AND 5),
    assigned_agent_id TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    source_session_id TEXT REFERENCES sessions(session_id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    due_at TEXT,
    acceptance_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(acceptance_json))
);

CREATE TABLE task_events (
    event_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE RESTRICT,
    sequence_no INTEGER NOT NULL CHECK(sequence_no > 0),
    event_type TEXT NOT NULL,
    actor_agent_id TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
    previous_hash TEXT NOT NULL CHECK(length(previous_hash) = 64),
    event_hash TEXT NOT NULL CHECK(length(event_hash) = 64),
    UNIQUE(task_id, sequence_no)
);

CREATE TABLE decisions (
    decision_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    task_id TEXT REFERENCES tasks(task_id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    decision TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK(status IN ('proposed','accepted','rejected','superseded')),
    confidence_status TEXT NOT NULL DEFAULT 'REPORTED'
        CHECK(confidence_status IN ('VERIFIED','REPORTED','PLANNED','UNKNOWN')),
    decided_by TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    supersedes_decision_id TEXT REFERENCES decisions(decision_id) ON DELETE RESTRICT,
    evidence_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(evidence_json))
);

CREATE TABLE research (
    research_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    lifecycle_status TEXT NOT NULL DEFAULT 'planned'
        CHECK(lifecycle_status IN ('planned','collecting','analyzing','challenged','verified','rejected','archived')),
    confidence_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK(confidence_status IN ('VERIFIED','REPORTED','PLANNED','UNKNOWN')),
    owner_agent_id TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    conclusions_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(conclusions_json))
);

CREATE TABLE sources (
    source_id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(project_id) ON DELETE RESTRICT,
    source_type TEXT NOT NULL
        CHECK(source_type IN ('repository','file','webpage','paper','dataset','conversation','runtime','other')),
    canonical_uri TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    publisher TEXT,
    observed_at TEXT NOT NULL,
    content_sha256 TEXT CHECK(content_sha256 IS NULL OR length(content_sha256) = 64),
    license_id TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(provenance_json))
);

CREATE TABLE claims (
    claim_id TEXT PRIMARY KEY,
    research_id TEXT NOT NULL REFERENCES research(research_id) ON DELETE RESTRICT,
    statement TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unverified'
        CHECK(status IN ('unverified','supported','challenged','refuted','inconclusive')),
    confidence REAL CHECK(confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    created_at TEXT NOT NULL
);

CREATE TABLE evidence (
    evidence_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id) ON DELETE RESTRICT,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    evidence_role TEXT NOT NULL DEFAULT 'supports'
        CHECK(evidence_role IN ('supports','contradicts','context')),
    excerpt TEXT NOT NULL DEFAULT '',
    locator TEXT NOT NULL DEFAULT '',
    verifier_agent_id TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    verification_status TEXT NOT NULL DEFAULT 'UNVERIFIED'
        CHECK(verification_status IN ('VERIFIED','REPORTED','UNVERIFIED','REJECTED')),
    observed_at TEXT NOT NULL,
    artifact_sha256 TEXT CHECK(artifact_sha256 IS NULL OR length(artifact_sha256) = 64)
);

CREATE TABLE experiments (
    experiment_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    research_id TEXT REFERENCES research(research_id) ON DELETE SET NULL,
    task_id TEXT REFERENCES tasks(task_id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK(status IN ('planned','running','passed','failed','blocked','cancelled')),
    config_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(config_json)),
    seed INTEGER,
    code_revision TEXT,
    started_at TEXT,
    completed_at TEXT,
    result_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(result_json))
);

CREATE TABLE artifacts (
    artifact_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    task_id TEXT REFERENCES tasks(task_id) ON DELETE SET NULL,
    experiment_id TEXT REFERENCES experiments(experiment_id) ON DELETE SET NULL,
    artifact_type TEXT NOT NULL,
    storage_uri TEXT NOT NULL,
    content_sha256 TEXT NOT NULL CHECK(length(content_sha256) = 64),
    size_bytes INTEGER CHECK(size_bytes IS NULL OR size_bytes >= 0),
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
);

CREATE TABLE checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    session_id TEXT REFERENCES sessions(session_id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    repository_commit TEXT,
    summary TEXT NOT NULL,
    next_action TEXT NOT NULL DEFAULT '',
    confidence_status TEXT NOT NULL DEFAULT 'REPORTED'
        CHECK(confidence_status IN ('VERIFIED','REPORTED','PLANNED','UNKNOWN')),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json))
);

CREATE TABLE entity_links (
    link_id INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    from_kind TEXT NOT NULL,
    from_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    to_kind TEXT NOT NULL,
    to_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(provenance_json)),
    UNIQUE(project_id, from_kind, from_id, relation, to_kind, to_id)
);

CREATE INDEX idx_tasks_project_status ON tasks(project_id, status);
CREATE INDEX idx_tasks_updated ON tasks(updated_at DESC);
CREATE INDEX idx_task_events_task_sequence ON task_events(task_id, sequence_no);
CREATE INDEX idx_decisions_project_status ON decisions(project_id, status);
CREATE INDEX idx_research_project_status ON research(project_id, lifecycle_status);
CREATE INDEX idx_sources_project_observed ON sources(project_id, observed_at DESC);
CREATE INDEX idx_claims_research_status ON claims(research_id, status);
CREATE INDEX idx_evidence_claim_status ON evidence(claim_id, verification_status);
CREATE INDEX idx_experiments_project_status ON experiments(project_id, status);
CREATE INDEX idx_artifacts_project_created ON artifacts(project_id, created_at DESC);
CREATE INDEX idx_checkpoints_project_created ON checkpoints(project_id, created_at DESC);
CREATE INDEX idx_links_from ON entity_links(project_id, from_kind, from_id);
CREATE INDEX idx_links_to ON entity_links(project_id, to_kind, to_id);

CREATE TRIGGER task_events_no_update
BEFORE UPDATE ON task_events BEGIN
    SELECT RAISE(ABORT, 'task_events are append-only');
END;
CREATE TRIGGER task_events_no_delete
BEFORE DELETE ON task_events BEGIN
    SELECT RAISE(ABORT, 'task_events are append-only');
END;
