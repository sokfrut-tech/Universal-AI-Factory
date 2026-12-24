"""W5-S1 Read-Only Planner Slice: Research Planner and Hypothesis Engine.

Strict W5-S1 scope boundaries (see docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md):
- Implements ONLY ResearchPlanner, HypothesisEngine, and EphemeralW5S1Store.
- Operates strictly in memory or in an isolated disposable SQLite database that refuses
  to open any authoritative UPKB SQL Core, World Intelligence, or Task Ledger database.
- Validates all inputs and outputs fail-closed against the frozen W5-S0 JSON Schemas and
  cross-field semantic validator (`UPKB/tools/validate_w5_contracts.py`).
- NO Evidence Router, NO Experiment Scheduler, NO Execution Adapter, NO Critic/Verifier,
  NO Knowledge Publisher, NO Learning Gate / model promotion, NO network/shell access,
  NO authoritative UPKB writes, NO SQL migrations, and NO changes to `evidence_mode="v1"`.
"""
from __future__ import annotations

import contextlib
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Callable, Mapping

from .world_intelligence import WORLD_LAYERS, validate_sha256_hex

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = _REPO_ROOT / "UPKB" / "tools"
_SAFE_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")

# Tables permitted inside an EphemeralW5S1Store SQLite database.
_ALLOWED_EPHEMERAL_TABLES = frozenset({"w5_s1_tasks", "w5_s1_hypothesis_sets"})
_ALLOWED_BUDGET_KEYS = frozenset({"max_wall_seconds", "max_experiments", "max_cost_usd"})

