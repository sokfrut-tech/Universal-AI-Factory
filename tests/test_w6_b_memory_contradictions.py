"""W6-B Conformance Tests: EvidenceMemoryIndex, ExperienceRetriever & ContradictionEngine (W6-07..W6-12).

Verifies all 6 canonical Stage B criteria specified in `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`
plus every pre-implementation governance requirement:
- `W6-07`: `EvidenceMemoryIndex` & `W6MemoryStore` isolation — authoritative `0001–0006` UPKB rejection with zero bytes
  modified, full W5-S3/S4 cryptographic verification (TelemetryEnvelope v2 Ed25519 + `metrics -> artifact_manifests ->
  output_digest` chain + VerificationAttestation v1 + Handler v2 diagnostics), missing diagnostics rejection, and
  full unkeyed hash-chain rewrite defense (Ed25519 re-verification on every read).
- `W6-08`: Segregated 3-class indexing (`W6-I05`) — `verified_execution_evidence`, `negative_experience`
  (`CLOSED_REFUTED` & `CLOSED_ABSTAINED`), and `operational_failure_record` (`CLOSED_OPERATIONAL_FAILURE`).
- `W6-09`: `ExperienceRetriever` (`W6-I06`) & 31-schema `validate_upkb.py` PASS — `EXACT_CONTEXT_MATCH` (including
  compatible `query.constraints <= episode.constraints`, `equivalence_claim=True`, `context_deltas=[]`) vs
  `PARTIAL_CONTEXT_ANALOGY` (`equivalence_claim=False`, mandatory `context_deltas` and `applicability_warnings`) vs
  `excluded_incompatible_count`.
- `W6-10`: Cross-project memory, retrieval & contradiction isolation (`W6-I01`) — zero leakage across `project_id`.
- `W6-11`: `ContradictionEngine` 4-kind detection (`POLARITY_REVERSAL`, `DIRECT_NUMERIC_CONFLICT`,
  `DOMAIN_BOUNDARY_CONFLICT`, `TEMPORAL_DRIFT_CONFLICT`), insufficient-data abstention, non-destructive resolution
  (`W6-I07`, full `verify_preregistration_before_execution()` + `verify_execution_receipt_dag()` for discriminating
  experiments; strict verified domain/holdout/leakage proof for `SCOPED_TO_DISTINCT_DOMAINS`), and concurrent
  deduplication under `ThreadPoolExecutor` + `Barrier`.
- `W6-12`: Full `CONTESTED` lifecycle & outbox crash recovery — `CLOSED_OPERATIONAL_FAILURE` exclusion, missing-node
  rejection (never auto-creates node), simulated crash between `W6MemoryStore` and `W6ExperienceStore` + idempotent
  `reconcile_pending_graph_sync()`, holding `CONTESTED` across multiple `HIGH` contradictions and restoring
  `pre_contested_status` only after the last resolves, atomic CAS protection against clobbering `SUPERSEDED`/`REFUTED`
  (`SKIPPED_SUPERSEDED_STATE`), and direct SQLite tamper tests on ALL 5 tables of `W6MemoryStore`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scientific_center import (  # noqa: E402
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    HANDLER_V2_TOOL_ID,
    HANDLER_V2_VERSION,
    CognitiveEpisodeManager,
    ContradictionEngine,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceMemoryIndex,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExperienceQueryContext,
    ExperienceRetriever,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    HypothesisGraphEngine,
    IndependentCritic,
    IndependentVerificationGate,
    OriginIdentity,
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    W6ExperienceStore,
    W6MemoryStore,
    build_evidence_provenance_receipt,
    build_execution_binding_manifest,
    build_verified_artifact_bundle,
    compute_canonical_dataset_manifest,
    jcs_sha256,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_execution_telemetry_envelope,
    sign_preregistered_prediction,
    sign_source_actor_provenance,
    validate_w6b_contract,
)
from scientific_center.w5_execution_auth import _load_w5_contract_validator  # noqa: E402
from scientific_center.w6_episode_graph import GENESIS_EVENT_HASH  # noqa: E402
from scientific_center.w6_experience_memory import _compute_memory_event_hash  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
    SAMPLE_DATASET_FILES,
    SAMPLE_DATASET_FP,
    SANDBOX_POL_SHA,
    _sha,
)
from test_w5_s5a_knowledge_proposal import _create_migrated_upkb_db  # noqa: E402
from test_w5_s5c_promotion_gate import _clean_tempdir  # noqa: E402
from test_w6_a_episode_graph import (  # noqa: E402
    _make_episode_manager,
    _make_w6_test_env,
    _record_outcome_from_bundle,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


def _build_custom_w5_s4_bundle(
    *,
    env: dict[str, Any],
    work_dir: Path,
    signed_prediction_digest: str,
    execution_id: str,
    project_id: str = "UNIVERSAL_AI_FACTORY",
    domains: tuple[str, ...] = ("technological",),
    seed: int = 101,
    holdout_f1: float = 0.92,
    neg_ctrl_f1: float = 0.45,
    holdout_count: int = 8,
    split_leakage_detected: bool = False,
    out_of_distribution: bool = False,
    extra_metrics_fields: dict[str, Any] | None = None,
    execution_succeeded: bool = True,
    run_s4: bool = True,
) -> dict[str, Any]:
    """Build a genuine W5-S1 -> S2 -> S3 -> S4-A -> S4-B bundle supporting custom domains, metrics, holdout_count, and projects."""
    ts = env["ts"]
    w5_keys = env["w5_keys"]
    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question=f"Evaluate chronological holdout performance for {execution_id}?",
            project_id=project_id,
            allowed_projects=frozenset({project_id}),
            domains=domains,
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=({"criterion_id": "SC-W6B", "metric": "holdout_f1", "threshold": 0.65, "direction": "gte"},),
            budget={"max_wall_seconds": 60.0, "max_experiments": 2, "max_cost_usd": 0.0},
            created_by="W5-PLANNER-1",
            seed=seed,
            created_at=ts["task_ts"],
        )
    )
    task = s1.planned.task
    hset = s1.hypotheses.hypothesis_set
    target_hyp = hset["hypotheses"][0]["hypothesis_id"]

    s2_store = EphemeralW5S2Store(work_dir / f"s2_{execution_id}.sqlite3")
    bundle = EvidenceRouter(store=s2_store).route_evidence(
        EvidenceRouteRequest(
            research_task=task,
            hypothesis_set=hset,
            target_hypothesis_id=target_hyp,
            sources=(
                SourceCandidate(
                    source_id=f"SRC-{execution_id}",
                    project_id=project_id,
                    source_type="paper",
                    canonical_uri=f"https://doi.org/10.1234/factory.2026.{execution_id.lower()}",
                    observed_at=ts["obs_ts"],
                    content_sha256=_sha(f"src:{execution_id}:{project_id}".encode("utf-8")),
                    license_id="CC-BY-4.0",
                    origin=OriginIdentity(kind="doi", identifier=f"10.1234/factory.2026.{execution_id.lower()}"),
                ),
            ),
            evidence_items=(
                EvidenceItemCandidate(
                    evidence_id=f"EV-{execution_id}",
                    source_id=f"SRC-{execution_id}",
                    evidence_role="supports",
                    excerpt="Pre-registered W6-B experiment evidence.",
                    locator="sec:w6b",
                    artifact_sha256=_sha(f"ev:{execution_id}:{project_id}".encode("utf-8")),
                    hypothesis_id=target_hyp,
                ),
            ),
            seed=seed,
            assembled_at=ts["asm_ts"],
        )
    ).bundle

    tool_params = {"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"}
    spec = ExperimentScheduler(
        tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
        store=s2_store,
    ).schedule_experiment(
        ExperimentScheduleRequest(
            research_task=task,
            hypothesis_set=hset,
            evidence_bundle=bundle,
            target_hypothesis_id=target_hyp,
            protocol_id=f"PROTO-{execution_id}",
            design_type="interventional",
            steps=(
                f"Run deterministic chronological holdout evaluation with preregistered_prediction_digest={signed_prediction_digest}",
            ),
            controls=(
                {
                    "control_id": "CTRL-NEG-1",
                    "control_kind": "negative_control",
                    "description": "Shuffled labels negative control.",
                },
            ),
            metrics=({"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},),
            dataset_fingerprint=SAMPLE_DATASET_FP,
            budget={"max_wall_seconds": 15.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
            stop_conditions=("wall_seconds_exceeded",),
            seed=seed,
            allowlisted_tool_id="scientific_center.chronological_holdout_eval",
            tool_parameters=tool_params,
        )
    ).spec

    ds_man, _ = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)
    rp = PlatformResourcePolicy(
        max_wall_seconds=30.0,
        max_memory_mb=512,
        max_cost_usd=0.0,
        max_cpu_seconds=20.0,
        max_processes=16,
        max_input_bytes=10 * 1024 * 1024,
        max_output_bytes=10 * 1024 * 1024,
    )
    man = build_execution_binding_manifest(
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        experiment_spec=spec,
        tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
        tool_parameters=tool_params,
        dataset_manifest_digest=jcs_sha256(ds_man),
        attestor_id="W5-ATTESTOR-1",
        attestor_policy_digest=ATTESTOR_POL_SHA,
        sandbox_mode="isolated_tempdir",
        sandbox_policy_digest=SANDBOX_POL_SHA,
        resource_policy_digest=rp.digest(),
    )
    nonce_hex = hashlib.sha256(f"nonce:{project_id}:{execution_id}:{seed}".encode("utf-8")).hexdigest()[:32]
    auth = sign_execution_authorization(
        authorization_id=f"AUTH-{execution_id}",
        nonce=nonce_hex,
        issued_by="W5-AUTHORIZER-1",
        issued_at=ts["auth_iss"],
        expires_at=ts["auth_exp"],
        audience="factory.w5.sandbox.ci",
        executor_id="W5-EXECUTOR-1",
        manifest=man,
        max_wall_seconds=15.0,
        max_memory_mb=256,
        max_cost_usd=0.0,
        authorization_policy_digest=AUTH_POL_SHA,
        key_id=w5_keys["authorizer"]["kid"],
        authorizer_private_key_seed_hex=w5_keys["authorizer"]["priv"],
    )
    metrics_obj: dict[str, Any] = {
        "contract": "factory.w5.experiment-metrics-output",
        "contract_version": 1,
        "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": holdout_f1}],
        "control_observations": [
            {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": neg_ctrl_f1}
        ],
        "holdout_count": holdout_count,
        "split_leakage_detected": split_leakage_detected,
        "out_of_distribution": out_of_distribution,
        "observed_domains": list(domains),
        "causal_claim_type": "interventional",
        "claimed_epistemic_status": "observed",
    }
    if extra_metrics_fields:
        metrics_obj.update(extra_metrics_fields)
    metrics_bytes = json.dumps(metrics_obj, sort_keys=True).encode("utf-8")
    out_artifacts = {"experiment_metrics_output.json": metrics_bytes} if execution_succeeded else {}
    art_bundle = build_verified_artifact_bundle(input_artifacts=SAMPLE_DATASET_FILES, output_artifacts=out_artifacts)
    telem = sign_execution_telemetry_envelope(
        execution_id=execution_id,
        experiment_id=spec["experiment_id"],
        project_id=project_id,
        executor_id="W5-EXECUTOR-1",
        attestor_id="W5-ATTESTOR-1",
        authorization_id=auth["authorization_id"],
        nonce=auth["nonce"],
        authorization_digest=jcs_sha256(auth),
        experiment_spec_digest=man["experiment_spec_digest"],
        protocol_digest=man["protocol_digest"],
        tool_registry_digest=man["tool_registry_digest"],
        execution_request_digest=man["execution_request_digest"],
        sandbox_policy_digest=SANDBOX_POL_SHA,
        resource_policy_digest=rp.digest(),
        attestor_policy_digest=ATTESTOR_POL_SHA,
        input_digest=art_bundle.input_digest,
        output_digest=art_bundle.output_digest,
        termination_reason="COMPLETED" if execution_succeeded else "CRASH",
        exit_status=0 if execution_succeeded else 92,
        execution_succeeded=execution_succeeded,
        started_at=ts["started_at"],
        finished_at=ts["finished_at"],
        resource_usage={
            "wall_seconds": 0.25,
            "cpu_seconds": 0.12,
            "peak_memory_mb": 32.0,
            "output_bytes": sum(len(v) for v in out_artifacts.values()),
            "artifact_count": len(out_artifacts),
        },
        artifact_manifests=art_bundle.to_manifest_list(),
        authorization_verification_result={
            "verified": True,
            "key_id": w5_keys["authorizer"]["kid"],
            "trust_bundle_version": env["s3_tb"].trust_bundle_version,
            "revocation_snapshot_version": env["s3_tb"].revocation_snapshot_version,
            "checked_at": ts["started_at"],
        },
        sandbox_capability_report={
            "os": "linux",
            "backend_id": "bwrap_linux_v1",
            "sandbox_mode": "isolated_tempdir",
            "trust_tier": "ci_same_host_supervisor",
            "external_anti_rollback": False,
            "enforced_controls": ["network_isolation", "host_fs_isolation"],
            "unenforced_controls": ["external_anti_rollback"],
        },
        key_id=w5_keys["attestor"]["kid"],
        attestor_private_key_seed_hex=w5_keys["attestor"]["priv"],
        verified_artifact_bundle=art_bundle,
    )
    raw_prov = build_evidence_provenance_receipt(
        project_id=project_id,
        subject=spec["experiment_id"],
        predicate="sandbox_execution_completed" if execution_succeeded else "sandbox_execution_crash",
        executor_id="W5-EXECUTOR-1",
        critic_id="W5-CRITIC-PENDING",
        author_id=hset["author_id"],
        evidence_payload={
            "execution_id": execution_id,
            "experiment_id": spec["experiment_id"],
            "project_id": project_id,
            "executor_id": "W5-EXECUTOR-1",
            "attestor_id": "W5-ATTESTOR-1",
            "input_digest": art_bundle.input_digest,
            "output_digest": art_bundle.output_digest,
            "execution_telemetry_envelope_sha256": jcs_sha256(telem),
        },
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=w5_keys["provenance_issuer"]["priv"],
        issued_at=ts["finished_at"],
    )
    raw_prov_str = raw_prov if isinstance(raw_prov, str) else json.dumps(raw_prov, sort_keys=True, separators=(",", ":"))
    prov_sha = hashlib.sha256(raw_prov_str.encode("utf-8")).hexdigest()

    receipt = {
        "contract": "factory.w5.execution-receipt",
        "contract_version": 1,
        "execution_id": execution_id,
        "experiment_id": spec["experiment_id"],
        "project_id": project_id,
        "executor_id": "W5-EXECUTOR-1",
        "tool_identity": {
            "tool_id": man["tool_id"],
            "version": man["tool_version"],
            "code_revision": man["tool_code_revision"],
        },
        "input_digest": art_bundle.input_digest,
        "output_digest": art_bundle.output_digest,
        "environment_manifest": {
            "os": "linux",
            "runtime": "python-3.12",
            "seed": seed,
            "sandbox_mode": "isolated_tempdir",
        },
        "started_at": ts["started_at"],
        "finished_at": ts["finished_at"],
        "exit_status": 0 if execution_succeeded else 92,
        "evidence_provenance_receipt_sha256": prov_sha,
    }
    _load_w5_contract_validator().require_valid_w5_contract(receipt)

    source_actor_provenance = sign_source_actor_provenance(
        evidence_bundle=bundle,
        entries=[
            {
                "source_id": src["source_id"],
                "content_sha256": src["content_sha256"],
                "source_actor_id": "W5-SRC-ACTOR-1",
                "actor_role": "source_author",
            }
            for src in bundle["sources"]
        ],
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=w5_keys["provenance_issuer"]["priv"],
        issued_at=ts["asm_ts"],
    )
    recording_provenance = sign_execution_recording_provenance(
        execution_receipt=receipt,
        raw_provenance_receipt=raw_prov_str,
        recording_actor_id="W5-RECORDER-1",
        recorded_at=ts["finished_at"],
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=w5_keys["provenance_issuer"]["priv"],
    )

    critic_res = None
    gate_res = None
    if run_s4 and execution_succeeded:
        critic: IndependentCritic = env["critic"]
        gate: IndependentVerificationGate = env["gate"]
        critic_res = critic.review_execution(
            critic_report_id=f"CRIT-{execution_id}",
            research_task=task,
            hypothesis_set=hset,
            evidence_bundle=bundle,
            experiment_spec=spec,
            manifest=man,
            execution_receipt=receipt,
            raw_provenance_receipt=raw_prov_str,
            telemetry_envelope=telem,
            source_actor_provenance=source_actor_provenance,
            recording_provenance=recording_provenance,
            input_artifacts=SAMPLE_DATASET_FILES,
            output_artifacts=out_artifacts,
            expected_authorization_digest=jcs_sha256(auth),
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_executor_id="W5-EXECUTOR-1",
            author_id=hset["author_id"],
            issued_by=auth["issued_by"],
        )
        gate_res = gate.verify_reviewed_execution(
            research_task=task,
            hypothesis_set=hset,
            evidence_bundle=bundle,
            experiment_spec=spec,
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            manifest=man,
            authorization=auth,
            execution_receipt=receipt,
            raw_provenance_receipt=raw_prov_str,
            telemetry_envelope=telem,
            input_artifacts=SAMPLE_DATASET_FILES,
            output_artifacts=out_artifacts,
            source_actor_provenance=source_actor_provenance,
            recording_provenance=recording_provenance,
            critic_report=critic_res.critic_report,
            critic_review_envelope=critic_res.critic_review_envelope,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
            expected_sandbox_policy_digest=SANDBOX_POL_SHA,
            expected_resource_policy_digest=man["resource_policy_digest"],
            expected_attestor_policy_digest=ATTESTOR_POL_SHA,
        )

    return {
        "task": task,
        "hset": hset,
        "target_hyp": target_hyp,
        "evidence_bundle": bundle,
        "spec": spec,
        "manifest": man,
        "auth": auth,
        "telemetry": telem,
        "receipt": receipt,
        "raw_provenance_receipt": raw_prov_str,
        "source_actor_provenance": source_actor_provenance,
        "recording_provenance": recording_provenance,
        "input_artifacts": SAMPLE_DATASET_FILES,
        "output_artifacts": out_artifacts,
        "metrics_bytes": metrics_bytes,
        "expected_input_digest": art_bundle.input_digest,
        "expected_output_digest": art_bundle.output_digest,
        "critic_res": critic_res,
        "gate_res": gate_res,
        "origin_fingerprint": bundle["independence_groups"][0]["origin_fingerprint"],
    }


def _create_and_index_episode(
    *,
    mgr: CognitiveEpisodeManager,
    mem_index: EvidenceMemoryIndex,
    env: dict[str, Any],
    work_dir: Path,
    episode_id: str,
    execution_id: str,
    target_hypothesis_id: str,
    project_id: str = "UNIVERSAL_AI_FACTORY",
    domains: tuple[str, ...] = ("technological",),
    constraints: tuple[str, ...] = ("budget_zero_usd",),
    tool_id: str = HANDLER_V2_TOOL_ID,
    tool_version: str = HANDLER_V2_VERSION,
    feature_schema_signature: str | None = None,
    seed: int = 101,
    holdout_f1: float = 0.92,
    neg_ctrl_f1: float = 0.45,
    holdout_count: int = 8,
    split_leakage_detected: bool = False,
    out_of_distribution: bool = False,
    close_refuted_category: str | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    fsig = feature_schema_signature or _sha(b"5-col-csv-v2")
    pred = sign_preregistered_prediction(
        prediction_id=f"PRED-{execution_id}",
        episode_id=episode_id,
        project_id=project_id,
        hypothesis_id=target_hypothesis_id,
        prediction_kind="binary_event_probability",
        target_observable="criterion_met",
        predicted_probability=0.80,
        uncertainty_note=f"Pre-registered forecast for {episode_id}.",
        committed_at=env["ts"]["pred_ts"],
        episode_author_id="W6-EP-AUTHOR-1",
        episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
    )
    w5 = _build_custom_w5_s4_bundle(
        env=env,
        work_dir=work_dir,
        signed_prediction_digest=pred["signed_prediction_digest"],
        execution_id=execution_id,
        project_id=project_id,
        domains=domains,
        seed=seed,
        holdout_f1=holdout_f1,
        neg_ctrl_f1=neg_ctrl_f1,
        holdout_count=holdout_count,
        split_leakage_detected=split_leakage_detected,
        out_of_distribution=out_of_distribution,
    )
    mgr.open_episode(
        episode_id=episode_id,
        project_id=project_id,
        research_task=w5["task"],
        hypothesis_set=w5["hset"],
        domains=domains,
        constraints=constraints,
        tool_id=tool_id,
        tool_version=tool_version,
        feature_schema_signature=fsig,
    )
    mgr.record_context_retrieved(project_id=project_id, episode_id=episode_id, retrieval_digest=_sha(f"ret:{episode_id}".encode("utf-8")))
    mgr.preregister_prediction(project_id=project_id, episode_id=episode_id, prediction=pred)
    mgr.bind_experiment(project_id=project_id, episode_id=episode_id, experiment_spec=w5["spec"], execution_authorization=w5["auth"])
    ep = _record_outcome_from_bundle(mgr, project_id=project_id, episode_id=episode_id, w5=w5)
    if close_refuted_category is not None:
        ep = mgr.record_scientific_refutation(project_id=project_id, episode_id=episode_id, failure_category=close_refuted_category)
    ix = mem_index.index_episode(
        project_id=project_id,
        episode_id=episode_id,
        target_hypothesis_id=target_hypothesis_id,
        execution_receipt=w5["receipt"],
        telemetry_envelope=w5["telemetry"],
        verification_decision_envelope=w5["gate_res"].decision_envelope,
        verification_attestation=w5["gate_res"].verification_attestation,
        evidence_bundle=w5["evidence_bundle"],
        critic_report=w5["critic_res"].critic_report,
        critic_review_envelope=w5["critic_res"].critic_review_envelope,
        raw_provenance_receipt=w5["raw_provenance_receipt"],
        metrics_output_bytes=w5["metrics_bytes"],
        window_start=window_start,
        window_end=window_end,
        handler_v2_input_artifacts=w5["input_artifacts"],
        handler_v2_output_artifacts=w5["output_artifacts"],
        expected_input_digest=w5["expected_input_digest"],
    )
    return ep, w5, ix


def _make_memory_index(
    *,
    mem_store: W6MemoryStore,
    exp_store: W6ExperienceStore,
    env: dict[str, Any],
    allowed_projects: frozenset[str] = frozenset({"UNIVERSAL_AI_FACTORY"}),
) -> EvidenceMemoryIndex:
    return EvidenceMemoryIndex(
        memory_store=mem_store,
        experience_store=exp_store,
        w6_trust_bundle=env["w6_tb"],
        s5_trust_bundle=env["s5_tb"],
        allowed_projects=allowed_projects,
        synthesizer_id="W6-SYNTH-1",
        synthesizer_private_key_seed_hex=env["w6_keys"]["experience_synthesizer"]["priv"],
        verification_gate_policy=env["gate_policy"],
        clock=lambda: env["ts"]["now_iso"],
    )


def _rewrite_entire_memory_hash_chain(db_path: Path, mutator_fn: Any) -> None:
    """Simulate an adversary with full local SQLite write access rewriting the entire unkeyed hash-chain cleanly."""
    c = sqlite3.connect(str(db_path))
    try:
        c.execute("DROP TRIGGER IF EXISTS w6_memory_events_no_update")
        c.execute("DROP TRIGGER IF EXISTS w6_indexed_episodes_no_update")
        mutator_fn(c)
        rows = c.execute(
            "SELECT sequence_no, event_id, project_id, entity_id, transition_id, idempotency_key, actor_id, actor_role, occurred_at, payload_json FROM w6_memory_events ORDER BY sequence_no ASC"
        ).fetchall()
        prev = GENESIS_EVENT_HASH
        for r in rows:
            seq, ev_id, prj, ent, tr_i, idem, aid, arole, occ, pjson = r
            ev_h = _compute_memory_event_hash(
                event_id=ev_id,
                project_id=prj,
                entity_id=ent,
                transition_id=tr_i,
                idempotency_key=idem,
                actor_id=aid,
                actor_role=arole,
                occurred_at=occ,
                payload_json=pjson,
                previous_hash=prev,
            )
            c.execute("UPDATE w6_memory_events SET previous_hash = ?, event_hash = ? WHERE sequence_no = ?", (prev, ev_h, seq))
            prev = ev_h
        c.execute(
            "CREATE TRIGGER w6_memory_events_no_update BEFORE UPDATE ON w6_memory_events BEGIN SELECT RAISE(ABORT, 'w6_memory_events is append-only'); END;"
        )
        c.execute(
            "CREATE TRIGGER w6_indexed_episodes_no_update BEFORE UPDATE ON w6_indexed_episodes BEGIN SELECT RAISE(ABORT, 'w6_indexed_episodes is append-only'); END;"
        )
        c.commit()
    finally:
        c.close()


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W6-B conformance tests")
class TestW6BConformance(unittest.TestCase):
    """Canonical W6-0 Section 8.2 criteria W6-07 through W6-12 + full cryptographic & concurrency tests."""

    # ------------------------------------------------------------------
    # W6-07: EvidenceMemoryIndex, W6MemoryStore isolation, W5 verification & full hash-chain rewrite defense
    # ------------------------------------------------------------------
    def test_w6_07_evidence_memory_index_w5_verification_tamper_and_rewrite_defense(self) -> None:
        """W6-07: Authoritative UPKB rejection, W5 telemetry/manifest/attestation verification & hash-chain rewrite defense."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_07_") as tmp:
            # 1. Real 0001-0006 authoritative UPKB DB rejected with ZERO bytes modified!
            upkb_db = tmp / "auth_upkb.db"
            _create_migrated_upkb_db(upkb_db)
            upkb_before = upkb_db.read_bytes()
            with self.assertRaises(PermissionError):
                W6MemoryStore(upkb_db)
            self.assertEqual(upkb_db.read_bytes(), upkb_before)

            exp_store = W6ExperienceStore(tmp / "w6_exp.db")
            mem_path = tmp / "w6_mem.db"
            mem_store = W6MemoryStore(mem_path)
            integ0 = mem_store.verify_integrity()
            self.assertTrue(integ0.ok)
            self.assertFalse(integ0.full_store_rollback_protected)
            self.assertFalse(integ0.external_anti_rollback)

            mgr = _make_episode_manager(store=exp_store, env=env)
            mem_idx = _make_memory_index(mem_store=mem_store, exp_store=exp_store, env=env)

            # 2. Authentic verified episode indexes cleanly with full provenance, diagnostics & origin_fingerprints
            ep, w5, ix = _create_and_index_episode(
                mgr=mgr,
                mem_index=mem_idx,
                env=env,
                work_dir=tmp,
                episode_id="EP-W607-OK",
                execution_id="EXEC-W607-OK",
                target_hypothesis_id="HYP-W607",
                holdout_f1=0.91,
            )
            self.assertEqual(ix["epistemic_class"], "verified_execution_evidence")
            self.assertEqual(ix["origin_fingerprints"], [w5["origin_fingerprint"]])
            self.assertEqual(ix["diagnostics"]["metrics"]["holdout_f1"], 0.91)
            self.assertEqual(len(mem_idx.list_verified_episodes(project_id="UNIVERSAL_AI_FACTORY")), 1)

            # 3. Negative checks at ingestion:
            # 3a. Unverified OPEN episode rejected
            mgr.open_episode(
                episode_id="EP-W607-OPEN",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"],
                hypothesis_set=w5["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            with self.assertRaisesRegex(PermissionError, "w6_memory_unverified_episode_rejected"):
                mem_idx.index_episode(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W607-OPEN", target_hypothesis_id="HYP-W607"
                )

            # 3b. Tampered metrics bytes (SHA-256 mismatch against signed artifact_manifests) rejected!
            pred2 = sign_preregistered_prediction(
                prediction_id="PRED-W607-BADM",
                episode_id="EP-W607-BADM",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-W607",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.80,
                uncertainty_note="Bad metrics bytes test.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5_2 = _build_custom_w5_s4_bundle(
                env=env, work_dir=tmp, signed_prediction_digest=pred2["signed_prediction_digest"], execution_id="EXEC-W607-BADM", seed=120
            )
            mgr.open_episode(
                episode_id="EP-W607-BADM", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_2["task"], hypothesis_set=w5_2["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W607-BADM", retrieval_digest=_sha(b"r2"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W607-BADM", prediction=pred2)
            mgr.bind_experiment(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W607-BADM", experiment_spec=w5_2["spec"], execution_authorization=w5_2["auth"])
            _record_outcome_from_bundle(mgr, project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W607-BADM", w5=w5_2)

            with self.assertRaisesRegex(PermissionError, "w6_memory_metrics_bytes_sha256_mismatch"):
                mem_idx.index_episode(
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W607-BADM",
                    target_hypothesis_id="HYP-W607",
                    execution_receipt=w5_2["receipt"],
                    telemetry_envelope=w5_2["telemetry"],
                    verification_decision_envelope=w5_2["gate_res"].decision_envelope,
                    verification_attestation=w5_2["gate_res"].verification_attestation,
                    evidence_bundle=w5_2["evidence_bundle"],
                    critic_report=w5_2["critic_res"].critic_report,
                    critic_review_envelope=w5_2["critic_res"].critic_review_envelope,
                    raw_provenance_receipt=w5_2["raw_provenance_receipt"],
                    metrics_output_bytes=b'{"tampered":true}',
                )

            # 3c. Missing W5 artifacts rejected fail-closed (missing diagnostics NEVER treated as pass!)
            with self.assertRaisesRegex(PermissionError, "w6_memory_missing_w5_artifacts"):
                mem_idx.index_episode(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W607-BADM", target_hypothesis_id="HYP-W607"
                )

            # 3d. P1-1: Full semantic W5 VerificationAttestation v1 & VerificationDecisionEnvelope v1 enforcement!
            #     Even when re-signed with the REAL pinned W5-VERIFIER-1 private key AND matching episode digests,
            #     mismatched subject_digest, evidence_digest, provenance_receipt_sha256, external_pin_verified=False,
            #     key_revoked=True, expired verified_at / checked_at, and tampered decision metadata MUST ALL FAIL CLOSED!
            from scientific_center.w5_verification_gate import (
                DOMAIN_VERIFICATION_ATTESTATION_V1,
                DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1,
            )
            from scientific_center.w6_experience_memory import (
                _sign_obj as _w6b_sign_obj,
                _verify_w5_decision_and_attestation_full,
            )

            ver_priv = env["w5_keys"]["verifier"]["priv"]
            ep_ok_base = json.loads(json.dumps(ix["episode"]))
            prov_ok_base = json.loads(json.dumps(ix["outcome_provenance"]))
            att_ok_base = json.loads(json.dumps(ix["w5_artifacts"]["verification_attestation"]))
            dec_ok_base = json.loads(json.dumps(ix["w5_artifacts"]["verification_decision_envelope"]))

            def _resign_att_and_dec(
                att_mut: dict[str, Any], dec_mut: dict[str, Any]
            ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
                att_u = {k: v for k, v in att_mut.items() if k != "signature"}
                att_s = {**att_u, "signature": _w6b_sign_obj(DOMAIN_VERIFICATION_ATTESTATION_V1, att_u, ver_priv)}
                att_dig = jcs_sha256(att_s)
                dec_u = {k: v for k, v in dec_mut.items() if k != "signature"}
                dec_u["attestation_jcs_sha256"] = att_dig
                dec_s = {**dec_u, "signature": _w6b_sign_obj(DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1, dec_u, ver_priv)}
                dec_dig = jcs_sha256(dec_s)
                ep_c = {**ep_ok_base, "verification_attestation_digest": att_dig, "verification_decision_digest": dec_dig}
                pr_c = {**prov_ok_base, "attestation_jcs_sha256": att_dig, "decision_envelope_digest": dec_dig}
                return att_s, dec_s, ep_c, pr_c

            def _run_full_sem(att_s: dict[str, Any], dec_s: dict[str, Any], ep_c: dict[str, Any], pr_c: dict[str, Any], ref_iso: str | None = None) -> None:
                _verify_w5_decision_and_attestation_full(
                    decision_envelope=dec_s,
                    verification_attestation=att_s,
                    execution_receipt=ix["w5_artifacts"]["execution_receipt"],
                    telemetry_envelope=ix["w5_artifacts"]["telemetry_envelope"],
                    evidence_bundle=ix["w5_artifacts"]["evidence_bundle"],
                    critic_report=ix["w5_artifacts"]["critic_report"],
                    critic_review_envelope=ix["w5_artifacts"]["critic_review_envelope"],
                    raw_provenance_receipt=ix["w5_artifacts"]["raw_provenance_receipt"],
                    episode=ep_c,
                    outcome_provenance=pr_c,
                    s5_trust_bundle=env["s5_tb"],
                    gate_policy=env["gate_policy"],
                    expected_verdict="VERIFIED",
                    reference_time_iso=ref_iso or env["ts"]["now_iso"],
                    live_now_iso=ref_iso or env["ts"]["now_iso"],
                )

            # 3d-i. Validly signed attestation with wrong subject_digest -> REJECTED
            a1, d1, e1, p1 = _resign_att_and_dec({**att_ok_base, "subject_digest": "f" * 64}, dict(dec_ok_base))
            with self.assertRaisesRegex(PermissionError, "subject_digest mismatch"):
                _run_full_sem(a1, d1, e1, p1)

            # 3d-ii. Validly signed attestation with wrong evidence_digest -> REJECTED
            a2, d2, e2, p2 = _resign_att_and_dec({**att_ok_base, "evidence_digest": "e" * 64}, dict(dec_ok_base))
            with self.assertRaisesRegex(PermissionError, "evidence_digest mismatch"):
                _run_full_sem(a2, d2, e2, p2)

            # 3d-iii. Validly signed attestation with wrong provenance_receipt_sha256 -> REJECTED
            a3, d3, e3, p3 = _resign_att_and_dec({**att_ok_base, "provenance_receipt_sha256": "d" * 64}, dict(dec_ok_base))
            with self.assertRaisesRegex(PermissionError, "provenance_receipt_sha256"):
                _run_full_sem(a3, d3, e3, p3)

            # 3d-iv. Validly signed attestation with external_pin_verified=False -> REJECTED
            bad_rev_pin = {**att_ok_base["revocation_check"], "external_pin_verified": False}
            a4, d4, e4, p4 = _resign_att_and_dec({**att_ok_base, "revocation_check": bad_rev_pin}, dict(dec_ok_base))
            with self.assertRaises(PermissionError):
                _run_full_sem(a4, d4, e4, p4)

            # 3d-v. Validly signed attestation with key_revoked=True -> REJECTED
            bad_rev_key = {**att_ok_base["revocation_check"], "key_revoked": True}
            a5, d5, e5, p5 = _resign_att_and_dec({**att_ok_base, "revocation_check": bad_rev_key}, dict(dec_ok_base))
            with self.assertRaises(PermissionError):
                _run_full_sem(a5, d5, e5, p5)

            # 3d-vi. Validly signed attestation with expired verified_at & checked_at (past max_attestation_age_s=86400s) -> REJECTED
            expired_ref = (
                datetime.fromisoformat(env["ts"]["now_iso"].replace("Z", "+00:00")) + timedelta(hours=25)
            ).isoformat().replace("+00:00", "Z")
            with self.assertRaisesRegex(PermissionError, "attestation_expired"):
                _run_full_sem(att_ok_base, dec_ok_base, ep_ok_base, prov_ok_base, ref_iso=expired_ref)

            stale_chk_ts = (
                datetime.fromisoformat(env["ts"]["verify_ts"].replace("Z", "+00:00")) - timedelta(hours=25)
            ).isoformat().replace("+00:00", "Z")
            bad_rev_stale = {**att_ok_base["revocation_check"], "checked_at": stale_chk_ts}
            a6, d6, e6, p6 = _resign_att_and_dec({**att_ok_base, "revocation_check": bad_rev_stale}, dict(dec_ok_base))
            with self.assertRaisesRegex(PermissionError, "revocation_check_expired"):
                _run_full_sem(a6, d6, e6, p6)

            # 3d-vii. Validly signed decision envelope with tampered trust_bundle_epoch, state_committed=True, or bad gate_policy_digest -> REJECTED
            a7, d7, e7, p7 = _resign_att_and_dec(dict(att_ok_base), {**dec_ok_base, "trust_bundle_epoch": 999})
            with self.assertRaisesRegex(PermissionError, "trust_bundle_metadata_mismatch"):
                _run_full_sem(a7, d7, e7, p7)
            a8, d8, e8, p8 = _resign_att_and_dec(dict(att_ok_base), {**dec_ok_base, "state_committed": True})
            with self.assertRaisesRegex(PermissionError, "state_committed_must_be_false"):
                _run_full_sem(a8, d8, e8, p8)
            a9, d9, e9, p9 = _resign_att_and_dec(dict(att_ok_base), {**dec_ok_base, "gate_policy_digest": "0" * 64})
            with self.assertRaisesRegex(PermissionError, "gate_policy_digest_mismatch"):
                _run_full_sem(a9, d9, e9, p9)

            # 3d-viii. Live ingest expiry test via EvidenceMemoryIndex.index_episode() with clock shifted +3h -> REJECTED!
            late_idx = EvidenceMemoryIndex(
                memory_store=mem_store,
                experience_store=exp_store,
                w6_trust_bundle=env["w6_tb"],
                s5_trust_bundle=env["s5_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=env["w6_keys"]["experience_synthesizer"]["priv"],
                verification_gate_policy=env["gate_policy"],
                clock=lambda: expired_ref,
            )
            with self.assertRaises(PermissionError):
                late_idx.index_episode(
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W607-BADM",
                    target_hypothesis_id="HYP-W607",
                    execution_receipt=w5_2["receipt"],
                    telemetry_envelope=w5_2["telemetry"],
                    verification_decision_envelope=w5_2["gate_res"].decision_envelope,
                    verification_attestation=w5_2["gate_res"].verification_attestation,
                    evidence_bundle=w5_2["evidence_bundle"],
                    critic_report=w5_2["critic_res"].critic_report,
                    critic_review_envelope=w5_2["critic_res"].critic_review_envelope,
                    raw_provenance_receipt=w5_2["raw_provenance_receipt"],
                    metrics_output_bytes=w5_2["metrics_bytes"],
                )

            # 4. FULL UNKEYED HASH-CHAIN REWRITE ATTACK on W6MemoryStore:
            #    Mutate metrics_output_utf8 & diagnostics inside BOTH w6_indexed_episodes AND w6_memory_events,
            #    recompute the entire hash-chain cleanly so verify_integrity() passes -> list_verified_episodes() MUST STILL FAIL CLOSED!
            chk = sqlite3.connect(str(mem_path))
            try:
                chk.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                chk.close()
            rw_path = tmp / "w6_mem_rewritten.db"
            rw_path.write_bytes(mem_path.read_bytes())

            def _tamper_metrics_and_rehash_rec(c: sqlite3.Connection) -> None:
                seq_no, pjson = c.execute(
                    "SELECT sequence_no, payload_json FROM w6_memory_events WHERE entity_id = 'EP-W607-OK' LIMIT 1"
                ).fetchone()
                pl = json.loads(pjson)
                rec = pl["indexed_episode"]
                rec["diagnostics"]["metrics"]["holdout_f1"] = 0.99
                # Recompute indexed_record_digest without synthesizer's private key
                rec["indexed_record_digest"] = jcs_sha256({k: v for k, v in rec.items() if k != "indexed_record_digest"})
                pl["indexed_episode"] = rec
                new_pjson = json.dumps(pl, sort_keys=True, separators=(",", ":"), allow_nan=False)
                new_rec_json = json.dumps(rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
                c.execute("UPDATE w6_memory_events SET payload_json = ? WHERE sequence_no = ?", (new_pjson, seq_no))
                c.execute(
                    "UPDATE w6_indexed_episodes SET indexed_record_digest = ?, indexed_record_json = ? WHERE episode_id = 'EP-W607-OK'",
                    (rec["indexed_record_digest"], new_rec_json),
                )

            _rewrite_entire_memory_hash_chain(rw_path, _tamper_metrics_and_rehash_rec)
            rw_store = W6MemoryStore(rw_path)
            self.assertTrue(rw_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)
            rw_idx = _make_memory_index(mem_store=rw_store, exp_store=exp_store, env=env)
            with self.assertRaisesRegex(PermissionError, "w6_invalid_role_signature"):
                rw_idx.list_verified_episodes(project_id="UNIVERSAL_AI_FACTORY")

            # 4b. EVEN STRONGER ATTACK: Attacker controls BOTH SQLite hash-chain AND experience_synthesizer key,
            #     re-signing the indexed record with mutated `metrics_output_utf8` (without W5 attestor private key!) ->
            #     read-time W5 `artifact_manifests -> output_digest` re-verification MUST STILL FAIL CLOSED!
            from scientific_center.w6_experience_memory import DOMAIN_W6_INDEXED_EPISODE_V1, _sign_obj

            rw_path_2 = tmp / "w6_mem_rewritten_w5_tamper.db"
            rw_path_2.write_bytes(mem_path.read_bytes())

            def _tamper_w5_bytes_and_resign_synth(c: sqlite3.Connection) -> None:
                seq_no, pjson = c.execute(
                    "SELECT sequence_no, payload_json FROM w6_memory_events WHERE entity_id = 'EP-W607-OK' LIMIT 1"
                ).fetchone()
                pl = json.loads(pjson)
                rec = pl["indexed_episode"]
                m_obj = json.loads(rec["w5_artifacts"]["metrics_output_utf8"])
                m_obj["metrics"][0]["value"] = 0.99
                rec["w5_artifacts"]["metrics_output_utf8"] = json.dumps(m_obj, sort_keys=True)
                rec["diagnostics"]["metrics"]["holdout_f1"] = 0.99
                unsigned_rec = {k: v for k, v in rec.items() if k not in ("signature", "indexed_record_digest")}
                rec["signature"] = _sign_obj(
                    DOMAIN_W6_INDEXED_EPISODE_V1, unsigned_rec, env["w6_keys"]["experience_synthesizer"]["priv"]
                )
                rec["indexed_record_digest"] = jcs_sha256({k: v for k, v in rec.items() if k != "indexed_record_digest"})
                pl["indexed_episode"] = rec
                new_pjson = json.dumps(pl, sort_keys=True, separators=(",", ":"), allow_nan=False)
                new_rec_json = json.dumps(rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
                c.execute("UPDATE w6_memory_events SET payload_json = ? WHERE sequence_no = ?", (new_pjson, seq_no))
                c.execute(
                    "UPDATE w6_indexed_episodes SET indexed_record_digest = ?, indexed_record_json = ? WHERE episode_id = 'EP-W607-OK'",
                    (rec["indexed_record_digest"], new_rec_json),
                )

            _rewrite_entire_memory_hash_chain(rw_path_2, _tamper_w5_bytes_and_resign_synth)
            rw_store_2 = W6MemoryStore(rw_path_2)
            self.assertTrue(rw_store_2.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)
            rw_idx_2 = _make_memory_index(mem_store=rw_store_2, exp_store=exp_store, env=env)
            with self.assertRaisesRegex(PermissionError, "w6_memory_metrics_bytes_sha256_mismatch"):
                rw_idx_2.list_verified_episodes(project_id="UNIVERSAL_AI_FACTORY")

    # ------------------------------------------------------------------
    # W6-08: Segregated negative experience & operational failure indexing (W6-I05)
    # ------------------------------------------------------------------
    def test_w6_08_segregated_negative_experience_and_operational_failure_indexing(self) -> None:
        """W6-08: Segregates verified positive, CLOSED_REFUTED, CLOSED_ABSTAINED & CLOSED_OPERATIONAL_FAILURE."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_08_") as tmp:
            exp_store = W6ExperienceStore(tmp / "w6_exp.db")
            mem_store = W6MemoryStore(tmp / "w6_mem.db")
            mgr = _make_episode_manager(store=exp_store, env=env)
            mem_idx = _make_memory_index(mem_store=mem_store, exp_store=exp_store, env=env)

            # 1. VERIFIED_POSITIVE
            _, w5_pos, ix_pos = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W608-POS", execution_id="EXEC-W608-POS", target_hypothesis_id="HYP-W608",
                seed=11, holdout_f1=0.90, neg_ctrl_f1=0.40,
            )
            # 2. CLOSED_REFUTED (NEGATIVE_CONTROL_FAIL)
            _, _, ix_ref = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W608-REF", execution_id="EXEC-W608-REF", target_hypothesis_id="HYP-W608",
                seed=12, holdout_f1=0.55, neg_ctrl_f1=0.65, close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            # 3. CLOSED_ABSTAINED (OOD)
            mgr.open_episode(
                episode_id="EP-W608-ABS", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_pos["task"], hypothesis_set=w5_pos["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W608-ABS", retrieval_digest=_sha(b"rabs"))
            mgr.record_epistemic_abstention(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W608-ABS", failure_category="OOD")
            ix_abs = mem_idx.index_episode(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W608-ABS", target_hypothesis_id="HYP-W608"
            )
            # 4. CLOSED_OPERATIONAL_FAILURE (PRE_CONTEXT_OPERATIONAL_ERROR)
            mgr.open_episode(
                episode_id="EP-W608-OPF", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_pos["task"], hypothesis_set=w5_pos["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W608-OPF",
                failure_category="PRE_CONTEXT_OPERATIONAL_ERROR", error_code="NETWORK_DOWN",
            )
            ix_opf = mem_idx.index_episode(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W608-OPF", target_hypothesis_id="HYP-W608"
            )

            self.assertEqual(ix_pos["epistemic_class"], "verified_execution_evidence")
            self.assertFalse(ix_pos["is_negative_experience"])
            self.assertFalse(ix_pos["is_operational_failure"])
            self.assertTrue(ix_pos["eligible_for_contradictions"])

            self.assertEqual(ix_ref["epistemic_class"], "negative_experience")
            self.assertTrue(ix_ref["is_negative_experience"])
            self.assertFalse(ix_ref["is_operational_failure"])
            self.assertTrue(ix_ref["eligible_for_contradictions"])

            self.assertEqual(ix_abs["epistemic_class"], "negative_experience")
            self.assertTrue(ix_abs["is_negative_experience"])
            self.assertFalse(ix_abs["is_operational_failure"])
            self.assertFalse(ix_abs["eligible_for_contradictions"])

            self.assertEqual(ix_opf["epistemic_class"], "operational_failure_record")
            self.assertFalse(ix_opf["is_negative_experience"])
            self.assertTrue(ix_opf["is_operational_failure"])
            self.assertFalse(ix_opf["eligible_for_contradictions"])
            self.assertEqual(len(mem_idx.list_verified_episodes(project_id="UNIVERSAL_AI_FACTORY")), 4)

    # ------------------------------------------------------------------
    # W6-09: ExperienceRetriever exact vs analogy separation (W6-I06) & 31-schema validate_upkb.py PASS
    # ------------------------------------------------------------------
    def test_w6_09_experience_retriever_exact_vs_analogy_and_31_schemas_validate_upkb(self) -> None:
        """W6-09: EXACT_CONTEXT_MATCH vs PARTIAL_CONTEXT_ANALOGY vs excluded_incompatible_count & 31 schemas PASS."""
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed: {proc.stdout}\n{proc.stderr}")

        env = _make_w6_test_env()
        # Schema-level negative tests: analogy CANNOT claim equivalence; exact CANNOT have context_deltas!
        bad_ret = {
            "contract": "factory.w6.experience-retrieval-result",
            "contract_version": 1,
            "retrieval_id": "RET-BAD-1",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "query_context_digest": "a" * 64,
            "matches": [
                {
                    "episode_id": "EP-1",
                    "episode_digest": "b" * 64,
                    "epistemic_class": "verified_execution_evidence",
                    "match_tier": "PARTIAL_CONTEXT_ANALOGY",
                    "equivalence_claim": True,  # FORBIDDEN for analogy!
                    "similarity_score": 0.7,
                    "context_deltas": ["domains differ"],
                    "applicability_warnings": ["analogy warning"],
                    "provenance_digest": "c" * 64,
                    "is_negative_experience": False,
                    "is_operational_failure": False,
                    "unresolved_high_contradiction_ids": [],
                }
            ],
            "excluded_incompatible_count": 0,
            "unresolved_high_contradictions": [],
            "insufficient_evidence": False,
            "retrieved_at": env["ts"]["now_iso"],
            "retrieval_digest": "d" * 64,
        }
        with self.assertRaises(ValueError):
            validate_w6b_contract(bad_ret)

        with _clean_tempdir("w6_09_") as tmp:
            exp_store = W6ExperienceStore(tmp / "w6_exp.db")
            mem_store = W6MemoryStore(tmp / "w6_mem.db")
            mgr = _make_episode_manager(store=exp_store, env=env)
            mem_idx = _make_memory_index(mem_store=mem_store, exp_store=exp_store, env=env)
            retriever = ExperienceRetriever(
                memory_index=mem_idx, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )

            fsig = _sha(b"5-col-csv-v2")
            # 1. Exact match (episode enforces superset of query constraints -> compatible per W6-I06!)
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W609-EXACT", execution_id="EXEC-W609-EXACT", target_hypothesis_id="HYP-W609",
                domains=("technological",), constraints=("budget_zero_usd", "no_network"),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION, feature_schema_signature=fsig, seed=21,
            )
            # 2. Analogy: missing required query constraint (`no_network` absent from episode) -> PARTIAL_CONTEXT_ANALOGY!
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W609-ANALOGY-CON", execution_id="EXEC-W609-ACON", target_hypothesis_id="HYP-W609",
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION, feature_schema_signature=fsig, seed=22,
            )
            # 3. Analogy: different domain (physical) with same tool -> PARTIAL_CONTEXT_ANALOGY!
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W609-ANALOGY-DOM", execution_id="EXEC-W609-ADOM", target_hypothesis_id="HYP-W609",
                domains=("physical",), constraints=("budget_zero_usd", "no_network"),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION, feature_schema_signature=fsig, seed=23,
            )
            # 4. Incompatible: different tool AND disjoint domain -> excluded_incompatible_count == 1!
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W609-INCOMPAT", execution_id="EXEC-W609-INCOMPAT", target_hypothesis_id="HYP-W609",
                domains=("biological",), constraints=("budget_zero_usd",),
                tool_id="other_tool.v1", tool_version="1.0.0", feature_schema_signature=_sha(b"other-schema"), seed=24,
            )

            res = retriever.retrieve(
                retrieval_id="RET-W609-1",
                query=ExperienceQueryContext(
                    project_id="UNIVERSAL_AI_FACTORY",
                    domains=("technological",),
                    constraints=("budget_zero_usd", "no_network"),
                    tool_id=HANDLER_V2_TOOL_ID,
                    tool_version=HANDLER_V2_VERSION,
                    feature_schema_signature=fsig,
                    target_hypothesis_id="HYP-W609",
                ),
            )
            self.assertEqual(res["excluded_incompatible_count"], 1)
            self.assertFalse(res["insufficient_evidence"])
            by_id = {m["episode_id"]: m for m in res["matches"]}
            self.assertEqual(set(by_id.keys()), {"EP-W609-EXACT", "EP-W609-ANALOGY-CON", "EP-W609-ANALOGY-DOM"})

            self.assertEqual(by_id["EP-W609-EXACT"]["match_tier"], "EXACT_CONTEXT_MATCH")
            self.assertTrue(by_id["EP-W609-EXACT"]["equivalence_claim"])
            self.assertEqual(by_id["EP-W609-EXACT"]["context_deltas"], [])

            for aid in ("EP-W609-ANALOGY-CON", "EP-W609-ANALOGY-DOM"):
                self.assertEqual(by_id[aid]["match_tier"], "PARTIAL_CONTEXT_ANALOGY")
                self.assertFalse(by_id[aid]["equivalence_claim"])
                self.assertTrue(len(by_id[aid]["context_deltas"]) >= 1)
                self.assertTrue(len(by_id[aid]["applicability_warnings"]) >= 1)

    # ------------------------------------------------------------------
    # W6-10: Cross-project memory, retrieval & contradiction isolation (W6-I01)
    # ------------------------------------------------------------------
    def test_w6_10_cross_project_memory_retrieval_and_contradiction_isolation(self) -> None:
        """W6-10: Strict project_id isolation across EvidenceMemoryIndex, ExperienceRetriever, and ContradictionEngine."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_10_") as tmp:
            exp_store = W6ExperienceStore(tmp / "w6_exp.db")
            mem_store = W6MemoryStore(tmp / "w6_mem.db")
            both_projs = frozenset({"UNIVERSAL_AI_FACTORY", "PROJECT_BETA"})
            mgr = _make_episode_manager(store=exp_store, env=env, allowed_projects=both_projs)
            mem_idx = _make_memory_index(mem_store=mem_store, exp_store=exp_store, env=env, allowed_projects=both_projs)

            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W610-A", execution_id="EXEC-W610-A", target_hypothesis_id="HYP-SHARED",
                project_id="UNIVERSAL_AI_FACTORY", seed=31, holdout_f1=0.92,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-W610-B", execution_id="EXEC-W610-B", target_hypothesis_id="HYP-SHARED",
                project_id="PROJECT_BETA", seed=32, holdout_f1=0.68,
            )

            ret_a = ExperienceRetriever(
                memory_index=mem_idx, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )
            res_a = ret_a.retrieve(
                retrieval_id="RET-W610-A",
                query=ExperienceQueryContext(
                    project_id="UNIVERSAL_AI_FACTORY",
                    domains=("technological",),
                    constraints=("budget_zero_usd",),
                    tool_id=HANDLER_V2_TOOL_ID,
                    tool_version=HANDLER_V2_VERSION,
                    feature_schema_signature=_sha(b"5-col-csv-v2"),
                ),
            )
            self.assertEqual([m["episode_id"] for m in res_a["matches"]], ["EP-W610-A"])

            # Unauthorized project query rejected fail-closed
            with self.assertRaisesRegex(PermissionError, "w6_project_isolation_violation"):
                ret_a.retrieve(
                    retrieval_id="RET-W610-FORBID",
                    query=ExperienceQueryContext(
                        project_id="PROJECT_BETA",
                        domains=("technological",),
                        constraints=("budget_zero_usd",),
                        tool_id=HANDLER_V2_TOOL_ID,
                        tool_version=HANDLER_V2_VERSION,
                        feature_schema_signature=_sha(b"5-col-csv-v2"),
                    ),
                )

            # Cross-project contradiction pair rejected fail-closed
            contra = ContradictionEngine(
                memory_index=mem_idx, allowed_projects=both_projs, clock=lambda: env["ts"]["now_iso"]
            )
            with self.assertRaisesRegex(PermissionError, "w6_project_isolation_violation"):
                contra.detect_and_record(
                    project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-W610-A", episode_b_id="EP-W610-B"
                )

    # ------------------------------------------------------------------
    # W6-11: All 4 contradiction kinds, insufficient data, non-destructive resolution & concurrency
    # ------------------------------------------------------------------
    def test_w6_11_contradiction_engine_all_4_kinds_nondestructive_resolution_and_concurrency(self) -> None:
        """W6-11: Detects all 4 conflict kinds, enforces strict resolution proof, preserves history & deduplicates concurrently."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_11_") as tmp:
            exp_store = W6ExperienceStore(tmp / "w6_exp.db")
            mem_store = W6MemoryStore(tmp / "w6_mem.db")
            mgr = _make_episode_manager(store=exp_store, env=env)
            graph = HypothesisGraphEngine(
                store=exp_store, w6_trust_bundle=env["w6_tb"], allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )
            mem_idx = _make_memory_index(mem_store=mem_store, exp_store=exp_store, env=env)
            contra = ContradictionEngine(
                memory_index=mem_idx, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )

            for hid in ("HYP-POL", "HYP-NUM", "HYP-DOM", "HYP-DRIFT"):
                graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id=hid, statement=f"Hypothesis {hid}")

            # 1. POLARITY_REVERSAL (HIGH)
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-POL-POS", execution_id="EXEC-POL-POS", target_hypothesis_id="HYP-POL",
                seed=41, holdout_f1=0.88, neg_ctrl_f1=0.45,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-POL-REF", execution_id="EXEC-POL-REF", target_hypothesis_id="HYP-POL",
                seed=42, holdout_f1=0.80, neg_ctrl_f1=0.85, close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            pol_recs = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-POL-POS", episode_b_id="EP-POL-REF"
            )
            pol_kinds = {r["contradiction_kind"]: r for r in pol_recs}
            self.assertIn("POLARITY_REVERSAL", pol_kinds)
            self.assertEqual(pol_kinds["POLARITY_REVERSAL"]["severity"], "HIGH")

            # 2. DIRECT_NUMERIC_CONFLICT (HIGH) + Concurrent deduplication race (6 threads, mixed (A,B) and (B,A)!)
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-NUM-HI", execution_id="EXEC-NUM-HI", target_hypothesis_id="HYP-NUM",
                seed=43, holdout_f1=0.94, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-NUM-LO", execution_id="EXEC-NUM-LO", target_hypothesis_id="HYP-NUM",
                seed=44, holdout_f1=0.72, neg_ctrl_f1=0.40,
            )
            barrier = threading.Barrier(6)

            def _race_detect(idx: int) -> str:
                barrier.wait(timeout=10.0)
                a_id, b_id = ("EP-NUM-HI", "EP-NUM-LO") if idx % 2 == 0 else ("EP-NUM-LO", "EP-NUM-HI")
                recs = contra.detect_and_record(
                    project_id="UNIVERSAL_AI_FACTORY", episode_a_id=a_id, episode_b_id=b_id, sync_graph=False
                )
                return recs[0]["contradiction_id"]

            with ThreadPoolExecutor(max_workers=6) as pool:
                cids = list(pool.map(_race_detect, range(6)))
            self.assertEqual(len(set(cids)), 1)  # Strictly 1 deduplicated contradiction across all 6 racing threads!
            num_cid = cids[0]
            contra.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")

            # 3. DOMAIN_BOUNDARY_CONFLICT (MEDIUM) + SCOPED_TO_DISTINCT_DOMAINS resolution
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-DOM-TECH", execution_id="EXEC-DOM-TECH", target_hypothesis_id="HYP-DOM",
                domains=("technological",), seed=45, holdout_f1=0.93, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-DOM-PHYS", execution_id="EXEC-DOM-PHYS", target_hypothesis_id="HYP-DOM",
                domains=("physical",), seed=46, holdout_f1=0.70, neg_ctrl_f1=0.40,
            )
            dom_recs = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-DOM-TECH", episode_b_id="EP-DOM-PHYS"
            )
            self.assertEqual(len(dom_recs), 1)
            self.assertEqual(dom_recs[0]["contradiction_kind"], "DOMAIN_BOUNDARY_CONFLICT")
            self.assertEqual(dom_recs[0]["severity"], "MEDIUM")
            # Scoping resolution using new independent episode C
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-DOM-SCOPE", execution_id="EXEC-DOM-SCOPE", target_hypothesis_id="HYP-DOM",
                domains=("physical",), seed=47, holdout_f1=0.71, neg_ctrl_f1=0.40,
            )
            scoped = contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=dom_recs[0]["contradiction_id"],
                resolution_status="SCOPED_TO_DISTINCT_DOMAINS",
                resolving_episode_id="EP-DOM-SCOPE",
                resolution_rationale="Verified distinct performance bounds across technological vs physical domains.",
            )
            self.assertEqual(scoped["resolution_status"], "SCOPED_TO_DISTINCT_DOMAINS")

            # 4. TEMPORAL_DRIFT_CONFLICT (HIGH) across strictly non-overlapping chronological windows
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-DRIFT-EARLY", execution_id="EXEC-DRIFT-EARLY", target_hypothesis_id="HYP-DRIFT",
                seed=48, holdout_f1=0.93, neg_ctrl_f1=0.40,
                window_start="2026-01-01T00:00:00Z", window_end="2026-01-31T23:59:59Z",
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-DRIFT-LATE", execution_id="EXEC-DRIFT-LATE", target_hypothesis_id="HYP-DRIFT",
                seed=49, holdout_f1=0.70, neg_ctrl_f1=0.40,
                window_start="2026-03-01T00:00:00Z", window_end="2026-03-31T23:59:59Z",
            )
            drift_recs = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-DRIFT-EARLY", episode_b_id="EP-DRIFT-LATE"
            )
            self.assertEqual(len(drift_recs), 1)
            self.assertEqual(drift_recs[0]["contradiction_kind"], "TEMPORAL_DRIFT_CONFLICT")
            self.assertEqual(drift_recs[0]["severity"], "HIGH")

            # 5. Strict non-destructive resolution of DIRECT_NUMERIC_CONFLICT (`RESOLVED_BY_DISCRIMINATING_EXPERIMENT`)
            # 5a. Reject missing preregistration/DAG bundle
            _, w5_c_badctx, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-NUM-BADCTX", execution_id="EXEC-NUM-BADCTX", target_hypothesis_id="HYP-NUM",
                domains=("physical",), seed=50, holdout_f1=0.89, neg_ctrl_f1=0.40,
            )
            with self.assertRaisesRegex(PermissionError, "w6_resolution_missing_preregistration_or_dag_bundle"):
                contra.resolve_contradiction(
                    project_id="UNIVERSAL_AI_FACTORY",
                    contradiction_id=num_cid,
                    resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                    resolving_episode_id="EP-NUM-BADCTX",
                    resolution_rationale="Missing bundle must fail.",
                )
            # 5b. Reject analogy/non-exact context C even with valid W5 bundle!
            with self.assertRaisesRegex(PermissionError, "w6_resolution_context_mismatch"):
                contra.resolve_contradiction(
                    project_id="UNIVERSAL_AI_FACTORY",
                    contradiction_id=num_cid,
                    resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                    resolving_episode_id="EP-NUM-BADCTX",
                    resolution_rationale="Wrong domain analogy must fail.",
                    experiment_spec=w5_c_badctx["spec"],
                    execution_authorization=w5_c_badctx["auth"],
                    telemetry_envelope=w5_c_badctx["telemetry"],
                    execution_receipt=w5_c_badctx["receipt"],
                    raw_provenance_receipt=w5_c_badctx["raw_provenance_receipt"],
                    expected_input_digest=w5_c_badctx["expected_input_digest"],
                    input_artifacts=w5_c_badctx["input_artifacts"],
                    output_artifacts=w5_c_badctx["output_artifacts"],
                )
            # 5c. Reject reusing A or B
            with self.assertRaisesRegex(PermissionError, "w6_resolution_episode_not_distinct"):
                contra.resolve_contradiction(
                    project_id="UNIVERSAL_AI_FACTORY",
                    contradiction_id=num_cid,
                    resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                    resolving_episode_id="EP-NUM-HI",
                    resolution_rationale="Reusing A must fail.",
                )

            # 5d. Authentic independent pre-registered discriminating episode C passes FULL preregistration + Receipt DAG!
            _, w5_c_ok, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-NUM-DISC", execution_id="EXEC-NUM-DISC", target_hypothesis_id="HYP-NUM",
                domains=("technological",), seed=51, holdout_f1=0.91, neg_ctrl_f1=0.40,
            )
            # Snapshot original detection row to prove W6-I07 non-destructive history preservation!
            conn = sqlite3.connect(str(tmp / "w6_mem.db"))
            try:
                orig_det_row = conn.execute(
                    "SELECT detection_json FROM w6_contradiction_detections WHERE contradiction_id = ?", (num_cid,)
                ).fetchone()[0]
            finally:
                conn.close()

            resolved_num = contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=num_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-NUM-DISC",
                resolution_rationale="Independent pre-registered discriminating experiment confirmed 0.91 holdout_f1.",
                experiment_spec=w5_c_ok["spec"],
                execution_authorization=w5_c_ok["auth"],
                telemetry_envelope=w5_c_ok["telemetry"],
                execution_receipt=w5_c_ok["receipt"],
                raw_provenance_receipt=w5_c_ok["raw_provenance_receipt"],
                expected_input_digest=w5_c_ok["expected_input_digest"],
                input_artifacts=w5_c_ok["input_artifacts"],
                output_artifacts=w5_c_ok["output_artifacts"],
            )
            self.assertEqual(resolved_num["resolution_status"], "RESOLVED_BY_DISCRIMINATING_EXPERIMENT")

            conn = sqlite3.connect(str(tmp / "w6_mem.db"))
            try:
                after_det_row = conn.execute(
                    "SELECT detection_json FROM w6_contradiction_detections WHERE contradiction_id = ?", (num_cid,)
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(orig_det_row, after_det_row)  # Historical detection record 100% immutable!

            # 6. Insufficient holdout samples abstains from fabricating false numeric conflict
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-TINY-1", execution_id="EXEC-TINY-1", target_hypothesis_id="HYP-NUM",
                seed=52, holdout_f1=0.95, neg_ctrl_f1=0.40, holdout_count=2,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-TINY-2", execution_id="EXEC-TINY-2", target_hypothesis_id="HYP-NUM",
                seed=53, holdout_f1=0.68, neg_ctrl_f1=0.40, holdout_count=2,
            )
            self.assertEqual(
                contra.detect_and_record(
                    project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-TINY-1", episode_b_id="EP-TINY-2"
                ),
                [],
            )
            self.assertTrue(mem_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)
            self.assertTrue(exp_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)

    # ------------------------------------------------------------------
    # W6-12: CONTESTED lifecycle, outbox crash recovery, atomic CAS race & 5-table SQLite tamper detection
    # ------------------------------------------------------------------
    def test_w6_12_contested_lifecycle_outbox_crash_recovery_atomic_cas_and_all_table_tampers(self) -> None:
        """W6-12: Operational failure exclusion, missing-node guard, crash reconciliation, multi-HIGH restore, CAS & tamper tests."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_12_") as tmp:
            exp_path = tmp / "w6_exp.db"
            mem_path = tmp / "w6_mem.db"
            exp_store = W6ExperienceStore(exp_path)
            mem_store = W6MemoryStore(mem_path)
            mgr = _make_episode_manager(store=exp_store, env=env)
            graph = HypothesisGraphEngine(
                store=exp_store, w6_trust_bundle=env["w6_tb"], allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )
            mem_idx = _make_memory_index(mem_store=mem_store, exp_store=exp_store, env=env)
            retriever = ExperienceRetriever(
                memory_index=mem_idx, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )
            contra = ContradictionEngine(
                memory_index=mem_idx, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )

            def _node_status(nid: str) -> str:
                c = sqlite3.connect(str(exp_path))
                try:
                    return str(
                        c.execute(
                            "SELECT status FROM w6_hypothesis_nodes WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND node_id = ?",
                            (nid,),
                        ).fetchone()[0]
                    )
                finally:
                    c.close()

            # 1. Missing target hypothesis node MUST fail closed (never auto-creates node!)
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-GHOST-1", execution_id="EXEC-GHOST-1", target_hypothesis_id="HYP-NONEXISTENT",
                seed=61, holdout_f1=0.93, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-GHOST-2", execution_id="EXEC-GHOST-2", target_hypothesis_id="HYP-NONEXISTENT",
                seed=62, holdout_f1=0.70, neg_ctrl_f1=0.40,
            )
            with self.assertRaisesRegex(PermissionError, "w6_contradiction_target_node_not_found"):
                contra.detect_and_record(
                    project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-GHOST-1", episode_b_id="EP-GHOST-2"
                )

            # 2. Operational failure MUST NOT trigger false contradiction or CONTESTED status!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-LIFE", statement="Lifecycle hypothesis", status="VERIFIED")
            _, w5_l1, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-LIFE-1", execution_id="EXEC-LIFE-1", target_hypothesis_id="HYP-LIFE",
                seed=63, holdout_f1=0.94, neg_ctrl_f1=0.40,
            )
            mgr.open_episode(
                episode_id="EP-LIFE-OPFAIL", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_l1["task"], hypothesis_set=w5_l1["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-LIFE-OPFAIL",
                failure_category="PRE_CONTEXT_OPERATIONAL_ERROR", error_code="OOM",
            )
            mem_idx.index_episode(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-LIFE-OPFAIL", target_hypothesis_id="HYP-LIFE"
            )
            self.assertEqual(
                contra.detect_and_record(
                    project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-LIFE-1", episode_b_id="EP-LIFE-OPFAIL"
                ),
                [],
            )
            self.assertEqual(_node_status("HYP-LIFE"), "VERIFIED")

            # 3. Simulated crash between committing HIGH contradiction #1 in W6MemoryStore and updating W6ExperienceStore!
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-LIFE-2", execution_id="EXEC-LIFE-2", target_hypothesis_id="HYP-LIFE",
                seed=64, holdout_f1=0.71, neg_ctrl_f1=0.40,
            )
            c1_list = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_a_id="EP-LIFE-1",
                episode_b_id="EP-LIFE-2",
                sync_graph=False,  # Simulates abrupt crash right before graph sync!
            )
            c1_id = c1_list[0]["contradiction_id"]
            # Node is still VERIFIED prior to reconciliation, YET ExperienceRetriever ALREADY surfaces the HIGH contradiction!
            self.assertEqual(_node_status("HYP-LIFE"), "VERIFIED")
            ret_pre = retriever.retrieve(
                retrieval_id="RET-W612-PRE",
                query=ExperienceQueryContext(
                    project_id="UNIVERSAL_AI_FACTORY",
                    domains=("technological",),
                    constraints=("budget_zero_usd",),
                    tool_id=HANDLER_V2_TOOL_ID,
                    tool_version=HANDLER_V2_VERSION,
                    feature_schema_signature=_sha(b"5-col-csv-v2"),
                    target_hypothesis_id="HYP-LIFE",
                ),
            )
            self.assertTrue(ret_pre["insufficient_evidence"])
            self.assertEqual([h["contradiction_id"] for h in ret_pre["unresolved_high_contradictions"]], [c1_id])

            # Reconcile pending outbox -> atomically transitions VERIFIED -> CONTESTED; 2nd reconcile is 100% idempotent!
            rep1 = contra.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertEqual(rep1.delivered_count, 1)
            self.assertEqual(rep1.remaining_pending_count, 0)
            self.assertEqual(_node_status("HYP-LIFE"), "CONTESTED")
            rep2 = contra.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertEqual(rep2.delivered_count, 0)

            # 4. Add a 2nd simultaneous HIGH contradiction on HYP-LIFE -> resolving #1 keeps CONTESTED; resolving #2 restores VERIFIED!
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-LIFE-3", execution_id="EXEC-LIFE-3", target_hypothesis_id="HYP-LIFE",
                seed=65, holdout_f1=0.69, neg_ctrl_f1=0.40,
            )
            c2_list = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-LIFE-1", episode_b_id="EP-LIFE-3"
            )
            c2_id = c2_list[0]["contradiction_id"]
            self.assertEqual(_node_status("HYP-LIFE"), "CONTESTED")

            _, w5_disc1, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-LIFE-DISC1", execution_id="EXEC-LIFE-DISC1", target_hypothesis_id="HYP-LIFE",
                seed=66, holdout_f1=0.92, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=c1_id,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-LIFE-DISC1",
                resolution_rationale="Resolved contradiction #1 while #2 still open.",
                experiment_spec=w5_disc1["spec"],
                execution_authorization=w5_disc1["auth"],
                telemetry_envelope=w5_disc1["telemetry"],
                execution_receipt=w5_disc1["receipt"],
                raw_provenance_receipt=w5_disc1["raw_provenance_receipt"],
                expected_input_digest=w5_disc1["expected_input_digest"],
                input_artifacts=w5_disc1["input_artifacts"],
                output_artifacts=w5_disc1["output_artifacts"],
            )
            # MUST remain CONTESTED because c2_id is still UNRESOLVED!
            self.assertEqual(_node_status("HYP-LIFE"), "CONTESTED")

            _, w5_disc2, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-LIFE-DISC2", execution_id="EXEC-LIFE-DISC2", target_hypothesis_id="HYP-LIFE",
                seed=67, holdout_f1=0.93, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=c2_id,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-LIFE-DISC2",
                resolution_rationale="Resolved last HIGH contradiction -> restore pre_contested_status VERIFIED.",
                experiment_spec=w5_disc2["spec"],
                execution_authorization=w5_disc2["auth"],
                telemetry_envelope=w5_disc2["telemetry"],
                execution_receipt=w5_disc2["receipt"],
                raw_provenance_receipt=w5_disc2["raw_provenance_receipt"],
                expected_input_digest=w5_disc2["expected_input_digest"],
                input_artifacts=w5_disc2["input_artifacts"],
                output_artifacts=w5_disc2["output_artifacts"],
            )
            # Restored cleanly to original pre_contested_status == VERIFIED!
            self.assertEqual(_node_status("HYP-LIFE"), "VERIFIED")

            # 5. Atomic CAS protection: if node becomes SUPERSEDED before RESTORE_HYPOTHESIS_STATUS delivers,
            #    atomic CAS MUST NOT overwrite SUPERSEDED -> records SKIPPED_SUPERSEDED_STATE!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-CAS", statement="CAS race node", status="ACTIVE")
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CAS-1", execution_id="EXEC-CAS-1", target_hypothesis_id="HYP-CAS",
                seed=71, holdout_f1=0.94, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CAS-2", execution_id="EXEC-CAS-2", target_hypothesis_id="HYP-CAS",
                seed=72, holdout_f1=0.70, neg_ctrl_f1=0.40,
            )
            cas_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-CAS-1", episode_b_id="EP-CAS-2"
            )[0]["contradiction_id"]
            self.assertEqual(_node_status("HYP-CAS"), "CONTESTED")

            _, w5_cas_disc, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CAS-DISC", execution_id="EXEC-CAS-DISC", target_hypothesis_id="HYP-CAS",
                seed=73, holdout_f1=0.91, neg_ctrl_f1=0.40,
            )
            # Resolve with sync_graph=False so RESTORE_HYPOTHESIS_STATUS is pending in outbox
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=cas_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-CAS-DISC",
                resolution_rationale="Pending restore to test atomic CAS against SUPERSEDED.",
                experiment_spec=w5_cas_disc["spec"],
                execution_authorization=w5_cas_disc["auth"],
                telemetry_envelope=w5_cas_disc["telemetry"],
                execution_receipt=w5_cas_disc["receipt"],
                raw_provenance_receipt=w5_cas_disc["raw_provenance_receipt"],
                expected_input_digest=w5_cas_disc["expected_input_digest"],
                input_artifacts=w5_cas_disc["input_artifacts"],
                output_artifacts=w5_cas_disc["output_artifacts"],
                sync_graph=False,
            )
            # Transition HYP-CAS to SUPERSEDED before pending restore delivers -> atomic CAS MUST skip!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-CAS", statement="CAS race node", status="SUPERSEDED")
            cas_rep = contra.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertEqual(cas_rep.skipped_superseded_count, 1)
            self.assertEqual(cas_rep.remaining_pending_count, 0)
            self.assertEqual(_node_status("HYP-CAS"), "SUPERSEDED")  # NEVER clobbered back to ACTIVE!

            # 5b. Concurrent CAS race (`ThreadPoolExecutor` + `Barrier`): simultaneous SUPERSEDED vs RESTORE_HYPOTHESIS_STATUS
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-RACE", statement="Concurrent CAS node", status="ACTIVE")
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-RC-1", execution_id="EXEC-RC-1", target_hypothesis_id="HYP-RACE",
                seed=74, holdout_f1=0.94, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-RC-2", execution_id="EXEC-RC-2", target_hypothesis_id="HYP-RACE",
                seed=75, holdout_f1=0.70, neg_ctrl_f1=0.40,
            )
            rc_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-RC-1", episode_b_id="EP-RC-2"
            )[0]["contradiction_id"]
            _, w5_rc_disc, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-RC-DISC", execution_id="EXEC-RC-DISC", target_hypothesis_id="HYP-RACE",
                seed=76, holdout_f1=0.91, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=rc_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-RC-DISC",
                resolution_rationale="Concurrent CAS race.",
                experiment_spec=w5_rc_disc["spec"],
                execution_authorization=w5_rc_disc["auth"],
                telemetry_envelope=w5_rc_disc["telemetry"],
                execution_receipt=w5_rc_disc["receipt"],
                raw_provenance_receipt=w5_rc_disc["raw_provenance_receipt"],
                expected_input_digest=w5_rc_disc["expected_input_digest"],
                input_artifacts=w5_rc_disc["input_artifacts"],
                output_artifacts=w5_rc_disc["output_artifacts"],
                sync_graph=False,
            )
            # Real multi-process CAS race: independent OS subprocess transitions HYP-RACE -> SUPERSEDED
            # concurrently with parent running atomic CAS reconcile_pending_graph_sync()!
            ready_flag = tmp / "cas_child_ready.flag"
            go_flag = tmp / "cas_go.flag"
            child_code = (
                "import hashlib, pathlib, sys, time\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from scientific_center import W6ExperienceStore, jcs_sha256\n"
                "from scientific_center.w6_episode_graph import _AtomicEventPlan\n"
                f"exp = W6ExperienceStore({str(exp_path)!r})\n"
                f"ready = pathlib.Path({str(ready_flag)!r})\n"
                f"go = pathlib.Path({str(go_flag)!r})\n"
                "ready.write_text('ready', encoding='utf-8')\n"
                "deadline = time.monotonic() + 15.0\n"
                "while not go.exists() and time.monotonic() < deadline:\n"
                "    time.sleep(0.005)\n"
                "def _prep(conn):\n"
                "    exp._verify_integrity_on_conn(conn, project_id='UNIVERSAL_AI_FACTORY')\n"
                "    stmt, st, cr, _ = conn.execute(\"SELECT statement, status, created_at, updated_at FROM w6_hypothesis_nodes WHERE project_id='UNIVERSAL_AI_FACTORY' AND node_id='HYP-RACE'\").fetchone()\n"
                f"    now_s = {env['ts']['now_iso']!r}\n"
                "    rec = {'project_id': 'UNIVERSAL_AI_FACTORY', 'node_id': 'HYP-RACE', 'statement': stmt, 'status': 'SUPERSEDED', 'created_at': cr, 'updated_at': now_s}\n"
                "    ik = hashlib.sha256(f'CHILD|SUP|{jcs_sha256(rec)}'.encode('utf-8')).hexdigest()\n"
                "    return _AtomicEventPlan(event_id=f'WEV-{ik[:16].upper()}', project_id='UNIVERSAL_AI_FACTORY', episode_id='NODE:HYP-RACE', transition_id='GRAPH_UPDATE_NODE_STATUS', idempotency_key=ik, actor_id='W6-CHILD-RACE-1', actor_role='hypothesis_graph_engine', occurred_at=now_s, payload={'node': rec}, apply_fn=lambda c: c.execute(\"UPDATE w6_hypothesis_nodes SET status='SUPERSEDED', updated_at=? WHERE project_id='UNIVERSAL_AI_FACTORY' AND node_id='HYP-RACE'\", (now_s,)), result='OK')\n"
                "exp.run_atomic_event_tx(_prep)\n"
            )
            child_env = dict(os.environ)
            child_env["PYTHONDONTWRITEBYTECODE"] = "1"
            child_env["UPKB_SQL_CORE_ROOT"] = str(ROOT)
            proc_child = subprocess.Popen(
                [sys.executable, "-B", "-c", child_code],
                cwd=str(ROOT),
                env=child_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            import time as _time
            wait_dl = _time.monotonic() + 15.0
            while not ready_flag.exists() and _time.monotonic() < wait_dl:
                _time.sleep(0.01)
            self.assertTrue(ready_flag.exists(), "CAS child process failed to become ready")
            go_flag.write_text("go", encoding="utf-8")
            contra.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            out_c, err_c = proc_child.communicate(timeout=30.0)
            self.assertEqual(proc_child.returncode, 0, f"CAS child failed: {out_c}\n{err_c}")
            # Regardless of OS process scheduling order, final status MUST be SUPERSEDED!
            self.assertEqual(_node_status("HYP-RACE"), "SUPERSEDED")

            # 5c. P1-2 REGRESSION TEST #1:
            #     `ACTIVE snapshot -> concurrent VERIFIED -> MARK delivery -> resolve -> VERIFIED must remain VERIFIED!`
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-MK-CAS", statement="MARK CAS rebase node", status="ACTIVE")
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-MKCAS-1", execution_id="EXEC-MKCAS-1", target_hypothesis_id="HYP-MK-CAS",
                seed=81, holdout_f1=0.95, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-MKCAS-2", execution_id="EXEC-MKCAS-2", target_hypothesis_id="HYP-MK-CAS",
                seed=82, holdout_f1=0.69, neg_ctrl_f1=0.40,
            )
            # Enqueue MARK with snapshot == ACTIVE (sync_graph=False simulates window before MARK delivery)
            mk_cas_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_a_id="EP-MKCAS-1",
                episode_b_id="EP-MKCAS-2",
                sync_graph=False,
            )[0]["contradiction_id"]
            self.assertEqual(_node_status("HYP-MK-CAS"), "ACTIVE")
            # Concurrent writer promotes HYP-MK-CAS from ACTIVE -> VERIFIED BEFORE MARK delivers!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-MK-CAS", statement="MARK CAS rebase node", status="VERIFIED")
            self.assertEqual(_node_status("HYP-MK-CAS"), "VERIFIED")
            # MARK delivery MUST detect CAS mismatch (expected ACTIVE != observed VERIFIED), append-only skip stale
            # command, rebase to pre_contested_status='VERIFIED', and transition VERIFIED -> CONTESTED!
            mk_rep = contra.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertEqual(mk_rep.skipped_superseded_count, 1)
            self.assertEqual(mk_rep.delivered_count, 1)
            self.assertEqual(mk_rep.remaining_pending_count, 0)
            self.assertEqual(_node_status("HYP-MK-CAS"), "CONTESTED")
            # Now resolve the contradiction -> MUST restore to VERIFIED (NEVER clobber back to stale ACTIVE)!
            _, w5_mk_disc, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-MKCAS-DISC", execution_id="EXEC-MKCAS-DISC", target_hypothesis_id="HYP-MK-CAS",
                seed=83, holdout_f1=0.92, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=mk_cas_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-MKCAS-DISC",
                resolution_rationale="Resolve after MARK CAS rebase -> VERIFIED must remain VERIFIED.",
                experiment_spec=w5_mk_disc["spec"],
                execution_authorization=w5_mk_disc["auth"],
                telemetry_envelope=w5_mk_disc["telemetry"],
                execution_receipt=w5_mk_disc["receipt"],
                raw_provenance_receipt=w5_mk_disc["raw_provenance_receipt"],
                expected_input_digest=w5_mk_disc["expected_input_digest"],
                input_artifacts=w5_mk_disc["input_artifacts"],
                output_artifacts=w5_mk_disc["output_artifacts"],
            )
            self.assertEqual(_node_status("HYP-MK-CAS"), "VERIFIED")

            # 5d. P1-2 REGRESSION TEST #2:
            #     Historical `pre_contested_status` from a COMPLETED cycle MUST NEVER be reused in a later cycle!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-CYCLE", statement="Multi-cycle node", status="ACTIVE")
            # Cycle 1: ACTIVE -> CONTESTED -> ACTIVE (completed!)
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-1A", execution_id="EXEC-CYC-1A", target_hypothesis_id="HYP-CYCLE",
                seed=91, holdout_f1=0.94, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-1B", execution_id="EXEC-CYC-1B", target_hypothesis_id="HYP-CYCLE",
                seed=92, holdout_f1=0.69, neg_ctrl_f1=0.40,
            )
            cyc1_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-CYC-1A", episode_b_id="EP-CYC-1B"
            )[0]["contradiction_id"]
            self.assertEqual(_node_status("HYP-CYCLE"), "CONTESTED")
            _, w5_cyc1_d, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-1D", execution_id="EXEC-CYC-1D", target_hypothesis_id="HYP-CYCLE",
                seed=93, holdout_f1=0.91, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=cyc1_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-CYC-1D",
                resolution_rationale="Complete Cycle 1 (ACTIVE -> CONTESTED -> ACTIVE).",
                experiment_spec=w5_cyc1_d["spec"],
                execution_authorization=w5_cyc1_d["auth"],
                telemetry_envelope=w5_cyc1_d["telemetry"],
                execution_receipt=w5_cyc1_d["receipt"],
                raw_provenance_receipt=w5_cyc1_d["raw_provenance_receipt"],
                expected_input_digest=w5_cyc1_d["expected_input_digest"],
                input_artifacts=w5_cyc1_d["input_artifacts"],
                output_artifacts=w5_cyc1_d["output_artifacts"],
            )
            self.assertEqual(_node_status("HYP-CYCLE"), "ACTIVE")

            # Cycle 2A: Node externally set to CONTESTED after Cycle 1 completed -> new HIGH contradiction MUST NOT
            # reuse Cycle 1's historical 'ACTIVE'; resolving it MUST leave node CONTESTED (no stale restore to ACTIVE)!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-CYCLE", statement="Multi-cycle node", status="CONTESTED")
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-2A", execution_id="EXEC-CYC-2A", target_hypothesis_id="HYP-CYCLE",
                seed=94, holdout_f1=0.95, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-2B", execution_id="EXEC-CYC-2B", target_hypothesis_id="HYP-CYCLE",
                seed=95, holdout_f1=0.68, neg_ctrl_f1=0.40,
            )
            cyc2_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-CYC-2A", episode_b_id="EP-CYC-2B"
            )[0]["contradiction_id"]
            _, w5_cyc2_d, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-2D", execution_id="EXEC-CYC-2D", target_hypothesis_id="HYP-CYCLE",
                seed=96, holdout_f1=0.92, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=cyc2_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-CYC-2D",
                resolution_rationale="Resolve Cycle 2A without reusing Cycle 1 historical ACTIVE.",
                experiment_spec=w5_cyc2_d["spec"],
                execution_authorization=w5_cyc2_d["auth"],
                telemetry_envelope=w5_cyc2_d["telemetry"],
                execution_receipt=w5_cyc2_d["receipt"],
                raw_provenance_receipt=w5_cyc2_d["raw_provenance_receipt"],
                expected_input_digest=w5_cyc2_d["expected_input_digest"],
                input_artifacts=w5_cyc2_d["input_artifacts"],
                output_artifacts=w5_cyc2_d["output_artifacts"],
            )
            self.assertEqual(_node_status("HYP-CYCLE"), "CONTESTED")

            # Cycle 3: Node promoted to VERIFIED -> two overlapping HIGH contradictions -> MUST inherit Cycle 3's
            # VERIFIED (NOT Cycle 1's ACTIVE!) and restore VERIFIED when both resolve!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-CYCLE", statement="Multi-cycle node", status="VERIFIED")
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-3A", execution_id="EXEC-CYC-3A", target_hypothesis_id="HYP-CYCLE",
                seed=97, holdout_f1=0.95, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-3B", execution_id="EXEC-CYC-3B", target_hypothesis_id="HYP-CYCLE",
                seed=98, holdout_f1=0.67, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-3C", execution_id="EXEC-CYC-3C", target_hypothesis_id="HYP-CYCLE",
                seed=99, holdout_f1=0.66, neg_ctrl_f1=0.40,
            )
            cyc3a_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-CYC-3A", episode_b_id="EP-CYC-3B"
            )[0]["contradiction_id"]
            cyc3b_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-CYC-3A", episode_b_id="EP-CYC-3C"
            )[0]["contradiction_id"]
            self.assertEqual(_node_status("HYP-CYCLE"), "CONTESTED")
            _, w5_cyc3_d1, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-3D1", execution_id="EXEC-CYC-3D1", target_hypothesis_id="HYP-CYCLE",
                seed=100, holdout_f1=0.93, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=cyc3a_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-CYC-3D1",
                resolution_rationale="Resolve first of two Cycle 3 HIGH contradictions.",
                experiment_spec=w5_cyc3_d1["spec"],
                execution_authorization=w5_cyc3_d1["auth"],
                telemetry_envelope=w5_cyc3_d1["telemetry"],
                execution_receipt=w5_cyc3_d1["receipt"],
                raw_provenance_receipt=w5_cyc3_d1["raw_provenance_receipt"],
                expected_input_digest=w5_cyc3_d1["expected_input_digest"],
                input_artifacts=w5_cyc3_d1["input_artifacts"],
                output_artifacts=w5_cyc3_d1["output_artifacts"],
            )
            self.assertEqual(_node_status("HYP-CYCLE"), "CONTESTED")
            _, w5_cyc3_d2, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CYC-3D2", execution_id="EXEC-CYC-3D2", target_hypothesis_id="HYP-CYCLE",
                seed=101, holdout_f1=0.94, neg_ctrl_f1=0.40,
            )
            contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=cyc3b_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-CYC-3D2",
                resolution_rationale="Resolve last Cycle 3 HIGH contradiction -> must restore VERIFIED.",
                experiment_spec=w5_cyc3_d2["spec"],
                execution_authorization=w5_cyc3_d2["auth"],
                telemetry_envelope=w5_cyc3_d2["telemetry"],
                execution_receipt=w5_cyc3_d2["receipt"],
                raw_provenance_receipt=w5_cyc3_d2["raw_provenance_receipt"],
                expected_input_digest=w5_cyc3_d2["expected_input_digest"],
                input_artifacts=w5_cyc3_d2["input_artifacts"],
                output_artifacts=w5_cyc3_d2["output_artifacts"],
            )
            self.assertEqual(_node_status("HYP-CYCLE"), "VERIFIED")

            # 5e. Round-2 P1 REGRESSION TEST: Crash AFTER successful W6ExperienceStore CAS (`VERIFIED -> CONTESTED`)
            #     and BEFORE W6MemoryStore writes `DELIVERED`! On restart, reconciliation MUST identify the already-committed
            #     graph CAS event by deterministic idempotency_key, preserve `pre_contested_status == 'VERIFIED'`
            #     (NOT overwrite with 'CONTESTED'), and restore to `VERIFIED` once the last contradiction resolves!
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-CRASH2", statement="Post-CAS crash node", status="VERIFIED")
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CR2-1", execution_id="EXEC-CR2-1", target_hypothesis_id="HYP-CRASH2",
                seed=111, holdout_f1=0.95, neg_ctrl_f1=0.40,
            )
            _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CR2-2", execution_id="EXEC-CR2-2", target_hypothesis_id="HYP-CRASH2",
                seed=112, holdout_f1=0.68, neg_ctrl_f1=0.40,
            )
            cr2_cid = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="EP-CR2-1", episode_b_id="EP-CR2-2", sync_graph=False
            )[0]["contradiction_id"]
            self.assertEqual(_node_status("HYP-CRASH2"), "VERIFIED")

            # Read the enqueued MARK command from W6MemoryStore and commit ONLY W6ExperienceStore CAS (simulating crash
            # immediately after ExperienceStore COMMIT and before MemoryStore writes DELIVERED!)
            c_cr2 = sqlite3.connect(str(mem_path))
            try:
                mark_cmd_row = c_cr2.execute(
                    """
                    SELECT command_id, command_type, target_node_id, contradiction_id, pre_contested_status, target_status
                    FROM w6_graph_sync_outbox_log
                    WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND contradiction_id = ? AND event_kind = 'ENQUEUED'
                    """,
                    (cr2_cid,),
                ).fetchone()
            finally:
                c_cr2.close()
            self.assertIsNotNone(mark_cmd_row)
            st_mid, obs_mid, _ = contra._deliver_single_outbox_command_atomic_cas(
                project_id="UNIVERSAL_AI_FACTORY",
                command_id=str(mark_cmd_row[0]),
                command_type=str(mark_cmd_row[1]),
                target_node_id=str(mark_cmd_row[2]),
                contradiction_id=str(mark_cmd_row[3]),
                pre_contested_status=str(mark_cmd_row[4]),
                target_status=str(mark_cmd_row[5]),
            )
            self.assertEqual(st_mid, "DELIVERED")
            self.assertEqual(obs_mid, "VERIFIED")
            self.assertEqual(_node_status("HYP-CRASH2"), "CONTESTED")

            # Restarted ContradictionEngine reconciles pending MARK -> MUST recover exact pre_contested_status='VERIFIED'!
            restarted_contra_2 = ContradictionEngine(
                memory_index=mem_idx, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), clock=lambda: env["ts"]["now_iso"]
            )
            rec_mid = restarted_contra_2.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertEqual(rec_mid.delivered_count, 1)
            self.assertEqual(rec_mid.skipped_superseded_count, 0)
            self.assertEqual(rec_mid.remaining_pending_count, 0)
            c_cr2_chk = sqlite3.connect(str(mem_path))
            try:
                deliv_row = c_cr2_chk.execute(
                    """
                    SELECT pre_contested_status, note FROM w6_graph_sync_outbox_log
                    WHERE command_id = ? AND event_kind = 'DELIVERED'
                    """,
                    (str(mark_cmd_row[0]),),
                ).fetchone()
            finally:
                c_cr2_chk.close()
            self.assertIsNotNone(deliv_row)
            self.assertEqual(str(deliv_row[0]), "VERIFIED")
            self.assertIn("recovered idempotent event", str(deliv_row[1]))

            # Resolve contradiction (and also verify post-graph-CAS crash recovery on RESTORE_HYPOTHESIS_STATUS!)
            _, w5_cr2_d, _ = _create_and_index_episode(
                mgr=mgr, mem_index=mem_idx, env=env, work_dir=tmp,
                episode_id="EP-CR2-DISC", execution_id="EXEC-CR2-DISC", target_hypothesis_id="HYP-CRASH2",
                seed=113, holdout_f1=0.92, neg_ctrl_f1=0.40,
            )
            restarted_contra_2.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=cr2_cid,
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="EP-CR2-DISC",
                resolution_rationale="Resolve after post-graph-CAS crash -> must restore VERIFIED.",
                experiment_spec=w5_cr2_d["spec"],
                execution_authorization=w5_cr2_d["auth"],
                telemetry_envelope=w5_cr2_d["telemetry"],
                execution_receipt=w5_cr2_d["receipt"],
                raw_provenance_receipt=w5_cr2_d["raw_provenance_receipt"],
                expected_input_digest=w5_cr2_d["expected_input_digest"],
                input_artifacts=w5_cr2_d["input_artifacts"],
                output_artifacts=w5_cr2_d["output_artifacts"],
                sync_graph=False,
            )
            # Simulate crash AFTER ExperienceStore RESTORE (CONTESTED -> VERIFIED) and BEFORE MemoryStore DELIVERED!
            c_cr2_r = sqlite3.connect(str(mem_path))
            try:
                res_cmd_row = c_cr2_r.execute(
                    """
                    SELECT command_id, command_type, target_node_id, contradiction_id, pre_contested_status, target_status
                    FROM w6_graph_sync_outbox_log
                    WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND contradiction_id = ?
                      AND command_type = 'RESTORE_HYPOTHESIS_STATUS' AND event_kind = 'ENQUEUED'
                    """,
                    (cr2_cid,),
                ).fetchone()
            finally:
                c_cr2_r.close()
            self.assertIsNotNone(res_cmd_row)
            self.assertEqual(str(res_cmd_row[5]), "VERIFIED")
            st_rmid, _, _ = restarted_contra_2._deliver_single_outbox_command_atomic_cas(
                project_id="UNIVERSAL_AI_FACTORY",
                command_id=str(res_cmd_row[0]),
                command_type=str(res_cmd_row[1]),
                target_node_id=str(res_cmd_row[2]),
                contradiction_id=str(res_cmd_row[3]),
                pre_contested_status=str(res_cmd_row[4]),
                target_status=str(res_cmd_row[5]),
            )
            self.assertEqual(st_rmid, "DELIVERED")
            self.assertEqual(_node_status("HYP-CRASH2"), "VERIFIED")
            # Restarted engine reconciles pending RESTORE -> records DELIVERED (recovered idempotent event), stays VERIFIED!
            rec_rmid = restarted_contra_2.reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertEqual(rec_rmid.delivered_count, 1)
            self.assertEqual(rec_rmid.skipped_superseded_count, 0)
            self.assertEqual(rec_rmid.remaining_pending_count, 0)
            self.assertEqual(_node_status("HYP-CRASH2"), "VERIFIED")

            # Both stores MUST pass full verify_integrity() after all CAS operations!
            self.assertTrue(exp_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)
            mem_integ = mem_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            self.assertTrue(mem_integ.ok)
            self.assertGreater(mem_integ.indexed_episodes_verified, 0)
            self.assertGreater(mem_integ.contradiction_detections_verified, 0)
            self.assertGreater(mem_integ.contradiction_resolutions_verified, 0)
            self.assertGreater(mem_integ.outbox_events_verified, 0)

            # 6. Direct SQLite tamper tests on ALL 5 tables of W6MemoryStore (after dropping append-only triggers)!
            def _assert_table_tamper_caught(table: str, update_sql: str, restore_sql: str) -> None:
                trig = f"{table}_no_update"
                c = sqlite3.connect(str(mem_path))
                try:
                    c.execute(f"DROP TRIGGER {trig}")
                    c.execute(update_sql)
                    c.commit()
                finally:
                    c.close()
                with self.assertRaisesRegex(PermissionError, "w6_memory_integrity_tamper_detected"):
                    mem_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
                c = sqlite3.connect(str(mem_path))
                try:
                    c.execute(restore_sql)
                    c.execute(f"CREATE TRIGGER {trig} BEFORE UPDATE ON {table} BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;")
                    c.commit()
                finally:
                    c.close()
                self.assertTrue(mem_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)

            _assert_table_tamper_caught(
                "w6_indexed_episodes",
                "UPDATE w6_indexed_episodes SET outcome_status = 'TAMPERED' WHERE episode_id = 'EP-LIFE-1'",
                "UPDATE w6_indexed_episodes SET outcome_status = 'VERIFIED_POSITIVE' WHERE episode_id = 'EP-LIFE-1'",
            )
            _assert_table_tamper_caught(
                "w6_contradiction_detections",
                f"UPDATE w6_contradiction_detections SET severity = 'LOW' WHERE contradiction_id = '{c1_id}'",
                f"UPDATE w6_contradiction_detections SET severity = 'HIGH' WHERE contradiction_id = '{c1_id}'",
            )
            _assert_table_tamper_caught(
                "w6_contradiction_resolutions",
                f"UPDATE w6_contradiction_resolutions SET resolution_rationale = 'TAMPERED' WHERE contradiction_id = '{c1_id}'",
                f"UPDATE w6_contradiction_resolutions SET resolution_rationale = 'Resolved contradiction #1 while #2 still open.' WHERE contradiction_id = '{c1_id}'",
            )
            c_ob = sqlite3.connect(str(mem_path))
            try:
                first_ob_id, first_ob_note = c_ob.execute(
                    "SELECT outbox_event_id, note FROM w6_graph_sync_outbox_log LIMIT 1"
                ).fetchone()
            finally:
                c_ob.close()
            _assert_table_tamper_caught(
                "w6_graph_sync_outbox_log",
                f"UPDATE w6_graph_sync_outbox_log SET note = 'TAMPERED' WHERE outbox_event_id = '{first_ob_id}'",
                f"UPDATE w6_graph_sync_outbox_log SET note = '{first_ob_note}' WHERE outbox_event_id = '{first_ob_id}'",
            )
            # Final tamper on w6_memory_events
            c_ev = sqlite3.connect(str(mem_path))
            try:
                c_ev.execute("DROP TRIGGER w6_memory_events_no_update")
                c_ev.execute("UPDATE w6_memory_events SET actor_id = 'EVIL-ACTOR' WHERE sequence_no = 1")
                c_ev.commit()
            finally:
                c_ev.close()
            with self.assertRaisesRegex(PermissionError, "w6_memory_integrity_tamper_detected"):
                mem_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")


if __name__ == "__main__":
    unittest.main()
