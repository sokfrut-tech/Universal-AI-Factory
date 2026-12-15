import json
import tempfile
import unittest
from pathlib import Path

from factory_runner.task_ledger import (
    GENESIS_HASH,
    ConcurrentWriteError,
    LedgerError,
    LedgerIntegrityError,
    VerificationContext,
    VerificationContextV2,
    append_event,
    audit_verification_status,
    read_ledger,
)

TASK = "FACTORY-CORE-001"
ACTOR = "coordinator"
TIME = "2026-12-05T12:00:00+00:00"


class TaskLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "task.jsonl"

    def append(self, kind, snapshot=None, number=1, **kwargs):
        current = snapshot or read_ledger(self.path, TASK)
        return append_event(
            self.path, task_id=TASK, actor=ACTOR, event_type=kind,
            payload=kwargs.pop("payload", {"note": "metadata only"}),
            expected_head=current.head_hash, event_id=f"event-{number}",
            timestamp=TIME, **kwargs,
        )

    def create_running(self):
        snap = self.append("task.created")
        snap = self.append("task.claimed", snap, 2)
        return self.append("task.started", snap, 3)

    def test_empty_snapshot_is_genesis(self):
        snap = read_ledger(self.path, TASK)
        self.assertEqual(snap.status, None)
        self.assertEqual(snap.head_hash, GENESIS_HASH)
        self.assertEqual(snap.events, ())

    def test_happy_path_requires_verification_before_completion(self):
        snap = self.create_running()
        snap = self.append("task.verification_passed", snap, 4)
        snap = self.append("task.completed", snap, 5)
        self.assertEqual(snap.status, "completed")
        self.assertEqual(len(snap.events), 5)

    def test_completion_without_verification_is_rejected(self):
        snap = self.create_running()
        with self.assertRaises(LedgerError):
            self.append("task.completed", snap, 4)
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_block_and_resume(self):
        snap = self.append("task.created")
        snap = self.append("task.blocked", snap, 2)
        self.assertEqual(snap.status, "blocked")
        snap = self.append("task.resumed", snap, 3)
        self.assertEqual(snap.status, "claimed")

    def test_stale_head_is_rejected(self):
        first = self.append("task.created")
        stale = first.head_hash
        latest = self.append("task.claimed", first, 2)
        with self.assertRaises(ConcurrentWriteError):
            append_event(
                self.path, task_id=TASK, actor=ACTOR, event_type="task.started",
                payload={}, expected_head=stale, event_id="event-3", timestamp=TIME,
            )
        self.assertEqual(read_ledger(self.path, TASK).head_hash, latest.head_hash)

    def test_duplicate_event_id_is_rejected(self):
        first = self.append("task.created")
        with self.assertRaises(LedgerError):
            append_event(
                self.path, task_id=TASK, actor=ACTOR, event_type="task.claimed",
                payload={}, expected_head=first.head_hash, event_id="event-1",
                timestamp=TIME,
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "pending")

    def test_existing_lock_fails_closed(self):
        lock = self.path.with_name(self.path.name + ".lock")
        lock.write_text("owner=unknown", encoding="utf-8")
        with self.assertRaises(ConcurrentWriteError):
            self.append("task.created")
        self.assertTrue(lock.exists())

    def test_tampered_event_is_detected(self):
        self.append("task.created")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["actor"] = "tampered"
        self.path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        with self.assertRaises(LedgerIntegrityError):
            read_ledger(self.path, TASK)

    def test_partial_final_record_is_rejected(self):
        self.append("task.created")
        self.path.write_bytes(self.path.read_bytes().rstrip(b"\n"))
        with self.assertRaises(LedgerIntegrityError):
            read_ledger(self.path, TASK)

    def test_timezone_is_required(self):
        with self.assertRaises(LedgerError):
            append_event(
                self.path, task_id=TASK, actor=ACTOR, event_type="task.created",
                payload={}, expected_head=GENESIS_HASH, event_id="event-1",
                timestamp="2026-12-05T12:00:00",
            )

    def test_task_identity_cannot_change(self):
        self.append("task.created")
        with self.assertRaises(LedgerIntegrityError):
            read_ledger(self.path, "OTHER-TASK")

    def test_symlink_journal_is_rejected(self):
        target = Path(self.temp.name) / "target.jsonl"
        target.write_text("", encoding="utf-8")
        link = Path(self.temp.name) / "link.jsonl"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable on this platform")
        with self.assertRaises(LedgerIntegrityError):
            read_ledger(link, TASK)

    def _v1_context(self, tested_commit="2" * 40):
        return VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository="sokfrut-tech/Universal-AI-Factory",
            base_commit="1" * 40,
            tested_commit=tested_commit,
            profile_id="factory-core@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )

    def _v1_payload(self, tested_commit="2" * 40, check_id="unit-tests", uri="https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123"):
        return {
            "contract": "factory.task-verification",
            "contract_version": 1,
            "task_id": TASK,
            "project_id": "UNIVERSAL_AI_FACTORY",
            "repository": "sokfrut-tech/Universal-AI-Factory",
            "base_commit": "1" * 40,
            "tested_commit": tested_commit,
            "profile_id": "factory-core@v1",
            "checks": [
                {
                    "check_id": check_id,
                    "result": "passed",
                    "exit_code": 0,
                    "evidence": {
                        "kind": "workflow_run",
                        "uri": uri,
                        "sha256": "a" * 64,
                    },
                }
            ],
            "verified_by": "verifier-agent",
            "verified_at": TIME,
        }

    def test_v1_evidence_verification_and_strict_completion_succeed(self):
        ctx = self._v1_context()
        snap = self.create_running()
        snap = self.append(
            "task.verification_passed",
            snap,
            4,
            payload=self._v1_payload(),
            verification_context=ctx,
        )
        self.assertEqual(audit_verification_status(snap), "v1_verified")
        snap = self.append(
            "task.completed",
            snap,
            5,
            payload={"summary": "verified v1"},
            verification_context=ctx,
            require_v1_evidence=True,
        )
        self.assertEqual(snap.status, "completed")
        self.assertEqual(audit_verification_status(snap), "v1_verified")

    def test_note_only_verification_rejected_when_context_supplied(self):
        ctx = self._v1_context()
        snap = self.create_running()
        with self.assertRaises(LedgerError):
            self.append(
                "task.verification_passed",
                snap,
                4,
                payload={"note": "metadata only"},
                verification_context=ctx,
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")
        self.assertEqual(audit_verification_status(read_ledger(self.path, TASK)), "unverified")

    def test_mismatched_commit_untrusted_host_or_missing_check_rejected(self):
        ctx = self._v1_context()
        snap = self.create_running()
        for bad_payload in (
            self._v1_payload(tested_commit="3" * 40),
            self._v1_payload(uri="https://attacker.example/run/1"),
            self._v1_payload(check_id="wrong-check"),
        ):
            with self.assertRaises(LedgerError):
                self.append(
                    "task.verification_passed",
                    snap,
                    4,
                    payload=bad_payload,
                    verification_context=ctx,
                )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_legacy_note_only_ledger_audits_unproven_and_fails_strict_completion(self):
        snap = self.create_running()
        snap = self.append("task.verification_passed", snap, 4)
        self.assertEqual(audit_verification_status(snap), "verification_unproven")
        with self.assertRaises(LedgerError):
            self.append("task.completed", snap, 5, require_v1_evidence=True)
        self.assertEqual(read_ledger(self.path, TASK).status, "verified")


    def _v2_external_context(self):
        return {
            "source_run_id": 123,
            "observer_run_id": 900,
            "source_job_id": 301,
            "collector_job_id": 901,
            "verifier_job_id": 902,
            "source_commit_sha": "3" * 40,
            "checked_out_commit_sha": "2" * 40,
            "base_commit_sha": "1" * 40,
            "required_source_job": "validate",
            "source_runner_id": 11,
            "collector_runner_id": 22,
            "verifier_runner_id": 33,
            "report_sha256": "d" * 64,
            "report_uri": "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/900",
        }

    def _v2_context(self, **overrides):
        external = self._v2_external_context()
        external.update(overrides)
        return VerificationContextV2(
            task_context=self._v1_context(),
            expected_independent_verification=external,
        )

    def _v2_payload(self):
        return {
            "contract": "factory.task-verification",
            "contract_version": 2,
            "task_id": TASK,
            "project_id": "UNIVERSAL_AI_FACTORY",
            "repository": "sokfrut-tech/Universal-AI-Factory",
            "base_commit": "1" * 40,
            "tested_commit": "2" * 40,
            "profile_id": "factory-core@v1",
            "checks": [{
                "check_id": "unit-tests",
                "result": "passed",
                "exit_code": 0,
                "evidence": {
                    "kind": "workflow_run",
                    "uri": "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123",
                    "sha256": "a" * 64,
                },
            }],
            "verified_by": "independent-coordinator",
            "verified_at": TIME,
            "independent_verification": {
                "result": {
                    "contract": "factory.independent-verification-result",
                    "contract_version": 1,
                    "verification_status": "PASS",
                    "verification_class": "PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK",
                    "verified_at": TIME,
                    "repository": "sokfrut-tech/Universal-AI-Factory",
                    "source_run_id": 123,
                    "observer_run_id": 900,
                    "source_commit_sha": "3" * 40,
                    "checked_out_commit_sha": "2" * 40,
                    "base_commit_sha": "1" * 40,
                    "required_source_job": "validate",
                    "runner_separation": {
                        "source_job_id": 301,
                        "source_runner_id": 11,
                        "collector_job_id": 901,
                        "collector_runner_id": 22,
                        "verifier_job_id": 902,
                        "verifier_runner_id": 33,
                        "distinct_platform_runner_ids": True,
                    },
                    "rechecked": {
                        "source_run_metadata": True,
                        "source_job_inventory": True,
                        "collector_report_against_fresh_api": True,
                        "observer_job_metadata": True,
                        "semantic_test_artifact_integrity": True,
                        "junit_report_summaries": True,
                    },
                    "semantic_tests": {
                        "artifact_id": 401,
                        "artifact_name": "upkb-semantic-test-reports",
                        "artifact_zip_sha256": "e" * 64,
                        "github_digest_present": True,
                        "reports": [
                            {
                                "path": "upkb-contract-tests.xml",
                                "sha256": "f" * 64,
                                "size_bytes": 4096,
                                "tests": 100,
                                "failures": 0,
                                "errors": 0,
                                "skipped": 0,
                            },
                            {
                                "path": "worker-contract-tests.xml",
                                "sha256": "a" * 64,
                                "size_bytes": 1024,
                                "tests": 5,
                                "failures": 0,
                                "errors": 0,
                                "skipped": 0,
                            },
                        ],
                        "total_tests": 105,
                        "failures": 0,
                        "errors": 0,
                        "skipped": 0,
                        "status": "PASS",
                        "interpretation": "JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED",
                    },
                    "trust_limitations": {
                        "runner_identity": "GITHUB_PLATFORM_REPORTED; NOT_CRYPTOGRAPHICALLY_ATTESTED",
                        "process_separation": "DISTINCT_RUNNER_IDS_REPORTED_BY_GITHUB",
                        "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
                        "api_source": "GITHUB_ACTIONS_REST_API_OVER_HTTPS",
                        "artifact_content_truth": "NOT_PROVEN_BY_SHA256",
                    },
                },
                "evidence": {
                    "kind": "artifact",
                    "uri": "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/900",
                    "sha256": "d" * 64,
                },
            },
        }

    def test_v2_evidence_gate_and_strict_completion_succeed(self):
        ctx = self._v2_context()
        snap = self.create_running()
        snap = self.append(
            "task.verification_passed", snap, 4,
            payload=self._v2_payload(), verification_context_v2=ctx,
        )
        self.assertEqual(audit_verification_status(snap), "verification_unproven")
        self.assertEqual(audit_verification_status(snap, ctx), "v2_verified")
        snap = self.append(
            "task.completed", snap, 5,
            payload={"summary": "verified v2"},
            verification_context_v2=ctx,
            require_v2_evidence=True,
        )
        self.assertEqual(snap.status, "completed")
        self.assertEqual(audit_verification_status(snap, ctx), "v2_verified")

    def test_v2_event_without_trusted_context_is_rejected(self):
        snap = self.create_running()
        with self.assertRaises(LedgerError):
            self.append(
                "task.verification_passed", snap, 4,
                payload=self._v2_payload(),
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_malformed_v2_claim_is_rejected_even_without_context(self):
        snap = self.create_running()
        payload = self._v2_payload()
        payload.pop("independent_verification")
        with self.assertRaises(LedgerError):
            self.append(
                "task.verification_passed", snap, 4,
                payload=payload,
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_v2_payload_mismatch_to_external_context_is_rejected(self):
        snap = self.create_running()
        ctx = self._v2_context(verifier_runner_id=44)
        with self.assertRaises(LedgerError):
            self.append(
                "task.verification_passed", snap, 4,
                payload=self._v2_payload(),
                verification_context_v2=ctx,
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_v2_completion_without_context_is_rejected(self):
        snap = self.create_running()
        ctx = self._v2_context()
        snap = self.append(
            "task.verification_passed", snap, 4,
            payload=self._v2_payload(), verification_context_v2=ctx,
        )
        with self.assertRaises(LedgerError):
            self.append("task.completed", snap, 5)
        self.assertEqual(read_ledger(self.path, TASK).status, "verified")

    def test_v2_completion_revalidates_trusted_context(self):
        snap = self.create_running()
        ctx = self._v2_context()
        snap = self.append(
            "task.verification_passed", snap, 4,
            payload=self._v2_payload(), verification_context_v2=ctx,
        )
        wrong_ctx = self._v2_context(verifier_runner_id=99)
        with self.assertRaises(LedgerError):
            self.append(
                "task.completed", snap, 5,
                verification_context_v2=wrong_ctx,
                require_v2_evidence=True,
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "verified")

    def test_v2_claim_cannot_be_submitted_under_v1_required_mode(self):
        snap = self.create_running()
        ctx = self._v2_context()
        with self.assertRaises(LedgerError):
            self.append(
                "task.verification_passed", snap, 4,
                payload=self._v2_payload(),
                verification_context_v2=ctx,
                require_v1_evidence=True,
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_v2_trusted_context_requires_the_expected_context_type(self):
        snap = self.create_running()
        with self.assertRaises(LedgerError):
            append_event(
                self.path,
                task_id=TASK,
                actor=ACTOR,
                event_type="task.verification_passed",
                payload=self._v2_payload(),
                expected_head=snap.head_hash,
                event_id="event-4",
                timestamp=TIME,
                verification_context_v2={"not": "a context object"},
            )
        self.assertEqual(read_ledger(self.path, TASK).status, "running")

    def test_v2_context_defensively_copies_and_freezes_external_bindings(self):
        external = self._v2_external_context()
        ctx = VerificationContextV2(
            task_context=self._v1_context(),
            expected_independent_verification=external,
        )
        external["verifier_runner_id"] = 22
        self.assertEqual(ctx.expected_independent_verification["verifier_runner_id"], 33)
        snap = self.create_running()
        snap = self.append(
            "task.verification_passed", snap, 4,
            payload=self._v2_payload(), verification_context_v2=ctx,
        )
        self.assertEqual(audit_verification_status(snap, ctx), "v2_verified")

    def test_v2_context_mapping_cannot_be_mutated_after_construction(self):
        ctx = self._v2_context()
        with self.assertRaises(TypeError):
            ctx.expected_independent_verification["verifier_runner_id"] = 22


    def test_v2_audit_with_wrong_context_reports_invalid(self):
        snap = self.create_running()
        snap = self.append(
            "task.verification_passed", snap, 4,
            payload=self._v2_payload(), verification_context_v2=self._v2_context(),
        )
        self.assertEqual(
            audit_verification_status(snap, self._v2_context(verifier_runner_id=777)),
            "verification_invalid",
        )

    def test_existing_v1_strict_path_remains_unchanged(self):
        ctx = self._v1_context()
        snap = self.create_running()
        snap = self.append(
            "task.verification_passed", snap, 4,
            payload=self._v1_payload(), verification_context=ctx,
        )
        snap = self.append(
            "task.completed", snap, 5,
            payload={"summary": "verified v1"}, verification_context=ctx,
            require_v1_evidence=True,
        )
        self.assertEqual(snap.status, "completed")
        self.assertEqual(audit_verification_status(snap), "v1_verified")


if __name__ == "__main__":
    unittest.main()
