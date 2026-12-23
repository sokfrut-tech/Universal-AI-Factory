"""Positive and adversarial contract tests for Verifier Run Manifest v1."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from validate_verifier_run_manifest import validate_verifier_run_manifest

REPOSITORY = "sokfrut-tech/Universal-AI-Factory"
BASE_COMMIT = "1" * 40
TESTED_COMMIT = "2" * 40
TREE_DIGEST = "3" * 64
ARTIFACT_DIGEST = "4" * 64
NONCE = "a" * 32
HOSTS = {"github.com"}


class VerifierRunManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "SCHEMA").mkdir()
        source_schema = Path(__file__).resolve().parents[1] / "SCHEMA" / "verifier_run_manifest.schema.json"
        shutil.copy2(source_schema, self.root / "SCHEMA" / source_schema.name)
        schema = json.loads(source_schema.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)

    def valid_manifest(self):
        return {
            "contract": "factory.verifier-run-manifest",
            "contract_version": 1,
            "run_id": "RUN-2026-001",
            "nonce": NONCE,
            "task_id": "TASK-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "repository": REPOSITORY,
            "base_commit": BASE_COMMIT,
            "tested_commit": TESTED_COMMIT,
            "source_tree_sha256": TREE_DIGEST,
            "profile_id": "factory-core@v1",
            "executor": {
                "principal_id": "executor-process",
                "trust_domain_id": "executor-job",
            },
            "verifier": {
                "implementation_id": "factory-independent-verifier",
                "implementation_version": "0.1.0",
                "principal_id": "verifier-process",
                "trust_domain_id": "verifier-job",
                "isolation_claim": {
                    "checkout_read_only": True,
                    "write_credentials_available": False,
                    "executor_credentials_shared": False,
                },
            },
            "runner": {
                "runner_id": "github-hosted-runner",
                "provider": "github-actions",
                "job_id": "verify / independent",
                "attestation_status": "UNAUTHENTICATED",
                "assertion_source": "SELF_REPORTED",
            },
            "checks": [{
                "check_id": "unit-tests",
                "command_sha256": "5" * 64,
                "result": "PASS",
                "exit_code": 0,
                "started_at": "2026-12-15T10:00:00Z",
                "completed_at": "2026-12-15T10:01:00Z",
                "evidence": [{
                    "kind": "workflow_run",
                    "uri": "https://github.com/" + REPOSITORY + "/actions/runs/123",
                    "sha256": "6" * 64,
                    "digest_origin": "SELF_REPORTED",
                }],
            }],
            "artifacts": [{
                "artifact_id": "source-bundle",
                "sha256": ARTIFACT_DIGEST,
                "size_bytes": 1024,
                "digest_origin": "EXECUTOR_DECLARED",
            }],
            "generated_at": "2026-12-15T10:02:00Z",
            "verification_class": "DECLARED_ONLY",
        }

    def validate(self, manifest=None, **overrides):
        context = {
            "expected_task_id": "TASK-001",
            "expected_project_id": "UNIVERSAL_AI_FACTORY",
            "expected_repository": REPOSITORY,
            "expected_base_commit": BASE_COMMIT,
            "expected_tested_commit": TESTED_COMMIT,
            "expected_source_tree_sha256": TREE_DIGEST,
            "expected_profile_id": "factory-core@v1",
            "expected_executor_principal_id": "executor-process",
            "expected_executor_trust_domain_id": "executor-job",
            "expected_verifier_principal_id": "verifier-process",
            "expected_verifier_trust_domain_id": "verifier-job",
            "expected_artifact_digests": {"source-bundle": ARTIFACT_DIGEST},
            "required_check_ids": {"unit-tests"},
            "allowed_evidence_hosts": HOSTS,
            "root": self.root,
        }
        context.update(overrides)
        return validate_verifier_run_manifest(manifest or self.valid_manifest(), **context)

    def test_valid_manifest_is_declared_only_not_authenticated(self):
        manifest = self.valid_manifest()
        self.assertEqual([], self.validate(manifest))
        self.assertEqual("DECLARED_ONLY", manifest["verification_class"])
        self.assertEqual("UNAUTHENTICATED", manifest["runner"]["attestation_status"])
        self.assertEqual("SELF_REPORTED", manifest["runner"]["assertion_source"])

    def test_schema_rejects_self_asserted_authenticated_runner(self):
        manifest = self.valid_manifest()
        manifest["runner"]["attestation_status"] = "AUTHENTICATED"
        self.assertTrue(self.validate(manifest))

    def test_schema_rejects_authenticated_independence_class(self):
        manifest = self.valid_manifest()
        manifest["verification_class"] = "INDEPENDENT_AUTHENTICATED"
        self.assertTrue(self.validate(manifest))

    def test_task_repository_commit_and_tree_must_match_coordinator(self):
        for field, value in (
            ("task_id", "TASK-OTHER"),
            ("repository", "attacker/other"),
            ("base_commit", "9" * 40),
            ("tested_commit", "8" * 40),
            ("source_tree_sha256", "7" * 64),
        ):
            with self.subTest(field=field):
                manifest = self.valid_manifest()
                manifest[field] = value
                self.assertTrue(self.validate(manifest))

    def test_profile_and_principal_bindings_must_match_trusted_context(self):
        mutations = (
            ("profile", lambda item: item.update(profile_id="other-profile")),
            ("executor principal", lambda item: item["executor"].update(principal_id="forged-executor")),
            ("executor trust domain", lambda item: item["executor"].update(trust_domain_id="forged-domain")),
            ("verifier principal", lambda item: item["verifier"].update(principal_id="forged-verifier")),
            ("verifier trust domain", lambda item: item["verifier"].update(trust_domain_id="forged-verifier-domain")),
        )
        for label, mutate in mutations:
            with self.subTest(binding=label):
                manifest = self.valid_manifest()
                mutate(manifest)
                self.assertTrue(self.validate(manifest))

    def test_declared_artifact_digest_must_match_trusted_digest(self):
        manifest = self.valid_manifest()
        manifest["artifacts"][0]["sha256"] = "f" * 64
        self.assertTrue(self.validate(manifest))

    def test_artifact_inventory_must_match_trusted_context(self):
        manifest = self.valid_manifest()
        manifest["artifacts"][0]["artifact_id"] = "unexpected"
        self.assertTrue(self.validate(manifest))

    def test_required_check_cannot_be_omitted_or_replaced(self):
        manifest = self.valid_manifest()
        manifest["checks"][0]["check_id"] = "other-check"
        errors = self.validate(manifest)
        self.assertTrue(any("missing required check IDs" in item for item in errors))
        self.assertTrue(any("unexpected check IDs" in item for item in errors))

    def test_duplicate_check_ids_are_rejected(self):
        manifest = self.valid_manifest()
        manifest["checks"].append(dict(manifest["checks"][0]))
        self.assertTrue(any("duplicate check_id" in item for item in self.validate(manifest)))

    def test_executor_and_verifier_must_use_distinct_declared_principals(self):
        manifest = self.valid_manifest()
        manifest["verifier"]["principal_id"] = manifest["executor"]["principal_id"]
        self.assertTrue(any("principal IDs must be distinct" in item for item in self.validate(manifest)))

    def test_executor_and_verifier_must_use_distinct_declared_trust_domains(self):
        manifest = self.valid_manifest()
        manifest["verifier"]["trust_domain_id"] = manifest["executor"]["trust_domain_id"]
        self.assertTrue(any("trust-domain IDs must be distinct" in item for item in self.validate(manifest)))

    def test_executor_cannot_self_report_writable_verifier_checkout(self):
        manifest = self.valid_manifest()
        manifest["verifier"]["isolation_claim"]["checkout_read_only"] = False
        self.assertTrue(self.validate(manifest))

    def test_untrusted_or_noncanonical_evidence_uri_is_rejected(self):
        bad_uris = (
            "https://evil.example/run/1",
            "https://github.com/" + REPOSITORY + "/actions/runs/123?token=secret",
            "https://github.com/" + REPOSITORY + "/actions/runs/123#fragment",
            "https://github.com/" + REPOSITORY + "/actions/%2e%2e/other",
            "https://github.com/someone/else/actions/runs/123",
        )
        for uri in bad_uris:
            with self.subTest(uri=uri):
                manifest = self.valid_manifest()
                manifest["checks"][0]["evidence"][0]["uri"] = uri
                self.assertTrue(self.validate(manifest))

    def test_replayed_run_id_or_nonce_is_rejected(self):
        manifest = self.valid_manifest()
        errors = self.validate(
            manifest,
            seen_run_ids={"RUN-2026-001"},
            seen_nonces={NONCE},
        )
        self.assertTrue(any("run_id has already been used" in item for item in errors))
        self.assertTrue(any("nonce has already been used" in item for item in errors))

    def test_check_completion_cannot_precede_start(self):
        manifest = self.valid_manifest()
        manifest["checks"][0]["started_at"] = "2026-12-15T10:02:00Z"
        manifest["checks"][0]["completed_at"] = "2026-12-15T10:01:00Z"
        self.assertTrue(any("completed_at precedes started_at" in item for item in self.validate(manifest)))

    def test_blocked_check_requires_null_exit_code(self):
        manifest = self.valid_manifest()
        manifest["checks"][0]["result"] = "BLOCKED"
        manifest["checks"][0]["exit_code"] = 1
        self.assertTrue(self.validate(manifest))

    def test_invalid_or_missing_schema_fails_closed(self):
        (self.root / "SCHEMA" / "verifier_run_manifest.schema.json").write_text(
            json.dumps({"type": "not-a-json-schema-type"}), encoding="utf-8"
        )
        self.assertTrue(self.validate())

    def test_validator_is_offline_and_does_not_mutate_replay_state(self):
        seen_runs = set()
        seen_nonces = set()
        manifest = self.valid_manifest()
        self.assertEqual([], self.validate(
            manifest, seen_run_ids=seen_runs, seen_nonces=seen_nonces
        ))
        self.assertEqual(set(), seen_runs)
        self.assertEqual(set(), seen_nonces)


if __name__ == "__main__":
    unittest.main()
