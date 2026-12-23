"""Crash-window model for durable dispatch intent and worker reconciliation.

The supervisor is an abstract idempotent launch boundary keyed by launch_key.
It is not an OS process supervisor and does not prove exactly-once execution.
"""
import sqlite3
from contextlib import closing


class FakeSupervisor:
    def __init__(self):
        self.available = True
        self.boot_id = "boot-A"
        self.next_pid = 100
        self.workers = {}

    def lookup(self, launch_key):
        if not self.available:
            return "UNKNOWN", None
        worker = self.workers.get(launch_key)
        if worker and worker["state"] == "running":
            return "RUNNING", dict(worker)
        return "ABSENT", None

    def launch(self, launch_key):
        status, worker = self.lookup(launch_key)
        if status != "ABSENT":
            return status, worker
        self.next_pid += 1
        worker = {
            "launch_key": launch_key,
            "boot_id": self.boot_id,
            "pid": self.next_pid,
            "start_ticks": self.next_pid * 17,
            "state": "running",
        }
        self.workers[launch_key] = worker
        return "RUNNING", dict(worker)

    def terminate(self, launch_key):
        worker = self.workers.get(launch_key)
        if worker is not None:
            worker["state"] = "terminated"


class DispatchLedger:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        with closing(self._connect()) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS dispatch (
                    task_id TEXT PRIMARY KEY,
                    attempt_id INTEGER NOT NULL,
                    fencing_token TEXT NOT NULL UNIQUE,
                    launch_key TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN (
                        'prepared','launch_requested','running',
                        'reconcile_required','completed','terminated'
                    )),
                    worker_boot_id TEXT,
                    worker_pid INTEGER,
                    worker_start_ticks INTEGER
                )
            """)

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def prepare(self, task_id, attempt_id, fencing_token, launch_key):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT state FROM dispatch WHERE task_id=?", (task_id,)
            ).fetchone()
            if row and row[0] not in ("completed", "terminated"):
                conn.rollback()
                return "task_inflight"
            conn.execute("""
                INSERT OR REPLACE INTO dispatch
                (task_id,attempt_id,fencing_token,launch_key,state,
                 worker_boot_id,worker_pid,worker_start_ticks)
                VALUES (?,?,?,?, 'prepared',NULL,NULL,NULL)
            """, (task_id, attempt_id, fencing_token, launch_key))
            conn.commit()
            return "prepared"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get(self, task_id):
        with closing(self._connect()) as conn:
            row = conn.execute("""
                SELECT task_id,attempt_id,fencing_token,launch_key,state,
                       worker_boot_id,worker_pid,worker_start_ticks
                FROM dispatch WHERE task_id=?
            """, (task_id,)).fetchone()
        if row is None:
            return None
        keys = ("task_id","attempt_id","fencing_token","launch_key","state",
                "worker_boot_id","worker_pid","worker_start_ticks")
        return dict(zip(keys, row))

    def set_state(self, task_id, fencing_token, state):
        with closing(self._connect()) as conn:
            return conn.execute(
                "UPDATE dispatch SET state=? WHERE task_id=? AND fencing_token=?",
                (state, task_id, fencing_token)
            ).rowcount

    def adopt_worker(self, task_id, fencing_token, worker):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute("""
                UPDATE dispatch
                SET state='running',worker_boot_id=?,worker_pid=?,worker_start_ticks=?
                WHERE task_id=? AND fencing_token=?
                  AND state IN ('prepared','launch_requested','reconcile_required')
            """, (worker["boot_id"], worker["pid"], worker["start_ticks"],
                  task_id, fencing_token)).rowcount
            conn.commit()
            return "adopted" if changed == 1 else "stale_or_terminal"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


class DispatchCoordinator:
    def __init__(self, ledger, supervisor):
        self.ledger = ledger
        self.supervisor = supervisor

    def dispatch(self, task_id, fencing_token):
        row = self.ledger.get(task_id)
        if not row or row["fencing_token"] != fencing_token:
            return "unknown_attempt"
        if row["state"] == "running":
            return "already_running"
        if row["state"] in ("completed", "terminated"):
            return "terminal_attempt"
        if row["state"] not in ("prepared", "launch_requested", "reconcile_required"):
            return "invalid_state"
        self.ledger.set_state(task_id, fencing_token, "launch_requested")
        status, worker = self.supervisor.launch(row["launch_key"])
        if status == "UNKNOWN":
            self.ledger.set_state(task_id, fencing_token, "reconcile_required")
            return "reconcile_required"
        return self.ledger.adopt_worker(task_id, fencing_token, worker)

    def recover(self, task_id, fencing_token):
        row = self.ledger.get(task_id)
        if not row or row["fencing_token"] != fencing_token:
            return "unknown_attempt"
        if row["state"] in ("completed", "terminated"):
            return "terminal_attempt"
        status, worker = self.supervisor.lookup(row["launch_key"])
        if status == "UNKNOWN":
            self.ledger.set_state(task_id, fencing_token, "reconcile_required")
            return "reconcile_required"
        if status == "RUNNING":
            if row["state"] == "running":
                expected = (row["worker_boot_id"], row["worker_pid"],
                            row["worker_start_ticks"])
                observed = (worker["boot_id"], worker["pid"], worker["start_ticks"])
                if expected != observed:
                    self.ledger.set_state(task_id, fencing_token, "reconcile_required")
                    return "identity_mismatch_hold"
                return "worker_confirmed"
            return self.ledger.adopt_worker(task_id, fencing_token, worker)
        if row["state"] == "running":
            # A previously acknowledged worker disappeared. Its side-effect
            # outcome is unknown, so do not silently create a duplicate attempt.
            self.ledger.set_state(task_id, fencing_token, "reconcile_required")
            return "worker_missing_hold"
        # Before any worker was acknowledged, authoritative ABSENT permits
        # idempotent launch using the same stable launch key.
        return self.dispatch(task_id, fencing_token)

    def complete(self, task_id, fencing_token, worker_identity):
        row = self.ledger.get(task_id)
        if not row or row["fencing_token"] != fencing_token:
            return "stale"
        expected = (row["worker_boot_id"], row["worker_pid"], row["worker_start_ticks"])
        if row["state"] != "running" or worker_identity != expected:
            return "stale"
        self.ledger.set_state(task_id, fencing_token, "completed")
        return "completed"
