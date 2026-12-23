"""Negative and positive contract tests for the UPKB JSON Schemas."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from build_context import BuildContextError, build_context
from validate_task_evidence import validate_task_evidence

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "SCHEMA"


def load_schema(name):
    schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())



class ContextBuilderContractTests(unittest.TestCase):
    COMMIT = "a" * 40

    def test_upkb_validator_source_compiles(self):
        source = (ROOT / "tools" / "validate_upkb.py").read_text(encoding="utf-8")
        compile(source, str(ROOT / "tools" / "validate_upkb.py"), "exec")

    def make_root(self, base, include_readme=True, checkpoint_path="PROJECTS/P1/CHECKPOINT.json"):
        root = Path(base) / "UPKB"
        (root / "CORE").mkdir(parents=True)
        (root / "INDEX").mkdir()
        (root / "PROJECTS" / "P1").mkdir(parents=True)
        for name in ("RULES.md", "SECURITY.md", "AGENT_START_PROTOCOL.md"):
            (root / "CORE" / name).write_text("test core", encoding="utf-8")
        (root / "README.md").write_text("UPKB test", encoding="utf-8")
        if include_readme:
            (root / "PROJECTS" / "P1" / "README.md").write_text("Project context", encoding="utf-8")
        checkpoint = {"checkpoint_id": "CP-1", "project_id": "P1", "verification_status": "REPORTED"}
        (root / "PROJECTS" / "P1" / "CHECKPOINT.json").write_text(json.dumps(checkpoint), encoding="utf-8")
        indexes = {
            "MASTER_INDEX.json": {},
            "PROJECT_INDEX.json": {"projects": [{"project_id": "P1", "name": "Project One"}]},
            "DOCUMENT_INDEX.json": {"records": []},
            "TASK_INDEX.json": {"records": []},
            "RESEARCH_INDEX.json": {"records": []},
            "AGENT_INDEX.json": {"agents": []},
            "ENVIRONMENT_INDEX.json": {"records": []},
            "CHECKPOINT_INDEX.json": {"records": [{
                "checkpoint_id": "CP-1", "project_id": "P1",
                "path": checkpoint_path, "updated_at": "2026-11-24T00:00:00Z",
            }]},
            "PULL_REQUEST_INDEX.json": {"records": []},
        }
        for name, value in indexes.items():
            (root / "INDEX" / name).write_text(json.dumps(value), encoding="utf-8")
        return root

    def test_context_packet_contains_exact_commit_and_project_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_root(tmp)
            packet = build_context(root, "P1", self.COMMIT)
            self.assertEqual(self.COMMIT, packet["upkb_commit"])
            self.assertEqual("P1", packet["project_id"])
            self.assertEqual("CP-1", packet["checkpoint"]["checkpoint_id"])
            self.assertEqual("Project context", packet["project_readme"])

    def test_context_builder_fails_closed_when_project_readme_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_root(tmp, include_readme=False)
            with self.assertRaisesRegex(BuildContextError, "PROJECTS/P1/README.md"):
                build_context(root, "P1", self.COMMIT)

    def test_context_builder_rejects_checkpoint_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_root(tmp, checkpoint_path="../outside.json")
            with self.assertRaisesRegex(BuildContextError, "unsafe checkpoint path"):
                build_context(root, "P1", self.COMMIT)

    def test_context_builder_requires_exact_source_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_root(tmp)
            with self.assertRaisesRegex(BuildContextError, "exact 40-character"):
                build_context(root, "P1", "unknown")

class SchemaContractTests(unittest.TestCase):
    def test_document_schema_rejects_missing_id_and_unknown_fields(self):
        validator = load_schema("document")
        self.assertTrue(list(validator.iter_errors({"title": "missing identity"})))
        self.assertTrue(list(validator.iter_errors({
            "document_id": "DOC-1", "project_id": "P1", "document_type": "other",
            "title": "Example", "status": "active", "verification_status": "VERIFIED",
            "created_at": "2026-11-24T00:00:00Z", "updated_at": "2026-11-24T00:00:00Z",
            "surprise": True,
        })))

    def test_document_schema_accepts_minimal_valid_record(self):
        validator = load_schema("document")
        record = {
            "document_id": "DOC-1", "project_id": "P1", "document_type": "other",
            "title": "Example", "status": "active", "verification_status": "VERIFIED",
            "created_at": "2026-11-24T00:00:00Z", "updated_at": "2026-11-24T00:00:00Z",
        }
        self.assertEqual([], list(validator.iter_errors(record)))

    def test_checkpoint_schema_rejects_invalid_evidence_status(self):
        validator = load_schema("checkpoint")
        record = {
            "checkpoint_id": "CP-1", "project_id": "P1",
            "updated_at": "2026-11-24T00:00:00Z", "updated_by": "test",
            "verification_status": "MAYBE",
        }
        self.assertTrue(list(validator.iter_errors(record)))

    def test_environment_schema_rejects_out_of_range_port(self):
        validator = load_schema("environment")
        record = {
            "environment_id": "ENV-1", "project_id": "P1", "host_type": "remote",
            "purpose": "test", "created_by": "test", "status": "running",
            "cleanup_policy": "never-auto-delete", "port": 70000,
        }
        self.assertTrue(list(validator.iter_errors(record)))


    def test_task_schema_validates_priority_and_required_fields(self):
        validator = load_schema("task")
        record = {
            "task_id": "TASK-1", "project_id": "P1", "title": "Inventory",
            "status": "active", "priority": "high", "owner": "GPT",
            "next_action": "Read source docs", "evidence": [],
            "verification_status": "REPORTED",
        }
        self.assertEqual([], list(validator.iter_errors(record)))
        record["priority"] = "urgent-ish"
        self.assertTrue(list(validator.iter_errors(record)))

    def test_agent_schema_rejects_unknown_agent_type(self):
        validator = load_schema("agent")
        record = {
            "agent_id": "GEMINI", "agent_type": "GEMINI", "status": "available",
            "capabilities": "Review", "verification_status": "REPORTED",
        }
        self.assertEqual([], list(validator.iter_errors(record)))
        record["agent_type"] = "UNREGISTERED"
        self.assertTrue(list(validator.iter_errors(record)))

    def test_pull_request_schema_rejects_malformed_commit_sha(self):
        validator = load_schema("pull_request")
        record = {
            "project_id": "P1", "repository": "owner/repo", "number": 7,
            "title": "Example", "head": "feature/example", "head_sha": "a" * 40,
            "base": "main", "draft": True, "url": "https://github.com/owner/repo/pull/7",
            "verification_status": "VERIFIED", "state": "open", "checked_at": "2026-11-24",
        }
        self.assertEqual([], list(validator.iter_errors(record)))
        record["head_sha"] = "not-a-sha"
        self.assertTrue(list(validator.iter_errors(record)))

    def test_research_schema_requires_provenance_and_adoption_state(self):
        validator = load_schema("research")
        record = {
            "research_id": "RES-1", "project_id": "P1", "title": "Model review",
            "source": "https://example.org/research", "source_date": "2026-11-24",
            "project_scope": ["P1"], "summary": "Reviewed candidate model.",
            "adoption_status": "under-review", "verification_status": "REPORTED",
        }
        self.assertEqual([], list(validator.iter_errors(record)))
        record["adoption_status"] = "deployed"
        self.assertTrue(list(validator.iter_errors(record)))


    def test_agent_report_schema_requires_exact_context_and_execution_evidence(self):
        validator = load_schema("agent_report")
        record = {
            "report_id": "RPT-1", "project_id": "P1", "task_id": "T1",
            "agent_id": "GEMINI", "agent_type": "GEMINI", "model": "test-model",
            "upkb_commit": "a" * 40, "context_id": "P1@" + "a" * 40,
            "execution_status": "partial", "generated_at": "2026-11-24T00:00:00Z",
            "summary": "Analysis completed with unverified items.",
            "changed_files": [], "evidence": ["https://example.org/run"],
            "checks": [{"name": "unit tests", "result": "passed", "exit_code": 0}],
            "unverified": ["Physical device"], "next_action": "Review report",
            "verification_status": "REPORTED",
        }
        self.assertEqual([], list(validator.iter_errors(record)))
        record["upkb_commit"] = "unknown"
        self.assertTrue(list(validator.iter_errors(record)))
        record["upkb_commit"] = "a" * 40
        record["checks"][0]["result"] = "green-ish"
        self.assertTrue(list(validator.iter_errors(record)))

    def test_all_schema_files_are_valid_draft_2020_12(self):
        for path in sorted(SCHEMA_DIR.glob("*.schema.json")):
            with self.subTest(schema=path.name):
                schema = json.loads(path.read_text(encoding="utf-8"))
                Draft202012Validator.check_schema(schema)
                self.assertEqual(
                    "https://json-schema.org/draft/2020-12/schema",
                    schema.get("$schema"),
                )

    def test_document_schema_accepts_research_plan_and_checkpoint_types(self):
        validator = load_schema("document")
        base = {
            "document_id": "DOC-CONTRACT-1",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "document_type": "research_plan",
            "title": "Research plan contract check",
            "status": "active",
            "verification_status": "REPORTED",
            "created_at": "2026-12-22T00:00:00Z",
            "updated_at": "2026-12-22T00:00:00Z",
        }
        self.assertEqual([], list(validator.iter_errors(base)))
        checkpoint_doc = dict(base, document_id="DOC-CONTRACT-2", document_type="checkpoint")
        self.assertEqual([], list(validator.iter_errors(checkpoint_doc)))
        invalid_doc = dict(base, document_id="DOC-CONTRACT-3", document_type="invalid_type")
        self.assertTrue(list(validator.iter_errors(invalid_doc)))


class ResearchEngineSchemaContractTests(unittest.TestCase):
    def test_legacy_research_record_remains_valid(self):
        validator = load_schema("research")
        record = {
            "research_id": "RES-LEGACY-1", "project_id": "P1",
            "title": "Legacy research", "source": "https://example.org/project",
            "source_date": "2026-11-24", "project_scope": ["P1"],
            "summary": "Existing format remains accepted.",
            "adoption_status": "under-review", "verification_status": "REPORTED",
            "evidence": ["https://example.org/evidence"],
        }
        self.assertEqual([], list(validator.iter_errors(record)))

    def test_research_record_accepts_claim_level_sources(self):
        validator = load_schema("research")
        record = {
            "research_id": "RES-CLAIMS-1", "project_id": "P1",
            "title": "Claim-level research", "source": "https://example.org/project",
            "source_date": "2026-11-28", "project_scope": ["P1"],
            "summary": "Claims are linked to typed sources.",
            "adoption_status": "under-review", "verification_status": "REPORTED",
            "record_version": "1.1.0", "lifecycle_status": "VERIFICATION_PENDING",
            "sources": [{
                "source_id": "SRC-1", "uri": "https://example.org/docs",
                "source_type": "official_documentation", "accessed_at": "2026-11-28T10:00:00Z",
                "version_ref": "v1.2.0",
            }],
            "claims": [{
                "claim_id": "CLM-1", "statement": "The library supports offline mode.",
                "importance": "high", "evidence_refs": ["SRC-1"],
                "confidence": "medium", "verifier_status": "pending",
                "analyst_id": "LOCAL_QWEN",
            }],
        }
        self.assertEqual([], list(validator.iter_errors(record)))

    def test_research_schema_rejects_malformed_content_hash_and_unknown_lifecycle(self):
        validator = load_schema("research")
        record = {
            "research_id": "RES-BAD-1", "project_id": "P1",
            "title": "Bad research", "source": "https://example.org",
            "source_date": "2026-11-28", "project_scope": ["P1"],
            "summary": "Invalid fields.", "adoption_status": "unknown",
            "verification_status": "UNKNOWN", "lifecycle_status": "DONE",
            "sources": [{
                "source_id": "SRC-1", "uri": "https://example.org/docs",
                "source_type": "official_documentation", "content_sha256": "not-a-hash",
            }],
        }
        self.assertTrue(list(validator.iter_errors(record)))

    def test_experiment_schema_accepts_planned_record(self):
        validator = load_schema("experiment")
        record = {
            "experiment_id": "EXP-1", "research_id": "RES-1", "project_id": "P1",
            "hypothesis": "Candidate reduces latency versus baseline.",
            "baseline": "baseline-runtime@1.0",
            "success_criteria": ["p95 latency improves by at least 10%"],
            "source_revisions": [
                {"component": "model", "revision": "sha256:abc", "kind": "model_revision"},
                {"component": "runtime", "revision": "1.0.0", "kind": "runtime_version"},
            ],
            "environment_id": None, "status": "PLANNED",
            "planned_at": "2026-11-28T10:00:00Z", "owner": "Factory",
            "metrics": [], "repetitions": 3, "artifacts": [],
        }
        self.assertEqual([], list(validator.iter_errors(record)))

    def test_experiment_schema_rejects_bad_hash_and_missing_finish_time(self):
        validator = load_schema("experiment")
        record = {
            "experiment_id": "EXP-2", "research_id": "RES-1", "project_id": "P1",
            "hypothesis": "Check repeatability.", "baseline": "baseline@1",
            "source_revisions": [{"component": "code", "revision": "a" * 40, "kind": "source_commit"}],
            "environment_id": None, "status": "PASSED",
            "planned_at": "2026-11-28T10:00:00Z", "owner": "Factory",
            "metrics": [], "repetitions": 1,
            "artifacts": [{"uri": "https://example.org/result.json", "sha256": "invalid"}],
        }
        self.assertTrue(list(validator.iter_errors(record)))



    def test_independent_pass_requires_verifier_and_evidence(self):
        validator = load_schema("research")
        record = {
            "research_id": "RES-VERIFIER-1", "project_id": "P1",
            "title": "Verifier gate", "source": "https://example.org",
            "source_date": "2026-11-28", "project_scope": ["P1"],
            "summary": "Independent verification requires evidence.",
            "adoption_status": "under-review", "verification_status": "REPORTED",
            "claims": [{
                "claim_id": "CLM-1", "statement": "A testable claim.",
                "importance": "critical", "evidence_refs": [],
                "confidence": "high", "verifier_status": "independent_pass",
            }],
        }
        self.assertTrue(list(validator.iter_errors(record)))

    def _run_validator_with_index_changes(self, mutate):
        with tempfile.TemporaryDirectory() as tmp:
            copied = Path(tmp) / "UPKB"
            shutil.copytree(ROOT, copied)
            mutate(copied / "INDEX")
            result = subprocess.run(
                [sys.executable, str(copied / "tools" / "validate_upkb.py")],
                capture_output=True, text=True, check=False,
            )
            return result

    def test_validator_rejects_experiment_with_unknown_research_id(self):
        def mutate(index_dir):
            path = index_dir / "EXPERIMENT_INDEX.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["records"] = [{
                "experiment_id": "EXP-UNKNOWN-1", "research_id": "RES-MISSING",
                "project_id": "UNIVERSAL_AI_FACTORY", "hypothesis": "Check a candidate.",
                "baseline": "baseline@1", "source_revisions": [
                    {"component": "model", "revision": "v1", "kind": "model_revision"}
                ],
                "environment_id": None, "status": "PLANNED",
                "planned_at": "2026-11-28T10:00:00Z", "owner": "test",
                "metrics": [], "repetitions": 1, "artifacts": [],
            }]
            path.write_text(json.dumps(document), encoding="utf-8")
        result = self._run_validator_with_index_changes(mutate)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("unknown research_id", result.stdout)

    def test_validator_rejects_master_index_path_traversal(self):
        def mutate(index_dir):
            path = index_dir / "MASTER_INDEX.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["projects_index"] = "../INDEX/PROJECT_INDEX.json"
            path.write_text(json.dumps(document), encoding="utf-8")
        result = self._run_validator_with_index_changes(mutate)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("MASTER_INDEX: projects_index contains an unsafe index path", result.stdout)

    def test_validator_excludes_research_with_unknown_project_from_foreign_keys(self):
        def mutate(index_dir):
            research_path = index_dir / "RESEARCH_INDEX.json"
            research = json.loads(research_path.read_text(encoding="utf-8"))
            research["records"] = [{
                "research_id": "RES-INVALID-PROJECT", "project_id": "PROJECT-DOES-NOT-EXIST",
                "title": "Invalid project reference", "source": "https://example.org/project",
                "source_date": "2026-11-28", "project_scope": ["PROJECT-DOES-NOT-EXIST"],
                "summary": "This record must not satisfy experiment foreign keys.",
                "adoption_status": "under-review", "verification_status": "REPORTED",
            }]
            research_path.write_text(json.dumps(research), encoding="utf-8")
            experiment_path = index_dir / "EXPERIMENT_INDEX.json"
            experiment = json.loads(experiment_path.read_text(encoding="utf-8"))
            experiment["records"] = [{
                "experiment_id": "EXP-INVALID-RESEARCH", "research_id": "RES-INVALID-PROJECT",
                "project_id": "UNIVERSAL_AI_FACTORY", "hypothesis": "Check invalid FK filtering.",
                "baseline": "baseline@1", "source_revisions": [
                    {"component": "model", "revision": "v1", "kind": "model_revision"}
                ],
                "environment_id": None, "status": "PLANNED",
                "planned_at": "2026-11-28T10:00:00Z", "owner": "test",
                "metrics": [], "repetitions": 1, "artifacts": [],
            }]
            experiment_path.write_text(json.dumps(experiment), encoding="utf-8")
        result = self._run_validator_with_index_changes(mutate)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("unknown project_id 'PROJECT-DOES-NOT-EXIST'", result.stdout)
        self.assertIn("unknown research_id 'RES-INVALID-PROJECT'", result.stdout)

    def test_validator_rejects_claim_with_unknown_source_reference(self):
        def mutate(index_dir):
            path = index_dir / "RESEARCH_INDEX.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["records"] = [{
                "research_id": "RES-SOURCE-1", "project_id": "UNIVERSAL_AI_FACTORY",
                "title": "Evidence linkage test", "source": "https://example.org/project",
                "source_date": "2026-11-28", "project_scope": ["UNIVERSAL_AI_FACTORY"],
                "summary": "A claim references a source that is not registered.",
                "adoption_status": "under-review", "verification_status": "REPORTED",
                "sources": [],
                "claims": [{
                    "claim_id": "CLM-1", "statement": "A claim requiring evidence.",
                    "importance": "high", "evidence_refs": ["SRC-MISSING"],
                    "confidence": "unverified", "verifier_status": "pending",
                }],
            }]
            path.write_text(json.dumps(document), encoding="utf-8")
        result = self._run_validator_with_index_changes(mutate)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("unknown evidence_refs", result.stdout)

    def test_validator_rejects_same_agent_as_independent_verifier(self):
        def mutate(index_dir):
            path = index_dir / "RESEARCH_INDEX.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["records"] = [{
                "research_id": "RES-SELF-1", "project_id": "UNIVERSAL_AI_FACTORY",
                "title": "Independence test", "source": "https://example.org/project",
                "source_date": "2026-11-28", "project_scope": ["UNIVERSAL_AI_FACTORY"],
                "summary": "Verifier identity must be distinct.",
                "adoption_status": "under-review", "verification_status": "REPORTED",
                "sources": [{
                    "source_id": "SRC-1", "uri": "https://example.org/docs",
                    "source_type": "official_documentation",
                }],
                "claims": [{
                    "claim_id": "CLM-1", "statement": "Claim under review.",
                    "importance": "high", "evidence_refs": ["SRC-1"],
                    "confidence": "high", "verifier_status": "independent_pass",
                    "analyst_id": "AGENT-A", "verifier_id": "AGENT-A",
                    "critic_id": "CRITIC-C", "critic_status": "no_issue_found",
                    "critic_report_ref": "ARTIFACTS/RESEARCH_CRITIQUE/CRIT-1.json",
                    "critic_report_sha256": "b" * 64,
                    "reviewed_upkb_commit": "a" * 40,
                    "verification_report_ref": "ARTIFACTS/RESEARCH_VERIFICATION/VRPT-1.json",
                    "verification_report_sha256": "c" * 64,
                }],
            }]
            path.write_text(json.dumps(document), encoding="utf-8")
        result = self._run_validator_with_index_changes(mutate)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("distinct verifier_id", result.stdout)


class TaskEvidenceContractTests(unittest.TestCase):
    BASE = "1" * 40
    TESTED = "2" * 40
    DIGEST = "a" * 64

    def valid_record(self):
        return {
            "contract": "factory.task-verification",
            "contract_version": 1,
            "task_id": "TASK-1",
            "project_id": "P1",
            "repository": "owner/repo",
            "base_commit": self.BASE,
            "tested_commit": self.TESTED,
            "profile_id": "repo-policy@v1",
            "checks": [{
                "check_id": "unit-tests",
                "result": "passed",
                "exit_code": 0,
                "evidence": {
                    "kind": "workflow_run",
                    "uri": "https://github.com/owner/repo/actions/runs/123",
                    "sha256": self.DIGEST,
                },
            }],
            "verified_by": "reviewer",
            "verified_at": "2026-12-05T12:00:00Z",
        }

    def validate(self, record):
        return validate_task_evidence(
            record,
            expected_task_id="TASK-1",
            expected_project_id="P1",
            expected_repository="owner/repo",
            expected_base_commit=self.BASE,
            expected_tested_commit=self.TESTED,
            expected_profile_id="repo-policy@v1",
            required_check_ids={"unit-tests"},
            allowed_evidence_hosts={"github.com"},
        )

    def test_valid_commit_bound_evidence_is_accepted(self):
        self.assertEqual([], self.validate(self.valid_record()))

    def test_wrong_tested_commit_is_rejected(self):
        record = self.valid_record()
        record["tested_commit"] = "3" * 40
        self.assertTrue(any("tested_commit" in error for error in self.validate(record)))

    def test_wrong_repository_or_profile_is_rejected(self):
        record = self.valid_record()
        record["repository"] = "other/repo"
        record["profile_id"] = "untrusted@latest"
        errors = self.validate(record)
        self.assertTrue(any("repository" in error for error in errors))
        self.assertTrue(any("profile_id" in error for error in errors))

    def test_duplicate_check_ids_are_rejected(self):
        record = self.valid_record()
        duplicate = json.loads(json.dumps(record["checks"][0]))
        duplicate["evidence"]["sha256"] = "b" * 64
        record["checks"].append(duplicate)
        self.assertTrue(any("duplicate check_id" in error for error in self.validate(record)))

    def test_missing_and_unexpected_checks_are_rejected(self):
        record = self.valid_record()
        record["checks"][0]["check_id"] = "other-check"
        errors = self.validate(record)
        self.assertTrue(any("missing required checks" in error for error in errors))
        self.assertTrue(any("unexpected checks" in error for error in errors))

    def test_untrusted_evidence_host_is_rejected(self):
        record = self.valid_record()
        record["checks"][0]["evidence"]["uri"] = "https://attacker.example/run/123"
        self.assertTrue(any("not trusted" in error for error in self.validate(record)))


    def test_github_evidence_path_must_match_expected_repository(self):
        record = self.valid_record()
        record["checks"][0]["evidence"]["uri"] = "https://github.com/attacker/other/actions/runs/123"
        self.assertTrue(any("does not match expected repository" in error for error in self.validate(record)))

    def test_non_https_evidence_uri_is_rejected(self):
        record = self.valid_record()
        record["checks"][0]["evidence"]["uri"] = "http://github.com/owner/repo/run/123"
        self.assertTrue(any("not trusted" in error for error in self.validate(record)))


    def test_nonstandard_evidence_port_is_rejected(self):
        record = self.valid_record()
        record["checks"][0]["evidence"]["uri"] = "https://github.com:444/owner/repo/run/123"
        self.assertTrue(any("not trusted" in error for error in self.validate(record)))

    def test_evidence_uri_with_embedded_credentials_is_rejected(self):
        record = self.valid_record()
        record["checks"][0]["evidence"]["uri"] = "https://user:pass@github.com/owner/repo/run/123"
        self.assertTrue(any("not trusted" in error for error in self.validate(record)))

    def test_failed_check_cannot_be_used_for_successful_verification(self):
        record = self.valid_record()
        record["checks"][0]["result"] = "failed"
        self.assertTrue(self.validate(record))


if __name__ == "__main__":
    unittest.main()
