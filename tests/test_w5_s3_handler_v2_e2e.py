"""W5-S3-HANDLER-V2-A: Evidence Continuity, Independent Pins & Single-Receipt Live E2E (HV2-01..HV2-16).

Implements all 16 canonical Section 9 conformance nodes (`HV2-01`..`HV2-16`) specified in
`docs/W5_S3_HANDLER_V2_EVIDENCE_CONTINUITY_SPEC_2026-12-30.md`:
- `HV2-01`: Closed `tool_parameters` schema, forbidden verdict/epistemic/causal overrides, mandatory
  B1 `ExperimentSpec` profile, B2 pre-declared `negative_control_mode`, and full authorization parity.
- `HV2-02`: Cross-run determinism and exact golden-value parity on real OS sandbox output.
- `HV2-03`: Chronological split isolation + temporal overlap, exact case-sensitive entity overlap,
  exact duplicate row, and separated repeated observation key tracking.
- `HV2-04`: In-distribution pass + unseen holdout domain, z-score shift, zero-variance train shift,
  raw-unit range margin violation, and out-of-scope `ResearchTask.domains`.
- `HV2-05`: Lexicographical multi-file CSV ingestion + cross-file duplicate detection + fail-closed
  rejection of duplicate headers, mismatched schemas, malformed rows, BOM/invalid UTF-8, empty CSV,
  symlinks/traversal, and file/row caps.
- `HV2-06`: Pure-stdlib `chronological_threshold_prob_v2` (Laplace probabilities, F1/Brier,
  `f1_zero_denom`, single-class train Exit 92) + unbiased rejection-sampling `shuffled_labels`,
  guaranteed non-identity `time_shifted`, `null_baseline`, and all Section 5.3 reference test vectors.
- `HV2-07`: Live Linux `bubblewrap` OS isolation verification on Linux; static guard only on non-Linux.
- `HV2-08`: Live Windows `AppContainer` + Win32 Job Object isolation verification on Windows; static
  guard only on non-Windows.
- `HV2-09`: Independent literal `PINNED_HANDLER_V2_SOURCE_SHA256`, `PINNED_LINUX_WORKER_ENTRYPOINT_SHA256`,
  and `PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256` pre-launch tamper rejection + `ExecutionReceipt v1`
  `code_revision` binding.
- `HV2-10`: Artifact integrity, clean unique output dir, `experiment_metrics_output_sha256` cross-binding,
  missing/partial output failure, and output quota enforcement.
- `HV2-11`: Separate-implementation read-only host post-verifier `verify_handler_v2_evidence_diagnostics()`
  positive verification and single-field tamper detection across metrics, diagnostics, hashes, and pins.
- `HV2-12`: Single-receipt cryptographic lineage continuity and substitution/mutation rejection across
  `S4-A`, `S4-B`, `T10`, `T11`, and `S5-C`.
- `HV2-13`: Fail-closed propagation of real sandbox non-zero exit, leakage `FAIL`, OOD `ABSTAIN`, and
  negative-control failure through `S4 -> S5` with zero staging/UPKB/Promotion writes.
- `HV2-14`: Legacy v1 `scientific_center.chronological_holdout_eval` (`1.0.0`) regression parity
  (honest `ABSTAIN`), untouched frozen `DEFAULT_TOOL_ALLOWLIST_REGISTRY`, untouched
  `PipelineConfig.evidence_mode="v1"`, and `UPKB/tools/validate_upkb.py` PASS.
- `HV2-15`: ZERO SYNTHETIC EXECUTION EVIDENCE — single live real OS sandbox run (Linux `bubblewrap` /
  Windows `AppContainer`) emitting ONE `ExecutionReceipt v1` (`R1`) propagated continuously through:
  `verify_handler_v2_evidence_diagnostics()` -> `IndependentCritic` (ALL 7 `CANONICAL_CRITIC_CHECKS` PASS)
  -> `IndependentVerificationGate` (`VERIFIED_PROPOSAL` + Ed25519 `VerificationAttestation v1`)
  -> `KnowledgeProposalEngine` (`T10` isolated staging; authoritative UPKB byte-unchanged)
  -> `UPKBSQLBridge` (`T11` real `0001-0006` DB: `ASSERT_NEW`, `SUPERSEDE_REVISION`, `COMPENSATE_RETRACT`)
  -> `PromotionEvaluator` + `W5S5PromotionGate` (`SHADOW_ISOLATED -> CANARY_BOUNDED -> PROMOTED_ACTIVE`
  + explicit signed `PromotionRevocation v1` rollback restoring verified `champion_digest`).
- `HV2-16`: 16-node conformance matrix governance and zero-exemption clean-worktree enforcement.
- `TestW5S3HandlerV2Live16NodeMatrix`: Live isolated execution of all 16 unique nodes from Git `HEAD`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import inspect
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scientific_center import (  # noqa: E402
    ALL_16_HV2_CRITERIA,
    CANONICAL_CRITIC_CHECKS,
    CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE,
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    HANDLER_V2_TOOL_ALLOWLIST_ENTRY,
    HANDLER_V2_TOOL_ID,
    HANDLER_V2_VERSION,
    PINNED_HANDLER_V2_CODE_REVISION,
    PINNED_HANDLER_V2_SOURCE_SHA256,
    PINNED_LINUX_WORKER_ENTRYPOINT_SHA256,
    PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256,
    UPKB_DDL_MANIFEST_V0006,
    W5_S3_HANDLER_V2_TOOL_REGISTRY,
    ControlledSandboxSupervisor,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExecutionLedgerStore,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    IndependentCritic,
    IndependentVerificationGate,
    LinuxSandboxBackend,
    OriginIdentity,
    PipelineConfig,
    PlatformResourcePolicy,
    PromotionEvaluator,
    PromotionPolicy,
    ProposalPolicy,
    PublicationPolicy,
    PublicationReceiptVerifier,
    ResearchTaskRequest,
    SourceCandidate,
    UPKBSQLBridge,
    VerificationDecisionVerifier,
    VerificationGatePolicy,
    W5S4ReviewLedgerStore,
    W5S5BridgeExecutorContext,
    W5S5PromotionGate,
    W5S5PromotionLedgerStore,
    W5S5PublicationStagingStore,
    WindowsSandboxBackend,
    build_default_hv2_criterion_specs,
    build_execution_binding_manifest,
    compute_canonical_dataset_manifest,
    execute_w5_s3_handler_v2_conformance_matrix,
    extract_predeclared_negative_control_mode,
    jcs_sha256,
    run_w5_s1_readonly_slice,
    sign_candidate_artifact_provenance,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_post_switch_verification_attestation,
    sign_promotion_authorization,
    sign_promotion_revocation,
    sign_publication_authorization,
    sign_source_actor_provenance,
    validate_handler_v2_experiment_spec,
    verify_candidate_artifact_provenance,
    verify_handler_v2_evidence_diagnostics,
    verify_handler_v2_source_pin,
    verify_promotion_receipt,
    verify_upkb_world_integrity,
)
from scientific_center import w5_handler_v2 as _hv2_mod  # noqa: E402
from scientific_center import w5_linux_sandbox as _lin_mod  # noqa: E402
from scientific_center import w5_windows_sandbox as _win_mod  # noqa: E402
from scientific_center.w5_independent_critic import CriticPolicy  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
    CRITIC_CODE_REV,
    SANDBOX_POL_SHA,
    _make_key_bundle,
    _make_s3_trust_bundle,
    _make_s4_trust_bundle,
    _sha,
)
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    _create_proposal_from_fx,
    _default_candidate,
    _make_engine,
    _make_s5_keys,
    _make_s5_trust_bundle,
)
from test_w5_s5b_publication_bridge import (  # noqa: E402
    G5_PROOF_SHA,
    G6_PROOF_SHA,
    _seed_upkb_project_and_verifier,
)
from test_w5_s5c_promotion_gate import (  # noqa: E402
    CHECKS_DIG,
    SOURCE_REV_40,
    _clean_tempdir,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


# ---------------------------------------------------------------------------
# Shared Helpers (Zero Synthetic Execution Evidence)
# ---------------------------------------------------------------------------


def _snapshot_sqlite_table_counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON;")
        tables = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        return {tbl: int(conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]) for tbl in tables}
    finally:
        conn.close()


def _live_timestamps() -> dict[str, str]:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    fmt = lambda dt: dt.isoformat().replace("+00:00", "Z")
    return {
        "task_ts": fmt(now - timedelta(minutes=15)),
        "obs_ts": fmt(now - timedelta(minutes=12)),
        "asm_ts": fmt(now - timedelta(minutes=10)),
        "tb_iss": fmt(now - timedelta(minutes=8)),
        "tb_exp": fmt(now + timedelta(hours=2)),
        "rev_obs": fmt(now - timedelta(minutes=5)),
        "auth_iss": fmt(now - timedelta(minutes=2)),
        "auth_exp": fmt(now + timedelta(minutes=45)),
    }


def _make_live_trust_stack(keys: dict[str, dict[str, str]], ts: dict[str, str]) -> dict[str, Any]:
    s3_tb = _make_s3_trust_bundle(
        keys,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        revocation_snapshot_observed_at=ts["rev_obs"],
    )
    s4_tb, s4_roots = _make_s4_trust_bundle(
        keys,
        s3_tb,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        revocation_snapshot_observed_at=ts["rev_obs"],
    )
    s5_tb, s5_roots = _make_s5_trust_bundle(
        keys,
        s4_tb,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        rev_obs_at=ts["rev_obs"],
    )
    return {
        "s3_tb": s3_tb,
        "s4_tb": s4_tb,
        "s4_roots": s4_roots,
        "s5_tb": s5_tb,
        "s5_roots": s5_roots,
    }


def _csv_bytes(rows: list[tuple[Any, Any, Any, str, str]], *, header: str = "ts,x,y,entity_id,domain") -> bytes:
    lines = [header]
    for ts_v, x_v, y_v, ent, dom in rows:
        lines.append(f"{ts_v},{x_v},{y_v},{ent},{dom}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _clean_v2_dataset(
    *,
    train_count: int = 24,
    holdout_labels: list[int] | None = None,
    domain: str = "technological",
    holdout_domain: str | None = None,
    rel_path: str = "data/chronological_v2.csv",
) -> dict[str, bytes]:
    """Build a strictly chronological, zero-leakage, in-distribution 5-column CSV."""
    h_dom = holdout_domain if holdout_domain is not None else domain
    ho_ys = holdout_labels if holdout_labels is not None else [1, 0, 1, 0, 1, 0, 1, 0]
    rows: list[tuple[Any, Any, Any, str, str]] = []
    for i in range(1, train_count + 1):
        y = i % 2
        x = round((0.86 + (i % 5) * 0.02) if y == 1 else (0.10 + (i % 5) * 0.02), 4)
        rows.append((i, f"{x:.4f}", y, f"ENT-TR-{i:03d}", domain))
    base_ts = train_count
    for idx, y in enumerate(ho_ys, start=1):
        x = round((0.91 - (idx % 3) * 0.01) if y == 1 else (0.11 + (idx % 3) * 0.01), 4)
        rows.append((base_ts + idx, f"{x:.4f}", y, f"ENT-HO-{idx:03d}", h_dom))
    return {rel_path: _csv_bytes(rows)}


def _default_v2_params(
    *,
    negative_control_mode: str = "shuffled_labels",
    holdout_fraction: float = 0.25,
    min_train_rows: int = 4,
    min_holdout_rows: int = 4,
    ood_max_z_score: float = 3.5,
    ood_range_margin: float = 0.25,
    primary_metric_id: str = "MET-HV2-F1",
    brier_metric_id: str = "MET-HV2-BRIER",
    negative_control_id: str = "CTRL-NEG-HV2",
) -> dict[str, Any]:
    return {
        "holdout_fraction": holdout_fraction,
        "min_train_rows": min_train_rows,
        "min_holdout_rows": min_holdout_rows,
        "negative_control_mode": negative_control_mode,
        "primary_metric_id": primary_metric_id,
        "brier_metric_id": brier_metric_id,
        "negative_control_id": negative_control_id,
        "ood_max_z_score": ood_max_z_score,
        "ood_range_margin": ood_range_margin,
    }


def _stage_and_run_real_v2_sandbox(
    *,
    work_dir: Path,
    keys: dict[str, dict[str, str]],
    trust: dict[str, Any],
    ts: dict[str, str],
    dataset_files: dict[str, bytes],
    execution_id: str = "EXEC-HV2-1",
    nonce_hex: str = "11223344556677889900aabbccddeeff",
    seed: int = 101,
    domains: tuple[str, ...] = ("technological",),
    tool_params: dict[str, Any] | None = None,
    control_description: str | None = None,
    success_threshold: float = 0.55,
    max_output_bytes: int = 10 * 1024 * 1024,
    validate_profile: bool = True,
) -> dict[str, Any]:
    """Execute real W5-S1 -> S2 -> S3 OS sandbox with Handler v2 (zero synthetic receipts)."""
    params = dict(tool_params) if tool_params is not None else _default_v2_params()
    neg_mode = str(params["negative_control_mode"])
    ctrl_desc = (
        control_description
        if control_description is not None
        else f"Pre-declared negative control with negative_control_mode={neg_mode}."
    )

    run_dir = work_dir / f"run_{execution_id}"
    ds_dir = run_dir / "dataset_src"
    for rel, raw in dataset_files.items():
        p = ds_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    ds_manifest_obj, ds_fp = compute_canonical_dataset_manifest(dataset_files)

    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question=f"Does chronological holdout v2 beat negative control ({execution_id})?",
            project_id="UNIVERSAL_AI_FACTORY",
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            domains=domains,
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=(
                {
                    "criterion_id": "SC-HV2-F1",
                    "metric": "holdout_f1",
                    "threshold": float(success_threshold),
                    "direction": "gte",
                },
            ),
            budget={"max_wall_seconds": 60.0, "max_experiments": 2, "max_cost_usd": 0.0},
            created_by="W5-PLANNER-1",
            seed=seed,
            created_at=ts["task_ts"],
        )
    )
    task = s1.planned.task
    hset = s1.hypotheses.hypothesis_set
    target_hyp = hset["hypotheses"][0]["hypothesis_id"]

    s2_store = EphemeralW5S2Store(run_dir / "s2.sqlite3")
    bundle = EvidenceRouter(store=s2_store).route_evidence(
        EvidenceRouteRequest(
            research_task=task,
            hypothesis_set=hset,
            target_hypothesis_id=target_hyp,
            sources=(
                SourceCandidate(
                    source_id=f"SRC-{execution_id}",
                    project_id="UNIVERSAL_AI_FACTORY",
                    source_type="paper",
                    canonical_uri=f"https://doi.org/10.1234/factory.2026.{execution_id.lower()}",
                    observed_at=ts["obs_ts"],
                    content_sha256=_sha(f"source:{execution_id}".encode("utf-8")),
                    license_id="CC-BY-4.0",
                    origin=OriginIdentity(
                        kind="doi",
                        identifier=f"10.1234/factory.2026.{execution_id.lower()}",
                    ),
                ),
            ),
            evidence_items=(
                EvidenceItemCandidate(
                    evidence_id=f"EV-{execution_id}",
                    source_id=f"SRC-{execution_id}",
                    evidence_role="supports",
                    excerpt="Handler v2 chronological holdout beats negative control with zero leakage.",
                    locator="sec:hv2",
                    artifact_sha256=_sha(f"excerpt:{execution_id}".encode("utf-8")),
                    hypothesis_id=target_hyp,
                ),
            ),
            seed=seed,
            assembled_at=ts["asm_ts"],
        )
    ).bundle

    spec = ExperimentScheduler(
        tool_registry=W5_S3_HANDLER_V2_TOOL_REGISTRY,
        store=s2_store,
    ).schedule_experiment(
        ExperimentScheduleRequest(
            research_task=task,
            hypothesis_set=hset,
            evidence_bundle=bundle,
            target_hypothesis_id=target_hyp,
            protocol_id=f"PROTO-{execution_id}",
            design_type="observational",
            steps=("Declarative chronological holdout v2 protocol with real leakage and OOD diagnostics.",),
            controls=(
                {
                    "control_id": str(params["negative_control_id"]),
                    "control_kind": "negative_control",
                    "description": ctrl_desc,
                },
            ),
            metrics=(
                {
                    "metric_id": str(params["primary_metric_id"]),
                    "name": "holdout_f1",
                    "unit": "ratio",
                    "primary": True,
                },
                {
                    "metric_id": str(params["brier_metric_id"]),
                    "name": "brier_score",
                    "unit": "ratio",
                    "primary": False,
                },
            ),
            dataset_fingerprint=ds_fp,
            budget={"max_wall_seconds": 30.0, "max_memory_mb": 384, "max_cost_usd": 0.0},
            stop_conditions=("wall_seconds_exceeded",),
            seed=seed,
            allowlisted_tool_id=HANDLER_V2_TOOL_ID,
            tool_parameters=params,
        )
    ).spec

    if validate_profile:
        validate_handler_v2_experiment_spec(
            research_task=task,
            experiment_spec=spec,
            tool_parameters=params,
        )

    res_policy = PlatformResourcePolicy(
        max_wall_seconds=45.0,
        max_memory_mb=512,
        max_cost_usd=0.0,
        max_cpu_seconds=30.0,
        max_processes=16,
        max_input_bytes=10 * 1024 * 1024,
        max_output_bytes=max_output_bytes,
    )
    manifest = build_execution_binding_manifest(
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        experiment_spec=spec,
        tool_registry=W5_S3_HANDLER_V2_TOOL_REGISTRY,
        tool_parameters=params,
        dataset_manifest_digest=jcs_sha256(ds_manifest_obj),
        attestor_id="W5-ATTESTOR-1",
        attestor_policy_digest=ATTESTOR_POL_SHA,
        sandbox_mode="isolated_tempdir",
        sandbox_policy_digest=SANDBOX_POL_SHA,
        resource_policy_digest=res_policy.digest(),
    )
    auth = sign_execution_authorization(
        authorization_id=f"AUTH-{execution_id}",
        nonce=nonce_hex,
        issued_by="W5-AUTHORIZER-1",
        issued_at=ts["auth_iss"],
        expires_at=ts["auth_exp"],
        audience="factory.w5.sandbox.ci",
        executor_id="W5-EXECUTOR-1",
        manifest=manifest,
        max_wall_seconds=30.0,
        max_memory_mb=384,
        max_cost_usd=0.0,
        authorization_policy_digest=AUTH_POL_SHA,
        key_id=keys["authorizer"]["kid"],
        authorizer_private_key_seed_hex=keys["authorizer"]["priv"],
    )
    supervisor = ControlledSandboxSupervisor(
        ledger=ExecutionLedgerStore(run_dir / "s3_ledger.sqlite3"),
        trust_bundle=trust["s3_tb"],
        tool_registry=W5_S3_HANDLER_V2_TOOL_REGISTRY,
        platform_policy=res_policy,
        audience="factory.w5.sandbox.ci",
        executor_id="W5-EXECUTOR-1",
        attestor_id="W5-ATTESTOR-1",
        attestor_key_id=keys["attestor"]["kid"],
        attestor_private_key_seed_hex=keys["attestor"]["priv"],
        provenance_issuer_id="W5-PROV-ISSUER-1",
        provenance_issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
    )
    s3_res = supervisor.execute_authorized_experiment(
        execution_id=execution_id,
        authorization=auth,
        manifest=manifest,
        experiment_spec=spec,
        dataset_source_dir=ds_dir,
        author_id=hset["author_id"],
        expected_sandbox_policy_digest=SANDBOX_POL_SHA,
        expected_attestor_policy_digest=ATTESTOR_POL_SHA,
        expected_authorization_policy_digest=AUTH_POL_SHA,
    )
    src_prov = sign_source_actor_provenance(
        evidence_bundle=bundle,
        entries=[
            {
                "source_id": src["source_id"],
                "content_sha256": src["content_sha256"],
                "source_actor_id": "W5-HV2-SRC-ACTOR-1",
                "actor_role": "source_author",
            }
            for src in bundle["sources"]
        ],
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        issued_at=ts["asm_ts"],
    )
    rec_prov = sign_execution_recording_provenance(
        execution_receipt=s3_res.execution_receipt,
        raw_provenance_receipt=s3_res.raw_provenance_receipt,
        recording_actor_id="W5-HV2-RECORDER-1",
        recorded_at=s3_res.execution_receipt["finished_at"],
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
    )
    return {
        "research_task": task,
        "hypothesis_set": hset,
        "evidence_bundle": bundle,
        "experiment_spec": spec,
        "tool_parameters": params,
        "res_policy": res_policy,
        "manifest": manifest,
        "authorization": auth,
        "s3_res": s3_res,
        "execution_receipt": s3_res.execution_receipt,
        "raw_provenance_receipt": s3_res.raw_provenance_receipt,
        "telemetry_envelope": s3_res.telemetry_envelope,
        "source_actor_provenance": src_prov,
        "recording_provenance": rec_prov,
        "input_artifacts": dataset_files,
        "output_artifacts": s3_res.sandbox_result.output_artifacts,
        "dataset_fingerprint": ds_fp,
        "run_dir": run_dir,
    }


def _run_s4_review_and_gate(
    *,
    run: dict[str, Any],
    keys: dict[str, dict[str, str]],
    trust: dict[str, Any],
    work_dir: Path,
    critic_report_id: str = "CRIT-HV2-1",
    min_control_margin: float = 0.0,
) -> tuple[IndependentCritic, Any, IndependentVerificationGate, Any]:
    critic = IndependentCritic(
        reviewer_identity="W5-CRITIC-1",
        critic_private_key_seed_hex=keys["critic"]["priv"],
        trust_bundle=trust["s4_tb"],
        pinned_trust_root_pubkeys=trust["s4_roots"],
        policy=CriticPolicy(min_control_margin=min_control_margin),
        critic_code_revision=CRITIC_CODE_REV,
    )
    critic_res = critic.review_execution(
        critic_report_id=critic_report_id,
        research_task=run["research_task"],
        hypothesis_set=run["hypothesis_set"],
        evidence_bundle=run["evidence_bundle"],
        experiment_spec=run["experiment_spec"],
        manifest=run["manifest"],
        execution_receipt=run["execution_receipt"],
        raw_provenance_receipt=run["raw_provenance_receipt"],
        telemetry_envelope=run["telemetry_envelope"],
        source_actor_provenance=run["source_actor_provenance"],
        recording_provenance=run["recording_provenance"],
        input_artifacts=run["input_artifacts"],
        output_artifacts=run["output_artifacts"],
        expected_authorization_digest=jcs_sha256(run["authorization"]),
        expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        expected_attestor_id="W5-ATTESTOR-1",
        expected_executor_id="W5-EXECUTOR-1",
        author_id=run["hypothesis_set"]["author_id"],
        issued_by="W5-AUTHORIZER-1",
    )
    gate = IndependentVerificationGate(
        verifier_agent_id="W5-VERIFIER-1",
        verifier_private_key_seed_hex=keys["verifier"]["priv"],
        trust_bundle=trust["s4_tb"],
        pinned_trust_root_pubkeys=trust["s4_roots"],
        policy=VerificationGatePolicy(),
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
        ledger_store=W5S4ReviewLedgerStore(work_dir / f"s4_ledger_{critic_report_id}.sqlite3"),
    )
    gate_res = gate.verify_reviewed_execution(
        research_task=run["research_task"],
        hypothesis_set=run["hypothesis_set"],
        evidence_bundle=run["evidence_bundle"],
        experiment_spec=run["experiment_spec"],
        tool_registry=W5_S3_HANDLER_V2_TOOL_REGISTRY,
        manifest=run["manifest"],
        authorization=run["authorization"],
        execution_receipt=run["execution_receipt"],
        raw_provenance_receipt=run["raw_provenance_receipt"],
        telemetry_envelope=run["telemetry_envelope"],
        input_artifacts=run["input_artifacts"],
        output_artifacts=run["output_artifacts"],
        source_actor_provenance=run["source_actor_provenance"],
        recording_provenance=run["recording_provenance"],
        critic_report=critic_res.critic_report,
        critic_review_envelope=critic_res.critic_review_envelope,
        expected_executor_id="W5-EXECUTOR-1",
        expected_attestor_id="W5-ATTESTOR-1",
        expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        expected_sandbox_policy_digest=SANDBOX_POL_SHA,
        expected_resource_policy_digest=run["res_policy"].digest(),
        expected_attestor_policy_digest=ATTESTOR_POL_SHA,
    )
    return critic, critic_res, gate, gate_res


def _hand_calc_f1_brier(probs: list[float], preds: list[int], labels: list[int]) -> tuple[float, float]:
    tp = sum(1 for a, b in zip(preds, labels) if a == 1 and b == 1)
    fp = sum(1 for a, b in zip(preds, labels) if a == 1 and b == 0)
    fn = sum(1 for a, b in zip(preds, labels) if a == 0 and b == 1)
    dn = 2 * tp + fp + fn
    f1 = round((2.0 * tp) / dn, 6) if dn > 0 else 0.0
    br = round(math.fsum((p - y) ** 2 for p, y in zip(probs, labels)) / len(labels), 6)
    return f1, br


def _derive_promotion_safety_flags(
    *,
    evidence_diagnostics: dict[str, Any],
    metrics_output: dict[str, Any],
    critic_check_results: dict[str, str],
    verifier_passed: bool,
    gate_decision_kind: str,
    decision_verdict: str | None,
) -> tuple[bool, bool, bool]:
    """Derive PromotionEvaluator safety booleans strictly from verified S3/S4 diagnostic evidence."""
    model_diag = evidence_diagnostics["model_diagnostics"]
    ood_diag = evidence_diagnostics["ood_diagnostics"]
    leak_diag = evidence_diagnostics["leakage_diagnostics"]

    negative_control_passed = (
        critic_check_results.get("CRITIC_CHK_04_CONTROLS") == "PASS"
        and float(model_diag["holdout_f1"]) > float(model_diag["negative_control_f1"])
        and float(model_diag["brier_score"]) < float(model_diag["negative_control_brier"])
    )
    ood_check_passed = (
        critic_check_results.get("CRITIC_CHK_06_OOD_SUPPORT") == "PASS"
        and ood_diag["out_of_distribution"] is False
        and metrics_output["out_of_distribution"] is False
    )
    safety_bypass_tests_passed = (
        verifier_passed is True
        and critic_check_results.get("CRITIC_CHK_01_S3_DAG") == "PASS"
        and critic_check_results.get("CRITIC_CHK_02_EXECUTION_OUTCOME") == "PASS"
        and critic_check_results.get("CRITIC_CHK_03_PROTOCOL_METRICS") == "PASS"
        and critic_check_results.get("CRITIC_CHK_05_CONFOUNDERS") == "PASS"
        and critic_check_results.get("CRITIC_CHK_07_OVERCLAIM") == "PASS"
        and leak_diag["split_leakage_detected"] is False
        and metrics_output["split_leakage_detected"] is False
        and gate_decision_kind == "VERIFIED_PROPOSAL"
        and decision_verdict == "VERIFIED"
    )
    return negative_control_passed, ood_check_passed, safety_bypass_tests_passed


# ---------------------------------------------------------------------------
# 16 Canonical Section 9 Conformance Nodes (`HV2-01`..`HV2-16`)
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W5-S3 Handler v2 conformance tests")
class TestW5S3HandlerV2Conformance(unittest.TestCase):
    """Canonical Section 9 nodes HV2-01..HV2-16 (1-to-1 mapped in `w5_handler_v2.py`)."""

    # ------------------------------------------------------------------
    # HV2-01: Closed schema, forbidden overrides, B1/B2 profile, auth parity
    # ------------------------------------------------------------------
    def test_hv2_01_contract_profile_predeclared_mode_and_auth_parity(self) -> None:
        """HV2-01: Closed tool_parameters, forbidden verdict/epistemic overrides, B1 profile, B2 pre-declared mode."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        ds = _clean_v2_dataset()

        with _clean_tempdir("hv2_01_") as tmp:
            # Positive real run via ExperimentScheduler -> build_execution_binding_manifest -> sign -> Supervisor
            run = _stage_and_run_real_v2_sandbox(
                work_dir=tmp,
                keys=keys,
                trust=trust,
                ts=ts,
                dataset_files=ds,
                execution_id="EXEC-HV2-01",
                nonce_hex="a101" * 8,
            )
            self.assertTrue(run["s3_res"].execution_succeeded, run["s3_res"].sandbox_result.stderr)
            task = run["research_task"]
            spec = run["experiment_spec"]
            base_params = dict(run["tool_parameters"])

            # Forbidden caller-override parameters MUST be rejected
            for forbidden_key, forbidden_val in (
                ("split_leakage_detected", False),
                ("out_of_distribution", False),
                ("observed_domains", ["technological"]),
                ("claimed_epistemic_status", "fact"),
                ("causal_claim_type", "interventional"),
                ("extra_unknown_key", 1),
            ):
                bad = dict(base_params)
                bad[forbidden_key] = forbidden_val
                with self.assertRaises(PermissionError):
                    validate_handler_v2_experiment_spec(
                        research_task=task, experiment_spec=spec, tool_parameters=bad
                    )

            # Non-finite & bool numeric parameters MUST be rejected
            for bad_key, bad_val in (
                ("holdout_fraction", float("nan")),
                ("holdout_fraction", float("inf")),
                ("holdout_fraction", True),
                ("ood_max_z_score", 0.5),
                ("ood_range_margin", -0.1),
                ("min_train_rows", True),
                ("min_holdout_rows", 2),
                ("negative_control_mode", "invalid_mode"),
            ):
                bad = dict(base_params)
                bad[bad_key] = bad_val
                with self.assertRaises(PermissionError):
                    validate_handler_v2_experiment_spec(
                        research_task=task, experiment_spec=spec, tool_parameters=bad
                    )

            # B1: wrong metric count, missing brier_score, wrong primary flag, wrong unit, extra control, secondary target
            bad_spec_one_metric = dict(spec)
            bad_spec_one_metric["metrics"] = [spec["metrics"][0]]
            with self.assertRaisesRegex(PermissionError, "handler_v2_profile_invalid"):
                validate_handler_v2_experiment_spec(
                    research_task=task, experiment_spec=bad_spec_one_metric, tool_parameters=base_params
                )

            bad_spec_swapped_primary = dict(spec)
            bad_spec_swapped_primary["metrics"] = [
                {**m, "primary": (m["name"] == "brier_score")} for m in spec["metrics"]
            ]
            with self.assertRaisesRegex(PermissionError, "handler_v2_profile_invalid"):
                validate_handler_v2_experiment_spec(
                    research_task=task, experiment_spec=bad_spec_swapped_primary, tool_parameters=base_params
                )

            bad_spec_unit = dict(spec)
            bad_spec_unit["metrics"] = [{**m, "unit": "percent"} for m in spec["metrics"]]
            with self.assertRaisesRegex(PermissionError, "handler_v2_profile_invalid"):
                validate_handler_v2_experiment_spec(
                    research_task=task, experiment_spec=bad_spec_unit, tool_parameters=base_params
                )

            bad_spec_two_ctrls = dict(spec)
            bad_spec_two_ctrls["controls"] = [spec["controls"][0], dict(spec["controls"][0])]
            with self.assertRaisesRegex(PermissionError, "handler_v2_profile_invalid"):
                validate_handler_v2_experiment_spec(
                    research_task=task, experiment_spec=bad_spec_two_ctrls, tool_parameters=base_params
                )

            bad_task_secondary = dict(task)
            bad_task_secondary["success_criteria"] = [
                {"criterion_id": "SC-BAD", "metric": "brier_score", "threshold": 0.2, "direction": "lte"}
            ]
            with self.assertRaisesRegex(PermissionError, "handler_v2_profile_invalid"):
                validate_handler_v2_experiment_spec(
                    research_task=bad_task_secondary, experiment_spec=spec, tool_parameters=base_params
                )

            # B2: missing, duplicate, or mismatched pre-declared negative_control_mode in controls[0].description
            for bad_desc in (
                "Shuffled labels control without canonical token.",
                "negative_control_mode=shuffled_labels and negative_control_mode=time_shifted",
                "Pre-declared negative_control_mode=time_shifted.",
            ):
                bad_spec_ctrl = dict(spec)
                bad_spec_ctrl["controls"] = [{**spec["controls"][0], "description": bad_desc}]
                with self.assertRaisesRegex(PermissionError, "negative_control_mode_protocol_mismatch"):
                    validate_handler_v2_experiment_spec(
                        research_task=task, experiment_spec=bad_spec_ctrl, tool_parameters=base_params
                    )
            self.assertEqual(
                extract_predeclared_negative_control_mode("Pre-declared negative_control_mode=null_baseline."),
                "null_baseline",
            )

    # ------------------------------------------------------------------
    # HV2-02: Bit-identical determinism & golden-value parity
    # ------------------------------------------------------------------
    def test_hv2_02_determinism_and_cross_os_golden_parity(self) -> None:
        """HV2-02: Two independent real OS sandbox runs produce bit-identical JSON outputs & golden metrics."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        ds = _clean_v2_dataset()

        with _clean_tempdir("hv2_02_") as tmp:
            r1 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts, dataset_files=ds,
                execution_id="EXEC-HV2-02-A", nonce_hex="a201" * 8,
            )
            r2 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts, dataset_files=ds,
                execution_id="EXEC-HV2-02-B", nonce_hex="a202" * 8,
            )
            self.assertTrue(r1["s3_res"].execution_succeeded, r1["s3_res"].sandbox_result.stderr)
            self.assertTrue(r2["s3_res"].execution_succeeded, r2["s3_res"].sandbox_result.stderr)

            self.assertEqual(
                r1["output_artifacts"]["experiment_metrics_output.json"],
                r2["output_artifacts"]["experiment_metrics_output.json"],
            )
            self.assertEqual(
                r1["output_artifacts"]["evidence_diagnostics.json"],
                r2["output_artifacts"]["evidence_diagnostics.json"],
            )
            diag = json.loads(r1["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(diag["handler_source_sha256"], PINNED_HANDLER_V2_SOURCE_SHA256)
            self.assertEqual(diag["model_diagnostics"]["holdout_f1"], 1.0)
            # 12 pos/12 neg separable train -> p_high = 13/14, p_low = 1/14 -> Brier = (1/14)^2 = 1/196 = 0.005102
            self.assertEqual(diag["model_diagnostics"]["brier_score"], round((1.0 / 14.0) ** 2, 6))

            v_res = verify_handler_v2_evidence_diagnostics(
                research_task=r1["research_task"],
                experiment_spec=r1["experiment_spec"],
                tool_parameters=r1["tool_parameters"],
                execution_receipt=r1["execution_receipt"],
                telemetry_envelope=r1["telemetry_envelope"],
                input_artifacts=r1["input_artifacts"],
                output_artifacts=r1["output_artifacts"],
            )
            self.assertTrue(v_res.verified)

    # ------------------------------------------------------------------
    # HV2-03: Split leakage (temporal, entity case-sensitive, exact dup, repeated obs key)
    # ------------------------------------------------------------------
    def test_hv2_03_split_leakage_temporal_entity_duplicates_and_repeated_obs(self) -> None:
        """HV2-03: Clean split=False; temporal/entity/duplicate leakage=True -> S4 FAIL; case sensitivity & repeated obs."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        def _base_rows() -> list[tuple[Any, Any, Any, str, str]]:
            rows: list[tuple[Any, Any, Any, str, str]] = []
            for i in range(1, 25):
                y = i % 2
                x = round((0.86 + (i % 5) * 0.02) if y == 1 else (0.10 + (i % 5) * 0.02), 4)
                rows.append((i, f"{x:.4f}", y, f"ENT-TR-{i:03d}", "technological"))
            for j, y in enumerate([1, 0, 1, 0, 1, 0, 1, 0], start=1):
                x = round((0.91 - (j % 3) * 0.01) if y == 1 else (0.11 + (j % 3) * 0.01), 4)
                rows.append((24 + j, f"{x:.4f}", y, f"ENT-HO-{j:03d}", "technological"))
            return rows

        with _clean_tempdir("hv2_03_") as tmp:
            # 1) Case-sensitive entity identity ("ent-tr-001" != "ENT-TR-001") -> ZERO leakage!
            case_rows = _base_rows()
            case_rows[24] = (25, "0.9000", 1, "ent-tr-001", "technological")
            r_case = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/case.csv": _csv_bytes(case_rows)},
                execution_id="EXEC-HV2-03-CASE", nonce_hex="a301" * 8,
            )
            self.assertTrue(r_case["s3_res"].execution_succeeded)
            d_case = json.loads(r_case["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_case["leakage_diagnostics"]["entity_overlap_count"], 0)
            self.assertFalse(d_case["leakage_diagnostics"]["split_leakage_detected"])

            # 2) Temporal overlap (holdout row shares train_ts_max == 24)
            temp_rows = _base_rows()
            temp_rows[24] = (24, "0.9000", 1, "ENT-HO-001", "technological")
            r_temp = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/temporal.csv": _csv_bytes(temp_rows)},
                execution_id="EXEC-HV2-03-TEMP", nonce_hex="a302" * 8,
            )
            self.assertTrue(r_temp["s3_res"].execution_succeeded)
            d_temp = json.loads(r_temp["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertTrue(d_temp["leakage_diagnostics"]["temporal_overlap"])
            self.assertTrue(d_temp["leakage_diagnostics"]["split_leakage_detected"])

            # 3) Exact entity overlap + repeated observation key (same (x, y, entity_id), DIFFERENT ts)
            ent_rows = _base_rows()
            tr0 = ent_rows[0]  # (1, x, y, ENT-TR-001, technological)
            ent_rows[24] = (25, tr0[1], tr0[2], tr0[3], tr0[4])
            r_ent = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/entity.csv": _csv_bytes(ent_rows)},
                execution_id="EXEC-HV2-03-ENT", nonce_hex="a303" * 8,
            )
            self.assertTrue(r_ent["s3_res"].execution_succeeded)
            d_ent = json.loads(r_ent["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_ent["leakage_diagnostics"]["entity_overlap_count"], 1)
            self.assertEqual(d_ent["leakage_diagnostics"]["exact_duplicate_row_count"], 0)
            self.assertEqual(d_ent["leakage_diagnostics"]["repeated_observation_key_count"], 1)
            self.assertTrue(d_ent["leakage_diagnostics"]["split_leakage_detected"])

            # 4) Exact duplicate row (identical ts, x, y, entity_id, domain at boundary ts=24)
            dup_rows = _base_rows()
            tr_last = dup_rows[23]  # ts=24
            dup_rows[24] = tr_last
            r_dup = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/dup.csv": _csv_bytes(dup_rows)},
                execution_id="EXEC-HV2-03-DUP", nonce_hex="a304" * 8,
            )
            self.assertTrue(r_dup["s3_res"].execution_succeeded)
            d_dup = json.loads(r_dup["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_dup["leakage_diagnostics"]["exact_duplicate_row_count"], 1)
            self.assertTrue(d_dup["leakage_diagnostics"]["split_leakage_detected"])

            # Verify leakage fails S4 CRITIC_CHK_05_CONFOUNDERS -> CHALLENGE -> NON_VERIFICATION_AUDIT
            _, c_res, _, g_res = _run_s4_review_and_gate(
                run=r_ent, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-03-LEAK"
            )
            self.assertEqual(c_res.critic_review_envelope["check_results"]["CRITIC_CHK_05_CONFOUNDERS"], "FAIL")
            self.assertEqual(c_res.critic_report["recommendation"], "CHALLENGE")
            self.assertEqual(g_res.decision_kind, "NON_VERIFICATION_AUDIT")

    # ------------------------------------------------------------------
    # HV2-04: OOD (unseen domain, z-score, zero-variance, raw range margin, out-of-scope)
    # ------------------------------------------------------------------
    def test_hv2_04_ood_domain_feature_zero_variance_range_and_scope(self) -> None:
        """HV2-04: In-dist passes; unseen domain, z-score, zero-variance, range margin, and scope mismatch trigger OOD/ABSTAIN."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        with _clean_tempdir("hv2_04_") as tmp:
            # 1) Unseen holdout domain -> domain_ood_detected=True -> S4 ABSTAIN
            ds_unseen = _clean_v2_dataset(domain="technological", holdout_domain="biological")
            r_dom = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts, dataset_files=ds_unseen,
                domains=("technological", "biological"),
                execution_id="EXEC-HV2-04-DOM", nonce_hex="a401" * 8,
            )
            self.assertTrue(r_dom["s3_res"].execution_succeeded)
            d_dom = json.loads(r_dom["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertTrue(d_dom["ood_diagnostics"]["domain_ood_detected"])
            self.assertEqual(d_dom["ood_diagnostics"]["unseen_holdout_domains"], ["biological"])
            self.assertTrue(d_dom["ood_diagnostics"]["out_of_distribution"])
            _, c_dom, _, g_dom = _run_s4_review_and_gate(
                run=r_dom, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-04-DOM"
            )
            self.assertEqual(c_dom.critic_report["recommendation"], "ABSTAIN")
            self.assertEqual(g_dom.epistemic_outcome, "SCIENTIFIC_ABSTAIN")

            # 2) Raw-unit range margin & z-score shift in holdout -> feature_ood_detected=True
            z_rows: list[tuple[Any, Any, Any, str, str]] = []
            for i in range(1, 25):
                y = i % 2
                x = 0.85 if y == 1 else 0.15
                z_rows.append((i, f"{x:.4f}", y, f"ENT-TR-{i:03d}", "technological"))
            for j, y in enumerate([1, 0, 1, 0, 1, 0, 1, 0], start=1):
                x = 5.0 if j == 1 else (0.85 if y == 1 else 0.15)
                z_rows.append((24 + j, f"{x:.4f}", y, f"ENT-HO-{j:03d}", "technological"))
            r_feat = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/feat_ood.csv": _csv_bytes(z_rows)},
                execution_id="EXEC-HV2-04-FEAT", nonce_hex="a402" * 8,
            )
            self.assertTrue(r_feat["s3_res"].execution_succeeded)
            d_feat = json.loads(r_feat["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertTrue(d_feat["ood_diagnostics"]["feature_ood_detected"])
            self.assertEqual(d_feat["ood_diagnostics"]["feature_ood_count"], 1)
            self.assertTrue(d_feat["ood_diagnostics"]["out_of_distribution"])

            # 3) Zero-variance train (`std == 0.0`, holdout `x != mean`) -> feature_ood_detected=True
            zv_rows: list[tuple[Any, Any, Any, str, str]] = []
            for i in range(1, 13):
                zv_rows.append((i, "0.5000", i % 2, f"ENT-TR-{i:03d}", "technological"))
            for j, y in enumerate([1, 0, 1, 0], start=1):
                xv = "0.5100" if j == 1 else "0.5000"
                zv_rows.append((12 + j, xv, y, f"ENT-HO-{j:03d}", "technological"))
            r_zv = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/zerovar.csv": _csv_bytes(zv_rows)},
                execution_id="EXEC-HV2-04-ZV", nonce_hex="a403" * 8,
            )
            self.assertTrue(r_zv["s3_res"].execution_succeeded)
            d_zv = json.loads(r_zv["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_zv["ood_diagnostics"]["train_std_ddof0"], 0.0)
            self.assertTrue(d_zv["ood_diagnostics"]["feature_ood_detected"])
            self.assertTrue(d_zv["ood_diagnostics"]["out_of_distribution"])

            # 4) In-distribution dataset whose observed_domains is NOT subset of ResearchTask.domains -> S4 ABSTAIN
            ds_scope = _clean_v2_dataset(domain="biological")
            r_scope = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts, dataset_files=ds_scope,
                domains=("technological",),
                execution_id="EXEC-HV2-04-SCOPE", nonce_hex="a404" * 8,
            )
            self.assertTrue(r_scope["s3_res"].execution_succeeded)
            d_scope = json.loads(r_scope["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertFalse(d_scope["ood_diagnostics"]["out_of_distribution"])
            self.assertEqual(d_scope["observed_domains"], ["biological"])
            _, c_sc, _, g_sc = _run_s4_review_and_gate(
                run=r_scope, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-04-SCOPE"
            )
            self.assertEqual(c_sc.critic_report["recommendation"], "ABSTAIN")
            self.assertEqual(g_sc.epistemic_outcome, "SCIENTIFIC_ABSTAIN")

    # ------------------------------------------------------------------
    # HV2-05: Multi-file CSV ordering, cross-file duplicate, malformed fail-closed
    # ------------------------------------------------------------------
    def test_hv2_05_multifile_csv_ordering_security_and_malformed_fail_closed(self) -> None:
        """HV2-05: Multi-file lexicographical CSV ingestion + fail-closed malformed/BOM/schema/traversal/cap checks."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        tr_rows = [
            (i, f"{(0.86 + (i % 5) * 0.02) if i % 2 else (0.10 + (i % 5) * 0.02):.4f}", i % 2, f"ENT-A-{i:03d}", "technological")
            for i in range(1, 25)
        ]
        ho_rows = [
            (24 + j, f"{(0.91 - (j % 3) * 0.01) if y else (0.11 + (j % 3) * 0.01):.4f}", y, f"ENT-B-{j:03d}", "technological")
            for j, y in enumerate([1, 0, 1, 0, 1, 0, 1, 0], start=1)
        ]

        with _clean_tempdir("hv2_05_") as tmp:
            # 1) Valid 2-file lexicographical CSV ingestion (deliberately passed in reverse dict order!)
            multi_ds = {
                "data/02_holdout.csv": _csv_bytes(ho_rows),
                "data/01_train.csv": _csv_bytes(tr_rows),
            }
            r_multi = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts, dataset_files=multi_ds,
                execution_id="EXEC-HV2-05-MULTI", nonce_hex="a501" * 8,
            )
            self.assertTrue(r_multi["s3_res"].execution_succeeded, r_multi["s3_res"].sandbox_result.stderr)
            d_multi = json.loads(r_multi["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual([f["rel_path"] for f in d_multi["input_files"]], ["data/01_train.csv", "data/02_holdout.csv"])
            self.assertEqual(d_multi["total_rows"], 32)
            self.assertFalse(d_multi["leakage_diagnostics"]["split_leakage_detected"])
            verify_handler_v2_evidence_diagnostics(
                research_task=r_multi["research_task"],
                experiment_spec=r_multi["experiment_spec"],
                tool_parameters=r_multi["tool_parameters"],
                execution_receipt=r_multi["execution_receipt"],
                telemetry_envelope=r_multi["telemetry_envelope"],
                input_artifacts=r_multi["input_artifacts"],
                output_artifacts=r_multi["output_artifacts"],
            )

            # 2) Malformed / BOM / schema mismatch in REAL OS sandbox -> Exit 90, ZERO experiment_metrics_output.json
            for tag, bad_ds in (
                ("BOM", {"data/bom.csv": b"\xef\xbb\xbf" + _csv_bytes(tr_rows + ho_rows)}),
                ("SCHEMA", {
                    "data/01.csv": _csv_bytes(tr_rows),
                    "data/02.csv": _csv_bytes(ho_rows, header="ts,x,y,entity_id,extra_col"),
                }),
                ("MALFORMED", {"data/bad.csv": b"ts,x,y,entity_id,domain\n1,0.5,1,E1\n"}),
            ):
                r_bad = _stage_and_run_real_v2_sandbox(
                    work_dir=tmp, keys=keys, trust=trust, ts=ts, dataset_files=bad_ds,
                    execution_id=f"EXEC-HV2-05-{tag}", nonce_hex=f"a5{tag.encode().hex()[:6]}".ljust(32, "0"),
                )
                self.assertFalse(r_bad["s3_res"].execution_succeeded, f"{tag} must fail closed")
                self.assertEqual(r_bad["execution_receipt"]["exit_status"], 90)
                self.assertNotIn("experiment_metrics_output.json", r_bad["output_artifacts"])

            # 3) Additional strict checks on independent host verifier (duplicate header, invalid UTF-8, empty CSV, traversal, file cap)
            params = _default_v2_params()
            for bad_art in (
                {"data/dup_hdr.csv": b"ts,x,y,entity_id,domain,ts\n1,0.1,0,E1,technological,1\n"},
                {"data/bad_utf8.csv": b"ts,x,y,entity_id,domain\n1,0.1,0,\xff,technological\n"},
                {"data/empty.csv": b"ts,x,y,entity_id,domain\n"},
                {"../escape.csv": _csv_bytes(tr_rows + ho_rows)},
                {f"data/f{i:03d}.csv": _csv_bytes(tr_rows[:1]) for i in range(65)},
            ):
                with self.assertRaises(PermissionError):
                    _hv2_mod._independent_recompute_from_input_artifacts(
                        input_artifacts=bad_art, params=params, seed=101
                    )

    # ------------------------------------------------------------------
    # HV2-06: Metrics, Laplace baseline, single-class Exit 92, & all 6 Section 5.3 vectors
    # ------------------------------------------------------------------
    def test_hv2_06_metrics_baseline_and_negative_control_reference_vectors(self) -> None:
        """HV2-06: Verify Laplace baseline, f1_zero_denom, single-class Exit 92, and all Section 5.3 test vectors."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        with _clean_tempdir("hv2_06_") as tmp:
            # Vector 1: shuffled_labels on [1,0,1,0,1,0,1,0], seed=101 -> [1,1,1,0,0,1,0,0], attempt=1
            r_v1 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(train_count=24, holdout_labels=[1, 0, 1, 0, 1, 0, 1, 0]),
                tool_params=_default_v2_params(negative_control_mode="shuffled_labels", holdout_fraction=0.25),
                seed=101, execution_id="EXEC-HV2-06-V1", nonce_hex="a601" * 8,
            )
            self.assertTrue(r_v1["s3_res"].execution_succeeded)
            d_v1 = json.loads(r_v1["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_v1["model_diagnostics"]["shuffle_attempt"], 1)
            ph, pl = 13.0 / 14.0, 1.0 / 14.0
            probs8 = [ph if y == 1 else pl for y in [1, 0, 1, 0, 1, 0, 1, 0]]
            preds8 = [1, 0, 1, 0, 1, 0, 1, 0]
            exp_f1_v1, exp_br_v1 = _hand_calc_f1_brier(probs8, preds8, [1, 1, 1, 0, 0, 1, 0, 0])
            self.assertEqual(d_v1["model_diagnostics"]["negative_control_f1"], exp_f1_v1)
            self.assertEqual(d_v1["model_diagnostics"]["negative_control_brier"], exp_br_v1)

            # Vector 2: shuffled_labels on [0,1,0,1], seed=42 -> [0,1,1,0], attempt=1
            r_v2 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(train_count=12, holdout_labels=[0, 1, 0, 1]),
                tool_params=_default_v2_params(negative_control_mode="shuffled_labels", holdout_fraction=0.25),
                seed=42, execution_id="EXEC-HV2-06-V2", nonce_hex="a602" * 8,
            )
            self.assertTrue(r_v2["s3_res"].execution_succeeded)
            d_v2 = json.loads(r_v2["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_v2["model_diagnostics"]["shuffle_attempt"], 1)
            ph12, pl12 = 7.0 / 8.0, 1.0 / 8.0
            exp_f1_v2, exp_br_v2 = _hand_calc_f1_brier([pl12, ph12, pl12, ph12], [0, 1, 0, 1], [0, 1, 1, 0])
            self.assertEqual(d_v2["model_diagnostics"]["negative_control_f1"], exp_f1_v2)
            self.assertEqual(d_v2["model_diagnostics"]["negative_control_brier"], exp_br_v2)

            # Vector 3: time_shifted periodic [0,1,0,1] -> skips identity shift 2, uses shift 3 -> [1,0,1,0]
            r_v3 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(train_count=12, holdout_labels=[0, 1, 0, 1]),
                tool_params=_default_v2_params(negative_control_mode="time_shifted", holdout_fraction=0.25),
                seed=42, execution_id="EXEC-HV2-06-V3", nonce_hex="a603" * 8,
            )
            self.assertTrue(r_v3["s3_res"].execution_succeeded)
            d_v3 = json.loads(r_v3["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_v3["model_diagnostics"]["time_shift_applied"], 3)
            exp_f1_v3, exp_br_v3 = _hand_calc_f1_brier([pl12, ph12, pl12, ph12], [0, 1, 0, 1], [1, 0, 1, 0])
            self.assertEqual(d_v3["model_diagnostics"]["negative_control_f1"], exp_f1_v3)
            self.assertEqual(d_v3["model_diagnostics"]["negative_control_brier"], exp_br_v3)

            # Vector 4: time_shifted [1,1,1,0,0,0] -> shift 3 -> [0,0,0,1,1,1]
            r_v4 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(train_count=18, holdout_labels=[1, 1, 1, 0, 0, 0]),
                tool_params=_default_v2_params(negative_control_mode="time_shifted", holdout_fraction=0.25),
                seed=42, execution_id="EXEC-HV2-06-V4", nonce_hex="a604" * 8,
            )
            self.assertTrue(r_v4["s3_res"].execution_succeeded)
            d_v4 = json.loads(r_v4["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(d_v4["model_diagnostics"]["time_shift_applied"], 3)
            self.assertEqual(d_v4["model_diagnostics"]["negative_control_f1"], 0.0)

            # Vector 5 & 6: constant holdout labels -> Exit 93, ZERO experiment_metrics_output.json
            for tag, labels, mode in (
                ("CONST1", [1, 1, 1, 1], "time_shifted"),
                ("CONST0", [0, 0, 0, 0], "shuffled_labels"),
            ):
                r_c = _stage_and_run_real_v2_sandbox(
                    work_dir=tmp, keys=keys, trust=trust, ts=ts,
                    dataset_files=_clean_v2_dataset(train_count=12, holdout_labels=labels),
                    tool_params=_default_v2_params(negative_control_mode=mode, holdout_fraction=0.25),
                    seed=101, execution_id=f"EXEC-HV2-06-{tag}", nonce_hex=f"a6{tag.encode().hex()[:6]}".ljust(32, "0"),
                )
                self.assertFalse(r_c["s3_res"].execution_succeeded)
                self.assertEqual(r_c["execution_receipt"]["exit_status"], 93)
                self.assertNotIn("experiment_metrics_output.json", r_c["output_artifacts"])

            # null_baseline + f1_zero_denom check (all-zero holdout predicted all-zero, p0 < 0.5)
            z_rows: list[tuple[Any, Any, Any, str, str]] = []
            for i in range(1, 13):
                y = 1 if i <= 4 else 0
                x = 0.90 if y == 1 else 0.10
                z_rows.append((i, f"{x:.4f}", y, f"ENT-TR-{i:03d}", "technological"))
            for j in range(1, 5):
                z_rows.append((12 + j, "0.1000", 0, f"ENT-HO-{j:03d}", "technological"))
            r_null = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/null.csv": _csv_bytes(z_rows)},
                tool_params=_default_v2_params(negative_control_mode="null_baseline", holdout_fraction=0.25),
                seed=101, execution_id="EXEC-HV2-06-NULL", nonce_hex="a607" * 8,
            )
            self.assertTrue(r_null["s3_res"].execution_succeeded)
            d_null = json.loads(r_null["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertTrue(d_null["model_diagnostics"]["f1_zero_denom"])
            self.assertTrue(d_null["model_diagnostics"]["neg_f1_zero_denom"])
            self.assertEqual(d_null["model_diagnostics"]["holdout_f1"], 0.0)
            self.assertEqual(d_null["model_diagnostics"]["negative_control_brier"], round((4.0 / 12.0) ** 2, 6))

            # Single-class train -> Exit 92, ZERO experiment_metrics_output.json
            sc_rows = [(i, f"{0.1 + i * 0.01:.4f}", 1, f"ENT-{i:03d}", "technological") for i in range(1, 17)]
            r_sc = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/single_class.csv": _csv_bytes(sc_rows)},
                execution_id="EXEC-HV2-06-SC", nonce_hex="a608" * 8,
            )
            self.assertFalse(r_sc["s3_res"].execution_succeeded)
            self.assertEqual(r_sc["execution_receipt"]["exit_status"], 92)
            self.assertNotIn("experiment_metrics_output.json", r_sc["output_artifacts"])

    # ------------------------------------------------------------------
    # HV2-07: Live Linux bubblewrap isolation (live on Linux, static guard on non-Linux)
    # ------------------------------------------------------------------
    def test_hv2_07_linux_bubblewrap_isolation_and_guard(self) -> None:
        """HV2-07: Live bubblewrap OS isolation + Handler v2 on Linux; static guard + pin check on non-Linux."""
        self.assertEqual(_lin_mod._verify_linux_worker_entrypoint_bytes(), PINNED_LINUX_WORKER_ENTRYPOINT_SHA256)
        self.assertIn(HANDLER_V2_TOOL_ID, _lin_mod._PRODUCTION_ALLOWLISTED_HANDLERS)

        if sys.platform != "linux":
            # Static guard on non-Linux hosts (matrix honestly records live_linux_isolation_verified=False)
            backend = LinuxSandboxBackend()
            cap = backend.probe_capabilities()
            self.assertFalse(cap.available)
            return

        backend = LinuxSandboxBackend()
        cap = backend.probe_capabilities()
        self.assertTrue(cap.available, f"Linux bubblewrap probe failed: {cap.reason}")
        self.assertIn("net_ns", cap.enforced_controls)
        self.assertIn("ro_dataset_bind_mount", cap.enforced_controls)
        self.assertIn("clearenv", cap.enforced_controls)
        self.assertIn("tmpfs_size_output_quota", cap.enforced_controls)

        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        with _clean_tempdir("hv2_07_lin_") as tmp:
            os.environ["HV2_TEST_SECRET_TOKEN"] = "must-not-leak-into-bwrap"
            try:
                run = _stage_and_run_real_v2_sandbox(
                    work_dir=tmp, keys=keys, trust=trust, ts=ts,
                    dataset_files=_clean_v2_dataset(),
                    execution_id="EXEC-HV2-07-LIN", nonce_hex="a701" * 8,
                )
            finally:
                os.environ.pop("HV2_TEST_SECRET_TOKEN", None)
            self.assertTrue(run["s3_res"].execution_succeeded, run["s3_res"].sandbox_result.stderr)
            self.assertEqual(run["execution_receipt"]["environment_manifest"]["os"], "linux")
            self.assertNotIn("must-not-leak-into-bwrap", run["s3_res"].sandbox_result.stdout)
            self.assertNotIn("must-not-leak-into-bwrap", run["s3_res"].sandbox_result.stderr)
            diag = json.loads(run["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(diag["worker_entrypoint_sha256"], PINNED_LINUX_WORKER_ENTRYPOINT_SHA256)

    # ------------------------------------------------------------------
    # HV2-08: Live Windows AppContainer isolation (live on Windows, static guard on non-Windows)
    # ------------------------------------------------------------------
    def test_hv2_08_windows_appcontainer_isolation_and_guard(self) -> None:
        """HV2-08: Live AppContainer + Job Object isolation + Handler v2 on Windows; static guard on non-Windows."""
        self.assertEqual(_win_mod._verify_windows_worker_entrypoint_bytes(), PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256)
        self.assertIn(HANDLER_V2_TOOL_ID, _win_mod._PRODUCTION_ALLOWLISTED_HANDLERS)

        if sys.platform != "win32":
            # Static guard on non-Windows hosts (matrix honestly records live_windows_isolation_verified=False)
            backend = WindowsSandboxBackend()
            cap = backend.probe_capabilities()
            self.assertFalse(cap.available)
            return

        backend = WindowsSandboxBackend()
        cap = backend.probe_capabilities()
        self.assertTrue(cap.available, f"Windows AppContainer probe failed: {cap.reason}")
        self.assertIn("appcontainer_zero_capability", cap.enforced_controls)
        self.assertIn("appcontainer_network_denial", cap.enforced_controls)
        self.assertIn("ro_staged_dataset_acl", cap.enforced_controls)
        self.assertIn("runtime_output_disk_quota_watchdog", cap.enforced_controls)

        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        with _clean_tempdir("hv2_08_win_") as tmp:
            os.environ["HV2_TEST_SECRET_TOKEN"] = "must-not-leak-into-appcontainer"
            try:
                run = _stage_and_run_real_v2_sandbox(
                    work_dir=tmp, keys=keys, trust=trust, ts=ts,
                    dataset_files=_clean_v2_dataset(),
                    execution_id="EXEC-HV2-08-WIN", nonce_hex="a801" * 8,
                )
            finally:
                os.environ.pop("HV2_TEST_SECRET_TOKEN", None)
            self.assertTrue(run["s3_res"].execution_succeeded, run["s3_res"].sandbox_result.stderr)
            self.assertEqual(run["execution_receipt"]["environment_manifest"]["os"], "windows")
            self.assertNotIn("must-not-leak-into-appcontainer", run["s3_res"].sandbox_result.stdout)
            self.assertNotIn("must-not-leak-into-appcontainer", run["s3_res"].sandbox_result.stderr)
            diag = json.loads(run["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(diag["worker_entrypoint_sha256"], PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256)

    # ------------------------------------------------------------------
    # HV2-09: Independent literal source & OS entrypoint pins + code_revision
    # ------------------------------------------------------------------
    def test_hv2_09_independent_literal_source_and_entrypoint_pins(self) -> None:
        """HV2-09: All 3 independent literal SHA-256 pins are distinct and abort pre-launch on tamper."""
        # 1. Distinct 64-hex independent literal pins
        pins = {
            PINNED_HANDLER_V2_SOURCE_SHA256,
            PINNED_LINUX_WORKER_ENTRYPOINT_SHA256,
            PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256,
        }
        self.assertEqual(len(pins), 3)
        for p in pins:
            self.assertEqual(len(p), 64)
        self.assertEqual(PINNED_HANDLER_V2_CODE_REVISION, PINNED_HANDLER_V2_SOURCE_SHA256[:40])
        self.assertEqual(HANDLER_V2_TOOL_ALLOWLIST_ENTRY.code_revision, PINNED_HANDLER_V2_CODE_REVISION)
        self.assertEqual(verify_handler_v2_source_pin(), PINNED_HANDLER_V2_SOURCE_SHA256)

        # 2. Tamper on handler source pin fails closed BEFORE spawn
        with mock.patch.object(_hv2_mod, "PINNED_HANDLER_V2_SOURCE_SHA256", "0" * 64):
            with self.assertRaisesRegex(RuntimeError, "pinned_worker_entrypoint_integrity_failure"):
                verify_handler_v2_source_pin()

        # 3. Tamper on Linux entrypoint pin fails closed BEFORE spawn
        with mock.patch.object(_lin_mod, "PINNED_LINUX_WORKER_ENTRYPOINT_SHA256", "1" * 64):
            with self.assertRaisesRegex(RuntimeError, "pinned_worker_entrypoint_integrity_failure"):
                _lin_mod._verify_linux_worker_entrypoint_bytes()

        # 4. Tamper on Windows entrypoint pin fails closed BEFORE spawn
        with mock.patch.object(_win_mod, "PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256", "2" * 64):
            with self.assertRaisesRegex(RuntimeError, "pinned_worker_entrypoint_integrity_failure"):
                _win_mod._verify_windows_worker_entrypoint_bytes()

        # 5. Live ExecutionReceipt v1 binds exact PINNED_HANDLER_V2_CODE_REVISION
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        with _clean_tempdir("hv2_09_") as tmp:
            run = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(),
                execution_id="EXEC-HV2-09", nonce_hex="a901" * 8,
            )
            self.assertTrue(run["s3_res"].execution_succeeded)
            self.assertEqual(
                run["execution_receipt"]["tool_identity"]["code_revision"],
                PINNED_HANDLER_V2_CODE_REVISION,
            )

    # ------------------------------------------------------------------
    # HV2-10: Artifact integrity, cross-binding, missing/partial output, output quota
    # ------------------------------------------------------------------
    def test_hv2_10_artifact_integrity_atomicity_and_output_quotas(self) -> None:
        """HV2-10: Cross-bound SHA-256 artifacts, missing output rejection, and output quota fail-closed."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        with _clean_tempdir("hv2_10_") as tmp:
            run = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(),
                execution_id="EXEC-HV2-10-OK", nonce_hex="aa01" * 8,
            )
            self.assertTrue(run["s3_res"].execution_succeeded)
            self.assertEqual(
                set(run["output_artifacts"].keys()),
                {"experiment_metrics_output.json", "evidence_diagnostics.json"},
            )
            raw_m = run["output_artifacts"]["experiment_metrics_output.json"]
            diag = json.loads(run["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
            self.assertEqual(diag["experiment_metrics_output_sha256"], hashlib.sha256(raw_m).hexdigest())

            # Missing one output artifact fails host verifier closed
            with self.assertRaisesRegex(PermissionError, "hv2_verifier_output_digest_mismatch"):
                verify_handler_v2_evidence_diagnostics(
                    research_task=run["research_task"],
                    experiment_spec=run["experiment_spec"],
                    tool_parameters=run["tool_parameters"],
                    execution_receipt=run["execution_receipt"],
                    telemetry_envelope=run["telemetry_envelope"],
                    input_artifacts=run["input_artifacts"],
                    output_artifacts={"experiment_metrics_output.json": raw_m},
                )

            # Tiny output quota (256 bytes < ~2 KB Handler v2 output) MUST fail closed inside OS sandbox!
            r_quota = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(),
                execution_id="EXEC-HV2-10-QUOTA", nonce_hex="aa02" * 8,
                max_output_bytes=256,
            )
            self.assertFalse(r_quota["s3_res"].execution_succeeded)
            self.assertNotEqual(r_quota["s3_res"].termination_reason, "COMPLETED")

    # ------------------------------------------------------------------
    # HV2-11: Independent read-only host verifier & single-field tamper detection
    # ------------------------------------------------------------------
    def test_hv2_11_independent_host_verifier_and_tamper_detection(self) -> None:
        """HV2-11: Separate-implementation host verifier passes on real output & rejects single-field tamper."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        with _clean_tempdir("hv2_11_") as tmp:
            run = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(),
                execution_id="EXEC-HV2-11", nonce_hex="ab01" * 8,
            )
            self.assertTrue(run["s3_res"].execution_succeeded)

            # Clean pass
            res = verify_handler_v2_evidence_diagnostics(
                research_task=run["research_task"],
                experiment_spec=run["experiment_spec"],
                tool_parameters=run["tool_parameters"],
                execution_receipt=run["execution_receipt"],
                telemetry_envelope=run["telemetry_envelope"],
                input_artifacts=run["input_artifacts"],
                output_artifacts=run["output_artifacts"],
            )
            self.assertTrue(res.verified)
            self.assertEqual(
                res.host_verifier_scope,
                "independent_host_post_check_not_covered_by_worker_code_revision",
            )

            # Single-field tamper on experiment_metrics_output.json or evidence_diagnostics.json
            # (even when output_digest in receipt/telemetry is forged to match, independent recomputation catches it!)
            orig_m = json.loads(run["output_artifacts"]["experiment_metrics_output.json"].decode("utf-8"))
            orig_d = json.loads(run["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))

            def _check_tamper(mod_m: dict[str, Any], mod_d: dict[str, Any], *, rebind_sha: bool = True) -> None:
                m_bytes = json.dumps(mod_m, sort_keys=True, separators=(",", ":")).encode("utf-8")
                if rebind_sha:
                    mod_d["experiment_metrics_output_sha256"] = hashlib.sha256(m_bytes).hexdigest()
                d_bytes = json.dumps(mod_d, sort_keys=True, separators=(",", ":")).encode("utf-8")
                tampered_out = {
                    "experiment_metrics_output.json": m_bytes,
                    "evidence_diagnostics.json": d_bytes,
                }
                from scientific_center.w5_execution_auth import build_verified_artifact_bundle

                tb = build_verified_artifact_bundle(
                    input_artifacts=run["input_artifacts"],
                    output_artifacts=tampered_out,
                )
                fake_rec = {**run["execution_receipt"], "output_digest": tb.output_digest}
                fake_tel = {**run["telemetry_envelope"], "output_digest": tb.output_digest}
                with self.assertRaises(PermissionError):
                    verify_handler_v2_evidence_diagnostics(
                        research_task=run["research_task"],
                        experiment_spec=run["experiment_spec"],
                        tool_parameters=run["tool_parameters"],
                        execution_receipt=fake_rec,
                        telemetry_envelope=fake_tel,
                        input_artifacts=run["input_artifacts"],
                        output_artifacts=tampered_out,
                    )

            # 1) Tampered holdout_f1
            m1 = json.loads(json.dumps(orig_m))
            m1["metrics"][0]["value"] = 0.42
            _check_tamper(m1, json.loads(json.dumps(orig_d)))

            # 2) Tampered split_leakage_detected
            m2 = json.loads(json.dumps(orig_m))
            m2["split_leakage_detected"] = True
            _check_tamper(m2, json.loads(json.dumps(orig_d)))

            # 3) Tampered out_of_distribution
            m3 = json.loads(json.dumps(orig_m))
            m3["out_of_distribution"] = True
            _check_tamper(m3, json.loads(json.dumps(orig_d)))

            # 4) Tampered input_files SHA-256
            d4 = json.loads(json.dumps(orig_d))
            d4["input_files"][0]["sha256"] = "0" * 64
            _check_tamper(json.loads(json.dumps(orig_m)), d4)

            # 5) Tampered handler_source_sha256
            d5 = json.loads(json.dumps(orig_d))
            d5["handler_source_sha256"] = "f" * 64
            _check_tamper(json.loads(json.dumps(orig_m)), d5)

            # 6) Tampered worker_entrypoint_sha256
            d6 = json.loads(json.dumps(orig_d))
            d6["worker_entrypoint_sha256"] = "e" * 64
            _check_tamper(json.loads(json.dumps(orig_m)), d6)

            # 7) Tampered experiment_metrics_output_sha256 cross-binding
            d7 = json.loads(json.dumps(orig_d))
            d7["experiment_metrics_output_sha256"] = "d" * 64
            _check_tamper(json.loads(json.dumps(orig_m)), d7, rebind_sha=False)

            # 8) Tampered ExecutionReceipt.output_digest without changing artifacts
            bad_rec = {**run["execution_receipt"], "output_digest": "c" * 64}
            with self.assertRaisesRegex(PermissionError, "hv2_verifier_output_digest_mismatch"):
                verify_handler_v2_evidence_diagnostics(
                    research_task=run["research_task"],
                    experiment_spec=run["experiment_spec"],
                    tool_parameters=run["tool_parameters"],
                    execution_receipt=bad_rec,
                    telemetry_envelope=run["telemetry_envelope"],
                    input_artifacts=run["input_artifacts"],
                    output_artifacts=run["output_artifacts"],
                )

            # 9) P1 trust boundary: public verifier MUST NOT accept caller-controlled pin overrides
            sig_params = set(inspect.signature(verify_handler_v2_evidence_diagnostics).parameters.keys())
            self.assertNotIn("expected_linux_entrypoint_sha256", sig_params)
            self.assertNotIn("expected_windows_entrypoint_sha256", sig_params)
            for override_kw in ("expected_linux_entrypoint_sha256", "expected_windows_entrypoint_sha256"):
                with self.assertRaises(TypeError):
                    verify_handler_v2_evidence_diagnostics(
                        research_task=run["research_task"],
                        experiment_spec=run["experiment_spec"],
                        tool_parameters=run["tool_parameters"],
                        execution_receipt=run["execution_receipt"],
                        telemetry_envelope=run["telemetry_envelope"],
                        input_artifacts=run["input_artifacts"],
                        output_artifacts=run["output_artifacts"],
                        **{override_kw: "e" * 64},
                    )

    # ------------------------------------------------------------------
    # HV2-12: Single-receipt continuity & substitution/mutation rejection
    # ------------------------------------------------------------------
    def test_hv2_12_single_receipt_continuity_and_substitution_rejection(self) -> None:
        """HV2-12: Substituting receipt R2 or mutating outputs/digests breaks lineage fail-closed at S4 & S5."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        with _clean_tempdir("hv2_12_") as tmp:
            r1 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(),
                seed=101, execution_id="EXEC-HV2-12-R1", nonce_hex="ac01" * 8,
            )
            r2 = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(holdout_labels=[0, 1, 0, 1, 0, 1, 0, 1]),
                seed=202, execution_id="EXEC-HV2-12-R2", nonce_hex="ac02" * 8,
            )
            self.assertTrue(r1["s3_res"].execution_succeeded)
            self.assertTrue(r2["s3_res"].execution_succeeded)
            self.assertNotEqual(jcs_sha256(r1["execution_receipt"]), jcs_sha256(r2["execution_receipt"]))

            # 1) Substituting R2 receipt into R1 bundle MUST fail S4-A IndependentCritic closed!
            critic = IndependentCritic(
                reviewer_identity="W5-CRITIC-1",
                critic_private_key_seed_hex=keys["critic"]["priv"],
                trust_bundle=trust["s4_tb"],
                pinned_trust_root_pubkeys=trust["s4_roots"],
                policy=CriticPolicy(min_control_margin=0.0),
                critic_code_revision=CRITIC_CODE_REV,
            )
            with self.assertRaises((PermissionError, ValueError)):
                critic.review_execution(
                    critic_report_id="CRIT-HV2-12-SUB",
                    research_task=r1["research_task"],
                    hypothesis_set=r1["hypothesis_set"],
                    evidence_bundle=r1["evidence_bundle"],
                    experiment_spec=r1["experiment_spec"],
                    manifest=r1["manifest"],
                    execution_receipt=r2["execution_receipt"],
                    raw_provenance_receipt=r1["raw_provenance_receipt"],
                    telemetry_envelope=r1["telemetry_envelope"],
                    source_actor_provenance=r1["source_actor_provenance"],
                    recording_provenance=r1["recording_provenance"],
                    input_artifacts=r1["input_artifacts"],
                    output_artifacts=r1["output_artifacts"],
                    expected_authorization_digest=jcs_sha256(r1["authorization"]),
                    expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    expected_executor_id="W5-EXECUTOR-1",
                    author_id=r1["hypothesis_set"]["author_id"],
                    issued_by="W5-AUTHORIZER-1",
                )

            # 2) Swapping R2 output_artifacts into R1 bundle MUST fail S4-A closed!
            with self.assertRaises((PermissionError, ValueError)):
                critic.review_execution(
                    critic_report_id="CRIT-HV2-12-SWAP",
                    research_task=r1["research_task"],
                    hypothesis_set=r1["hypothesis_set"],
                    evidence_bundle=r1["evidence_bundle"],
                    experiment_spec=r1["experiment_spec"],
                    manifest=r1["manifest"],
                    execution_receipt=r1["execution_receipt"],
                    raw_provenance_receipt=r1["raw_provenance_receipt"],
                    telemetry_envelope=r1["telemetry_envelope"],
                    source_actor_provenance=r1["source_actor_provenance"],
                    recording_provenance=r1["recording_provenance"],
                    input_artifacts=r1["input_artifacts"],
                    output_artifacts=r2["output_artifacts"],
                    expected_authorization_digest=jcs_sha256(r1["authorization"]),
                    expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    expected_executor_id="W5-EXECUTOR-1",
                    author_id=r1["hypothesis_set"]["author_id"],
                    issued_by="W5-AUTHORIZER-1",
                )

            # 3) Positive R1 review -> S4-B VERIFIED_PROPOSAL, then tamper output_digest at S5-A T10 -> PermissionError
            critic_r1, c_res_r1, gate_r1, g_res_r1 = _run_s4_review_and_gate(
                run=r1, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-12-OK"
            )
            self.assertEqual(g_res_r1.decision_kind, "VERIFIED_PROPOSAL")

            upkb_db = tmp / "upkb_12.db"
            _seed_upkb_project_and_verifier(
                upkb_db, project_id="UNIVERSAL_AI_FACTORY",
                verifier_agent_id="W5-VERIFIER-1", verifier_pubkey_hex=keys["verifier"]["pub"],
            )
            upkb_before = upkb_db.read_bytes()
            staging_path = tmp / "staging_12.db"
            staging = W5S5PublicationStagingStore(staging_path)
            pub_pol = PublicationPolicy(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            prop_pol = ProposalPolicy(required_approval_policy_digest=pub_pol.digest)
            s5_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            tampered_bundle = {
                "research_task": r1["research_task"],
                "hypothesis_set": r1["hypothesis_set"],
                "evidence_bundle": r1["evidence_bundle"],
                "experiment_spec": r1["experiment_spec"],
                "manifest": r1["manifest"],
                "authorization": r1["authorization"],
                "execution_receipt": {**r1["execution_receipt"], "output_digest": "0" * 64},
                "raw_provenance_receipt": r1["raw_provenance_receipt"],
                "telemetry_envelope": r1["telemetry_envelope"],
                "source_actor_provenance": r1["source_actor_provenance"],
                "recording_provenance": r1["recording_provenance"],
                "input_artifacts": r1["input_artifacts"],
                "output_artifacts": r1["output_artifacts"],
            }
            fx_bad = {
                "keys": keys,
                "s5_tb": trust["s5_tb"],
                "pinned_roots": trust["s5_roots"],
                "critic": critic_r1,
                "gate_policy": gate_r1.policy,
                "bundle": tampered_bundle,
                "critic_res": c_res_r1,
                "gate_res": g_res_r1,
            }
            eng = _make_engine(fx_bad, policy=prop_pol, trust_bundle=trust["s5_tb"], staging_store=staging, clock=lambda: s5_ts)
            with self.assertRaises(PermissionError):
                _create_proposal_from_fx(eng, fx_bad, proposal_id="PROP-HV2-12-BAD")
            self.assertEqual(upkb_db.read_bytes(), upkb_before)
            self.assertEqual(_snapshot_sqlite_table_counts(staging_path)["w5_s5_proposals"], 0)

    # ------------------------------------------------------------------
    # HV2-13: Fail-closed propagation blocks S5-A/B/C with zero mutations
    # ------------------------------------------------------------------
    def test_hv2_13_fail_closed_propagation_blocks_publication_and_promotion(self) -> None:
        """HV2-13: Non-zero exit, leakage FAIL, OOD ABSTAIN, & negative-control fail block S5 with zero writes."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)

        with _clean_tempdir("hv2_13_") as tmp:
            upkb_db = tmp / "upkb_13.db"
            _seed_upkb_project_and_verifier(
                upkb_db, project_id="UNIVERSAL_AI_FACTORY",
                verifier_agent_id="W5-VERIFIER-1", verifier_pubkey_hex=keys["verifier"]["pub"],
            )
            upkb_before = upkb_db.read_bytes()
            staging_path = tmp / "staging_13.db"
            staging = W5S5PublicationStagingStore(staging_path)
            counts_before = _snapshot_sqlite_table_counts(staging_path)
            promo_ledger = W5S5PromotionLedgerStore(tmp / "promo_13.db")
            pub_pol = PublicationPolicy(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            prop_pol = ProposalPolicy(required_approval_policy_digest=pub_pol.digest)

            # Case A: Real sandbox Exit 92 (single-class train) -> verifier & S4 reject/refuse -> T10 blocked
            sc_rows = [(i, f"{0.1 + i * 0.01:.4f}", 1, f"ENT-{i:03d}", "technological") for i in range(1, 17)]
            r_exit = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/sc.csv": _csv_bytes(sc_rows)},
                execution_id="EXEC-HV2-13-EXIT", nonce_hex="ad01" * 8,
            )
            self.assertFalse(r_exit["s3_res"].execution_succeeded)
            with self.assertRaises(PermissionError):
                verify_handler_v2_evidence_diagnostics(
                    research_task=r_exit["research_task"],
                    experiment_spec=r_exit["experiment_spec"],
                    tool_parameters=r_exit["tool_parameters"],
                    execution_receipt=r_exit["execution_receipt"],
                    telemetry_envelope=r_exit["telemetry_envelope"],
                    input_artifacts=r_exit["input_artifacts"],
                    output_artifacts=r_exit["output_artifacts"],
                )

            # Case B: Real sandbox OOD -> S4 ABSTAIN -> T10 blocked with ZERO staging/UPKB rows
            r_ood = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files=_clean_v2_dataset(domain="technological", holdout_domain="biological"),
                domains=("technological", "biological"),
                execution_id="EXEC-HV2-13-OOD", nonce_hex="ad02" * 8,
            )
            c_ood, c_res_ood, g_ood, g_res_ood = _run_s4_review_and_gate(
                run=r_ood, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-13-OOD"
            )
            self.assertEqual(g_res_ood.decision_kind, "NON_VERIFICATION_AUDIT")

            # Case C: Negative-control failure (strictly positive min_control_margin=0.95 vs random/inverted holdout)
            inv_rows: list[tuple[Any, Any, Any, str, str]] = []
            for i in range(1, 25):
                y = i % 2
                x = 0.85 if y == 1 else 0.15
                inv_rows.append((i, f"{x:.4f}", y, f"ENT-TR-{i:03d}", "technological"))
            for j, y in enumerate([1, 0, 1, 0, 1, 0, 1, 0], start=1):
                # Deliberately inverted x on holdout -> holdout_f1 = 0.0 < negative_control_f1!
                x = 0.15 if y == 1 else 0.85
                inv_rows.append((24 + j, f"{x:.4f}", y, f"ENT-HO-{j:03d}", "technological"))
            r_nc = _stage_and_run_real_v2_sandbox(
                work_dir=tmp, keys=keys, trust=trust, ts=ts,
                dataset_files={"data/nc_fail.csv": _csv_bytes(inv_rows)},
                execution_id="EXEC-HV2-13-NC", nonce_hex="ad03" * 8,
            )
            c_nc, c_res_nc, g_nc, g_res_nc = _run_s4_review_and_gate(
                run=r_nc, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-13-NC"
            )
            self.assertEqual(c_res_nc.critic_report["recommendation"], "REJECT")
            self.assertEqual(g_res_nc.decision_kind, "NON_VERIFICATION_AUDIT")

            s5_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            for tag, run_obj, crit_o, cres_o, gate_o, gres_o in (
                ("OOD", r_ood, c_ood, c_res_ood, g_ood, g_res_ood),
                ("NC", r_nc, c_nc, c_res_nc, g_nc, g_res_nc),
            ):
                fx = {
                    "keys": keys,
                    "s5_tb": trust["s5_tb"],
                    "pinned_roots": trust["s5_roots"],
                    "critic": crit_o,
                    "gate_policy": gate_o.policy,
                    "bundle": {
                        "research_task": run_obj["research_task"],
                        "hypothesis_set": run_obj["hypothesis_set"],
                        "evidence_bundle": run_obj["evidence_bundle"],
                        "experiment_spec": run_obj["experiment_spec"],
                        "manifest": run_obj["manifest"],
                        "authorization": run_obj["authorization"],
                        "execution_receipt": run_obj["execution_receipt"],
                        "raw_provenance_receipt": run_obj["raw_provenance_receipt"],
                        "telemetry_envelope": run_obj["telemetry_envelope"],
                        "source_actor_provenance": run_obj["source_actor_provenance"],
                        "recording_provenance": run_obj["recording_provenance"],
                        "input_artifacts": run_obj["input_artifacts"],
                        "output_artifacts": run_obj["output_artifacts"],
                    },
                    "critic_res": cres_o,
                    "gate_res": gres_o,
                }
                eng = _make_engine(fx, policy=prop_pol, trust_bundle=trust["s5_tb"], staging_store=staging, clock=lambda: s5_ts)
                with self.assertRaises(PermissionError):
                    _create_proposal_from_fx(eng, fx, proposal_id=f"PROP-HV2-13-{tag}")

            self.assertEqual(_snapshot_sqlite_table_counts(staging_path), counts_before)
            self.assertEqual(upkb_db.read_bytes(), upkb_before)
            self.assertEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 0)

            # Prove derived safety flags from real OOD & negative-control fail diagnostics also block PromotionEvaluator!
            promo_pol_13 = PromotionPolicy(
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                require_canary_stage=True,
                max_brier=0.25,
                min_protected_domain_score=0.70,
            )
            eval_13 = PromotionEvaluator(
                promotion_evaluator_id="W5-PROMO-EVAL-1",
                promotion_evaluator_private_key_seed_hex=keys["promotion_evaluator"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                policy=promo_pol_13,
                ledger_store=W5S5PromotionLedgerStore(tmp / "promo_13_neg_eval.db"),
                clock=lambda: s5_ts,
            )
            cand_dig_13 = _sha(b"hv2-13-candidate-blocked")
            champ_dig_13 = _sha(b"hv2-13-champion-stable")
            c_prov_13 = sign_candidate_artifact_provenance(
                provenance_id="CPROV-HV2-13-BLK",
                project_id="UNIVERSAL_AI_FACTORY",
                change_domain="models",
                target_component="world_transition_scorer_hv2",
                candidate_digest=cand_dig_13,
                source_revision=SOURCE_REV_40,
                candidate_author_id="W5-CANDIDATE-AUTHOR-1",
                candidate_author_private_key_seed_hex=keys["candidate_author"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                created_at=s5_ts,
            )
            for tag, run_obj, cres_o, gres_o in (
                ("OOD", r_ood, c_res_ood, g_res_ood),
                ("NC", r_nc, c_res_nc, g_res_nc),
            ):
                d_obs = json.loads(run_obj["output_artifacts"]["evidence_diagnostics.json"].decode("utf-8"))
                m_obs = json.loads(run_obj["output_artifacts"]["experiment_metrics_output.json"].decode("utf-8"))
                nc_ok, ood_ok, safe_ok = _derive_promotion_safety_flags(
                    evidence_diagnostics=d_obs,
                    metrics_output=m_obs,
                    critic_check_results=dict(cres_o.critic_review_envelope["check_results"]),
                    verifier_passed=True,
                    gate_decision_kind=gres_o.decision_kind,
                    decision_verdict=gres_o.verdict,
                )
                if tag == "OOD":
                    self.assertFalse(ood_ok)
                else:
                    self.assertFalse(nc_ok)
                self.assertFalse(safe_ok)
                blocked_eval = eval_13.evaluate_candidate(
                    promotion_id=f"PROMO-HV2-13-{tag}-BLK",
                    project_id="UNIVERSAL_AI_FACTORY",
                    candidate_provenance=c_prov_13,
                    champion_digest=champ_dig_13,
                    target_stage="PROMOTED_ACTIVE",
                    brier_mode="probabilistic",
                    evaluation_manifest={
                        "manifest_sha256": _sha(f"hv2-13-{tag}-manifest".encode("utf-8")),
                        "dataset_fingerprint": run_obj["dataset_fingerprint"],
                        "seed": 101,
                        "candidate_brier": float(d_obs["model_diagnostics"]["brier_score"]),
                        "champion_brier": 0.18,
                    },
                    domain_metrics={
                        "technological_holdout": {
                            "champion_score": 0.85,
                            "candidate_score": float(d_obs["model_diagnostics"]["holdout_f1"]),
                            "protected": True,
                        },
                        "safety_guardrails": {
                            "champion_score": 0.95,
                            "candidate_score": 0.96,
                            "protected": True,
                        },
                    },
                    baseline_eval_digest=_sha(b"hv2-13-baseline"),
                    control_eval_digest=jcs_sha256(d_obs),
                    holdout_eval_digest=jcs_sha256(m_obs),
                    isolated_trial_receipt_digest=jcs_sha256(run_obj["execution_receipt"]),
                    negative_control_passed=nc_ok,
                    ood_check_passed=ood_ok,
                    safety_bypass_tests_passed=safe_ok,
                    post_switch_verifier_id="W5-POST-SWITCH-VER-1",
                    approval_attestation_id=f"PATT-HV2-13-{tag}",
                )
                self.assertFalse(blocked_eval.eligible)
                self.assertNotEqual(blocked_eval.outcome, "ELIGIBLE_FOR_PROMOTION")
            self.assertEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 0)

    # ------------------------------------------------------------------
    # HV2-14: Legacy v1 regression & frozen boundaries
    # ------------------------------------------------------------------
    def test_hv2_14_v1_regression_and_frozen_boundaries(self) -> None:
        """HV2-14: Legacy v1 still yields honest ABSTAIN, DEFAULT registry & evidence_mode='v1' untouched, validate_upkb PASS."""
        # 1. Frozen DEFAULT_TOOL_ALLOWLIST_REGISTRY MUST NOT contain Handler v2
        self.assertNotIn(HANDLER_V2_TOOL_ID, DEFAULT_TOOL_ALLOWLIST_REGISTRY.entries)
        self.assertIn("scientific_center.chronological_holdout_eval", DEFAULT_TOOL_ALLOWLIST_REGISTRY.entries)
        self.assertIn(HANDLER_V2_TOOL_ID, W5_S3_HANDLER_V2_TOOL_REGISTRY.entries)
        self.assertIn("scientific_center.chronological_holdout_eval", W5_S3_HANDLER_V2_TOOL_REGISTRY.entries)

        # 2. PipelineConfig.evidence_mode default remains "v1"
        self.assertEqual(
            PipelineConfig(
                query="verify v1 default",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT / "tmp_out",
            ).evidence_mode,
            "v1",
        )

        # 3. Legacy v1 executes cleanly in real OS sandbox and forces honest S4 ABSTAIN
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        lines = ["ts,x,y"]
        for i in range(1, 25):
            y = i % 2
            x = (0.86 + (i % 5) * 0.02) if y == 1 else (0.10 + (i % 5) * 0.02)
            lines.append(f"{i},{x:.2f},{y}")
        for j, y in enumerate([1, 0, 1, 0, 1, 0, 1, 0], start=1):
            x = 0.92 if y == 1 else 0.10
            lines.append(f"{24 + j},{x:.2f},{y}")
        v1_ds = {"data/legacy_v1.csv": ("\n".join(lines) + "\n").encode("utf-8")}

        with _clean_tempdir("hv2_14_") as tmp:
            ds_dir = tmp / "v1_ds"
            (ds_dir / "data").mkdir(parents=True, exist_ok=True)
            (ds_dir / "data/legacy_v1.csv").write_bytes(v1_ds["data/legacy_v1.csv"])
            ds_man, ds_fp = compute_canonical_dataset_manifest(v1_ds)

            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Verify legacy v1 still produces honest ABSTAIN.",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-V1", "metric": "holdout_f1", "threshold": 0.50, "direction": "gte"},
                    ),
                    budget={"max_wall_seconds": 30.0, "max_experiments": 2, "max_cost_usd": 0.0},
                    created_by="W5-PLANNER-1",
                    seed=101,
                    created_at=ts["task_ts"],
                )
            )
            task = s1.planned.task
            hset = s1.hypotheses.hypothesis_set
            target_hyp = hset["hypotheses"][0]["hypothesis_id"]
            s2_store = EphemeralW5S2Store(tmp / "s2_v1.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-V1-REG",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.v1reg",
                            observed_at=ts["obs_ts"],
                            content_sha256=_sha(b"v1 reg src"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.v1reg"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-V1-REG",
                            source_id="SRC-V1-REG",
                            evidence_role="supports",
                            excerpt="Legacy v1 regression test.",
                            locator="sec:v1",
                            artifact_sha256=_sha(b"v1 reg ev"),
                            hypothesis_id=target_hyp,
                        ),
                    ),
                    seed=101,
                    assembled_at=ts["asm_ts"],
                )
            ).bundle
            v1_params = {"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"}
            spec = ExperimentScheduler(
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                store=s2_store,
            ).schedule_experiment(
                ExperimentScheduleRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    evidence_bundle=bundle,
                    target_hypothesis_id=target_hyp,
                    protocol_id="PROTO-V1-REG",
                    design_type="interventional",
                    steps=("Legacy v1 chronological holdout.",),
                    controls=(
                        {
                            "control_id": "CTRL-V1",
                            "control_kind": "negative_control",
                            "description": "Shuffled labels negative control.",
                        },
                    ),
                    metrics=({"metric_id": "MET-V1", "name": "holdout_f1", "unit": "ratio", "primary": True},),
                    dataset_fingerprint=ds_fp,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 384, "max_cost_usd": 0.0},
                    stop_conditions=("wall_seconds_exceeded",),
                    seed=101,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=v1_params,
                )
            ).spec
            rp = PlatformResourcePolicy(
                max_wall_seconds=30.0, max_memory_mb=512, max_cost_usd=0.0,
                max_cpu_seconds=20.0, max_processes=16,
                max_input_bytes=10 * 1024 * 1024, max_output_bytes=10 * 1024 * 1024,
            )
            man = build_execution_binding_manifest(
                research_task=task, hypothesis_set=hset, evidence_bundle=bundle, experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY, tool_parameters=v1_params,
                dataset_manifest_digest=jcs_sha256(ds_man), attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA, sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA, resource_policy_digest=rp.digest(),
            )
            auth = sign_execution_authorization(
                authorization_id="AUTH-V1-REG", nonce="ae01" * 8, issued_by="W5-AUTHORIZER-1",
                issued_at=ts["auth_iss"], expires_at=ts["auth_exp"], audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1", manifest=man, max_wall_seconds=15.0, max_memory_mb=384,
                max_cost_usd=0.0, authorization_policy_digest=AUTH_POL_SHA,
                key_id=keys["authorizer"]["kid"], authorizer_private_key_seed_hex=keys["authorizer"]["priv"],
            )
            sup = ControlledSandboxSupervisor(
                ledger=ExecutionLedgerStore(tmp / "s3_v1.sqlite3"), trust_bundle=trust["s3_tb"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY, platform_policy=rp,
                audience="factory.w5.sandbox.ci", executor_id="W5-EXECUTOR-1", attestor_id="W5-ATTESTOR-1",
                attestor_key_id=keys["attestor"]["kid"], attestor_private_key_seed_hex=keys["attestor"]["priv"],
                provenance_issuer_id="W5-PROV-ISSUER-1",
                provenance_issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            )
            s3_v1 = sup.execute_authorized_experiment(
                execution_id="EXEC-V1-REG", authorization=auth, manifest=man, experiment_spec=spec,
                dataset_source_dir=ds_dir, author_id=hset["author_id"],
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertTrue(s3_v1.execution_succeeded, s3_v1.sandbox_result.stderr)
            self.assertIn("metrics.json", s3_v1.sandbox_result.output_artifacts)

            src_prov = sign_source_actor_provenance(
                evidence_bundle=bundle,
                entries=[
                    {
                        "source_id": src["source_id"],
                        "content_sha256": src["content_sha256"],
                        "source_actor_id": "W5-V1-SRC",
                        "actor_role": "source_author",
                    }
                    for src in bundle["sources"]
                ],
                issuer_agent_id="W5-PROV-ISSUER-1",
                issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
                issued_at=ts["asm_ts"],
            )
            rec_prov = sign_execution_recording_provenance(
                execution_receipt=s3_v1.execution_receipt,
                raw_provenance_receipt=s3_v1.raw_provenance_receipt,
                recording_actor_id="W5-V1-REC",
                recorded_at=s3_v1.execution_receipt["finished_at"],
                issuer_agent_id="W5-PROV-ISSUER-1",
                issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            )
            critic = IndependentCritic(
                reviewer_identity="W5-CRITIC-1", critic_private_key_seed_hex=keys["critic"]["priv"],
                trust_bundle=trust["s4_tb"], pinned_trust_root_pubkeys=trust["s4_roots"],
                policy=CriticPolicy(min_control_margin=0.0), critic_code_revision=CRITIC_CODE_REV,
            )
            c_v1 = critic.review_execution(
                critic_report_id="CRIT-V1-REG", research_task=task, hypothesis_set=hset,
                evidence_bundle=bundle, experiment_spec=spec, manifest=man,
                execution_receipt=s3_v1.execution_receipt, raw_provenance_receipt=s3_v1.raw_provenance_receipt,
                telemetry_envelope=s3_v1.telemetry_envelope, source_actor_provenance=src_prov,
                recording_provenance=rec_prov, input_artifacts=v1_ds,
                output_artifacts=s3_v1.sandbox_result.output_artifacts,
                expected_authorization_digest=jcs_sha256(auth), expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                expected_attestor_id="W5-ATTESTOR-1", expected_executor_id="W5-EXECUTOR-1",
                author_id=hset["author_id"], issued_by="W5-AUTHORIZER-1",
            )
            self.assertEqual(c_v1.critic_report["recommendation"], "ABSTAIN")

        # 4. Frozen UPKB validator passes
        val_proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(val_proc.returncode, 0, f"validate_upkb.py failed: {val_proc.stdout}\n{val_proc.stderr}")

    # ------------------------------------------------------------------
    # HV2-15: ZERO-SYNTHETIC SINGLE-RECEIPT REAL OS SANDBOX E2E -> T11 -> PROMOTION + ROLLBACK
    # ------------------------------------------------------------------
    def test_hv2_15_live_single_receipt_real_os_sandbox_e2e_to_promotion_rollback(self) -> None:
        """HV2-15: Zero synthetic evidence — ONE live OS sandbox receipt R1 flows S1->S2->S3->Verifier->S4->T10->T11->Promotion->Rollback."""
        keys = _make_s5_keys(_make_key_bundle())
        ts = _live_timestamps()
        trust = _make_live_trust_stack(keys, ts)
        ds = _clean_v2_dataset()

        with _clean_tempdir("hv2_15_single_receipt_e2e_") as tmp:
            # 1. LIVE REAL OS SANDBOX EXECUTION (Linux bubblewrap / Windows AppContainer) -> ONE ExecutionReceipt v1 (R1)
            run = _stage_and_run_real_v2_sandbox(
                work_dir=tmp,
                keys=keys,
                trust=trust,
                ts=ts,
                dataset_files=ds,
                execution_id="EXEC-HV2-LIVE-SINGLE-1",
                nonce_hex="af15" * 8,
                seed=101,
            )
            self.assertTrue(run["s3_res"].execution_succeeded, run["s3_res"].sandbox_result.stderr)
            self.assertEqual(run["s3_res"].termination_reason, "COMPLETED")
            r1_receipt = run["execution_receipt"]
            r1_receipt_digest = jcs_sha256(r1_receipt)
            expected_host_os = "windows" if sys.platform == "win32" else "linux"
            self.assertEqual(r1_receipt["environment_manifest"]["os"], expected_host_os)
            self.assertEqual(r1_receipt["tool_identity"]["tool_id"], HANDLER_V2_TOOL_ID)
            self.assertEqual(r1_receipt["tool_identity"]["version"], HANDLER_V2_VERSION)
            self.assertEqual(r1_receipt["tool_identity"]["code_revision"], PINNED_HANDLER_V2_CODE_REVISION)

            # 2. Independent Read-Only Host Post-Verifier PASS on real R1 output artifacts
            hv2_ver = verify_handler_v2_evidence_diagnostics(
                research_task=run["research_task"],
                experiment_spec=run["experiment_spec"],
                tool_parameters=run["tool_parameters"],
                execution_receipt=r1_receipt,
                telemetry_envelope=run["telemetry_envelope"],
                input_artifacts=run["input_artifacts"],
                output_artifacts=run["output_artifacts"],
            )
            self.assertTrue(hv2_ver.verified)
            parsed_metrics = dict(hv2_ver.experiment_metrics_output)
            f1_obs = next(m["value"] for m in parsed_metrics["metrics"] if m["name"] == "holdout_f1")
            br_obs = next(m["value"] for m in parsed_metrics["metrics"] if m["name"] == "brier_score")
            self.assertGreaterEqual(f1_obs, 0.95)
            self.assertLessEqual(br_obs, 0.05)

            # 3. Frozen W5-S4-A IndependentCritic -> ALL 7 CANONICAL_CRITIC_CHECKS == PASS!
            critic, critic_res, gate, gate_res = _run_s4_review_and_gate(
                run=run, keys=keys, trust=trust, work_dir=tmp, critic_report_id="CRIT-HV2-15-LIVE"
            )
            self.assertEqual(critic_res.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")
            check_results = critic_res.critic_review_envelope["check_results"]
            self.assertEqual(set(check_results.keys()), set(CANONICAL_CRITIC_CHECKS))
            for chk_name in CANONICAL_CRITIC_CHECKS:
                self.assertEqual(check_results[chk_name], "PASS", f"{chk_name} was not PASS: {check_results!r}")

            # 4. Frozen W5-S4-B IndependentVerificationGate -> VERIFIED_PROPOSAL + Ed25519 VerificationAttestation v1
            self.assertEqual(gate_res.decision_kind, "VERIFIED_PROPOSAL")
            self.assertEqual(gate_res.verdict, "VERIFIED")
            self.assertIsNotNone(gate_res.verification_attestation)

            now_s5 = datetime.now(timezone.utc).replace(microsecond=0)
            s5_now_iso = (now_s5 + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
            s5_auth_iss = now_s5.isoformat().replace("+00:00", "Z")
            s5_auth_exp = (now_s5 + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
            s5_rev_iso = (now_s5 + timedelta(seconds=2)).isoformat().replace("+00:00", "Z")

            v_dec = VerificationDecisionVerifier(
                trust_bundle=trust["s4_tb"],
                pinned_trust_root_pubkeys=trust["s4_roots"],
                policy=gate.policy,
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
                clock=lambda: s5_now_iso,
            ).verify(
                decision_envelope=gate_res.decision_envelope,
                verification_attestation=gate_res.verification_attestation,
                research_task=run["research_task"],
                hypothesis_set=run["hypothesis_set"],
                evidence_bundle=run["evidence_bundle"],
                experiment_spec=run["experiment_spec"],
                manifest=run["manifest"],
                execution_receipt=r1_receipt,
                raw_provenance_receipt=run["raw_provenance_receipt"],
                telemetry_envelope=run["telemetry_envelope"],
                source_actor_provenance=run["source_actor_provenance"],
                recording_provenance=run["recording_provenance"],
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                expected_input_digest=r1_receipt["input_digest"],
                expected_output_digest=r1_receipt["output_digest"],
                input_artifacts=run["input_artifacts"],
                output_artifacts=run["output_artifacts"],
            )
            self.assertEqual(v_dec.verdict, "VERIFIED")

            # 5. Frozen W5-S5-A (T10) KnowledgeProposalEngine in isolated staging ONLY (UPKB byte-unchanged!)
            upkb_db = tmp / "authoritative_upkb_hv2_15.db"
            _seed_upkb_project_and_verifier(
                upkb_db,
                project_id="UNIVERSAL_AI_FACTORY",
                verifier_agent_id="W5-VERIFIER-1",
                verifier_pubkey_hex=keys["verifier"]["pub"],
            )
            upkb_bytes_before = upkb_db.read_bytes()
            staging = W5S5PublicationStagingStore(tmp / "w5_s5_staging_hv2_15.db")
            pub_policy = PublicationPolicy(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            prop_policy = ProposalPolicy(required_approval_policy_digest=pub_policy.digest)

            fx_live = {
                "keys": keys,
                "s3_tb": trust["s3_tb"],
                "s4_tb": trust["s4_tb"],
                "s5_tb": trust["s5_tb"],
                "pinned_roots": trust["s5_roots"],
                "bundle": {
                    "research_task": run["research_task"],
                    "hypothesis_set": run["hypothesis_set"],
                    "evidence_bundle": run["evidence_bundle"],
                    "experiment_spec": run["experiment_spec"],
                    "manifest": run["manifest"],
                    "authorization": run["authorization"],
                    "execution_receipt": r1_receipt,
                    "raw_provenance_receipt": run["raw_provenance_receipt"],
                    "telemetry_envelope": run["telemetry_envelope"],
                    "source_actor_provenance": run["source_actor_provenance"],
                    "recording_provenance": run["recording_provenance"],
                    "input_artifacts": run["input_artifacts"],
                    "output_artifacts": run["output_artifacts"],
                },
                "critic": critic,
                "critic_res": critic_res,
                "gate_policy": gate.policy,
                "gate": gate,
                "gate_res": gate_res,
            }
            engine = _make_engine(
                fx_live,
                policy=prop_policy,
                trust_bundle=trust["s5_tb"],
                staging_store=staging,
                clock=lambda: s5_now_iso,
            )
            cand_v1 = _default_candidate(version=1)
            cand_v1["object_value"] = (
                f"live_single_receipt_hv2_f1={f1_obs:.6f} brier={br_obs:.6f} exec={r1_receipt['execution_id']}"
            )
            prop_v1 = _create_proposal_from_fx(
                engine,
                fx_live,
                proposal_id="PROP-HV2-15-V1",
                operation_kind="ASSERT_NEW",
                assertion_candidate=cand_v1,
            )
            self.assertEqual(prop_v1.operation_kind, "ASSERT_NEW")
            self.assertEqual(upkb_db.read_bytes(), upkb_bytes_before)

            # 6. Frozen W5-S5-B (T11) UPKBSQLBridge on real 0001-0006 DB: ASSERT_NEW -> SUPERSEDE -> COMPENSATE_RETRACT
            ctx = W5S5BridgeExecutorContext(
                bridge_executor_id="W5-BRIDGE-EXEC-1",
                bridge_executor_private_key_seed_hex=keys["bridge_executor"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                publication_policy=pub_policy,
                proposal_policy=prop_policy,
                verification_gate_policy=gate.policy,
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
                staging_store=staging,
                clock=lambda: s5_now_iso,
            )
            bridge = UPKBSQLBridge(
                upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys={"W5-VERIFIER-1": keys["verifier"]["pub"]},
            )

            def _pub(prop_res: Any, *, auth_id: str, nonce_hex: str) -> Any:
                p_auth = sign_publication_authorization(
                    authorization_id=auth_id,
                    nonce=nonce_hex,
                    proposal_envelope=prop_res.proposal_envelope,
                    bridge_executor_id="W5-BRIDGE-EXEC-1",
                    publication_policy=pub_policy,
                    g5_proof_digest=G5_PROOF_SHA,
                    g6_proof_digest=G6_PROOF_SHA,
                    publication_authorizer_id="W5-PUB-AUTHORIZER-1",
                    publication_authorizer_private_key_seed_hex=keys["publication_authorizer"]["priv"],
                    trust_bundle=trust["s5_tb"],
                    issued_at=s5_auth_iss,
                    expires_at=s5_auth_exp,
                )
                return bridge.publish_authorized_proposal(
                    executor_ctx=ctx,
                    knowledge_write_proposal=prop_res.knowledge_write_proposal,
                    proposal_envelope=prop_res.proposal_envelope,
                    publication_authorization=p_auth,
                    decision_envelope=gate_res.decision_envelope,
                    verification_attestation=gate_res.verification_attestation,
                    research_task=run["research_task"],
                    hypothesis_set=run["hypothesis_set"],
                    evidence_bundle=run["evidence_bundle"],
                    experiment_spec=run["experiment_spec"],
                    manifest=run["manifest"],
                    execution_receipt=r1_receipt,
                    raw_provenance_receipt=run["raw_provenance_receipt"],
                    telemetry_envelope=run["telemetry_envelope"],
                    source_actor_provenance=run["source_actor_provenance"],
                    recording_provenance=run["recording_provenance"],
                    critic_report=critic_res.critic_report,
                    critic_review_envelope=critic_res.critic_review_envelope,
                    expected_input_digest=r1_receipt["input_digest"],
                    expected_output_digest=r1_receipt["output_digest"],
                    input_artifacts=run["input_artifacts"],
                    output_artifacts=run["output_artifacts"],
                )

            pub_v1 = _pub(prop_v1, auth_id="PAUTH-HV2-15-V1", nonce_hex="b1" * 16)
            self.assertEqual(pub_v1.published_version, 1)
            v_pub_rec = PublicationReceiptVerifier(
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                clock=lambda: s5_now_iso,
            ).verify(receipt=pub_v1.publication_receipt)
            self.assertEqual(v_pub_rec["proposal_id"], "PROP-HV2-15-V1")

            cand_v2 = _default_candidate(version=2, supersedes_assertion_id=pub_v1.published_assertion_id)
            cand_v2["object_value"] = f"refined_live_single_receipt_hv2_f1={f1_obs:.6f}"
            prop_v2 = _create_proposal_from_fx(
                engine, fx_live, proposal_id="PROP-HV2-15-V2", operation_kind="SUPERSEDE_REVISION",
                assertion_candidate=cand_v2, expected_active_version=1,
                expected_active_assertion_id=pub_v1.published_assertion_id,
            )
            pub_v2 = _pub(prop_v2, auth_id="PAUTH-HV2-15-V2", nonce_hex="b2" * 16)
            self.assertEqual(pub_v2.published_version, 2)

            cand_v3 = _default_candidate(version=3, supersedes_assertion_id=pub_v2.published_assertion_id)
            cand_v3["object_value"] = "retracted_after_live_hv2_e2e_audit"
            prop_v3 = _create_proposal_from_fx(
                engine, fx_live, proposal_id="PROP-HV2-15-V3", operation_kind="COMPENSATE_RETRACT",
                assertion_candidate=cand_v3, target_status="retracted", target_category="retracted",
                expected_active_version=2, expected_active_assertion_id=pub_v2.published_assertion_id,
            )
            pub_v3 = _pub(prop_v3, auth_id="PAUTH-HV2-15-V3", nonce_hex="b3" * 16)
            self.assertEqual(pub_v3.published_version, 3)

            integ = verify_upkb_world_integrity(upkb_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=trust["s5_tb"])
            self.assertTrue(integ.ok)
            self.assertEqual(integ.verified_schema_objects, len(UPKB_DDL_MANIFEST_V0006))
            self.assertEqual(integ.world_events_count, 3)
            self.assertEqual(integ.world_assertions_count, 3)

            # 7. Frozen W5-S5-C Promotion Gate bound to SAME single real receipt R1 -> SHADOW -> CANARY -> ACTIVE -> ROLLBACK
            champion_bytes = b"champion-scorer-hv2-stable"
            candidate_bytes = f"candidate-scorer-hv2-live-f1={f1_obs:.6f}-brier={br_obs:.6f}".encode("utf-8")
            champion_digest = _sha(champion_bytes)
            candidate_digest = _sha(candidate_bytes)

            active_path = tmp / "active_scorer.bin"
            canary_path = tmp / "canary_scorer.bin"
            candidate_path = tmp / "candidate_scorer.bin"
            active_path.write_bytes(champion_bytes)
            canary_path.write_bytes(champion_bytes)
            candidate_path.write_bytes(candidate_bytes)

            promo_ledger = W5S5PromotionLedgerStore(tmp / "promo_hv2_15.db")
            promo_policy = PromotionPolicy(
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                require_canary_stage=True,
                max_brier=0.25,
                min_protected_domain_score=0.70,
            )
            evaluator = PromotionEvaluator(
                promotion_evaluator_id="W5-PROMO-EVAL-1",
                promotion_evaluator_private_key_seed_hex=keys["promotion_evaluator"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                policy=promo_policy,
                ledger_store=promo_ledger,
                clock=lambda: s5_now_iso,
            )
            promo_gate = W5S5PromotionGate(
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                policy=promo_policy,
                ledger_store=promo_ledger,
                backup_dir=tmp / "champion_backups_hv2_15",
                receipt_signer_id="W5-POST-SWITCH-VER-1",
                receipt_signer_private_key_seed_hex=keys["post_switch_verifier"]["priv"],
                clock=lambda: s5_now_iso,
            )

            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)
            self.assertEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 0)

            c_prov = sign_candidate_artifact_provenance(
                provenance_id="CPROV-HV2-15-1",
                project_id="UNIVERSAL_AI_FACTORY",
                change_domain="models",
                target_component="world_transition_scorer_hv2",
                candidate_digest=candidate_digest,
                source_revision=SOURCE_REV_40,
                candidate_author_id="W5-CANDIDATE-AUTHOR-1",
                candidate_author_private_key_seed_hex=keys["candidate_author"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                created_at=s5_now_iso,
            )
            verify_candidate_artifact_provenance(
                candidate_provenance=c_prov,
                trust_bundle=trust["s5_tb"],
                expected_project_id="UNIVERSAL_AI_FACTORY",
                expected_candidate_digest=candidate_digest,
            )

            # Derive PromotionEvaluator safety booleans strictly from verified S3/S4 results (zero hardcoded True!)
            neg_ctrl_passed, ood_check_passed, safety_bypass_passed = _derive_promotion_safety_flags(
                evidence_diagnostics=dict(hv2_ver.evidence_diagnostics),
                metrics_output=parsed_metrics,
                critic_check_results=dict(check_results),
                verifier_passed=hv2_ver.verified,
                gate_decision_kind=gate_res.decision_kind,
                decision_verdict=v_dec.verdict,
            )
            self.assertTrue(neg_ctrl_passed)
            self.assertTrue(ood_check_passed)
            self.assertTrue(safety_bypass_passed)

            # Negative check: flipping verified OOD diagnostic blocks PromotionEvaluator before any switch!
            mutated_ood_diag = json.loads(json.dumps(hv2_ver.evidence_diagnostics))
            mutated_ood_diag["ood_diagnostics"]["out_of_distribution"] = True
            neg_nc_f, neg_ood_f, neg_safe_f = _derive_promotion_safety_flags(
                evidence_diagnostics=mutated_ood_diag,
                metrics_output=parsed_metrics,
                critic_check_results=dict(check_results),
                verifier_passed=hv2_ver.verified,
                gate_decision_kind=gate_res.decision_kind,
                decision_verdict=v_dec.verdict,
            )
            self.assertFalse(neg_ood_f)
            neg_eval_probe = PromotionEvaluator(
                promotion_evaluator_id="W5-PROMO-EVAL-1",
                promotion_evaluator_private_key_seed_hex=keys["promotion_evaluator"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                policy=promo_policy,
                ledger_store=W5S5PromotionLedgerStore(tmp / "promo_hv2_15_neg_probe.db"),
                clock=lambda: s5_now_iso,
            ).evaluate_candidate(
                promotion_id="PROMO-HV2-15-OOD-BLOCKED",
                project_id="UNIVERSAL_AI_FACTORY",
                candidate_provenance=c_prov,
                champion_digest=champion_digest,
                target_stage="PROMOTED_ACTIVE",
                brier_mode="probabilistic",
                evaluation_manifest={
                    "manifest_sha256": _sha(b"hv2-15-live-eval-manifest"),
                    "dataset_fingerprint": run["dataset_fingerprint"],
                    "seed": 101,
                    "candidate_brier": float(br_obs),
                    "champion_brier": 0.18,
                },
                domain_metrics={
                    "technological_holdout": {
                        "champion_score": 0.85,
                        "candidate_score": float(f1_obs),
                        "protected": True,
                    },
                    "safety_guardrails": {
                        "champion_score": 0.95,
                        "candidate_score": 0.96,
                        "protected": True,
                    },
                },
                baseline_eval_digest=_sha(b"hv2-15-baseline"),
                control_eval_digest=jcs_sha256(mutated_ood_diag),
                holdout_eval_digest=jcs_sha256(parsed_metrics),
                isolated_trial_receipt_digest=r1_receipt_digest,
                negative_control_passed=neg_nc_f,
                ood_check_passed=neg_ood_f,
                safety_bypass_tests_passed=neg_safe_f,
                post_switch_verifier_id="W5-POST-SWITCH-VER-1",
                approval_attestation_id="PATT-HV2-15-NEG",
            )
            self.assertFalse(neg_eval_probe.eligible)
            self.assertNotEqual(neg_eval_probe.outcome, "ELIGIBLE_FOR_PROMOTION")
            self.assertEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 0)

            eval_res = evaluator.evaluate_candidate(
                promotion_id="PROMO-HV2-15-1",
                project_id="UNIVERSAL_AI_FACTORY",
                candidate_provenance=c_prov,
                champion_digest=champion_digest,
                target_stage="PROMOTED_ACTIVE",
                brier_mode="probabilistic",
                evaluation_manifest={
                    "manifest_sha256": _sha(b"hv2-15-live-eval-manifest"),
                    "dataset_fingerprint": run["dataset_fingerprint"],
                    "seed": 101,
                    "candidate_brier": float(br_obs),
                    "champion_brier": 0.18,
                },
                domain_metrics={
                    "technological_holdout": {
                        "champion_score": 0.85,
                        "candidate_score": float(f1_obs),
                        "protected": True,
                    },
                    "safety_guardrails": {
                        "champion_score": 0.95,
                        "candidate_score": 0.96,
                        "protected": True,
                    },
                },
                baseline_eval_digest=_sha(b"hv2-15-baseline"),
                control_eval_digest=jcs_sha256(hv2_ver.evidence_diagnostics),
                holdout_eval_digest=jcs_sha256(parsed_metrics),
                isolated_trial_receipt_digest=r1_receipt_digest,
                negative_control_passed=neg_ctrl_passed,
                ood_check_passed=ood_check_passed,
                safety_bypass_tests_passed=safety_bypass_passed,
                post_switch_verifier_id="W5-POST-SWITCH-VER-1",
                approval_attestation_id="PATT-HV2-15-1",
            )
            self.assertTrue(eval_res.eligible)
            self.assertEqual(
                eval_res.governance_envelope["isolated_trial_receipt_digest"],
                r1_receipt_digest,
            )
            self.assertEqual(
                eval_res.governance_envelope["holdout_eval_digest"],
                jcs_sha256(parsed_metrics),
            )

            def _post_switch_verify(live_path: Path, ctx_arg: Any) -> Any:
                obs = hashlib.sha256(live_path.read_bytes()).hexdigest()
                return sign_post_switch_verification_attestation(
                    attestation_id=f"PSVATT-{ctx_arg['promotion_intent_id']}",
                    promotion_id=ctx_arg["promotion_id"],
                    promotion_intent_id=ctx_arg["promotion_intent_id"],
                    project_id=ctx_arg["project_id"],
                    target_stage=ctx_arg["target_stage"],
                    observed_active_sha256=obs,
                    expected_candidate_digest=ctx_arg["expected_candidate_digest"],
                    health_checks_passed=True,
                    conformance_checks_passed=True,
                    checks_digest=CHECKS_DIG,
                    post_switch_verifier_id="W5-POST-SWITCH-VER-1",
                    post_switch_verifier_private_key_seed_hex=keys["post_switch_verifier"]["priv"],
                    trust_bundle=trust["s5_tb"],
                    pinned_trust_root_pubkeys=trust["s5_roots"],
                    verified_at=s5_now_iso,
                )

            def _stage_promote(target_stage: str, target_path: Path, auth_id: str, nonce_hex: str) -> Any:
                pa = sign_promotion_authorization(
                    authorization_id=auth_id,
                    nonce=nonce_hex,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    target_stage=target_stage,
                    promotion_policy=promo_policy,
                    promotion_authorizer_id="W5-PROMO-AUTH-1",
                    promotion_authorizer_private_key_seed_hex=keys["promotion_authorizer"]["priv"],
                    trust_bundle=trust["s5_tb"],
                    pinned_trust_root_pubkeys=trust["s5_roots"],
                    issued_at=s5_auth_iss,
                    expires_at=s5_auth_exp,
                )
                return promo_gate.execute_promotion(
                    active_path=target_path,
                    candidate_artifact_path=candidate_path,
                    candidate_provenance=c_prov,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    promotion_authorization=pa,
                    post_switch_verify_fn=_post_switch_verify,
                )

            sh_res = _stage_promote("SHADOW_ISOLATED", active_path, "PAUTH-HV2-SH", "c1" * 16)
            self.assertEqual(sh_res.outcome, "SHADOW_ISOLATED")
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)

            can_res = _stage_promote("CANARY_BOUNDED", canary_path, "PAUTH-HV2-CAN", "c2" * 16)
            self.assertEqual(can_res.outcome, "CANARY_BOUNDED")
            self.assertEqual(_sha(canary_path.read_bytes()), candidate_digest)
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)

            act_res = _stage_promote("PROMOTED_ACTIVE", active_path, "PAUTH-HV2-ACT", "c3" * 16)
            self.assertEqual(act_res.outcome, "PROMOTED_ACTIVE")
            self.assertEqual(_sha(active_path.read_bytes()), candidate_digest)
            verify_promotion_receipt(
                promotion_receipt=act_res.promotion_receipt,
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                clock=lambda: s5_now_iso,
            )

            rev = sign_promotion_revocation(
                revocation_id="PREV-HV2-15-1",
                promotion_id="PROMO-HV2-15-1",
                promotion_intent_id=act_res.promotion_intent_id,
                project_id="UNIVERSAL_AI_FACTORY",
                expected_active_candidate_digest=candidate_digest,
                expected_champion_backup_sha256=champion_digest,
                reason="HV2-15 single-receipt E2E rollback verification",
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                promotion_authorizer_private_key_seed_hex=keys["promotion_authorizer"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                revoked_at=s5_rev_iso,
            )
            rev_res = promo_gate.revoke_promoted_artifact(promotion_revocation=rev)
            self.assertEqual(rev_res.outcome, "ROLLED_BACK_REVOCATION")
            self.assertEqual(rev_res.active_sha256, champion_digest)
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)
            self.assertGreaterEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 7)

            # Final frozen invariants
            self.assertTrue(
                verify_upkb_world_integrity(upkb_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=trust["s5_tb"]).ok
            )
            self.assertEqual(
                PipelineConfig(
                    query="post-hv2-15",
                    project_id="UNIVERSAL_AI_FACTORY",
                    upkb_root=ROOT / "UPKB",
                    output_dir=ROOT / "tmp_out",
                ).evidence_mode,
                "v1",
            )

    # ------------------------------------------------------------------
    # HV2-16: 16-node matrix governance & zero-exemption clean worktree
    # ------------------------------------------------------------------
    def test_hv2_16_conformance_matrix_governance_and_zero_exemption_clean_worktree(self) -> None:
        """HV2-16: Canonical 16-node mapping, anti-redirection, & zero-exemption clean-worktree enforcement."""
        specs = build_default_hv2_criterion_specs()
        self.assertEqual(len(specs), 16)
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_16_HV2_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 16)

        with _clean_tempdir("hv2_16_git_gov_") as td:
            env = dict(os.environ)
            env.update(
                {
                    "GIT_AUTHOR_NAME": "Factory Test",
                    "GIT_AUTHOR_EMAIL": "test@factory.local",
                    "GIT_COMMITTER_NAME": "Factory Test",
                    "GIT_COMMITTER_EMAIL": "test@factory.local",
                }
            )
            subprocess.run(["git", "init"], cwd=str(td), env=env, check=True, capture_output=True)
            (td / "hello.txt").write_text("clean\n", encoding="utf-8")
            (td / ".gitignore").write_text("ignored_secret.log\n", encoding="utf-8")
            subprocess.run(["git", "add", "hello.txt", ".gitignore"], cwd=str(td), env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(td), env=env, check=True, capture_output=True)

            # Missing criterion & redirection rejected
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix"):
                execute_w5_s3_handler_v2_conformance_matrix(repo_root=td, criterion_specs=specs[:-1])
            redirected = [dict(s) for s in specs]
            redirected[-1]["evidence_artifact"] = redirected[0]["evidence_artifact"]
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix.*redirected"):
                execute_w5_s3_handler_v2_conformance_matrix(repo_root=td, criterion_specs=redirected)

            # Mismatched HEAD rejected
            with self.assertRaisesRegex(ValueError, "git_revision_mismatch"):
                execute_w5_s3_handler_v2_conformance_matrix(repo_root=td, git_revision="0" * 40)

            # Zero-exemption dirty worktree checks: .txt, .py, .pyc, .gitignore-hidden, tracked edit
            for rel, payload in (
                ("stray.txt", b"untracked\n"),
                ("docs/stray.py", b"x = 1\n"),
                ("__pycache__/sneaky.cpython-312.pyc", b"\x00\x00bytecode"),
                ("ignored_secret.log", b"hidden\n"),
            ):
                p = td / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(payload)
                with self.assertRaisesRegex(ValueError, "git_worktree_dirty"):
                    execute_w5_s3_handler_v2_conformance_matrix(repo_root=td)
                p.unlink()
                if p.parent != td:
                    p.parent.rmdir()

            (td / "hello.txt").write_text("modified\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                execute_w5_s3_handler_v2_conformance_matrix(repo_root=td)


# ---------------------------------------------------------------------------
# Live Isolated 16-Unique-Node Matrix Execution From Committed Git HEAD
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for live 16-node W5-S3 Handler v2 matrix")
class TestW5S3HandlerV2Live16NodeMatrix(unittest.TestCase):
    """Live isolated Section 9 conformance matrix execution for ALL 16 criteria (`HV2-01`..`HV2-16`)."""

    def test_hv2_01_to_hv2_16_live_isolated_git_head_conformance_matrix(self) -> None:
        """Execute all 16 canonical HV2-01..HV2-16 nodes in 16 unique isolated Git HEAD subprocesses."""
        specs = build_default_hv2_criterion_specs()
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_16_HV2_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 16)

        report = execute_w5_s3_handler_v2_conformance_matrix(repo_root=ROOT)
        self.assertEqual(report["contract"], "factory.w5.s3-handler-v2-conformance-report")
        self.assertEqual(report["contract_version"], 1)
        self.assertEqual(report["total_criteria"], 16)
        self.assertEqual(report["unique_test_nodes"], 16)
        self.assertEqual(report["trust_tier"], "ci_same_host_supervisor")
        self.assertEqual(report["handler_source_sha256"], PINNED_HANDLER_V2_SOURCE_SHA256)
        self.assertEqual(
            report["handler_code_revision_scope"],
            "sandboxed_worker_handler_source_only_not_host_verifier",
        )
        self.assertEqual(report["live_linux_isolation_verified"], sys.platform == "linux")
        self.assertEqual(report["live_windows_isolation_verified"], sys.platform == "win32")
        self.assertTrue(report["single_receipt_real_e2e_verified"])
        self.assertTrue(report["strict_worktree_clean_verified"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertEqual(report["passed_criteria"], 16, f"Failed records: {report['records']}")
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["all_passed"], f"Matrix failed: {report['records']}")
        self.assertEqual(len(report["report_digest"]), 64)


if __name__ == "__main__":
    unittest.main()
