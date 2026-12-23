"""Tests for the research-only SQLite Desktop Operator recovery store."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from desktop_operator_durable_store import (
    AdmissionConflict,
    IdempotencyConflict,
    JournalIntegrityError,
    SQLiteCoordinatorStore,
    StaleAttempt,
    StoreError,
    UnsafeRelease,
)

MODULE_DIR = Path(__file__).resolve().parent


def make_store(path: Path) -> SQLiteCoordinatorStore:
    return SQLiteCoordinatorStore(
        path,
        trusted_verifier_ids={"verifier-A"},
        trusted_supervisor_ids={"supervisor-A", "supervisor-B"},
    )


def prepare_reconciled_attempt(store: SQLiteCoordinatorStore, suffix: str = "1") -> None:
    store.admit_attempt(
        task_id="task", attempt_id=f"attempt-{suffix}", fencing_token=int(suffix),
        reservation_id=f"reservation-{suffix}", cpu_slots=1, memory_bytes=1024,
        event_id=f"admit-{suffix}",
    )
    store.record_worker_started(
        task_id="task", attempt_id=f"attempt-{suffix}", fencing_token=int(suffix),
        supervisor_id="supervisor-A", supervisor_epoch=7,
        worker_identity=f"pid:{100 + int(suffix)}:start:555", evidence_ref=f"worker-evidence-{suffix}",
        event_id=f"worker-{suffix}",
    )
    store.confirm_worker_quiescent(
        task_id="task", attempt_id=f"attempt-{suffix}", fencing_token=int(suffix),
        supervisor_id="supervisor-A", supervisor_epoch=7,
        worker_identity=f"pid:{100 + int(suffix)}:start:555", evidence_ref=f"quiescent-evidence-{suffix}",
        event_id=f"quiescent-{suffix}",
    )
    store.record_side_effect_reconciliation(
        task_id="task", attempt_id=f"attempt-{suffix}", fencing_token=int(suffix),
        outcome="absent", verifier_id="verifier-A", evidence_ref=f"effect-evidence-{suffix}",
        event_id=f"effect-{suffix}",
    )


class DurableStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "desktop-operator.sqlite3"
        self.store = make_store(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_state_and_events_commit_atomically_and_survive_reopen(self):
        seq = self.store.admit_attempt(
            task_id="task", attempt_id="a1", fencing_token=11,
            reservation_id="res-11", cpu_slots=2, memory_bytes=4096, event_id="evt-admit-11",
        )
        receipt = self.store.get_head_receipt()
        reopened = make_store(self.db)
        state = reopened.snapshot("task")
        self.assertEqual(seq, 1)
        self.assertEqual(state["event_count"], 1)
        self.assertEqual(state["attempts"][0]["attempt_id"], "a1")
        self.assertEqual(state["reservations"][0]["state"], "held")
        self.assertEqual(reopened.verify_integrity(receipt)["valid"], True)

    def test_exact_admission_replay_returns_original_sequence(self):
        args = dict(task_id="task", attempt_id="a1", fencing_token=12,
                    reservation_id="res-12", cpu_slots=1, memory_bytes=10, event_id="same-event")
        first = self.store.admit_attempt(**args)
        second = self.store.admit_attempt(**args)
        self.assertEqual(first, second)
        self.assertEqual(self.store.snapshot()["event_count"], 1)

    def test_event_id_reuse_with_changed_payload_is_rejected(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=13,
                                 reservation_id="res-13", cpu_slots=1, memory_bytes=10,
                                 event_id="same-event")
        with self.assertRaises(IdempotencyConflict):
            self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=13,
                                     reservation_id="res-13", cpu_slots=2, memory_bytes=10,
                                     event_id="same-event")

    def test_worker_binding_rejects_untrusted_or_rebound_supervisor(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=14,
                                 reservation_id="res-14", cpu_slots=1, memory_bytes=10,
                                 event_id="admit")
        with self.assertRaises(StoreError):
            self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=14,
                                             supervisor_id="untrusted", supervisor_epoch=1,
                                             worker_identity="pid:1", evidence_ref="ev", event_id="w1")
        self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=14,
                                          supervisor_id="supervisor-A", supervisor_epoch=1,
                                          worker_identity="pid:1", evidence_ref="ev", event_id="w1")
        with self.assertRaises(IdempotencyConflict):
            self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=14,
                                             supervisor_id="supervisor-B", supervisor_epoch=2,
                                             worker_identity="pid:2", evidence_ref="ev2", event_id="w2")

    def test_quiescence_must_match_exact_worker_and_supervisor_epoch(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=15,
                                 reservation_id="res-15", cpu_slots=1, memory_bytes=10,
                                 event_id="admit")
        self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=15,
                                          supervisor_id="supervisor-A", supervisor_epoch=2,
                                          worker_identity="pid:15:start:9", evidence_ref="worker", event_id="worker")
        with self.assertRaises(UnsafeRelease):
            self.store.confirm_worker_quiescent(task_id="task", attempt_id="a1", fencing_token=15,
                                                supervisor_id="supervisor-B", supervisor_epoch=2,
                                                worker_identity="pid:15:start:9", evidence_ref="bad", event_id="q1")
        with self.assertRaises(UnsafeRelease):
            self.store.confirm_worker_quiescent(task_id="task", attempt_id="a1", fencing_token=15,
                                                supervisor_id="supervisor-A", supervisor_epoch=2,
                                                worker_identity="pid:15:start:10", evidence_ref="bad", event_id="q2")

    def test_unknown_side_effect_blocks_release_until_later_reconciled(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=16,
                                 reservation_id="res-16", cpu_slots=1, memory_bytes=10, event_id="admit")
        self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=16,
                                          supervisor_id="supervisor-A", supervisor_epoch=1,
                                          worker_identity="pid:16:start:1", evidence_ref="worker", event_id="worker")
        self.store.confirm_worker_quiescent(task_id="task", attempt_id="a1", fencing_token=16,
                                            supervisor_id="supervisor-A", supervisor_epoch=1,
                                            worker_identity="pid:16:start:1", evidence_ref="stopped", event_id="q")
        self.store.record_side_effect_reconciliation(task_id="task", attempt_id="a1", fencing_token=16,
                                                     outcome="unknown", verifier_id="verifier-A",
                                                     evidence_ref="unknown", event_id="unknown")
        with self.assertRaises(UnsafeRelease):
            self.store.release_reservation(task_id="task", attempt_id="a1", fencing_token=16,
                                           reservation_id="res-16", event_id="release-too-early")
        self.store.record_side_effect_reconciliation(task_id="task", attempt_id="a1", fencing_token=16,
                                                     outcome="absent", verifier_id="verifier-A",
                                                     evidence_ref="later-absent", event_id="absent")
        self.store.release_reservation(task_id="task", attempt_id="a1", fencing_token=16,
                                       reservation_id="res-16", event_id="release")

    def test_two_supervisors_can_run_separate_tasks_without_cross_claiming(self):
        self.store.admit_attempt(task_id="task-A", attempt_id="a1", fencing_token=41,
                                 reservation_id="res-A", cpu_slots=1, memory_bytes=10, event_id="admit-A")
        self.store.admit_attempt(task_id="task-B", attempt_id="b1", fencing_token=51,
                                 reservation_id="res-B", cpu_slots=1, memory_bytes=10, event_id="admit-B")
        self.store.record_worker_started(task_id="task-A", attempt_id="a1", fencing_token=41,
                                          supervisor_id="supervisor-A", supervisor_epoch=3,
                                          worker_identity="pid:410:start:3", evidence_ref="worker-A", event_id="worker-A")
        self.store.record_worker_started(task_id="task-B", attempt_id="b1", fencing_token=51,
                                          supervisor_id="supervisor-B", supervisor_epoch=8,
                                          worker_identity="pid:510:start:8", evidence_ref="worker-B", event_id="worker-B")
        with self.assertRaises(UnsafeRelease):
            self.store.confirm_worker_quiescent(task_id="task-A", attempt_id="a1", fencing_token=41,
                                                supervisor_id="supervisor-B", supervisor_epoch=8,
                                                worker_identity="pid:510:start:8", evidence_ref="cross-claim", event_id="bad-cross-claim")
        self.store.confirm_worker_quiescent(task_id="task-A", attempt_id="a1", fencing_token=41,
                                            supervisor_id="supervisor-A", supervisor_epoch=3,
                                            worker_identity="pid:410:start:3", evidence_ref="stopped-A", event_id="q-A")
        self.store.confirm_worker_quiescent(task_id="task-B", attempt_id="b1", fencing_token=51,
                                            supervisor_id="supervisor-B", supervisor_epoch=8,
                                            worker_identity="pid:510:start:8", evidence_ref="stopped-B", event_id="q-B")

    def test_recovery_after_reservation_commit_but_before_worker_spawn(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=42,
                                 reservation_id="res-42", cpu_slots=1, memory_bytes=10, event_id="admit-42")
        reopened = make_store(self.db)
        self.assertEqual(reopened.snapshot("task")["reservations"][0]["state"], "held")
        reopened.confirm_worker_never_started(task_id="task", attempt_id="a1", fencing_token=42,
                                              supervisor_id="supervisor-A", supervisor_epoch=9,
                                              evidence_ref="supervisor-confirms-not-launched", event_id="not-spawned")
        reopened.record_side_effect_reconciliation(task_id="task", attempt_id="a1", fencing_token=42,
                                                   outcome="absent", verifier_id="verifier-A",
                                                   evidence_ref="no-effect", event_id="effect-absent")
        reopened.release_reservation(task_id="task", attempt_id="a1", fencing_token=42,
                                     reservation_id="res-42", event_id="release-42")
        reopened.admit_attempt(task_id="task", attempt_id="a2", fencing_token=43,
                               reservation_id="res-43", cpu_slots=1, memory_bytes=10, event_id="admit-43")
        self.assertEqual(reopened.snapshot("task")["reservations"][-1]["state"], "held")

    def test_recovery_records_worker_already_started_before_coordinator_restart(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=45,
                                 reservation_id="res-45", cpu_slots=1, memory_bytes=10,
                                 event_id="admit-45")
        # Simulate the supervisor's independent process registry. The process
        # has started, but the coordinator died before persisting worker_started.
        registry = Path(self.temp.name) / "supervisor-worker.json"
        registry.write_text(
            '{"supervisor_id":"supervisor-A","supervisor_epoch":11,'
            '"worker_identity":"pid:450:start:11"}', encoding="utf-8"
        )
        reopened = make_store(self.db)
        worker = json.loads(registry.read_text(encoding="utf-8"))
        reopened.record_worker_started(
            task_id="task", attempt_id="a1", fencing_token=45,
            supervisor_id=worker["supervisor_id"], supervisor_epoch=worker["supervisor_epoch"],
            worker_identity=worker["worker_identity"], evidence_ref="supervisor-registry://worker-45",
            event_id="worker-started-45",
        )
        state = reopened.snapshot("task")
        self.assertEqual(state["attempts"][0]["state"], "worker_started")
        self.assertEqual(state["attempts"][0]["worker_identity"], "pid:450:start:11")
        with self.assertRaises(UnsafeRelease):
            reopened.confirm_worker_never_started(
                task_id="task", attempt_id="a1", fencing_token=45,
                supervisor_id="supervisor-A", supervisor_epoch=11,
                evidence_ref="incorrect-no-spawn", event_id="false-no-spawn-45",
            )
        self.assertTrue(reopened.verify_integrity()["valid"])

    def test_worker_started_commit_survives_lost_ack_and_replays_exactly(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=46,
                                 reservation_id="res-46", cpu_slots=1, memory_bytes=10,
                                 event_id="admit-46")
        child_code = "\n".join([
            "import os, sys",
            "from desktop_operator_durable_store import SQLiteCoordinatorStore",
            "store = SQLiteCoordinatorStore(",
            "    sys.argv[1], trusted_verifier_ids={'verifier-A'},",
            "    trusted_supervisor_ids={'supervisor-A', 'supervisor-B'},",
            "    fault_hook=lambda stage: os._exit(73) if stage == 'after_commit_before_ack' else None,",
            ")",
            "store.record_worker_started(",
            "    task_id='task', attempt_id='a1', fencing_token=46,",
            "    supervisor_id='supervisor-A', supervisor_epoch=12,",
            "    worker_identity='pid:460:start:12', evidence_ref='worker-evidence-46',",
            "    event_id='worker-started-46',",
            ")",
        ])
        env = dict(os.environ)
        env["PYTHONPATH"] = str(MODULE_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run([sys.executable, "-c", child_code, str(self.db)],
                              env=env, timeout=15)
        self.assertEqual(proc.returncode, 73)
        reopened = make_store(self.db)
        sequence = reopened.record_worker_started(
            task_id="task", attempt_id="a1", fencing_token=46,
            supervisor_id="supervisor-A", supervisor_epoch=12,
            worker_identity="pid:460:start:12", evidence_ref="worker-evidence-46",
            event_id="worker-started-46",
        )
        state = reopened.snapshot("task")
        self.assertEqual(sequence, 2)
        self.assertEqual(state["event_count"], 2)
        self.assertEqual(state["attempts"][0]["worker_identity"], "pid:460:start:12")
        self.assertTrue(reopened.verify_integrity()["valid"])

    def test_late_worker_start_is_rejected_after_no_spawn_confirmation(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=44,
                                 reservation_id="res-44", cpu_slots=1, memory_bytes=10, event_id="admit-44")
        self.store.confirm_worker_never_started(task_id="task", attempt_id="a1", fencing_token=44,
                                                 supervisor_id="supervisor-A", supervisor_epoch=10,
                                                 evidence_ref="not-launched", event_id="not-spawned-44")
        with self.assertRaises(StaleAttempt):
            self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=44,
                                             supervisor_id="supervisor-A", supervisor_epoch=10,
                                             worker_identity="late-pid:44", evidence_ref="late-start",
                                             event_id="late-worker")

    def test_release_requires_quiescence_side_effect_and_exact_reservation(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=17,
                                 reservation_id="res-17", cpu_slots=1, memory_bytes=10, event_id="admit")
        with self.assertRaises(UnsafeRelease):
            self.store.release_reservation(task_id="task", attempt_id="a1", fencing_token=17,
                                           reservation_id="res-17", event_id="early-release")
        with self.assertRaises(StaleAttempt):
            self.store.release_reservation(task_id="task", attempt_id="a1", fencing_token=17,
                                           reservation_id="wrong", event_id="wrong-release")
        self.assertEqual(self.store.snapshot("task")["reservations"][0]["state"], "held")

    def test_retry_admission_requires_previous_attempt_released_and_absent(self):
        prepare_reconciled_attempt(self.store, "18")
        with self.assertRaises(AdmissionConflict):
            self.store.admit_attempt(task_id="task", attempt_id="a2", fencing_token=19,
                                     reservation_id="res-19", cpu_slots=1, memory_bytes=10,
                                     event_id="admit-19")
        self.store.release_reservation(task_id="task", attempt_id="attempt-18", fencing_token=18,
                                       reservation_id="reservation-18", event_id="release-18")
        self.store.admit_attempt(task_id="task", attempt_id="a2", fencing_token=19,
                                 reservation_id="res-19", cpu_slots=1, memory_bytes=10,
                                 event_id="admit-19")
        rows = self.store.snapshot("task")["reservations"]
        self.assertEqual([x["state"] for x in rows], ["released", "held"])

    def test_side_effect_present_releases_worker_resources_but_blocks_retry(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=20,
                                 reservation_id="res-20", cpu_slots=1, memory_bytes=10, event_id="admit")
        self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=20,
                                         supervisor_id="supervisor-A", supervisor_epoch=1,
                                         worker_identity="pid:20:start:1", evidence_ref="worker", event_id="worker")
        self.store.confirm_worker_quiescent(task_id="task", attempt_id="a1", fencing_token=20,
                                            supervisor_id="supervisor-A", supervisor_epoch=1,
                                            worker_identity="pid:20:start:1", evidence_ref="stopped", event_id="q")
        self.store.record_side_effect_reconciliation(task_id="task", attempt_id="a1", fencing_token=20,
                                                     outcome="present", verifier_id="verifier-A",
                                                     evidence_ref="effect-present", event_id="effect")
        self.store.release_reservation(task_id="task", attempt_id="a1", fencing_token=20,
                                       reservation_id="res-20", event_id="release")
        with self.assertRaises(AdmissionConflict):
            self.store.admit_attempt(task_id="task", attempt_id="a2", fencing_token=21,
                                     reservation_id="res-21", cpu_slots=1, memory_bytes=10, event_id="admit-2")

    def test_concurrent_duplicate_admissions_are_idempotent(self):
        barrier = threading.Barrier(8)
        results, errors = [], []
        args = dict(task_id="task", attempt_id="a1", fencing_token=22,
                    reservation_id="res-22", cpu_slots=1, memory_bytes=20, event_id="same-admission")
        def worker():
            try:
                barrier.wait()
                results.append(self.store.admit_attempt(**args))
            except BaseException as exc:
                errors.append(exc)
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=15)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(set(results)), 1)
        state = self.store.snapshot()
        self.assertEqual(state["event_count"], 1)
        self.assertEqual(len([r for r in state["reservations"] if r["state"] == "held"]), 1)

    def test_release_vs_new_admission_race_is_serialized(self):
        prepare_reconciled_attempt(self.store, "23")
        barrier = threading.Barrier(2)
        result = {"admit": None, "release": None}
        def do_release():
            barrier.wait()
            result["release"] = self.store.release_reservation(
                task_id="task", attempt_id="attempt-23", fencing_token=23,
                reservation_id="reservation-23", event_id="release-23",
            )
        def do_admit():
            barrier.wait()
            try:
                result["admit"] = self.store.admit_attempt(
                    task_id="task", attempt_id="attempt-24", fencing_token=24,
                    reservation_id="reservation-24", cpu_slots=1, memory_bytes=10,
                    event_id="admit-24",
                )
            except AdmissionConflict:
                result["admit"] = "blocked-before-release"
        threads = [threading.Thread(target=do_release), threading.Thread(target=do_admit)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=15)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertIsInstance(result["release"], int)
        if result["admit"] == "blocked-before-release":
            result["admit"] = self.store.admit_attempt(
                task_id="task", attempt_id="attempt-24", fencing_token=24,
                reservation_id="reservation-24", cpu_slots=1, memory_bytes=10,
                event_id="admit-24",
            )
        state = self.store.snapshot("task")
        held = [row for row in state["reservations"] if row["state"] == "held"]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["reservation_id"], "reservation-24")
        self.assertEqual(state["attempts"][0]["state"], "released")
        self.assertEqual(state["attempts"][1]["state"], "admitted")

    def test_crash_before_commit_rolls_back_state_and_event(self):
        code = r'''
import os, sys
from desktop_operator_durable_store import SQLiteCoordinatorStore
store = SQLiteCoordinatorStore(sys.argv[1], fault_hook=lambda stage: os._exit(71) if stage == "before_commit" else None)
store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=31, reservation_id="res-31", cpu_slots=1, memory_bytes=1, event_id="evt-31")
'''
        env = dict(os.environ)
        env["PYTHONPATH"] = str(MODULE_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run([sys.executable, "-c", code, str(self.db)], env=env, timeout=15)
        self.assertEqual(proc.returncode, 71)
        reopened = make_store(self.db)
        self.assertEqual(reopened.snapshot()["event_count"], 0)
        self.assertEqual(reopened.snapshot()["attempts"], [])
        self.assertTrue(reopened.verify_integrity()["valid"])

    def test_crash_after_commit_before_ack_replays_without_duplicate(self):
        code = r'''
import os, sys
from desktop_operator_durable_store import SQLiteCoordinatorStore
store = SQLiteCoordinatorStore(sys.argv[1], fault_hook=lambda stage: os._exit(72) if stage == "after_commit_before_ack" else None)
store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=32, reservation_id="res-32", cpu_slots=1, memory_bytes=1, event_id="evt-32")
'''
        env = dict(os.environ)
        env["PYTHONPATH"] = str(MODULE_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run([sys.executable, "-c", code, str(self.db)], env=env, timeout=15)
        self.assertEqual(proc.returncode, 72)
        reopened = make_store(self.db)
        self.assertEqual(reopened.snapshot()["event_count"], 1)
        seq = reopened.admit_attempt(task_id="task", attempt_id="a1", fencing_token=32,
                                     reservation_id="res-32", cpu_slots=1, memory_bytes=1,
                                     event_id="evt-32")
        self.assertEqual(seq, 1)
        self.assertEqual(reopened.snapshot()["event_count"], 1)
        self.assertTrue(reopened.verify_integrity()["valid"])

    def test_hash_chain_detects_payload_tampering_and_tail_deletion(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=33,
                                 reservation_id="res-33", cpu_slots=1, memory_bytes=1, event_id="evt-33")
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            with conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE events SET payload_json='{}' WHERE sequence=1")
                conn.execute("DROP TRIGGER events_immutable_update")
                conn.execute("UPDATE events SET payload_json='{}' WHERE sequence=1")
        with self.assertRaises(JournalIntegrityError):
            self.store.verify_integrity()
        clean_path = Path(self.temp.name) / "clean.sqlite3"
        clean = make_store(clean_path)
        clean.admit_attempt(task_id="task", attempt_id="a1", fencing_token=34,
                            reservation_id="res-34", cpu_slots=1, memory_bytes=1, event_id="evt-34")
        with contextlib.closing(sqlite3.connect(clean_path)) as conn:
            with conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM events WHERE sequence=1")
                conn.execute("DROP TRIGGER events_immutable_delete")
                conn.execute("DELETE FROM events WHERE sequence=1")
        with self.assertRaises(JournalIntegrityError):
            clean.verify_integrity()
        state_path = Path(self.temp.name) / "state-tampered.sqlite3"
        state_store = make_store(state_path)
        state_store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=35,
                                  reservation_id="res-35", cpu_slots=1, memory_bytes=1, event_id="evt-35")
        with contextlib.closing(sqlite3.connect(state_path)) as conn:
            with conn:
                conn.execute("UPDATE reservations SET memory_bytes=999 WHERE reservation_id='res-35'")
        with self.assertRaises(JournalIntegrityError):
            state_store.verify_integrity()
        with self.assertRaises(JournalIntegrityError):
            state_store.admit_attempt(task_id="another-task", attempt_id="a2", fencing_token=36,
                                      reservation_id="res-36", cpu_slots=1, memory_bytes=1,
                                      event_id="evt-36")



    def test_side_effect_reconciliation_before_quiescence_is_rejected(self):
        self.store.admit_attempt(task_id="task", attempt_id="a1", fencing_token=24,
                                 reservation_id="res-24", cpu_slots=1, memory_bytes=10, event_id="admit")
        self.store.record_worker_started(task_id="task", attempt_id="a1", fencing_token=24,
                                          supervisor_id="supervisor-A", supervisor_epoch=1,
                                          worker_identity="pid:24:start:1", evidence_ref="worker", event_id="worker")
        with self.assertRaises(UnsafeRelease):
            self.store.record_side_effect_reconciliation(task_id="task", attempt_id="a1", fencing_token=24,
                                                         outcome="absent", verifier_id="verifier-A",
                                                         evidence_ref="too-early", event_id="effect-early")
        self.assertEqual(self.store.snapshot("task")["attempts"][0]["side_effect_outcome"], "unknown")
        self.store.confirm_worker_quiescent(task_id="task", attempt_id="a1", fencing_token=24,
                                            supervisor_id="supervisor-A", supervisor_epoch=1,
                                            worker_identity="pid:24:start:1", evidence_ref="stopped", event_id="q")
        self.store.record_side_effect_reconciliation(task_id="task", attempt_id="a1", fencing_token=24,
                                                     outcome="absent", verifier_id="verifier-A",
                                                     evidence_ref="after-quiescence", event_id="effect-after")
        self.assertEqual(self.store.snapshot("task")["attempts"][0]["side_effect_outcome"], "absent")

if __name__ == "__main__":
    unittest.main()
