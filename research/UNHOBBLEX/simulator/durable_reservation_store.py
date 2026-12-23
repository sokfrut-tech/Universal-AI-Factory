"""SQLite-backed durable reservation ledger for coordinator restart experiments.

Each operation uses a short BEGIN IMMEDIATE transaction. Usage is derived from
held reservation rows, so a new coordinator instance reconstructs capacity use.
"""
import sqlite3
from contextlib import closing


class DurableReservationStore:
    def __init__(self, db_path, cpu_capacity, memory_capacity_mb, provider_capacities=None):
        if cpu_capacity <= 0 or memory_capacity_mb <= 0:
            raise ValueError("CPU and memory capacities must be positive")
        self.db_path = str(db_path)
        self.cpu_capacity = cpu_capacity
        self.memory_capacity_mb = memory_capacity_mb
        self.provider_capacities = dict(provider_capacities or {})
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS reservations (
                    reservation_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    attempt_id INTEGER NOT NULL CHECK(attempt_id > 0),
                    fencing_token TEXT NOT NULL UNIQUE,
                    cpu_slots INTEGER NOT NULL CHECK(cpu_slots > 0),
                    memory_mb INTEGER NOT NULL CHECK(memory_mb > 0),
                    provider TEXT,
                    state TEXT NOT NULL CHECK(state IN ('held', 'released')),
                    worker_state TEXT NOT NULL CHECK(
                        worker_state IN ('running', 'lease_expired', 'terminated', 'completed')
                    )
                )
            """)
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS one_held_attempt_per_task
                ON reservations(task_id) WHERE state = 'held'
            """)

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def reserve(self, reservation_id, task_id, attempt_id, fencing_token,
                cpu_slots, memory_mb, provider=None):
        if min(attempt_id, cpu_slots, memory_mb) <= 0:
            raise ValueError("attempt and resource costs must be positive")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM reservations WHERE reservation_id=? OR fencing_token=?",
                (reservation_id, fencing_token)
            ).fetchone():
                conn.rollback()
                return "duplicate_reservation"
            if conn.execute(
                "SELECT 1 FROM reservations WHERE task_id=? AND state='held'",
                (task_id,)
            ).fetchone():
                conn.rollback()
                return "task_has_held_attempt"
            cpu, memory = conn.execute("""
                SELECT COALESCE(SUM(cpu_slots),0), COALESCE(SUM(memory_mb),0)
                FROM reservations WHERE state='held'
            """).fetchone()
            if cpu + cpu_slots > self.cpu_capacity:
                conn.rollback()
                return "cpu_capacity"
            if memory + memory_mb > self.memory_capacity_mb:
                conn.rollback()
                return "memory_capacity"
            if provider:
                used = conn.execute("""
                    SELECT COUNT(*) FROM reservations
                    WHERE state='held' AND provider=?
                """, (provider,)).fetchone()[0]
                if used >= self.provider_capacities.get(provider, 0):
                    conn.rollback()
                    return "provider_capacity"
            conn.execute("""
                INSERT INTO reservations
                (reservation_id,task_id,attempt_id,fencing_token,cpu_slots,memory_mb,
                 provider,state,worker_state)
                VALUES (?,?,?,?,?,?,?,'held','running')
            """, (reservation_id, task_id, attempt_id, fencing_token,
                  cpu_slots, memory_mb, provider))
            conn.commit()
            return "reserved"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def expire(self, reservation_id, fencing_token):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""
                SELECT state,worker_state FROM reservations
                WHERE reservation_id=? AND fencing_token=?
            """, (reservation_id, fencing_token)).fetchone()
            if row is None:
                conn.rollback()
                return "unknown_or_wrong_attempt"
            state, worker_state = row
            if state == "released":
                conn.rollback()
                return "already_released"
            if worker_state == "lease_expired":
                conn.rollback()
                return "already_expired"
            if worker_state != "running":
                conn.rollback()
                return "not_running"
            conn.execute("""
                UPDATE reservations SET worker_state='lease_expired'
                WHERE reservation_id=? AND fencing_token=? AND state='held'
            """, (reservation_id, fencing_token))
            conn.commit()
            return "expired_fenced"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def confirm_terminated(self, reservation_id, fencing_token):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""
                SELECT state,worker_state FROM reservations
                WHERE reservation_id=? AND fencing_token=?
            """, (reservation_id, fencing_token)).fetchone()
            if row is None:
                conn.rollback()
                return "unknown_or_wrong_attempt"
            state, worker_state = row
            if state == "released":
                conn.rollback()
                return "already_released"
            if worker_state != "lease_expired":
                conn.rollback()
                return "termination_unconfirmed"
            changed = conn.execute("""
                UPDATE reservations
                SET state='released',worker_state='terminated'
                WHERE reservation_id=? AND fencing_token=?
                  AND state='held' AND worker_state='lease_expired'
            """, (reservation_id, fencing_token)).rowcount
            conn.commit()
            return "terminated" if changed == 1 else "already_released"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def complete(self, reservation_id, fencing_token):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""
                SELECT state,worker_state FROM reservations
                WHERE reservation_id=? AND fencing_token=?
            """, (reservation_id, fencing_token)).fetchone()
            if row is None:
                conn.rollback()
                return "unknown_or_wrong_attempt"
            state, worker_state = row
            if state == "released":
                conn.rollback()
                return "already_released"
            if worker_state != "running":
                conn.rollback()
                return "stale_or_expired"
            changed = conn.execute("""
                UPDATE reservations
                SET state='released',worker_state='completed'
                WHERE reservation_id=? AND fencing_token=?
                  AND state='held' AND worker_state='running'
            """, (reservation_id, fencing_token)).rowcount
            conn.commit()
            return "completed" if changed == 1 else "already_released"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def usage(self):
        with closing(self._connect()) as conn:
            cpu, memory = conn.execute("""
                SELECT COALESCE(SUM(cpu_slots),0), COALESCE(SUM(memory_mb),0)
                FROM reservations WHERE state='held'
            """).fetchone()
            provider_rows = conn.execute("""
                SELECT provider,COUNT(*) FROM reservations
                WHERE state='held' AND provider IS NOT NULL GROUP BY provider
            """).fetchall()
            return {"cpu": cpu, "memory_mb": memory, "providers": dict(provider_rows)}

    def get_reservation(self, reservation_id):
        with closing(self._connect()) as conn:
            row = conn.execute("""
                SELECT reservation_id,task_id,attempt_id,fencing_token,cpu_slots,
                       memory_mb,provider,state,worker_state
                FROM reservations WHERE reservation_id=?
            """, (reservation_id,)).fetchone()
            if row is None:
                return None
            keys = ("reservation_id","task_id","attempt_id","fencing_token","cpu_slots",
                    "memory_mb","provider","state","worker_state")
            return dict(zip(keys, row))
