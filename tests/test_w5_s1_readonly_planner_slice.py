"""Acceptance test suite for W5-S1 Read-Only Planner Slice (S1-01 through S1-12).

Directly proves every W5-S1 criterion:
- S1-01: Planner accepts a valid question and emits a validated ResearchTask v1 + digest.
- S1-02: Forbidden project_id (outside allowed_projects or empty scope) fails closed.
- S1-03: Budget and scope are validated fail-closed BEFORE task creation.
- S1-04: Hypothesis Engine emits >= 2 distinct competing hypotheses.
- S1-05: Every hypothesis has valid non-fact epistemic status and matching category.
- S1-06: At least one explicit null hypothesis is present without ID collision.
- S1-07: Explicit assumptions and falsifiers with valid hypothesis references are present.
- S1-08: Deterministic replay with identical inputs + seed produces identical JSON and digests.
- S1-09: Replaying with the same idempotency_key produces zero duplicates; conflict fails closed.
- S1-10: Unknown fields and malformed contracts fail closed.
- S1-11: Failure during planning or hypothesis synthesis leaves zero partial records in store.
- S1-12: Authoritative UPKB DB (0001-0006) is bit-for-bit untouched, EphemeralW5S1Store
         refuses to open authoritative UPKB DBs, and PipelineConfig.evidence_mode remains "v1".
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from validate_w5_contracts import (  # noqa: E402
    W5ContractValidationError,
    canonical_contract_digest,
    validate_w5_contract,
)

from scientific_center import (  # noqa: E402
    EphemeralW5S1Store,
    HypothesisEngine,
    PipelineConfig,
    PlannerBudgetPolicy,
    ResearchPlanner,
    ResearchTaskRequest,
    WorldKnowledgeStore,
    run_w5_s1_readonly_slice,
)

FIXED_TS = "2026-12-24T08:30:00Z"


def _load_authoritative_migrator():
    migrate_path = ROOT / "UPKB" / "SQL" / "migrate.py"
    spec = importlib.util.spec_from_file_location("upkb_sql_migrate_s1", migrate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load authoritative migrator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


def _valid_request(**overrides) -> ResearchTaskRequest:
    base = dict(
        question="Does chronological holdout splitting prevent leakage on E0 synthetic streams?",
        project_id="UNIVERSAL_AI_FACTORY",
        allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
        domains=("technological",),
        out_of_scope=("production_deployment", "authoritative_upkb_writes"),
        constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
        success_criteria=(
            {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
            {"criterion_id": "SC-2", "metric": "negative_control_fd", "threshold": 0.0, "direction": "lte"},
        ),
        budget={"max_wall_seconds": 120.0, "max_experiments": 3, "max_cost_usd": 0.0},
        created_by="W5-PLANNER-1",
        seed=42,
        created_at=FIXED_TS,
    )
    base.update(overrides)
    return ResearchTaskRequest(**base)


class TestW5S1ReadOnlyPlannerSlice(unittest.TestCase):
    """End-to-end verification of W5-S1 acceptance criteria S1-01 through S1-12."""

    def test_s1_01_planner_creates_valid_research_task_with_canonical_digest(self) -> None:
        store = EphemeralW5S1Store()
        try:
            planner = ResearchPlanner(store=store)
            planned = planner.plan_task(_valid_request(research_id="RES-S1-001"))
            self.assertEqual(planned.state, "PLANNED")
            self.assertFalse(planned.replayed)
            self.assertEqual(planned.task["contract"], "factory.w5.research-task")
            self.assertEqual(planned.task["contract_version"], 1)
            self.assertEqual(planned.task["project_id"], "UNIVERSAL_AI_FACTORY")
            self.assertEqual(planned.task["research_id"], "RES-S1-001")
            self.assertEqual(validate_w5_contract(planned.task), [])
            self.assertEqual(planned.task_digest, canonical_contract_digest(planned.task))
            self.assertEqual(store.count_tasks(), 1)
        finally:
            store.close()

    def test_s1_02_forbidden_project_id_and_empty_scope_fail_closed(self) -> None:
        store = EphemeralW5S1Store()
        try:
            planner = ResearchPlanner(store=store)
            with self.assertRaisesRegex(PermissionError, "access_denied"):
                planner.plan_task(
                    _valid_request(
                        project_id="UNAUTHORIZED_PROJECT",
                        allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    )
                )
            with self.assertRaisesRegex(PermissionError, "access_denied"):
                planner.plan_task(_valid_request(allowed_projects=frozenset()))
            self.assertEqual(store.count_tasks(), 0)

            # HypothesisEngine also enforces project scope isolation
            planned = planner.plan_task(_valid_request())
            engine_other = HypothesisEngine(allowed_projects=frozenset({"OTHER_PROJECT"}), store=store)
            with self.assertRaisesRegex(PermissionError, "access_denied"):
                engine_other.generate_hypotheses(planned.task)
            self.assertEqual(store.count_hypothesis_sets(), 0)
        finally:
            store.close()

    def test_s1_03_budget_and_scope_validated_before_task_creation(self) -> None:
        store = EphemeralW5S1Store()
        try:
            policy = PlannerBudgetPolicy(max_wall_seconds=300.0, max_experiments=5, max_cost_usd=0.0)
            planner = ResearchPlanner(budget_policy=policy, store=store)

            bad_cases = [
                ("wall_exceeds_policy", _valid_request(budget={"max_wall_seconds": 600.0, "max_experiments": 1, "max_cost_usd": 0.0})),
                ("wall_non_positive", _valid_request(budget={"max_wall_seconds": 0.0, "max_experiments": 1, "max_cost_usd": 0.0})),
                ("experiments_exceed_policy", _valid_request(budget={"max_wall_seconds": 60.0, "max_experiments": 10, "max_cost_usd": 0.0})),
                ("cost_exceeds_zero_policy", _valid_request(budget={"max_wall_seconds": 60.0, "max_experiments": 1, "max_cost_usd": 1.0})),
                ("cost_negative", _valid_request(budget={"max_wall_seconds": 60.0, "max_experiments": 1, "max_cost_usd": -0.5})),
                ("empty_domains", _valid_request(domains=())),
                ("unsupported_domain", _valid_request(domains=("nonexistent_layer",))),
                ("empty_constraints", _valid_request(constraints=())),
                ("blank_constraint_entry", _valid_request(constraints=("ok", "   "))),
                ("empty_criteria", _valid_request(success_criteria=())),
                ("short_question", _valid_request(question="why?")),
                (
                    "unknown_budget_key",
                    _valid_request(
                        budget={
                            "max_wall_seconds": 60.0,
                            "max_experiments": 1,
                            "max_cost_usd": 0.0,
                            "unexpected_budget_field": 99,
                        }
                    ),
                ),
            ]
            for label, req in bad_cases:
                with self.subTest(case=label):
                    with self.assertRaises(ValueError):
                        planner.plan_task(req)
            self.assertEqual(store.count_tasks(), 0)
        finally:
            store.close()

    def test_s1_04_05_06_07_hypothesis_engine_competing_hypotheses_null_assumptions_and_falsifiers(self) -> None:
        store = EphemeralW5S1Store()
        try:
            res = run_w5_s1_readonly_slice(_valid_request(), store=store)
            hs = res.hypotheses.hypothesis_set
            self.assertEqual(res.hypotheses.state, "HYPOTHESES_READY")
            self.assertEqual(validate_w5_contract(hs), [])

            # S1-04: At least 2 distinct competing hypotheses
            hyp_ids = [h["hypothesis_id"] for h in hs["hypotheses"]]
            self.assertGreaterEqual(len(hyp_ids), 2)
            self.assertEqual(len(hyp_ids), len(set(hyp_ids)))
            self.assertEqual(len({h["statement"] for h in hs["hypotheses"]}), len(hyp_ids))

            # S1-05: Strict non-fact epistemic status and matching category
            valid_pairs = {
                ("inferred", "hypothesis"),
                ("predicted", "prediction"),
                ("counterfactual", "prediction"),
            }
            for h in hs["hypotheses"]:
                self.assertIn((h["epistemic_status"], h["knowledge_category"]), valid_pairs)
                self.assertNotEqual(h["knowledge_category"], "fact")
                self.assertNotEqual(h["epistemic_status"], "observed")

            # S1-06: At least one explicit null hypothesis without ID collision
            null_ids = [n["null_hypothesis_id"] for n in hs["null_hypotheses"]]
            self.assertGreaterEqual(len(null_ids), 1)
            self.assertEqual(set(null_ids) & set(hyp_ids), set())

            # S1-07: Non-empty assumptions and falsifiers targeting existing hypotheses
            self.assertGreaterEqual(len(hs["assumptions"]), 1)
            self.assertGreaterEqual(len(hs["falsifiers"]), len(hyp_ids))
            for f in hs["falsifiers"]:
                self.assertIn(f["target_hypothesis_id"], set(hyp_ids))
        finally:
            store.close()

    def test_s1_04_duplicate_hypothesis_statements_rejected_fail_closed(self) -> None:
        store = EphemeralW5S1Store()
        try:
            # Two different IDs with identical statement MUST fail closed (with atomic rollback)
            with self.assertRaisesRegex(ValueError, "duplicate_hypothesis_statement"):
                run_w5_s1_readonly_slice(
                    _valid_request(),
                    store=store,
                    custom_hypotheses=(
                        {
                            "hypothesis_id": "HYP-DUP-1",
                            "statement": "Chronological splitting prevents temporal leakage on E0.",
                            "epistemic_status": "inferred",
                            "knowledge_category": "hypothesis",
                        },
                        {
                            "hypothesis_id": "HYP-DUP-2",
                            "statement": "Chronological splitting prevents temporal leakage on E0.",
                            "epistemic_status": "predicted",
                            "knowledge_category": "prediction",
                        },
                    ),
                )
            self.assertEqual(store.count_tasks(), 0)
            self.assertEqual(store.count_hypothesis_sets(), 0)

            # Whitespace/case/punctuation-equivalent statements MUST also fail closed
            with self.assertRaisesRegex(ValueError, "duplicate_hypothesis_statement"):
                run_w5_s1_readonly_slice(
                    _valid_request(),
                    store=store,
                    custom_hypotheses=(
                        {
                            "hypothesis_id": "HYP-NORM-1",
                            "statement": "Chronological splitting prevents temporal leakage.",
                            "epistemic_status": "inferred",
                            "knowledge_category": "hypothesis",
                        },
                        {
                            "hypothesis_id": "HYP-NORM-2",
                            "statement": "   chronological   splitting prevents TEMPORAL leakage   ",
                            "epistemic_status": "predicted",
                            "knowledge_category": "prediction",
                        },
                    ),
                )
            self.assertEqual(store.count_tasks(), 0)
            self.assertEqual(store.count_hypothesis_sets(), 0)

            # Null hypothesis duplicating a competing hypothesis statement MUST fail closed
            with self.assertRaisesRegex(ValueError, "duplicate_hypothesis_statement"):
                run_w5_s1_readonly_slice(
                    _valid_request(),
                    store=store,
                    custom_hypotheses=(
                        {
                            "hypothesis_id": "HYP-COMP-1",
                            "statement": "Chronological holdout improves generalization.",
                            "epistemic_status": "inferred",
                            "knowledge_category": "hypothesis",
                        },
                        {
                            "hypothesis_id": "HYP-COMP-2",
                            "statement": "Baseline regularization explains the F1 gain.",
                            "epistemic_status": "predicted",
                            "knowledge_category": "prediction",
                        },
                    ),
                    custom_null_hypotheses=(
                        {
                            "null_hypothesis_id": "NULL-DUP-1",
                            "statement": "chronological holdout improves generalization",
                        },
                    ),
                )
            self.assertEqual(store.count_tasks(), 0)
            self.assertEqual(store.count_hypothesis_sets(), 0)

            # Duplicate null hypotheses with different IDs MUST fail closed
            with self.assertRaisesRegex(ValueError, "duplicate_null_hypothesis_statement"):
                run_w5_s1_readonly_slice(
                    _valid_request(),
                    store=store,
                    custom_null_hypotheses=(
                        {
                            "null_hypothesis_id": "NULL-A",
                            "statement": "No effect beyond sampling noise.",
                        },
                        {
                            "null_hypothesis_id": "NULL-B",
                            "statement": "no effect beyond sampling noise",
                        },
                    ),
                )
            self.assertEqual(store.count_tasks(), 0)
            self.assertEqual(store.count_hypothesis_sets(), 0)
        finally:
            store.close()

    def test_s1_08_deterministic_replay_with_same_inputs_and_seed(self) -> None:
        req = _valid_request(seed=2026)
        r1 = run_w5_s1_readonly_slice(req)
        r2 = run_w5_s1_readonly_slice(req)
        self.assertEqual(r1.planned.task, r2.planned.task)
        self.assertEqual(r1.planned.task_digest, r2.planned.task_digest)
        self.assertEqual(r1.hypotheses.hypothesis_set, r2.hypotheses.hypothesis_set)
        self.assertEqual(r1.hypotheses.hypothesis_set_digest, r2.hypotheses.hypothesis_set_digest)

        # Default deterministic mode MUST fail closed when created_at=None (prevents wall-clock drift)
        store = EphemeralW5S1Store()
        try:
            with self.assertRaisesRegex(ValueError, "deterministic_timestamp_required"):
                run_w5_s1_readonly_slice(_valid_request(created_at=None), store=store)
            self.assertEqual(store.count_tasks(), 0)
            self.assertEqual(store.count_hypothesis_sets(), 0)
        finally:
            store.close()

        # Different seed produces distinct deterministic IDs/digests
        r3 = run_w5_s1_readonly_slice(_valid_request(seed=2027))
        self.assertNotEqual(r1.planned.task_digest, r3.planned.task_digest)
        self.assertNotEqual(r1.hypotheses.hypothesis_set_digest, r3.hypotheses.hypothesis_set_digest)

    def test_s1_08_09_wall_clock_none_created_at_replays_across_seconds_and_rejects_conflicts(self) -> None:
        timestamps = iter(
            [
                "2026-12-24T09:00:00Z",
                "2026-12-24T09:00:05Z",
                "2026-12-24T09:00:10Z",
                "2026-12-24T09:00:15Z",
                "2026-12-24T09:00:20Z",
            ]
        )

        def ticking_clock() -> str:
            return next(timestamps)

        with tempfile.TemporaryDirectory() as tmp:
            store = EphemeralW5S1Store(db_path=Path(tmp) / "w5_s1_wallclock.sqlite")
            try:
                # 1. Auto-generated idempotency_key with created_at=None repeated across second boundary
                req_auto = _valid_request(created_at=None, idempotency_key=None, seed=77)
                first = run_w5_s1_readonly_slice(
                    req_auto, store=store, allow_wall_clock=True, clock=ticking_clock
                )
                self.assertFalse(first.planned.replayed)
                self.assertFalse(first.hypotheses.replayed)
                self.assertEqual(first.planned.task["created_at"], "2026-12-24T09:00:00Z")
                self.assertEqual(first.planned.task_digest, canonical_contract_digest(first.planned.task))

                # Second call happens 5 seconds later: MUST replay original task & digest, NOT raise conflict
                second = run_w5_s1_readonly_slice(
                    req_auto, store=store, allow_wall_clock=True, clock=ticking_clock
                )
                self.assertTrue(second.planned.replayed)
                self.assertTrue(second.hypotheses.replayed)
                self.assertEqual(second.planned.task, first.planned.task)
                self.assertEqual(second.planned.task_digest, first.planned.task_digest)
                self.assertEqual(second.planned.task_digest, canonical_contract_digest(second.planned.task))
                self.assertEqual(second.hypotheses.hypothesis_set, first.hypotheses.hypothesis_set)
                self.assertEqual(second.hypotheses.hypothesis_set_digest, first.hypotheses.hypothesis_set_digest)
                self.assertEqual(store.count_tasks(), 1)
                self.assertEqual(store.count_hypothesis_sets(), 1)

                # 2. Explicit idempotency_key with created_at=None: replay across seconds works,
                #    but genuinely altered inputs MUST fail closed with idempotency_key_conflict
                explicit_key = "a" * 64
                req_exp = _valid_request(created_at=None, idempotency_key=explicit_key, seed=88)
                exp_first = run_w5_s1_readonly_slice(
                    req_exp, store=store, allow_wall_clock=True, clock=ticking_clock
                )
                self.assertEqual(exp_first.planned.task["created_at"], "2026-12-24T09:00:10Z")
                exp_replay = run_w5_s1_readonly_slice(
                    req_exp, store=store, allow_wall_clock=True, clock=ticking_clock
                )
                self.assertTrue(exp_replay.planned.replayed)
                self.assertEqual(exp_replay.planned.task_digest, exp_first.planned.task_digest)

                altered = _valid_request(
                    created_at=None,
                    idempotency_key=explicit_key,
                    seed=88,
                    question="Altered question reusing the same wall-clock idempotency key?",
                )
                with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
                    run_w5_s1_readonly_slice(
                        altered, store=store, allow_wall_clock=True, clock=ticking_clock
                    )

                # Explicit mismatched created_at reusing the same key MUST also fail closed
                mismatched_ts = _valid_request(
                    created_at="2026-12-24T09:59:59Z",
                    idempotency_key=explicit_key,
                    seed=88,
                )
                with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
                    run_w5_s1_readonly_slice(mismatched_ts, store=store, allow_wall_clock=True)

                self.assertEqual(store.count_tasks(), 2)
                self.assertEqual(store.count_hypothesis_sets(), 2)
            finally:
                store.close()

    def test_s1_09_idempotency_key_deduplicates_replays_and_rejects_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            disp_db = Path(tmp) / "w5_s1_disposable.sqlite"
            store = EphemeralW5S1Store(db_path=disp_db)
            fixed_key = "1" * 64
            req = _valid_request(idempotency_key=fixed_key)

            first = run_w5_s1_readonly_slice(req, store=store)
            self.assertFalse(first.planned.replayed)
            self.assertFalse(first.hypotheses.replayed)
            self.assertEqual(store.count_tasks(), 1)
            self.assertEqual(store.count_hypothesis_sets(), 1)

            # Exact replay returns stored records with zero duplicates
            second = run_w5_s1_readonly_slice(req, store=store)
            self.assertTrue(second.planned.replayed)
            self.assertTrue(second.hypotheses.replayed)
            self.assertEqual(second.planned.task_digest, first.planned.task_digest)
            self.assertEqual(second.hypotheses.hypothesis_set_digest, first.hypotheses.hypothesis_set_digest)
            self.assertEqual(store.count_tasks(), 1)
            self.assertEqual(store.count_hypothesis_sets(), 1)

            # Reusing same idempotency_key with altered payload MUST fail closed
            conflicting = _valid_request(
                idempotency_key=fixed_key,
                question="Completely different research question reusing old key?",
            )
            with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
                run_w5_s1_readonly_slice(conflicting, store=store)
            self.assertEqual(store.count_tasks(), 1)
            self.assertEqual(store.count_hypothesis_sets(), 1)
            store.close()

    def test_s1_10_unknown_fields_and_malformed_contracts_rejected_fail_closed(self) -> None:
        planner = ResearchPlanner()
        planned = planner.plan_task(_valid_request())
        engine = HypothesisEngine()

        # Unknown extra field on ResearchTask fails closed
        bad_task = copy.deepcopy(planned.task)
        bad_task["unexpected_field"] = "forbidden"
        with self.assertRaises(W5ContractValidationError):
            engine.generate_hypotheses(bad_task)

        # Malformed custom HypothesisSet (only 1 hypothesis) fails closed
        with self.assertRaises(W5ContractValidationError):
            engine.generate_hypotheses(
                planned.task,
                custom_hypotheses=(
                    {
                        "hypothesis_id": "HYP-ONLY-1",
                        "statement": "Single non-competing hypothesis should fail.",
                        "epistemic_status": "inferred",
                        "knowledge_category": "hypothesis",
                    },
                ),
            )

        # Hypothesis trying to claim fact/observed fails closed
        with self.assertRaises(W5ContractValidationError):
            engine.generate_hypotheses(
                planned.task,
                custom_hypotheses=(
                    {
                        "hypothesis_id": "HYP-BAD-1",
                        "statement": "Prematurely claiming hypothesis as observed fact.",
                        "epistemic_status": "observed",
                        "knowledge_category": "fact",
                    },
                    {
                        "hypothesis_id": "HYP-BAD-2",
                        "statement": "Alternative competing hypothesis statement.",
                        "epistemic_status": "inferred",
                        "knowledge_category": "hypothesis",
                    },
                ),
            )

        # Dangling falsifier target fails closed
        with self.assertRaises(W5ContractValidationError):
            engine.generate_hypotheses(
                planned.task,
                custom_falsifiers=(
                    {
                        "falsifier_id": "FALS-BAD",
                        "target_hypothesis_id": "HYP-DOES-NOT-EXIST",
                        "condition": "Dangling reference should fail closed.",
                    },
                ),
            )

        # Passing a valid non-ResearchTask contract (e.g. HypothesisSet) into HypothesisEngine fails closed
        valid_hs = engine.generate_hypotheses(planned.task)
        with self.assertRaises(W5ContractValidationError):
            engine.generate_hypotheses(valid_hs.hypothesis_set)

        # Version > 1 without supersedes_hypothesis_set_id fails closed; v1 with supersedes fails closed
        with self.assertRaises(ValueError):
            engine.generate_hypotheses(planned.task, version=2)
        with self.assertRaises(ValueError):
            engine.generate_hypotheses(
                planned.task,
                version=1,
                supersedes_hypothesis_set_id=valid_hs.hypothesis_set["hypothesis_set_id"],
            )
        v2 = engine.generate_hypotheses(
            planned.task,
            version=2,
            supersedes_hypothesis_set_id=valid_hs.hypothesis_set["hypothesis_set_id"],
        )
        self.assertEqual(v2.hypothesis_set["version"], 2)
        self.assertEqual(
            v2.hypothesis_set["supersedes_hypothesis_set_id"],
            valid_hs.hypothesis_set["hypothesis_set_id"],
        )

    def test_s1_11_failure_leaves_zero_partial_records_in_ephemeral_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            disp_db = Path(tmp) / "w5_s1_atomic.sqlite"
            store = EphemeralW5S1Store(db_path=disp_db)
            try:
                # Planning succeeds, but HypothesisEngine fails validation -> atomic rollback leaves 0 tasks and 0 sets!
                with self.assertRaises(W5ContractValidationError):
                    run_w5_s1_readonly_slice(
                        _valid_request(),
                        store=store,
                        custom_null_hypotheses=(),  # Invalid: missing null hypothesis
                    )
                self.assertEqual(store.count_tasks(), 0)
                self.assertEqual(store.count_hypothesis_sets(), 0)
            finally:
                store.close()

    def test_s1_12_zero_authoritative_upkb_writes_and_v1_default_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth_upkb_db = root / "upkb_authoritative.sqlite"
            world_db = root / "world_authoritative.sqlite"

            # 1. Create a real authoritative UPKB SQL Core DB (migrations 0001-0006)
            migrate = _load_authoritative_migrator()
            migrate(auth_upkb_db, ROOT / "UPKB" / "SQL" / "migrations")
            before_sha = hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest()

            # 2. EphemeralW5S1Store MUST refuse to open an authoritative UPKB DB or WorldKnowledgeStore DB
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_write_forbidden"):
                EphemeralW5S1Store(db_path=auth_upkb_db)

            world_store = WorldKnowledgeStore(db_path=world_db)
            world_store.close()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_write_forbidden"):
                EphemeralW5S1Store(db_path=world_db)

            # Even a future/unknown foreign SQLite table is refused read-only without touching the file
            import sqlite3
            foreign_db = root / "foreign_future.sqlite"
            fconn = sqlite3.connect(foreign_db)
            fconn.execute("CREATE TABLE future_upkb_0007_table (id INTEGER PRIMARY KEY)")
            fconn.commit()
            fconn.close()
            foreign_before = hashlib.sha256(foreign_db.read_bytes()).hexdigest()
            with self.assertRaisesRegex(PermissionError, "ephemeral_store_isolation_violation"):
                EphemeralW5S1Store(db_path=foreign_db)
            self.assertEqual(hashlib.sha256(foreign_db.read_bytes()).hexdigest(), foreign_before)

            # 3. Running W5-S1 on a separate disposable store leaves authoritative UPKB bit-for-bit identical
            disp_store = EphemeralW5S1Store(db_path=root / "disposable_s1.sqlite")
            try:
                res = run_w5_s1_readonly_slice(_valid_request(), store=disp_store)
                self.assertEqual(res.planned.state, "PLANNED")
                self.assertEqual(res.hypotheses.state, "HYPOTHESES_READY")
            finally:
                disp_store.close()

            after_sha = hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest()
            self.assertEqual(after_sha, before_sha)

            # 4. PipelineConfig.evidence_mode default remains "v1"
            cfg = PipelineConfig(
                query="verify default mode",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=root / "out",
            )
            self.assertEqual(cfg.evidence_mode, "v1")


if __name__ == "__main__":
    unittest.main()
