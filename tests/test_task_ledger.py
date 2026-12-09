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


if __name__ == "__main__":
    unittest.main()
