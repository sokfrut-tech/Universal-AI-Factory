"""Acceptance & adversarial test suite for W5-S2-B ExperimentScheduler & Atomic S2 Design Slice.

Directly verifies every W5-S2-B requirement and negative scenario:
- ToolAllowlistRegistry deep recursive immutability (`parameter_schema`, nested dicts/lists,
  `limits`, `__setattr__`/`__delattr__`, unknown entry fields, duplicate tool_id, bad 40-hex
  `code_revision`, uppercase hex normalization, `registry_digest` sensitivity, `protocol_digest`
  sensitivity, post-init registry tamper detection via `verify_integrity()`).
- Input contracts (`S2-01`): unknown version, extra field on closed schema, wrong contract type,
  mismatched `project_id`, `research_task_id`, `hypothesis_id`.
- Budgets (`S2-11`): exceeds `ResearchTask.budget`, exceeds `tool.limits`, `NaN`, `Infinity`,
  negative values, `bool`, exact Decimal comparison (no implicit float rounding bypass).
- Protocol & scientific controls (`S2-09`, `S2-10`, `S2-12`): missing/empty controls, missing
  `primary=True` metric, ambiguous multiple `primary=True` metrics, invalid 64-hex
  `dataset_fingerprint`, invalid `seed` (`bool`, string, negative, out-of-range), missing/invalid
  `stop_conditions`, shell commands, Python execution, URL callbacks, percent-encoded smuggling,
  executable file paths in both `protocol.steps` and `tool_parameters`, unknown/inactive tools.
- Idempotency & conflict handling (`S2-13`, `S2-14`) & reproducibility (`S2-18`).
- True SQLite atomicity (`S2-15`) across `EvidenceRouter` -> `ExperimentScheduler`:
  1) EvidenceRouter failure: Scheduler is NEVER called, store untouched.
  2) ExperimentScheduler failure after EvidenceBundle write: full rollback -> 0 bundles, 0 specs.
  3) Post-schedule failure before commit: full rollback -> 0 bundles, 0 specs.
  4) Rollback with pre-existing committed records in store: pre-existing records remain intact!
  5) Successful transaction: both records visible only upon commit.
- Read-only authoritative UPKB boundary (`S2-16`) & no state-machine commit (`S2-17`).
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
from pathlib import Path
import sqlite3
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
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    MAX_SEED,
    TOOL_ALLOWLIST_VERSION,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    OriginIdentity,
    PipelineConfig,
    ResearchTaskRequest,
    SourceCandidate,
    ToolAllowlistEntry,
    ToolAllowlistRegistry,
    ToolLimits,
    count_experiment_specs,
    run_w5_s1_readonly_slice,
    run_w5_s2_design_slice,
)

FIXED_TASK_TS = "2026-12-24T10:00:00Z"
FIXED_OBS_TS = "2026-12-24T10:10:00Z"
FIXED_ASSEMBLED_TS = "2026-12-24T10:20:00Z"
DATASET_FP = hashlib.sha256(b"chronological-e0-dataset-v1").hexdigest()
VALID_REV_40 = "1643739730a8ada0229970af8d3bb1964668dcb1"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_authoritative_migrator():
    migrate_path = ROOT / "UPKB" / "SQL" / "migrate.py"
    spec = importlib.util.spec_from_file_location("upkb_sql_migrate_s2b", migrate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load authoritative migrator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


def _make_s1_and_s2a_fixtures(project_id: str = "UNIVERSAL_AI_FACTORY", seed: int = 42):
    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question="Does chronological holdout prevent leakage on E0 streams?",
            project_id=project_id,
            allowed_projects=frozenset({project_id}),
            domains=("technological",),
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=(
                {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
            ),
            budget={"max_wall_seconds": 180.0, "max_experiments": 3, "max_cost_usd": 0.0},
            created_by="W5-PLANNER-S2B-TEST",
            seed=seed,
            created_at=FIXED_TASK_TS,
        )
    )
    task = s1.planned.task
    hset = s1.hypotheses.hypothesis_set
    target_hyp = hset["hypotheses"][0]["hypothesis_id"]
    ev_req = EvidenceRouteRequest(
        research_task=task,
        hypothesis_set=hset,
        target_hypothesis_id=target_hyp,
        sources=(
            SourceCandidate(
                source_id="SRC-PAPER-S2B",
                project_id=project_id,
                source_type="paper",
                canonical_uri="https://doi.org/10.1234/factory.2026.s2b",
                observed_at=FIXED_OBS_TS,
                content_sha256=_sha(b"s2b paper bytes"),
                license_id="CC-BY-4.0",
                origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s2b"),
            ),
        ),
        evidence_items=(
            EvidenceItemCandidate(
                evidence_id="EV-S2B-1",
                source_id="SRC-PAPER-S2B",
                evidence_role="supports",
                excerpt="Chronological split eliminates temporal lookahead.",
                locator="section:3.1",
                artifact_sha256=_sha(b"s2b excerpt bytes"),
                hypothesis_id=target_hyp,
            ),
        ),
        seed=seed,
        assembled_at=FIXED_ASSEMBLED_TS,
    )
    routed = EvidenceRouter().route_evidence(ev_req)
    return task, hset, routed.bundle, target_hyp, ev_req


def _valid_schedule_kwargs(task, hset, bundle, target_hyp, **overrides):
    base = dict(
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        target_hypothesis_id=target_hyp,
        protocol_id="PROTO-CHRONO-01",
        design_type="interventional",
        steps=(
            "Partition dataset strictly by observation timestamp into train and holdout sets.",
            "Evaluate baseline and intervention models on identical held-out records.",
            "Compare primary holdout F1 against shuffled-label negative control.",
        ),
        controls=(
            {
                "control_id": "CTRL-NEG-1",
                "control_kind": "negative_control",
                "description": "Shuffled-label negative control verifying zero false discovery.",
            },
            {
                "control_id": "CTRL-BASE-1",
                "control_kind": "baseline_control",
                "description": "Unmodified uniform baseline evaluated on identical holdout split.",
            },
        ),
        metrics=(
            {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
            {"metric_id": "MET-BRIER", "name": "brier_score", "unit": "score", "primary": False},
        ),
        dataset_fingerprint=DATASET_FP,
        budget={"max_wall_seconds": 120.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
        stop_conditions=(
            "Stop if wall clock exceeds 120 seconds.",
            "Stop if negative control false discovery rate exceeds zero.",
        ),
        seed=2026,
        allowlisted_tool_id="scientific_center.chronological_holdout_eval",
        tool_parameters={"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"},
    )
    base.update(overrides)
    return base


class TestW5S2BExperimentScheduler(unittest.TestCase):
    """Comprehensive W5-S2-B acceptance, security, and atomicity test suite."""

    def test_s2_12_tool_allowlist_registry_recursive_immutability_and_digest_sensitivity(self) -> None:
        # 1. Nested dicts & lists inside parameter_schema and limits MUST be recursively deep-frozen
        nested_enum = ["chronological", "stratified"]
        nested_props = {
            "mode": {"type": "string", "enum": nested_enum},
            "nested": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"alpha": {"type": "number", "minimum": 0.0}},
            },
        }
        schema_input = {
            "type": "object",
            "additionalProperties": False,
            "properties": nested_props,
        }
        limits_input = {"max_wall_seconds": 90.0, "max_memory_mb": 256, "max_cost_usd": 0.0}
        caps_input = ["profile_only"]

        entry = ToolAllowlistEntry(
            tool_id="scientific_center.custom_profiler",
            version="1.2.3",
            code_revision=VALID_REV_40.upper(),  # uppercase must normalize to lowercase
            status="ACTIVE",
            capabilities=caps_input,  # type: ignore[arg-type]
            parameter_schema=schema_input,
            limits=limits_input,
            deterministic=True,
        )
        registry = ToolAllowlistRegistry(entries=(entry,))
        digest_before = registry.registry_digest
        self.assertEqual(entry.code_revision, VALID_REV_40.lower())

        # Mutate ALL caller input structures (top-level and deeply nested) AFTER registration
        nested_enum.append("injected_mode")
        nested_props["mode"]["enum"] = ["hacked"]
        nested_props["nested"]["properties"]["alpha"]["minimum"] = -999.0
        schema_input["additionalProperties"] = True
        limits_input["max_wall_seconds"] = 99999.0
        caps_input.append("shell_exec")

        # Registered entry & digest MUST remain completely unchanged!
        self.assertEqual(entry.capabilities, ("profile_only",))
        self.assertEqual(entry.limits.max_wall_seconds, 90.0)
        self.assertFalse(entry.parameter_schema["additionalProperties"])
        self.assertEqual(entry.parameter_schema["properties"]["mode"]["enum"], ("chronological", "stratified"))
        self.assertEqual(
            entry.parameter_schema["properties"]["nested"]["properties"]["alpha"]["minimum"],
            0.0,
        )
        self.assertEqual(registry.registry_digest, digest_before)

        # Direct mutation attempts on Registry, Entry, Limits, and nested MappingProxyType MUST fail
        with self.assertRaises(TypeError):
            registry.entries["injected"] = entry  # type: ignore[index]
        with self.assertRaises(TypeError):
            entry.parameter_schema["properties"]["mode"]["enum"] = ("x",)  # type: ignore[index]
        with self.assertRaises(AttributeError):
            registry.registry_digest = "0" * 64  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            del registry.registry_digest  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            entry.status = "INACTIVE"  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            entry.limits.max_wall_seconds = 1.0  # type: ignore[misc]

        # Unknown field in tool descriptor fails closed
        with self.assertRaises(ValueError):
            ToolAllowlistEntry.from_mapping(
                {
                    "tool_id": "scientific_center.bad_extra",
                    "version": "1.0.0",
                    "code_revision": VALID_REV_40,
                    "status": "ACTIVE",
                    "capabilities": ("cap",),
                    "parameter_schema": {"type": "object", "additionalProperties": False},
                    "limits": {"max_wall_seconds": 30.0, "max_memory_mb": 64, "max_cost_usd": 0.0},
                    "deterministic": True,
                    "unexpected_field": "forbidden",
                }
            )

        # Duplicate tool_id fails closed
        with self.assertRaises(ValueError):
            ToolAllowlistRegistry(
                entries=(
                    entry,
                    ToolAllowlistEntry(
                        tool_id="scientific_center.custom_profiler",
                        version="2.0.0",
                        code_revision=VALID_REV_40,
                        status="ACTIVE",
                        capabilities=("profile_only",),
                        parameter_schema={"type": "object", "additionalProperties": False},
                        limits=ToolLimits(max_wall_seconds=90.0, max_memory_mb=256, max_cost_usd=0.0),
                        deterministic=True,
                    ),
                )
            )

        # Nested open object schema (additionalProperties: True or omitted) MUST fail closed at registration!
        open_nested_schemas = [
            (
                "nested_additional_true",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "nested": {
                            "type": "object",
                            "additionalProperties": True,
                            "properties": {"x": {"type": "integer"}},
                        }
                    },
                },
            ),
            (
                "nested_additional_omitted",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "nested": {
                            "type": "object",
                            "properties": {"x": {"type": "integer"}},
                        }
                    },
                },
            ),
            (
                "nested_array_item_object_open",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "items_list": {
                            "type": "array",
                            "items": {"type": "object", "properties": {"k": {"type": "string"}}},
                        }
                    },
                },
            ),
            (
                "nested_defs_object_open",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "$defs": {"sub": {"type": "object", "additionalProperties": True}},
                },
            ),
        ]
        for label, bad_schema in open_nested_schemas:
            with self.subTest(open_schema=label):
                with self.assertRaises(ValueError):
                    ToolAllowlistEntry(
                        tool_id="scientific_center.open_nested",
                        version="1.0.0",
                        code_revision=VALID_REV_40,
                        status="ACTIVE",
                        capabilities=("cap",),
                        parameter_schema=bad_schema,
                        limits=ToolLimits(max_wall_seconds=30.0, max_memory_mb=64, max_cost_usd=0.0),
                        deterministic=True,
                    )

        # Bad code_revision (not 40 hex chars) fails closed
        for bad_rev in ("short", "z" * 40, VALID_REV_40 + "0", "main"):
            with self.subTest(bad_rev=bad_rev):
                with self.assertRaises(ValueError):
                    ToolAllowlistEntry(
                        tool_id="scientific_center.bad_rev",
                        version="1.0.0",
                        code_revision=bad_rev,
                        status="ACTIVE",
                        capabilities=("cap",),
                        parameter_schema={"type": "object", "additionalProperties": False},
                        limits=ToolLimits(max_wall_seconds=30.0, max_memory_mb=64, max_cost_usd=0.0),
                        deterministic=True,
                    )

        # Changing limits or parameter_schema changes BOTH registry_digest AND ExperimentSpec protocol_digest!
        reg_a = ToolAllowlistRegistry(
            entries=(
                ToolAllowlistEntry(
                    tool_id="scientific_center.chronological_holdout_eval",
                    version="1.0.0",
                    code_revision=VALID_REV_40,
                    status="ACTIVE",
                    capabilities=("eval",),
                    parameter_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["holdout_fraction"],
                        "properties": {
                            "holdout_fraction": {"type": "number", "minimum": 0.05, "maximum": 0.5},
                            "negative_control_mode": {"type": "string", "enum": ["shuffled_labels"]},
                        },
                    },
                    limits=ToolLimits(max_wall_seconds=300.0, max_memory_mb=512, max_cost_usd=0.0),
                    deterministic=True,
                ),
            )
        )
        reg_b = ToolAllowlistRegistry(
            entries=(
                ToolAllowlistEntry(
                    tool_id="scientific_center.chronological_holdout_eval",
                    version="1.0.0",
                    code_revision=VALID_REV_40,
                    status="ACTIVE",
                    capabilities=("eval",),
                    parameter_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["holdout_fraction"],
                        "properties": {
                            "holdout_fraction": {"type": "number", "minimum": 0.05, "maximum": 0.5},
                            "negative_control_mode": {"type": "string", "enum": ["shuffled_labels"]},
                        },
                    },
                    limits=ToolLimits(max_wall_seconds=250.0, max_memory_mb=512, max_cost_usd=0.0),  # changed limit
                    deterministic=True,
                ),
            )
        )
        self.assertNotEqual(reg_a.registry_digest, reg_b.registry_digest)

        task, hset, bundle, target_hyp, _ = _make_s1_and_s2a_fixtures()
        req = ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp))
        res_a = ExperimentScheduler(store=EphemeralW5S2Store(), tool_registry=reg_a).schedule_experiment(req)
        res_b = ExperimentScheduler(store=EphemeralW5S2Store(), tool_registry=reg_b).schedule_experiment(req)
        self.assertNotEqual(res_a.protocol_digest, res_b.protocol_digest)
        self.assertNotEqual(res_a.spec_digest, res_b.spec_digest)

        # Tampering with registry post-digest calculation MUST fail closed inside Scheduler!
        tampered_reg = ToolAllowlistRegistry(entries=(reg_a.entries["scientific_center.chronological_holdout_eval"],))
        object.__setattr__(tampered_reg, "_registry_digest", "f" * 64)
        with self.assertRaisesRegex(RuntimeError, "registry_integrity_mismatch"):
            ExperimentScheduler(store=EphemeralW5S2Store(), tool_registry=tampered_reg).schedule_experiment(req)

    def test_s2_01_02_contracts_versions_extra_fields_and_identifier_bindings(self) -> None:
        task, hset, bundle, target_hyp, _ = _make_s1_and_s2a_fixtures()
        scheduler = ExperimentScheduler(
            store=EphemeralW5S2Store(),
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
        )

        # Valid happy path
        valid_res = scheduler.schedule_experiment(
            ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp))
        )
        self.assertEqual(validate_w5_contract(valid_res.spec), [])
        self.assertEqual(valid_res.spec_digest, canonical_contract_digest(valid_res.spec))
        self.assertEqual(valid_res.proposed_state, "EXPERIMENT_APPROVED")
        self.assertFalse(valid_res.state_committed)
        self.assertEqual(TOOL_ALLOWLIST_VERSION, "tool-allowlist:v1")

        # Unknown contract version on any of the three contracts fails closed
        for label, key in (("task_v2", "research_task"), ("hset_v2", "hypothesis_set"), ("bundle_v2", "evidence_bundle")):
            with self.subTest(case=label):
                kwargs = _valid_schedule_kwargs(task, hset, bundle, target_hyp)
                bad_doc = copy.deepcopy(kwargs[key])
                bad_doc["contract_version"] = 2
                kwargs[key] = bad_doc
                with self.assertRaises(W5ContractValidationError):
                    scheduler.schedule_experiment(ExperimentScheduleRequest(**kwargs))

        # Extra field on any closed schema fails closed
        for label, key in (("task_extra", "research_task"), ("hset_extra", "hypothesis_set"), ("bundle_extra", "evidence_bundle")):
            with self.subTest(case=label):
                kwargs = _valid_schedule_kwargs(task, hset, bundle, target_hyp)
                bad_doc = copy.deepcopy(kwargs[key])
                bad_doc["unexpected_extra"] = 123
                kwargs[key] = bad_doc
                with self.assertRaises(W5ContractValidationError):
                    scheduler.schedule_experiment(ExperimentScheduleRequest(**kwargs))

        # Mismatched task_id, project_id, or hypothesis_id fails closed
        other_task, other_hset, other_bundle, other_hyp, _ = _make_s1_and_s2a_fixtures(seed=99)
        with self.assertRaisesRegex(ValueError, "contract_binding_mismatch"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(**_valid_schedule_kwargs(other_task, hset, bundle, target_hyp))
            )
        with self.assertRaisesRegex(ValueError, "contract_binding_mismatch"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, other_bundle, target_hyp))
            )
        with self.assertRaisesRegex(ValueError, "unknown_target_hypothesis"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, "HYP-MISSING"))
            )

        # Cross-project mismatch fails closed
        foreign_task, foreign_hset, foreign_bundle, foreign_hyp, _ = _make_s1_and_s2a_fixtures(project_id="FOREIGN_PROJ")
        with self.assertRaisesRegex(PermissionError, "access_denied"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(foreign_task, foreign_hset, foreign_bundle, foreign_hyp)
                )
            )
        with self.assertRaisesRegex(PermissionError, "access_denied"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, foreign_bundle, target_hyp))
            )

    def test_s2_11_budget_bounds_and_invalid_numeric_values_fail_closed(self) -> None:
        task, hset, bundle, target_hyp, _ = _make_s1_and_s2a_fixtures()
        scheduler = ExperimentScheduler(store=EphemeralW5S2Store())

        bad_budgets = [
            ("exceeds_task_wall", {"max_wall_seconds": 180.0001, "max_memory_mb": 256, "max_cost_usd": 0.0}),
            ("exceeds_task_cost", {"max_wall_seconds": 60.0, "max_memory_mb": 256, "max_cost_usd": 0.01}),
            ("exceeds_tool_memory", {"max_wall_seconds": 60.0, "max_memory_mb": 1024, "max_cost_usd": 0.0}),
            ("nan_wall", {"max_wall_seconds": float("nan"), "max_memory_mb": 256, "max_cost_usd": 0.0}),
            ("inf_wall", {"max_wall_seconds": float("inf"), "max_memory_mb": 256, "max_cost_usd": 0.0}),
            ("neg_wall", {"max_wall_seconds": -10.0, "max_memory_mb": 256, "max_cost_usd": 0.0}),
            ("zero_wall", {"max_wall_seconds": 0.0, "max_memory_mb": 256, "max_cost_usd": 0.0}),
            ("neg_cost", {"max_wall_seconds": 60.0, "max_memory_mb": 256, "max_cost_usd": -0.01}),
            ("nan_cost", {"max_wall_seconds": 60.0, "max_memory_mb": 256, "max_cost_usd": float("nan")}),
            ("bool_memory", {"max_wall_seconds": 60.0, "max_memory_mb": True, "max_cost_usd": 0.0}),
            ("low_memory", {"max_wall_seconds": 60.0, "max_memory_mb": 8, "max_cost_usd": 0.0}),
            ("unknown_budget_key", {"max_wall_seconds": 60.0, "max_memory_mb": 256, "max_cost_usd": 0.0, "gpu": 1}),
        ]
        for label, bad_budget in bad_budgets:
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(task, hset, bundle, target_hyp, budget=bad_budget)
                        )
                    )

        # Also test budget exceeding tool.limits.max_wall_seconds even when <= ResearchTask.budget (120 vs 180)
        with self.assertRaisesRegex(ValueError, "budget_exceeded"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(
                        task,
                        hset,
                        bundle,
                        target_hyp,
                        allowlisted_tool_id="scientific_center.dataset_profiler",
                        tool_parameters={"split_strategy": "chronological"},
                        budget={"max_wall_seconds": 150.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
                    )
                )
            )

    def test_s2_09_10_12_controls_metrics_fingerprint_seed_stops_and_security_policy(self) -> None:
        task, hset, bundle, target_hyp, _ = _make_s1_and_s2a_fixtures()
        scheduler = ExperimentScheduler(store=EphemeralW5S2Store())

        # S2-09: Empty controls fail closed
        with self.assertRaises(ValueError):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp, controls=()))
            )

        # S2-10: Missing primary=True metric fails closed; ambiguous multiple primary=True fails closed
        with self.assertRaisesRegex(ValueError, "missing_primary_metric"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(
                        task,
                        hset,
                        bundle,
                        target_hyp,
                        metrics=({"metric_id": "M1", "name": "f1", "unit": "ratio", "primary": False},),
                    )
                )
            )
        with self.assertRaisesRegex(ValueError, "ambiguous_primary_metric"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(
                        task,
                        hset,
                        bundle,
                        target_hyp,
                        metrics=(
                            {"metric_id": "M1", "name": "f1", "unit": "ratio", "primary": True},
                            {"metric_id": "M2", "name": "acc", "unit": "ratio", "primary": True},
                        ),
                    )
                )
            )

        # Dataset fingerprint != 64 hex fails closed
        for bad_fp in ("", "abc", "g" * 64, "1" * 63):
            with self.subTest(bad_fp=bad_fp):
                with self.assertRaises(ValueError):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(task, hset, bundle, target_hyp, dataset_fingerprint=bad_fp)
                        )
                    )

        # Seed: bool, str, negative, out-of-range fail closed
        for bad_seed in (True, False, "42", -1, MAX_SEED + 1):
            with self.subTest(bad_seed=bad_seed):
                with self.assertRaises(ValueError):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(task, hset, bundle, target_hyp, seed=bad_seed)
                        )
                    )

        # Missing/blank/duplicate stop conditions fail closed
        for bad_stops in ((), ("   ",), ("Stop if wall clock exceeds 60s.", "stop if wall clock exceeds 60s.")):
            with self.subTest(bad_stops=bad_stops):
                with self.assertRaises(ValueError):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(task, hset, bundle, target_hyp, stop_conditions=bad_stops)
                        )
                    )

        # Unknown, wildcard, or INACTIVE tool fails closed
        for bad_tool in ("unknown.tool", "scientific_center.*", "scientific_center.legacy_deprecated_eval"):
            with self.subTest(bad_tool=bad_tool):
                with self.assertRaisesRegex(PermissionError, "tool_not_allowlisted"):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(task, hset, bundle, target_hyp, allowlisted_tool_id=bad_tool)
                        )
                    )

        # Unsafe protocol.steps (shell, Python exec, URL/callback schemes, protocol-relative, smuggling, exec path) fail closed
        unsafe_steps = [
            "Run evaluation && rm -rf /tmp/data",
            "Execute bash -c 'echo pwn'",
            "Evaluate using python3 -c 'import os; os.system(\"id\")'",
            "Post metrics to https://attacker.example/callback",
            "Trigger callback javascript:alert(1) on completion",
            "Trigger mixed-case JaVaScRiPt:void(0) handler",
            "Invoke vbscript:msgbox(1) macro",
            "Embed data:text/html,payload callback URI",
            "Fetch protocol-relative //example.org/callback/path",
            "Fetch single-letter scheme x://host/path",
            "Invoke opaque single-letter URI x:payload",
            "Invoke custom opaque URI custom+cb:internal.service/hook",
            "Invoke opaque query URI custom:?callback=1",
            "Fetch IPv6 authority //[::1]/callback",
            "Fetch userinfo authority //user@host/path",
            "Fetch IPv6 userinfo authority //user:pass@[::1]:8080/hook",
            "Send telemetry to custom+cb://internal.service/hook",
            "Email results to mailto:exfil@example.org",
            "Invoke /usr/bin/env runner on split",
            "Run C:\\Windows\\System32\\cmd.exe /c dir",
            "Execute script ./run_eval.sh on holdout",
            "Encoded path %2fbin%2fsh payload",
            "Line1\nLine2 multiline injection",
        ]
        for step in unsafe_steps:
            with self.subTest(unsafe_step=step):
                with self.assertRaisesRegex(ValueError, "unsafe_declarative_content"):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(task, hset, bundle, target_hyp, steps=(step,))
                        )
                    )

        # Unsafe tool_parameters (extra unknown key, shell/URI/callback/exec path inside string parameter) fail closed
        with self.assertRaisesRegex(ValueError, "tool_parameter_validation_failed"):
            scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(
                        task,
                        hset,
                        bundle,
                        target_hyp,
                        tool_parameters={"holdout_fraction": 0.25, "extra_unlisted": True},
                    )
                )
            )
        for bad_param_val in (
            "https://evil.example/cb",
            "javascript:alert(1)",
            "//example.org/path",
            "x://host/path",
            "x:payload",
            "custom+cb:internal.service/hook",
            "custom:?callback=1",
            "//[::1]/callback",
            "//user@host/path",
            "//user:pass@[::1]:8080/hook",
            "custom+proto://host/x",
            "data:text/plain,abc",
            "eval(payload)",
            "/bin/sh",
            "runner.exe",
        ):
            with self.subTest(bad_param_val=bad_param_val):
                with self.assertRaisesRegex(ValueError, "unsafe_declarative_content"):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(
                            **_valid_schedule_kwargs(
                                task,
                                hset,
                                bundle,
                                target_hyp,
                                allowlisted_tool_id="scientific_center.ablation_comparator",
                                tool_parameters={"baseline_name": bad_param_val},
                            )
                        )
                    )

    def test_s2_13_14_18_idempotency_conflict_and_reproducibility(self) -> None:
        task, hset, bundle, target_hyp, _ = _make_s1_and_s2a_fixtures()
        with tempfile.TemporaryDirectory() as tmp:
            store = EphemeralW5S2Store(db_path=Path(tmp) / "w5_s2b_idem.sqlite")
            try:
                scheduler = ExperimentScheduler(store=store)
                fixed_key = "c" * 64
                req = ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(task, hset, bundle, target_hyp, idempotency_key=fixed_key)
                )
                first = scheduler.schedule_experiment(req)
                second = scheduler.schedule_experiment(req)
                self.assertFalse(first.replayed)
                self.assertTrue(second.replayed)
                self.assertEqual(first.spec, second.spec)
                self.assertEqual(first.spec_digest, second.spec_digest)
                self.assertEqual(count_experiment_specs(store), 1)

                # Reusing same idempotency_key with different seed fails closed
                altered = ExperimentScheduleRequest(
                    **_valid_schedule_kwargs(task, hset, bundle, target_hyp, seed=9999, idempotency_key=fixed_key)
                )
                with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
                    scheduler.schedule_experiment(altered)
                self.assertEqual(count_experiment_specs(store), 1)
            finally:
                store.close()

    def test_s2_11_research_task_max_experiments_cap_enforced_and_replays_allowed(self) -> None:
        # 0. ExperimentScheduler MUST fail closed without a store (prevents bypassing max_experiments!)
        with self.assertRaisesRegex(ValueError, "store_required"):
            ExperimentScheduler(store=None)  # type: ignore[arg-type]

        # 0b. Legacy disposable SQLite DB missing research_task_id column MUST fail closed clearly
        with tempfile.TemporaryDirectory() as legacy_tmp:
            legacy_db = Path(legacy_tmp) / "legacy_s2.sqlite"
            lconn = sqlite3.connect(legacy_db)
            lconn.execute(
                """
                CREATE TABLE w5_s2_experiment_specs (
                    idempotency_key TEXT PRIMARY KEY,
                    experiment_id TEXT NOT NULL UNIQUE,
                    project_id TEXT NOT NULL,
                    hypothesis_id TEXT NOT NULL,
                    spec_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            lconn.commit()
            lconn.close()
            legacy_store = EphemeralW5S2Store(db_path=legacy_db)
            try:
                with self.assertRaisesRegex(RuntimeError, "incompatible_ephemeral_schema"):
                    ExperimentScheduler(store=legacy_store)
            finally:
                legacy_store.close()

        # Build a ResearchTask with max_experiments=2
        s1 = run_w5_s1_readonly_slice(
            ResearchTaskRequest(
                question="Does chronological holdout respect max_experiments cap?",
                project_id="UNIVERSAL_AI_FACTORY",
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                domains=("technological",),
                out_of_scope=("production_writes",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                success_criteria=(
                    {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
                ),
                budget={"max_wall_seconds": 180.0, "max_experiments": 2, "max_cost_usd": 0.0},
                created_by="W5-PLANNER-CAP-TEST",
                seed=55,
                created_at=FIXED_TASK_TS,
            )
        )
        task, hset = s1.planned.task, s1.hypotheses.hypothesis_set
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        ev_req = EvidenceRouteRequest(
            research_task=task,
            hypothesis_set=hset,
            target_hypothesis_id=target_hyp,
            sources=(
                SourceCandidate(
                    source_id="SRC-CAP-1",
                    project_id="UNIVERSAL_AI_FACTORY",
                    source_type="paper",
                    canonical_uri="https://doi.org/10.1234/factory.2026.cap",
                    observed_at=FIXED_OBS_TS,
                    content_sha256=_sha(b"cap test paper"),
                    license_id="CC-BY-4.0",
                    origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.cap"),
                ),
            ),
            evidence_items=(
                EvidenceItemCandidate(
                    evidence_id="EV-CAP-1",
                    source_id="SRC-CAP-1",
                    evidence_role="supports",
                    excerpt="Cap test excerpt.",
                    locator="p.1",
                    artifact_sha256=_sha(b"cap excerpt"),
                    hypothesis_id=target_hyp,
                ),
            ),
            seed=55,
            assembled_at=FIXED_ASSEMBLED_TS,
        )
        bundle = EvidenceRouter().route_evidence(ev_req).bundle

        with tempfile.TemporaryDirectory() as tmp:
            store = EphemeralW5S2Store(db_path=Path(tmp) / "w5_s2_cap.sqlite")
            try:
                scheduler = ExperimentScheduler(store=store)
                r1 = scheduler.schedule_experiment(
                    ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp, seed=1))
                )
                # Replay of experiment #1 MUST NOT consume additional quota
                r1_replay = scheduler.schedule_experiment(
                    ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp, seed=1))
                )
                self.assertTrue(r1_replay.replayed)
                self.assertEqual(r1_replay.spec_digest, r1.spec_digest)
                self.assertEqual(count_experiment_specs(store), 1)

                # Experiment #2 reaches max_experiments=2
                scheduler.schedule_experiment(
                    ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp, seed=2))
                )
                self.assertEqual(count_experiment_specs(store), 2)

                # Distinct experiment #3 MUST fail closed with budget_exceeded (max_experiments)
                with self.assertRaisesRegex(ValueError, "max_experiments"):
                    scheduler.schedule_experiment(
                        ExperimentScheduleRequest(**_valid_schedule_kwargs(task, hset, bundle, target_hyp, seed=3))
                    )
                self.assertEqual(count_experiment_specs(store), 2)

                # Calling atomic run_w5_s2_design_slice for experiment #3 rolls back the new EvidenceBundle too!
                base_kwargs = _valid_schedule_kwargs(task, hset, bundle, target_hyp)
                slice_params = {
                    k: base_kwargs[k]
                    for k in (
                        "protocol_id",
                        "design_type",
                        "steps",
                        "controls",
                        "metrics",
                        "dataset_fingerprint",
                        "budget",
                        "stop_conditions",
                        "allowlisted_tool_id",
                        "tool_parameters",
                    )
                }
                with self.assertRaisesRegex(ValueError, "max_experiments"):
                    run_w5_s2_design_slice(
                        store=store,
                        evidence_request=ev_req,
                        experiment_seed=4,
                        **slice_params,
                    )
                self.assertEqual(store.count_evidence_bundles(), 0)
                self.assertEqual(count_experiment_specs(store), 2)
            finally:
                store.close()

    def test_s2_15_atomic_transactions_router_scheduler_rollback_and_preexisting_preservation(self) -> None:
        task, hset, _, target_hyp, ev_req = _make_s1_and_s2a_fixtures(seed=10)
        base_kwargs = _valid_schedule_kwargs(task, hset, {}, target_hyp)
        slice_params = {
            k: base_kwargs[k]
            for k in (
                "protocol_id",
                "design_type",
                "steps",
                "controls",
                "metrics",
                "dataset_fingerprint",
                "budget",
                "stop_conditions",
                "allowlisted_tool_id",
                "tool_parameters",
            )
        }

        # Scenario 0a: Public API MUST NOT accept arbitrary user callbacks (no post_schedule_hook)
        with self.assertRaises(TypeError):
            run_w5_s2_design_slice(  # type: ignore[call-arg]
                store=EphemeralW5S2Store(),
                evidence_request=ev_req,
                post_schedule_hook=lambda _a, _b: None,
                **slice_params,
            )

        # Scenario 0b: Missing shared store MUST fail closed BEFORE calling EvidenceRouter or ExperimentScheduler
        router_called = False

        class SpyRouter(EvidenceRouter):
            def route_evidence(self, request: EvidenceRouteRequest):
                nonlocal router_called
                router_called = True
                return super().route_evidence(request)

        with self.assertRaisesRegex(ValueError, "atomic_store_required"):
            run_w5_s2_design_slice(
                store=None,  # type: ignore[arg-type]
                evidence_request=ev_req,
                evidence_router=SpyRouter(),
                **slice_params,
            )
        self.assertFalse(router_called)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "w5_s2_atomic.sqlite"
            store = EphemeralW5S2Store(db_path=db_path)
            try:
                # Scenario 1: EvidenceRouter fails -> Scheduler is NEVER called, store untouched (0/0)
                scheduler_called = False

                class SpyScheduler(ExperimentScheduler):
                    def schedule_experiment(self, request: ExperimentScheduleRequest):
                        nonlocal scheduler_called
                        scheduler_called = True
                        return super().schedule_experiment(request)

                bad_ev_req = EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-BAD-LIC",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/bad.lic",
                            observed_at=FIXED_OBS_TS,
                            content_sha256=_sha(b"bad lic"),
                            license_id="Proprietary",
                        ),
                    ),
                    evidence_items=ev_req.evidence_items,
                    seed=10,
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
                with self.assertRaisesRegex(PermissionError, "license_policy_rejected"):
                    run_w5_s2_design_slice(
                        store=store,
                        evidence_request=bad_ev_req,
                        experiment_scheduler=SpyScheduler(store=store),
                        **slice_params,
                    )
                self.assertFalse(scheduler_called)
                self.assertEqual(store.count_evidence_bundles(), 0)
                self.assertEqual(count_experiment_specs(store), 0)

                # Scenario 2: EvidenceRouter succeeds & writes EvidenceBundle, THEN ExperimentScheduler fails
                #             -> FULL SQLite ROLLBACK leaving 0 bundles and 0 specs!
                with self.assertRaisesRegex(PermissionError, "tool_not_allowlisted"):
                    run_w5_s2_design_slice(
                        store=store,
                        evidence_request=ev_req,
                        **{**slice_params, "allowlisted_tool_id": "unknown.unregistered.tool"},
                    )
                self.assertEqual(store.count_evidence_bundles(), 0)
                self.assertEqual(count_experiment_specs(store), 0)

                # Scenario 3: Both EvidenceBundle and ExperimentSpec created inside transaction, THEN failure occurs
                #             BEFORE commit (injected purely via test-only store subclass, zero production hooks!)
                #             -> FULL SQLite ROLLBACK leaving 0 bundles and 0 specs!
                class FailingBeforeCommitStore(EphemeralW5S2Store):
                    @contextlib.contextmanager
                    def transaction(self):
                        with super().transaction():
                            yield self
                            raise RuntimeError("simulated_crash_before_commit")

                fail_store = FailingBeforeCommitStore(db_path=db_path)
                with self.assertRaisesRegex(RuntimeError, "simulated_crash_before_commit"):
                    run_w5_s2_design_slice(
                        store=fail_store,
                        evidence_request=ev_req,
                        **slice_params,
                    )
                fail_store.close()
                self.assertEqual(store.count_evidence_bundles(), 0)
                self.assertEqual(count_experiment_specs(store), 0)

                # Scenario 4: Successful transaction commits BOTH records only after completion!
                #             Verify a separate read-only connection sees (0, 0) while uncommitted, then (1, 1) after commit.
                outside_counts: list[tuple[int, int]] = []

                class ObservingBeforeCommitStore(EphemeralW5S2Store):
                    @contextlib.contextmanager
                    def transaction(self):
                        with super().transaction():
                            yield self
                            ro = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
                            try:
                                b_cnt = int(ro.execute("SELECT COUNT(*) FROM w5_s2_evidence_bundles").fetchone()[0])
                                s_cnt = int(ro.execute("SELECT COUNT(*) FROM w5_s2_experiment_specs").fetchone()[0])
                                outside_counts.append((b_cnt, s_cnt))
                            finally:
                                ro.close()

                obs_store = ObservingBeforeCommitStore(db_path=db_path)
                ok = run_w5_s2_design_slice(
                    store=obs_store,
                    evidence_request=ev_req,
                    **slice_params,
                )
                obs_store.close()
                self.assertEqual(outside_counts, [(0, 0)])
                self.assertEqual(store.count_evidence_bundles(), 1)
                self.assertEqual(count_experiment_specs(store), 1)
                self.assertEqual(validate_w5_contract(ok.evidence.bundle), [])
                self.assertEqual(validate_w5_contract(ok.experiment.spec), [])

                # Scenario 5: Rollback with PRE-EXISTING committed records MUST preserve them intact!
                task2, hset2, _, hyp2, ev_req2 = _make_s1_and_s2a_fixtures(seed=20)
                with self.assertRaisesRegex(ValueError, "missing_primary_metric"):
                    run_w5_s2_design_slice(
                        store=store,
                        evidence_request=ev_req2,
                        **{
                            **slice_params,
                            "metrics": ({"metric_id": "M1", "name": "f1", "unit": "ratio", "primary": False},),
                        },
                    )
                self.assertEqual(store.count_evidence_bundles(), 1)
                self.assertEqual(count_experiment_specs(store), 1)
                # Verify pre-existing committed bundle & spec remain readable and intact
                replay_ok = run_w5_s2_design_slice(
                    store=store,
                    evidence_request=ev_req,
                    **slice_params,
                )
                self.assertTrue(replay_ok.evidence.replayed)
                self.assertTrue(replay_ok.experiment.replayed)
                self.assertEqual(replay_ok.evidence.bundle_digest, ok.evidence.bundle_digest)
                self.assertEqual(replay_ok.experiment.spec_digest, ok.experiment.spec_digest)
            finally:
                store.close()

    def test_s2_16_17_readonly_upkb_boundary_v1_default_and_no_state_commit(self) -> None:
        task, hset, _, target_hyp, ev_req = _make_s1_and_s2a_fixtures()
        base_kwargs = _valid_schedule_kwargs(task, hset, {}, target_hyp)
        slice_params = {
            k: base_kwargs[k]
            for k in (
                "protocol_id",
                "design_type",
                "steps",
                "controls",
                "metrics",
                "dataset_fingerprint",
                "budget",
                "stop_conditions",
                "allowlisted_tool_id",
                "tool_parameters",
            )
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth_upkb_db = root / "upkb_authoritative.sqlite"
            migrate = _load_authoritative_migrator()
            migrate(auth_upkb_db, ROOT / "UPKB" / "SQL" / "migrations")
            upkb_before = hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest()

            disp_store = EphemeralW5S2Store(db_path=root / "disposable_s2b.sqlite")
            try:
                res = run_w5_s2_design_slice(evidence_request=ev_req, store=disp_store, **slice_params)
                self.assertEqual(res.evidence.proposed_state, "EVIDENCE_READY")
                self.assertFalse(res.evidence.state_committed)
                self.assertEqual(res.experiment.proposed_state, "EXPERIMENT_APPROVED")
                self.assertFalse(res.experiment.state_committed)
                self.assertNotIn(res.experiment.proposed_state, {"RUNNING", "EXECUTED", "VERIFIED", "PUBLISHED"})
            finally:
                disp_store.close()

            self.assertEqual(hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest(), upkb_before)
            cfg = PipelineConfig(
                query="verify v1 default",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=root / "out",
            )
            self.assertEqual(cfg.evidence_mode, "v1")


if __name__ == "__main__":
    unittest.main()