# Authoritative tables that EphemeralW5S1Store must NEVER share a database with.
_FORBIDDEN_AUTHORITATIVE_TABLES = frozenset(
    {
        "schema_migrations",
        "projects",
        "research",
        "sources",
        "claims",
        "evidence",
        "experiments",
        "artifacts",
        "agents",
        "tasks",
        "task_events",
        "decisions",
        "checkpoints",
        "entity_links",
        "audit_log",
        "world_assertions",
        "world_events",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_canonical(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _normalize_statement(text: str) -> str:
    """Normalize a hypothesis or null-hypothesis statement for duplicate detection."""
    collapsed = re.sub(r"\s+", " ", text.strip()).casefold()
    return collapsed.rstrip(".!?;:")


def _task_semantic_digest(task: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 of all ResearchTask semantic fields excluding created_at."""
    semantic_view = {k: v for k, v in task.items() if k != "created_at"}
    return _sha256_canonical(semantic_view)


def _load_w5_contract_validator():
    """Load repository-owned frozen W5-S0 contract validator by absolute path."""
    path = (_TOOLS_DIR / "validate_w5_contracts.py").resolve()
    existing = sys.modules.get("validate_w5_contracts")
    if existing is not None:
        existing_path = getattr(existing, "__file__", None)
        if existing_path and Path(existing_path).resolve() == path:
            return existing
    spec = importlib.util.spec_from_file_location("validate_w5_contracts", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("frozen W5-S0 contract validator is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules["validate_w5_contracts"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop("validate_w5_contracts", None)
        raise
    return module


def _validate_nonempty_str_sequence(
    items: Any,
    label: str,
    *,
    allow_empty: bool = False,
    deduplicate: bool = False,
) -> tuple[str, ...]:
    if isinstance(items, (str, bytes)) or not hasattr(items, "__iter__"):
        raise ValueError(f"{label} must be a sequence of non-empty strings")
    result: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}[{idx}] must be a non-empty string")
        clean = item.strip()
        if deduplicate:
            if clean not in seen:
                seen.add(clean)
                result.append(clean)
        else:
            result.append(clean)
    if not allow_empty and not result:
        raise ValueError(f"{label} must be non-empty")
    return tuple(result)


def _validate_positive_finite(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    val = float(value)
    if allow_zero:
        if val < 0.0:
            raise ValueError(f"{label} must be >= 0")
    elif val <= 0.0:
        raise ValueError(f"{label} must be > 0")
    return val


@dataclass(frozen=True)
class PlannerBudgetPolicy:
    """Maximum resource budget policy enforced by ResearchPlanner before task creation."""

    max_wall_seconds: float = 3600.0
    max_experiments: int = 20
    max_cost_usd: float = 0.0

    def __post_init__(self) -> None:
        _validate_positive_finite(self.max_wall_seconds, "policy.max_wall_seconds")
        if isinstance(self.max_experiments, bool) or not isinstance(self.max_experiments, int) or self.max_experiments < 1:
            raise ValueError("policy.max_experiments must be an integer >= 1")
        _validate_positive_finite(self.max_cost_usd, "policy.max_cost_usd", allow_zero=True)


@dataclass(frozen=True)
class ResearchTaskRequest:
    """Bounded input specification for ResearchPlanner (W5-S1)."""

    question: str
    project_id: str
    allowed_projects: frozenset[str]
    domains: tuple[str, ...]
    constraints: tuple[str, ...]
    success_criteria: tuple[Mapping[str, Any], ...]
    budget: Mapping[str, Any]
    out_of_scope: tuple[str, ...] = ()
    created_by: str = "W5-RESEARCH-PLANNER"
    seed: int = 0
    created_at: str | None = None
    idempotency_key: str | None = None
    research_id: str | None = None


@dataclass(frozen=True)
class PlannedResearchResult:
    """Validated ResearchTask v1 output with canonical SHA-256 digest."""

    task: dict[str, Any]
    task_digest: str
    state: str = "PLANNED"
    replayed: bool = False


@dataclass(frozen=True)
class HypothesisGenerationResult:
    """Validated HypothesisSet v1 output with canonical SHA-256 digest."""

    hypothesis_set: dict[str, Any]
    hypothesis_set_digest: str
    state: str = "HYPOTHESES_READY"
    replayed: bool = False


@dataclass(frozen=True)
class W5S1SliceResult:
    """Combined read-only W5-S1 slice result (ResearchTask + HypothesisSet)."""

    planned: PlannedResearchResult
    hypotheses: HypothesisGenerationResult


class EphemeralW5S1Store:
    """In-memory or isolated disposable SQLite store strictly isolated from authoritative UPKB.

    Guarantees:
    - Refuses to initialize on any SQLite database containing authoritative UPKB SQL Core,
      World Intelligence, or Task Ledger tables (`PermissionError`).
    - Enforces idempotency by `idempotency_key` (same digest replays without duplicates;
      conflicting digest fails closed).
    - Supports atomic transactional grouping (`transaction()`) so failures leave zero
      partial records persisted.
    """

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        self._db_target = ":memory:" if self._is_memory else str(Path(db_path))
        self._mem_conn: sqlite3.Connection | None = None
        if self._is_memory:
            self._mem_conn = sqlite3.connect(":memory:", isolation_level=None)
            self._mem_conn.row_factory = sqlite3.Row
            self._mem_conn.execute("PRAGMA foreign_keys = ON;")
        else:
            target_path = Path(self._db_target)
            if target_path.exists():
                self._preflight_check_existing_file_readonly(target_path)
            target_path.parent.mkdir(parents=True, exist_ok=True)
        self._active_conn: sqlite3.Connection | None = None
        self._init_db()

    @staticmethod
    def _check_existing_tables(existing_tables: set[str]) -> None:
        forbidden = sorted(existing_tables & _FORBIDDEN_AUTHORITATIVE_TABLES)
        if forbidden:
            raise PermissionError(
                "authoritative_upkb_write_forbidden: EphemeralW5S1Store cannot share a database "
                f"with authoritative tables {forbidden!r}; use in-memory or a dedicated disposable DB"
            )
        foreign = sorted(existing_tables - _ALLOWED_EPHEMERAL_TABLES)
        if foreign:
            raise PermissionError(
                "ephemeral_store_isolation_violation: EphemeralW5S1Store refuses to open a database "
                f"containing non-ephemeral tables {foreign!r}"
            )

    @classmethod
    def _preflight_check_existing_file_readonly(cls, target_path: Path) -> None:
        uri = target_path.resolve().as_uri() + "?mode=ro"
        ro_conn = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            existing_tables = {
                str(row[0])
                for row in ro_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
        finally:
            ro_conn.close()
        cls._check_existing_tables(existing_tables)

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    @contextlib.contextmanager
    def _connect(self, *, write: bool = False):
        if self._active_conn is not None:
            yield self._active_conn
            return
        if self._mem_conn is not None:
            if write:
                self._mem_conn.execute("BEGIN IMMEDIATE")
                try:
                    yield self._mem_conn
                    self._mem_conn.execute("COMMIT")
                except Exception:
                    if self._mem_conn.in_transaction:
                        self._mem_conn.execute("ROLLBACK")
                    raise
            else:
                yield self._mem_conn
            return
        conn = sqlite3.connect(self._db_target, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            else:
                yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def transaction(self):
        """Run multiple ephemeral S1 writes in a single atomic transaction (all-or-nothing)."""
        if self._active_conn is not None:
            yield self
            return
        with self._connect(write=True) as conn:
            self._active_conn = conn
            try:
                yield self
            finally:
                self._active_conn = None

    def _init_db(self) -> None:
        with self._connect(write=True) as conn:
            existing_tables = {
                str(row["name"])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            self._check_existing_tables(existing_tables)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS w5_s1_tasks (
                    idempotency_key TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL UNIQUE,
                    project_id TEXT NOT NULL,
                    task_digest TEXT NOT NULL,
                    semantic_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json))
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS w5_s1_hypothesis_sets (
                    idempotency_key TEXT PRIMARY KEY,
                    hypothesis_set_id TEXT NOT NULL UNIQUE,
                    research_task_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    hypothesis_set_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json))
                )
                """
            )

    def put_task(
        self,
        *,
        idempotency_key: str,
        task: Mapping[str, Any],
        task_digest: str,
        semantic_digest: str | None = None,
        match_semantic_on_replay: bool = False,
    ) -> tuple[dict[str, Any], str, bool]:
        payload_json = _canonical_json(task)
        sem_digest = semantic_digest if semantic_digest is not None else _task_semantic_digest(task)
        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT task_digest, semantic_digest, payload_json FROM w5_s1_tasks WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if match_semantic_on_replay:
                    if str(existing["semantic_digest"]) != sem_digest:
                        raise ValueError(
                            f"idempotency_key_conflict: task key {idempotency_key!r} "
                            f"already bound to different semantic inputs"
                        )
                elif str(existing["task_digest"]) != task_digest:
                    raise ValueError(
                        f"idempotency_key_conflict: task key {idempotency_key!r} already bound to a different digest"
                    )
                return json.loads(str(existing["payload_json"])), str(existing["task_digest"]), True
            conn.execute(
                """
                INSERT INTO w5_s1_tasks(
                    idempotency_key, task_id, project_id, task_digest, semantic_digest, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    str(task["task_id"]),
                    str(task["project_id"]),
                    task_digest,
                    sem_digest,
                    payload_json,
                ),
            )
            return json.loads(payload_json), task_digest, False

    def put_hypothesis_set(
        self,
        *,
        idempotency_key: str,
        hypothesis_set: Mapping[str, Any],
        hypothesis_set_digest: str,
    ) -> tuple[dict[str, Any], bool]:
        payload_json = _canonical_json(hypothesis_set)
        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT hypothesis_set_digest, payload_json FROM w5_s1_hypothesis_sets WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if str(existing["hypothesis_set_digest"]) != hypothesis_set_digest:
                    raise ValueError(
                        f"idempotency_key_conflict: hypothesis_set key {idempotency_key!r} "
                        f"already bound to a different digest"
                    )
                return json.loads(str(existing["payload_json"])), True
            conn.execute(
                """
                INSERT INTO w5_s1_hypothesis_sets(
                    idempotency_key, hypothesis_set_id, research_task_id,
                    project_id, hypothesis_set_digest, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    str(hypothesis_set["hypothesis_set_id"]),
                    str(hypothesis_set["research_task_id"]),
                    str(hypothesis_set["project_id"]),
                    hypothesis_set_digest,
                    payload_json,
                ),
            )
            return json.loads(payload_json), False

    def count_tasks(self) -> int:
        with self._connect(write=False) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM w5_s1_tasks").fetchone()[0])

    def count_hypothesis_sets(self) -> int:
        with self._connect(write=False) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM w5_s1_hypothesis_sets").fetchone()[0])


class ResearchPlanner:
    """W5-S1 Research Planner converting a bounded question into a validated ResearchTask v1.

    Explicit time policy (S1-08 / S1-09):
    - Deterministic by default (`allow_wall_clock=False`): callers MUST pass an explicit
      RFC3339 UTC `created_at` so repeated runs with identical inputs + seed always produce
      identical JSON and canonical SHA-256 digests even without a store.
    - Opt-in wall-clock mode (`allow_wall_clock=True`): `created_at=None` uses `clock()`.
      When an `EphemeralW5S1Store` is attached, replays with `created_at=None` across
      second boundaries compare the canonical semantic digest (all fields except `created_at`),
      replaying the original stored `ResearchTask` (preserving its original `created_at` and
      digest) while still rejecting altered inputs with `idempotency_key_conflict`.
    """

    def __init__(
        self,
        *,
        budget_policy: PlannerBudgetPolicy | None = None,
        store: EphemeralW5S1Store | None = None,
        allow_wall_clock: bool = False,
        clock: Callable[[], str] = _utc_now_iso,
    ) -> None:
        self.budget_policy = budget_policy or PlannerBudgetPolicy()
        self.store = store
        self.allow_wall_clock = bool(allow_wall_clock)
        self._clock = clock

    def plan_task(self, request: ResearchTaskRequest) -> PlannedResearchResult:
        # 1. Fail-closed project-scope check BEFORE creating any task (S1-02).
        if not request.allowed_projects:
            raise PermissionError("access_denied: allowed_projects must be non-empty")
        allowed_projects_clean = _validate_nonempty_str_sequence(
            sorted(request.allowed_projects)
            if all(isinstance(p, str) for p in request.allowed_projects)
            else list(request.allowed_projects),
            "allowed_projects",
            deduplicate=True,
        )
        project_id = request.project_id.strip() if isinstance(request.project_id, str) else ""
        if not project_id or project_id not in allowed_projects_clean:
            raise PermissionError(
                f"access_denied: project_id {request.project_id!r} is outside allowed_projects"
            )

        # 2. Fail-closed question, seed, scope, constraints, and budget validation (S1-03).
        question = request.question.strip() if isinstance(request.question, str) else ""
        if len(question) < 5 or len(question) > 2000:
            raise ValueError("question must be between 5 and 2000 non-whitespace characters")
        if isinstance(request.seed, bool) or not isinstance(request.seed, int):
            raise ValueError("seed must be an integer")

        domains = _validate_nonempty_str_sequence(request.domains, "scope.domains", deduplicate=True)
        invalid_domains = [d for d in domains if d not in WORLD_LAYERS]
        if invalid_domains:
            raise ValueError(f"unsupported scope domains: {invalid_domains!r}")

        constraints = _validate_nonempty_str_sequence(request.constraints, "constraints")
        if not request.success_criteria:
            raise ValueError("success_criteria must be non-empty")

        out_of_scope = _validate_nonempty_str_sequence(
            request.out_of_scope, "scope.out_of_scope", allow_empty=True
        )
        created_by = request.created_by.strip() if isinstance(request.created_by, str) else ""
        if not created_by:
            raise ValueError("created_by must be non-empty")

        if not isinstance(request.budget, Mapping):
            raise ValueError("budget must be a mapping")
        unknown_budget_keys = sorted(set(request.budget.keys()) - _ALLOWED_BUDGET_KEYS)
        if unknown_budget_keys:
            raise ValueError(f"budget contains unknown fields: {unknown_budget_keys!r}")
        wall_s = _validate_positive_finite(request.budget.get("max_wall_seconds"), "budget.max_wall_seconds")
        max_exp = request.budget.get("max_experiments")
        if isinstance(max_exp, bool) or not isinstance(max_exp, int) or max_exp < 1:
            raise ValueError("budget.max_experiments must be an integer >= 1")
        cost_usd = _validate_positive_finite(
            request.budget.get("max_cost_usd"), "budget.max_cost_usd", allow_zero=True
        )
        if wall_s > self.budget_policy.max_wall_seconds:
            raise ValueError(
                f"budget_exceeded: max_wall_seconds {wall_s} exceeds policy limit {self.budget_policy.max_wall_seconds}"
            )
        if max_exp > self.budget_policy.max_experiments:
            raise ValueError(
                f"budget_exceeded: max_experiments {max_exp} exceeds policy limit {self.budget_policy.max_experiments}"
            )
        if cost_usd > self.budget_policy.max_cost_usd:
            raise ValueError(
                f"budget_exceeded: max_cost_usd {cost_usd} exceeds policy limit {self.budget_policy.max_cost_usd}"
            )

        normalized_criteria = [copy.deepcopy(dict(item)) for item in request.success_criteria]
        normalized_budget = {
            "max_wall_seconds": wall_s,
            "max_experiments": max_exp,
            "max_cost_usd": cost_usd,
        }
        allowed_sorted = sorted(allowed_projects_clean)
        if request.created_at is None:
            if not self.allow_wall_clock:
                raise ValueError(
                    "deterministic_timestamp_required: request.created_at is required in deterministic mode "
                    "(pass explicit RFC3339 UTC created_at or set allow_wall_clock=True)"
                )
            created_at = self._clock()
            match_semantic_on_replay = True
        else:
            created_at = request.created_at
            match_semantic_on_replay = False
        rid: str | None = None
        if request.research_id is not None:
            if not isinstance(request.research_id, str):
                raise ValueError(f"invalid research_id: {request.research_id!r}")
            rid = request.research_id.strip()
            if not _SAFE_ID_RE.fullmatch(rid):
                raise ValueError(f"invalid research_id: {request.research_id!r}")

        # Deterministic task_id and idempotency_key driven by canonical inputs + seed (S1-08, S1-09).
        seed_material: dict[str, Any] = {
            "project_id": project_id,
            "allowed_projects": allowed_sorted,
            "question": question,
            "domains": list(domains),
            "out_of_scope": list(out_of_scope),
            "constraints": list(constraints),
            "success_criteria": normalized_criteria,
            "budget": normalized_budget,
            "created_by": created_by,
            "seed": request.seed,
        }
        if rid is not None:
            seed_material["research_id"] = rid
        deterministic_key = _sha256_canonical(seed_material)
        idem_key = (
            validate_sha256_hex(request.idempotency_key, label="idempotency_key")
            if request.idempotency_key is not None
            else deterministic_key
        )
        task_id = f"W5-TASK-{deterministic_key[:12].upper()}"

        task_doc: dict[str, Any] = {
            "contract": "factory.w5.research-task",
            "contract_version": 1,
            "task_id": task_id,
            "project_id": project_id,
            "question": question,
            "scope": {
                "allowed_projects": allowed_sorted,
                "domains": list(domains),
                "out_of_scope": list(out_of_scope),
            },
            "constraints": list(constraints),
            "success_criteria": normalized_criteria,
            "budget": normalized_budget,
            "created_by": created_by,
            "created_at": created_at,
            "idempotency_key": idem_key,
        }
        if rid is not None:
            task_doc["research_id"] = rid

        # 3. Validate against frozen W5-S0 schema + cross-field semantic invariants (S1-01, S1-10).
        validator = _load_w5_contract_validator()
        task_digest = validator.require_valid_w5_contract(task_doc)
        semantic_digest = _task_semantic_digest(task_doc)

        # 4. Store ephemerally (idempotent) if a disposable/in-memory store is attached (S1-09).
        replayed = False
        if self.store is not None:
            task_doc, task_digest, replayed = self.store.put_task(
                idempotency_key=idem_key,
                task=task_doc,
                task_digest=task_digest,
                semantic_digest=semantic_digest,
                match_semantic_on_replay=match_semantic_on_replay,
            )

        return PlannedResearchResult(
            task=task_doc,
            task_digest=task_digest,
            state="PLANNED",
            replayed=replayed,
        )


class HypothesisEngine:
    """W5-S1 Hypothesis Engine producing versioned competing hypotheses, null hypotheses, and falsifiers."""

    def __init__(
        self,
        *,
        allowed_projects: frozenset[str] | None = None,
        store: EphemeralW5S1Store | None = None,
    ) -> None:
        self.allowed_projects = allowed_projects
        self.store = store

    def generate_hypotheses(
        self,
        research_task: Mapping[str, Any],
        *,
        author_id: str = "W5-HYPOTHESIS-ENGINE",
        seed: int = 0,
        version: int = 1,
        supersedes_hypothesis_set_id: str | None = None,
        created_at: str | None = None,
        idempotency_key: str | None = None,
        custom_hypotheses: tuple[Mapping[str, Any], ...] | None = None,
        custom_null_hypotheses: tuple[Mapping[str, Any], ...] | None = None,
        custom_assumptions: tuple[str, ...] | None = None,
        custom_falsifiers: tuple[Mapping[str, Any], ...] | None = None,
    ) -> HypothesisGenerationResult:
        # 1. Fail-closed validation of input ResearchTask contract (S1-10).
        validator = _load_w5_contract_validator()
        if not isinstance(research_task, Mapping) or research_task.get("contract") != "factory.w5.research-task":
            raise validator.W5ContractValidationError(
                "HypothesisEngine requires a valid factory.w5.research-task contract"
            )
        task_digest = validator.require_valid_w5_contract(research_task)

        project_id = str(research_task["project_id"])
        if self.allowed_projects is not None and project_id not in self.allowed_projects:
            raise PermissionError(
                f"access_denied: project_id {project_id!r} is outside HypothesisEngine allowed_projects"
            )
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError("version must be an integer >= 1")
        if version == 1 and supersedes_hypothesis_set_id is not None:
            raise ValueError("version=1 hypothesis set must have supersedes_hypothesis_set_id=None")
        if version > 1:
            if not isinstance(supersedes_hypothesis_set_id, str) or not _SAFE_ID_RE.fullmatch(
                supersedes_hypothesis_set_id.strip()
            ):
                raise ValueError("version > 1 hypothesis set requires a valid supersedes_hypothesis_set_id")
            supersedes_hypothesis_set_id = supersedes_hypothesis_set_id.strip()
        author_clean = author_id.strip() if isinstance(author_id, str) else ""
        if not author_clean:
            raise ValueError("author_id must be non-empty")

        task_id = str(research_task["task_id"])
        question = str(research_task["question"])
        primary_domain = str(research_task["scope"]["domains"][0])
        primary_crit = research_task["success_criteria"][0]
        metric_name = str(primary_crit["metric"])
        threshold = primary_crit["threshold"]
        direction = str(primary_crit["direction"])

        # Deterministic identifier stem derived from task_digest + seed + version (S1-08).
        stem = _sha256_canonical(
            {
                "task_id": task_id,
                "task_digest": task_digest,
                "seed": seed,
                "version": version,
                "author_id": author_clean,
            }
        )[:10].upper()

        if custom_hypotheses is not None:
            hypotheses = [copy.deepcopy(dict(h)) for h in custom_hypotheses]
        else:
            # Always synthesize >= 2 competing hypotheses with strict non-fact epistemic status (S1-04, S1-05).
            h1_id = f"HYP-{stem}-A"
            h2_id = f"HYP-{stem}-B"
            hypotheses = [
                {
                    "hypothesis_id": h1_id,
                    "statement": (
                        f"Primary mechanism ({primary_domain}): direct intervention addressing "
                        f"'{question}' satisfies {metric_name} ({direction} {threshold}) on held-out evaluation."
                    ),
                    "epistemic_status": "inferred",
                    "knowledge_category": "hypothesis",
                    "prior_confidence": 0.55,
                },
                {
                    "hypothesis_id": h2_id,
                    "statement": (
                        f"Competing alternative ({primary_domain}): observed variation in {metric_name} "
                        f"for '{question}' is explained by baseline confounding or regularization rather than the primary mechanism."
                    ),
                    "epistemic_status": "predicted",
                    "knowledge_category": "prediction",
                    "prior_confidence": 0.45,
                },
            ]

        if custom_null_hypotheses is not None:
            null_hypotheses = [copy.deepcopy(dict(n)) for n in custom_null_hypotheses]
        else:
            null_hypotheses = [
                {
                    "null_hypothesis_id": f"NULL-{stem}-0",
                    "statement": (
                        f"Null hypothesis: no reproducible difference in {metric_name} relative to "
                        f"baseline controls occurs for '{question}' beyond sampling noise (seed={seed})."
                    ),
                }
            ]

        if custom_assumptions is not None:
            assumptions = list(
                _validate_nonempty_str_sequence(custom_assumptions, "assumptions", allow_empty=True)
            )
        else:
            assumptions = [
                f"Evaluation data remains scoped strictly to project {project_id} without train/test leakage.",
                f"Paired controls are evaluated under identical resource constraints (seed={seed}).",
            ]

        if custom_falsifiers is not None:
            falsifiers = [copy.deepcopy(dict(f)) for f in custom_falsifiers]
        else:
            falsifiers = [
                {
                    "falsifier_id": f"FALS-{stem}-{idx}",
                    "target_hypothesis_id": str(h.get("hypothesis_id", "")),
                    "condition": (
                        f"Held-out or negative-control evaluation fails to meet {metric_name} "
                        f"({direction} {threshold}) or exhibits protected-domain regression."
                    ),
                }
                for idx, h in enumerate(hypotheses, 1)
            ]

        ts = created_at if created_at is not None else str(research_task["created_at"])
        hyp_set_doc: dict[str, Any] = {
            "contract": "factory.w5.hypothesis-set",
            "contract_version": 1,
            "hypothesis_set_id": f"HYPSET-{stem}-V{version}",
            "research_task_id": task_id,
            "project_id": project_id,
            "hypotheses": hypotheses,
            "null_hypotheses": null_hypotheses,
            "assumptions": assumptions,
            "falsifiers": falsifiers,
            "version": version,
            "supersedes_hypothesis_set_id": supersedes_hypothesis_set_id,
            "author_id": author_clean,
            "created_at": ts,
        }

        # 2. Fail-closed validation against frozen W5-S0 schema + cross-field semantic invariants (S1-04..S1-07, S1-10).
        hyp_digest = validator.require_valid_w5_contract(hyp_set_doc)

        # 2b. S1-04 fail-closed distinctness check: competing hypotheses and null hypotheses
        #     must have distinct normalized statements (not merely different IDs).
        seen_hyp_statements: set[str] = set()
        for idx, hyp in enumerate(hypotheses):
            norm = _normalize_statement(str(hyp["statement"]))
            if not norm or norm in seen_hyp_statements:
                raise ValueError(
                    f"duplicate_hypothesis_statement: hypotheses[{idx}] duplicates another competing hypothesis statement"
                )
            seen_hyp_statements.add(norm)
        seen_null_statements: set[str] = set()
        for idx, nh in enumerate(null_hypotheses):
            norm = _normalize_statement(str(nh["statement"]))
            if not norm or norm in seen_null_statements:
                raise ValueError(
                    f"duplicate_null_hypothesis_statement: null_hypotheses[{idx}] duplicates another null hypothesis"
                )
            if norm in seen_hyp_statements:
                raise ValueError(
                    f"duplicate_hypothesis_statement: null_hypotheses[{idx}] duplicates a competing hypothesis statement"
                )
            seen_null_statements.add(norm)

        idem_key = (
            validate_sha256_hex(idempotency_key, label="idempotency_key")
            if idempotency_key is not None
            else _sha256_canonical(
                {
                    "transition": "HYPOTHESES_READY",
                    "research_task_id": task_id,
                    "task_digest": task_digest,
                    "seed": seed,
                    "version": version,
                    "supersedes_hypothesis_set_id": supersedes_hypothesis_set_id,
                    "author_id": author_clean,
                }
            )
        )

        replayed = False
        if self.store is not None:
            hyp_set_doc, replayed = self.store.put_hypothesis_set(
                idempotency_key=idem_key,
                hypothesis_set=hyp_set_doc,
                hypothesis_set_digest=hyp_digest,
            )

        return HypothesisGenerationResult(
            hypothesis_set=hyp_set_doc,
            hypothesis_set_digest=hyp_digest,
            state="HYPOTHESES_READY",
            replayed=replayed,
        )


def run_w5_s1_readonly_slice(
    request: ResearchTaskRequest,
    *,
    budget_policy: PlannerBudgetPolicy | None = None,
    store: EphemeralW5S1Store | None = None,
    allow_wall_clock: bool = False,
    clock: Callable[[], str] = _utc_now_iso,
    author_id: str = "W5-HYPOTHESIS-ENGINE",
    custom_hypotheses: tuple[Mapping[str, Any], ...] | None = None,
    custom_null_hypotheses: tuple[Mapping[str, Any], ...] | None = None,
    custom_assumptions: tuple[str, ...] | None = None,
    custom_falsifiers: tuple[Mapping[str, Any], ...] | None = None,
) -> W5S1SliceResult:
    """Execute the read-only W5-S1 slice (ResearchPlanner -> HypothesisEngine) atomically.

    If HypothesisEngine fails after ResearchPlanner succeeds, any ephemeral store write is
    rolled back atomically so zero partial state persists (S1-11).
    """
    planner = ResearchPlanner(
        budget_policy=budget_policy,
        store=store,
        allow_wall_clock=allow_wall_clock,
        clock=clock,
    )
    engine = HypothesisEngine(allowed_projects=request.allowed_projects, store=store)

    def _run() -> W5S1SliceResult:
        planned = planner.plan_task(request)
        hypotheses = engine.generate_hypotheses(
            planned.task,
            author_id=author_id,
            seed=request.seed,
            created_at=planned.task["created_at"],
            custom_hypotheses=custom_hypotheses,
            custom_null_hypotheses=custom_null_hypotheses,
            custom_assumptions=custom_assumptions,
            custom_falsifiers=custom_falsifiers,
        )
        return W5S1SliceResult(planned=planned, hypotheses=hypotheses)

    if store is not None:
        with store.transaction():
            return _run()
    return _run()
