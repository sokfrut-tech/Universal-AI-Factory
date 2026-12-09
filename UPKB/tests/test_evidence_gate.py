"""Contract tests for the offline Research Evidence Gate."""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from evidence_gate import evaluate_research_record, verify_claim
from critic_gate import verify_critique

SOURCE = {
    "source_id": "SRC-1",
    "uri": "https://example.org/spec",
    "source_type": "official_documentation",
}


class EvidenceGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "SCHEMA").mkdir()
        (self.root / "ARTIFACTS" / "RESEARCH_VERIFICATION").mkdir(parents=True)
        (self.root / "ARTIFACTS" / "RESEARCH_CRITIQUE").mkdir(parents=True)
        schema_root = Path(__file__).resolve().parents[1] / "SCHEMA"
        for schema_name in ("verification_report.schema.json", "critic_report.schema.json"):
            shutil.copy2(schema_root / schema_name, self.root / "SCHEMA" / schema_name)
        self.critic_report = {
            "critic_report_id": "CRIT-1",
            "research_id": "RES-1",
            "claim_id": "CLM-1",
            "project_id": "P1",
            "analyst_id": "ANALYST-A",
            "critic_id": "CRITIC-C",
            "upkb_commit": "b" * 40,
            "generated_at": "2026-11-29T04:00:00Z",
            "method": "primary_source_challenge",
            "outcome": "NO_ISSUE_FOUND",
            "reviewed_source_ids": ["SRC-1"],
            "findings": [],
            "alternatives": [],
            "missing_assumptions": [],
            "counterexamples": [],
            "risks": [],
            "unresolved": [],
            "abstentions": [],
        }
        self.critic_path = self.root / "ARTIFACTS" / "RESEARCH_CRITIQUE" / "CRIT-1.json"
        self.write_critic_report()
        self.report = {
            "report_id": "VRPT-1",
            "research_id": "RES-1",
            "claim_id": "CLM-1",
            "project_id": "P1",
            "analyst_id": "ANALYST-A",
            "verifier_id": "VERIFIER-B",
            "upkb_commit": "b" * 40,
            "generated_at": "2026-11-29T04:00:00Z",
            "method": "primary_source_review",
            "outcome": "PASS",
            "execution_status": "completed",
            "reviewed_source_ids": ["SRC-1"],
            "evidence": ["Reviewed official specification section 4."],
            "unverified": [],
        }
        self.report_path = self.root / "ARTIFACTS" / "RESEARCH_VERIFICATION" / "VRPT-1.json"
        self.write_report()
        self.record = {
            "research_id": "RES-1",
            "project_id": "P1",
            "sources": [SOURCE],
            "claims": [{
                "claim_id": "CLM-1",
                "statement": "The component supports offline operation.",
                "importance": "high",
                "evidence_refs": ["SRC-1"],
                "confidence": "high",
                "verifier_status": "independent_pass",
                "analyst_id": "ANALYST-A",
                "critic_status": "no_issue_found",
                "critic_id": "CRITIC-C",
                "critic_report_ref": "ARTIFACTS/RESEARCH_CRITIQUE/CRIT-1.json",
                "critic_report_sha256": self.critic_digest(),
                "reviewed_upkb_commit": "b" * 40,
                "verifier_id": "VERIFIER-B",
                "verification_report_ref": "ARTIFACTS/RESEARCH_VERIFICATION/VRPT-1.json",
                "verification_report_sha256": self.digest(),
            }],
        }

    def tearDown(self):
        self.temp.cleanup()

    def write_report(self):
        self.report_path.write_text(json.dumps(self.report, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    def write_critic_report(self):
        self.critic_path.write_text(json.dumps(self.critic_report, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    def critic_digest(self):
        return hashlib.sha256(self.critic_path.read_bytes()).hexdigest()

    def digest(self):
        return hashlib.sha256(self.report_path.read_bytes()).hexdigest()

    def test_valid_independent_verification_passes(self):
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("PASS", result["status"], result["reasons"])

    def test_verifier_must_use_critic_reviewed_snapshot(self):
        self.report["upkb_commit"] = "c" * 40
        self.write_report()
        self.record["claims"][0]["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("upkb_commit", result["reasons"][0])

    def test_report_hash_mismatch_fails_closed(self):
        self.record["claims"][0]["verification_report_sha256"] = "0" * 64
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("SHA-256 mismatch", result["reasons"][0])

    def test_report_identity_mismatch_fails_closed(self):
        self.report["verifier_id"] = "SOMEONE-ELSE"
        self.write_report()
        self.record["claims"][0]["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("metadata mismatch", result["reasons"][0])

    def test_report_must_cover_every_claim_source(self):
        self.report["reviewed_source_ids"] = ["SRC-OTHER"]
        self.write_report()
        self.record["claims"][0]["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("did not review source IDs", result["reasons"][0])

    def test_same_critic_and_verifier_is_blocked(self):
        self.record["claims"][0]["verifier_id"] = "CRITIC-C"
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("must all be distinct", result["reasons"][0])

    def test_same_analyst_and_verifier_is_blocked(self):
        self.record["claims"][0]["verifier_id"] = "ANALYST-A"
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("must all be distinct", result["reasons"][0])

    def test_missing_report_is_blocked(self):
        self.report_path.unlink()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("does not exist", result["reasons"][0])

    def test_non_independent_claim_cannot_pass(self):
        self.record["claims"][0]["verifier_status"] = "self_review"
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])

    def test_verified_lifecycle_requires_top_level_verified_status(self):
        self.record["lifecycle_status"] = "VERIFIED"
        self.record["verification_status"] = "REPORTED"
        result = evaluate_research_record(self.record, self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertTrue(any("top-level verification_status VERIFIED" in reason
                            for item in result["claims"] for reason in item["reasons"]))

    def test_unsafe_report_path_is_rejected(self):
        self.record["claims"][0]["verification_report_ref"] = (
            "ARTIFACTS/RESEARCH_VERIFICATION/../escape.json"
        )
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])

    def test_valid_critic_report_passes(self):
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("PASS", result["status"], result["reasons"])

    def test_critic_report_hash_mismatch_fails(self):
        self.record["claims"][0]["critic_report_sha256"] = "0" * 64
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("SHA-256 mismatch", result["reasons"][0])

    def test_same_analyst_and_critic_is_blocked(self):
        self.record["claims"][0]["critic_id"] = "ANALYST-A"
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("identities are identical", result["reasons"][0])

    def test_critic_challenge_is_a_failure_even_without_unresolved_items(self):
        self.critic_report["outcome"] = "CHALLENGE"
        self.critic_report["findings"] = ["The source contradicts the claim."]
        self.write_critic_report()
        self.record["claims"][0]["critic_status"] = "challenge"
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("challenged the claim", result["reasons"][0])

    def test_critic_snapshot_commit_mismatch_fails(self):
        self.critic_report["upkb_commit"] = "c" * 40
        self.write_critic_report()
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("upkb_commit", result["reasons"][0])

    def test_critic_must_cover_every_claim_source(self):
        self.critic_report["reviewed_source_ids"] = ["SRC-OTHER"]
        self.write_critic_report()
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("did not review source IDs", result["reasons"][0])

    def test_critic_metadata_mismatch_fails(self):
        self.critic_report["claim_id"] = "CLM-OTHER"
        self.write_critic_report()
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("claim_id", result["reasons"][0])

    def test_critic_symlink_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            outside_path = Path(outside) / "external.json"
            outside_path.write_text(self.critic_path.read_text(encoding="utf-8"), encoding="utf-8")
            self.critic_path.unlink()
            try:
                self.critic_path.symlink_to(outside_path)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable on this platform")
            result = verify_critique(self.record, self.record["claims"][0], self.root)
            self.assertEqual("FAIL", result["status"])
            self.assertIn("outside UPKB", result["reasons"][0])

    def test_missing_critic_report_is_blocked(self):
        self.critic_path.unlink()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("does not exist", result["reasons"][0])

    def test_unsafe_critic_report_path_is_rejected(self):
        self.record["claims"][0]["critic_report_ref"] = (
            "ARTIFACTS/RESEARCH_CRITIQUE/../escape.json"
        )
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])

    def test_no_issue_found_with_unresolved_items_fails_schema(self):
        self.critic_report["unresolved"] = ["unresolved counterexample"]
        self.write_critic_report()
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("Critic report schema", result["reasons"][0])

    def test_no_issue_found_with_abstentions_is_blocked(self):
        self.critic_report["abstentions"] = ["Could not verify the source independently."]
        self.write_critic_report()
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("abstentions", result["reasons"][0])

    def test_invalid_critic_schema_fails_closed_without_exception(self):
        (self.root / "SCHEMA" / "critic_report.schema.json").write_text(
            json.dumps({"type": "not-a-json-schema-type"}), encoding="utf-8"
        )
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("cannot be loaded", result["reasons"][0])

    def test_invalid_verification_schema_fails_closed_without_exception(self):
        (self.root / "SCHEMA" / "verification_report.schema.json").write_text(
            json.dumps({"type": "not-a-json-schema-type"}), encoding="utf-8"
        )
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("cannot be loaded", result["reasons"][0])

    def test_evidence_gate_requires_critic_before_verifier(self):
        self.critic_path.unlink()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("Critic Gate BLOCKED", result["reasons"][0])

    def test_critic_inconclusive_is_blocked(self):
        self.critic_report["outcome"] = "INCONCLUSIVE"
        self.write_critic_report()
        self.record["claims"][0]["critic_status"] = "inconclusive"
        self.record["claims"][0]["critic_report_sha256"] = self.critic_digest()
        result = verify_critique(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])

    def test_verifier_completed_fail_is_a_failure(self):
        self.report["outcome"] = "FAIL"
        self.write_report()
        self.record["claims"][0]["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("does not match", result["reasons"][0])

    def test_verifier_blocked_outcome_is_blocked(self):
        self.report["outcome"] = "BLOCKED"
        self.report["execution_status"] = "blocked"
        self.write_report()
        self.record["claims"][0]["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, self.record["claims"][0], self.root)
        self.assertEqual("BLOCKED", result["status"])

    def test_aggregate_failure_takes_precedence_over_blocked(self):
        from evidence_gate import aggregate_status
        self.assertEqual("FAIL", aggregate_status(["BLOCKED", "PASS", "FAIL"]))

    def test_aggregate_pass_requires_all_requested_gates_to_pass(self):
        from evidence_gate import aggregate_status
        self.assertEqual("PASS", aggregate_status(["PASS", "PASS"]))
        self.assertEqual("BLOCKED", aggregate_status(["PASS", "BLOCKED"]))
        self.assertEqual("NOT_REQUESTED", aggregate_status([]))
        self.assertEqual("PASS", aggregate_status(["NOT_REQUESTED", "PASS"]))
        self.assertEqual("NOT_REQUESTED", aggregate_status(["NOT_REQUESTED"]))

    def test_research_record_surfaces_critic_challenge_before_verifier(self):
        self.critic_report["outcome"] = "CHALLENGE"
        self.critic_report["findings"] = ["Counterevidence found."]
        self.write_critic_report()
        claim = self.record["claims"][0]
        claim["critic_status"] = "challenge"
        claim["critic_report_sha256"] = self.critic_digest()
        claim["verifier_status"] = "pending"
        result = evaluate_research_record(self.record, self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertEqual("FAIL", result["claims"][0]["status"])

    def test_failed_claim_without_verifier_report_is_blocked(self):
        claim = self.record["claims"][0]
        claim["verifier_status"] = "failed"
        self.report_path.unlink()
        result = verify_claim(self.record, claim, self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("does not exist", result["reasons"][0])

    def test_failed_claim_requires_report_backed_completed_fail(self):
        claim = self.record["claims"][0]
        claim["verifier_status"] = "failed"
        self.report["outcome"] = "FAIL"
        self.write_report()
        claim["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, claim, self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("rejected the claim", result["reasons"][0])

    def test_failed_claim_with_bad_report_digest_fails_integrity_check(self):
        claim = self.record["claims"][0]
        claim["verifier_status"] = "failed"
        self.report["outcome"] = "FAIL"
        self.write_report()
        claim["verification_report_sha256"] = "0" * 64
        result = verify_claim(self.record, claim, self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("SHA-256 mismatch", result["reasons"][0])

    def test_failed_claim_with_report_metadata_mismatch_fails(self):
        claim = self.record["claims"][0]
        claim["verifier_status"] = "failed"
        self.report["outcome"] = "FAIL"
        self.report["verifier_id"] = "UNRELATED-VERIFIER"
        self.write_report()
        claim["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, claim, self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("metadata mismatch", result["reasons"][0])

    def test_failed_claim_with_pass_report_is_a_mismatch(self):
        claim = self.record["claims"][0]
        claim["verifier_status"] = "failed"
        self.report["outcome"] = "PASS"
        self.write_report()
        claim["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, claim, self.root)
        self.assertEqual("FAIL", result["status"])
        self.assertIn("does not match", result["reasons"][0])

    def test_failed_claim_report_must_cover_claim_sources(self):
        claim = self.record["claims"][0]
        claim["verifier_status"] = "failed"
        self.report["outcome"] = "FAIL"
        self.report["reviewed_source_ids"] = ["SRC-OTHER"]
        self.write_report()
        claim["verification_report_sha256"] = self.digest()
        result = verify_claim(self.record, claim, self.root)
        self.assertEqual("BLOCKED", result["status"])
        self.assertIn("did not review source IDs", result["reasons"][0])

    def _run_validator(self, research_record, report_bytes=None, report_path=None,
                       critic_report_bytes=None, critic_report_path=None):
        with tempfile.TemporaryDirectory() as tmp:
            copied = Path(tmp) / "UPKB"
            shutil.copytree(Path(__file__).resolve().parents[1], copied)
            index_path = copied / "INDEX" / "RESEARCH_INDEX.json"
            index_doc = json.loads(index_path.read_text(encoding="utf-8"))
            index_doc["records"] = [research_record]
            index_path.write_text(json.dumps(index_doc), encoding="utf-8")
            if report_bytes is not None and report_path is not None:
                destination = copied / report_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(report_bytes)
            if critic_report_bytes is not None and critic_report_path is not None:
                destination = copied / critic_report_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(critic_report_bytes)
            return subprocess.run(
                [sys.executable, str(copied / "tools" / "validate_upkb.py")],
                capture_output=True, text=True, check=False,
            )

    def test_upkb_validator_blocks_verified_claim_without_report_artifact(self):
        valid_critic = dict(self.critic_report)
        valid_critic["project_id"] = "UNIVERSAL_AI_FACTORY"
        valid_critic["research_id"] = "RES-GATE-1"
        critic_bytes = (json.dumps(valid_critic, sort_keys=True, indent=2) + "\n").encode("utf-8")
        critic_hash = hashlib.sha256(critic_bytes).hexdigest()

        record = {
            "research_id": "RES-GATE-1", "project_id": "UNIVERSAL_AI_FACTORY",
            "title": "Evidence gate integration", "source": "https://example.org",
            "source_date": "2026-11-29", "project_scope": ["UNIVERSAL_AI_FACTORY"],
            "summary": "A verified claim must resolve to a report artifact.",
            "adoption_status": "under-review", "verification_status": "VERIFIED",
            "lifecycle_status": "VERIFIED", "sources": [SOURCE],
            "claims": [{
                "claim_id": "CLM-1", "statement": "A claim with a missing report.",
                "importance": "critical", "evidence_refs": ["SRC-1"],
                "confidence": "high", "verifier_status": "independent_pass",
                "analyst_id": "ANALYST-A",
                "critic_status": "no_issue_found", "critic_id": "CRITIC-C",
                "critic_report_ref": "ARTIFACTS/RESEARCH_CRITIQUE/CRIT-1.json",
                "critic_report_sha256": critic_hash,
                "reviewed_upkb_commit": "b" * 40,
                "verifier_id": "VERIFIER-B",
                "verification_report_ref": "ARTIFACTS/RESEARCH_VERIFICATION/VRPT-MISSING.json",
                "verification_report_sha256": "a" * 64,
            }],
        }
        result = self._run_validator(
            record,
            critic_report_bytes=critic_bytes,
            critic_report_path="ARTIFACTS/RESEARCH_CRITIQUE/CRIT-1.json",
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Evidence Gate BLOCKED", result.stdout)

    def test_upkb_validator_accepts_complete_verified_report_artifact(self):
        valid_report = dict(self.report)
        valid_report["project_id"] = "UNIVERSAL_AI_FACTORY"
        report_bytes = (json.dumps(valid_report, sort_keys=True, indent=2) + "\n").encode("utf-8")
        report_hash = hashlib.sha256(report_bytes).hexdigest()

        valid_critic = dict(self.critic_report)
        valid_critic["project_id"] = "UNIVERSAL_AI_FACTORY"
        critic_bytes = (json.dumps(valid_critic, sort_keys=True, indent=2) + "\n").encode("utf-8")
        critic_hash = hashlib.sha256(critic_bytes).hexdigest()

        record = {
            "research_id": "RES-1", "project_id": "UNIVERSAL_AI_FACTORY",
            "title": "Evidence gate integration", "source": "https://example.org",
            "source_date": "2026-11-29", "project_scope": ["UNIVERSAL_AI_FACTORY"],
            "summary": "A complete Critic and verifier report pair is linked to the claim.",
            "adoption_status": "under-review", "verification_status": "VERIFIED",
            "lifecycle_status": "VERIFIED", "sources": [SOURCE],
            "claims": [{
                "claim_id": "CLM-1", "statement": "A claim with complete reports.",
                "importance": "critical", "evidence_refs": ["SRC-1"],
                "confidence": "high", "verifier_status": "independent_pass",
                "analyst_id": "ANALYST-A", "verifier_id": "VERIFIER-B",
                "critic_status": "no_issue_found", "critic_id": "CRITIC-C",
                "critic_report_ref": "ARTIFACTS/RESEARCH_CRITIQUE/CRIT-1.json",
                "critic_report_sha256": critic_hash, "reviewed_upkb_commit": "b" * 40,
                "verification_report_ref": "ARTIFACTS/RESEARCH_VERIFICATION/VRPT-1.json",
                "verification_report_sha256": report_hash,
            }],
        }
        result = self._run_validator(
            record, report_bytes, Path("ARTIFACTS/RESEARCH_VERIFICATION/VRPT-1.json"),
            critic_bytes, Path("ARTIFACTS/RESEARCH_CRITIQUE/CRIT-1.json")
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


    def _run_evidence_gate_cli(self, index_bytes):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "INDEX").mkdir()
            (root / "SCHEMA").mkdir()
            (root / "INDEX" / "RESEARCH_INDEX.json").write_bytes(index_bytes)
            schema_path = Path(__file__).resolve().parents[1] / "SCHEMA" / "research.schema.json"
            shutil.copy2(schema_path, root / "SCHEMA" / "research.schema.json")
            return subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "tools" / "evidence_gate.py"),
                 "--root", str(root)],
                capture_output=True, text=True, check=False,
            )

    def test_cli_rejects_research_index_without_records_array(self):
        result = self._run_evidence_gate_cli(b'{"schema_version":"1.1.0"}')
        self.assertEqual(2, result.returncode)
        self.assertIn('"status": "ERROR"', result.stdout)
        self.assertIn("records array", result.stdout)

    def test_cli_rejects_non_object_research_records(self):
        result = self._run_evidence_gate_cli(b'{"records":["not-a-record"]}')
        self.assertEqual(2, result.returncode)
        self.assertIn("entries must be objects", result.stdout)

    def test_cli_rejects_schema_invalid_research_record(self):
        result = self._run_evidence_gate_cli(b'{"records":[{"research_id":"BROKEN"}]}')
        self.assertEqual(2, result.returncode)
        self.assertIn("failed research schema validation", result.stdout)

    def test_cli_rejects_invalid_utf8_index(self):
        result = self._run_evidence_gate_cli(b'{"records":[],"note":"' + bytes([0xff]) + b'"}')
        self.assertEqual(2, result.returncode)
        self.assertIn('"status": "ERROR"', result.stdout)

    def test_cli_accepts_valid_empty_research_index_as_not_requested(self):
        result = self._run_evidence_gate_cli(b'{"records":[]}')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('"status": "NOT_REQUESTED"', result.stdout)


if __name__ == "__main__":
    unittest.main()
