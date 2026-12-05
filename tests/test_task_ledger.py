import json
import tempfile
import unittest
from pathlib import Path

from factory_runner.task_ledger import (
    GENESIS_HASH,
    ConcurrentWriteError,
    LedgerError,
    LedgerIntegrityError,
    append_event,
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


if __name__ == "__main__":
    unittest.main()
