-- A repository can serve multiple logical projects (for example a product
-- repository and a separately tracked experiment). Keep repositories canonical
-- and model project membership explicitly.
CREATE TABLE project_repositories (
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    repository_id INTEGER NOT NULL REFERENCES repositories(repository_id) ON DELETE RESTRICT,
    relationship TEXT NOT NULL DEFAULT 'primary'
        CHECK(relationship IN ('primary','shared','experiment','upstream','dependency')),
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK(is_primary IN (0,1)),
    provenance_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(provenance_json)),
    PRIMARY KEY(project_id, repository_id)
);

CREATE UNIQUE INDEX idx_project_repositories_one_primary
    ON project_repositories(project_id)
    WHERE is_primary = 1;
CREATE INDEX idx_project_repositories_repository
    ON project_repositories(repository_id, project_id);
