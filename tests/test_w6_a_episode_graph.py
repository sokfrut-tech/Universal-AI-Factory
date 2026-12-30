"""W6-A Conformance Tests: Episode Model, W6TrustBundle, Isolated W6ExperienceStore & Hypothesis Graph (W6-01..W6-06).

Verifies all 6 canonical Stage A criteria specified in `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`,
plus full Round-1 audit hardening (`P1-01`, `P1-02`, `P2-01`, `P2-02`):
- `W6-01`: Draft 2020-12 W6 schema validation (`cognitive_episode`, `hypothesis_graph_edge`,
  `preregistered_prediction`), closed `additionalProperties: false`, unified nullable optional fields,
  conditional binary vs continuous schema validation, schema-level SUPPORTS/REFUTES state gating,
  and `UPKB/tools/validate_upkb.py` PASS with zero edits to `w5/*`.
- `W6-02`: `W6ExperienceStore` isolation — SQLite WAL, append-only hash-chain, symlink/reparse-point guard,
  and fail-closed rejection of real `0001–0006` authoritative UPKB DB with ZERO bytes modified.
- `W6-03`: `CognitiveEpisodeManager` full FSM enforcement with REAL frozen W5 `IndependentCritic` +
  `IndependentVerificationGate` + `VerificationDecisionVerifier` (blocking forged `VerificationAttestation`,
  mismatched `attestation_jcs_sha256`, foreign `VerificationDecisionEnvelope`, and forged signatures),
  segregated `CLOSED_REFUTED`, `CLOSED_ABSTAINED`, and stage-specific `CLOSED_OPERATIONAL_FAILURE`
  (including `VERIFIER_OPERATIONAL_REFUSAL`).
- `W6-04`: Cryptographic pre-registration (`W6-I04`) — signed `PreRegisteredPrediction v1` (`signed_prediction_digest`
  covering signature + key ID + algorithm + `committed_at`) bound into frozen `ExperimentSpec.protocol.steps` ->
  `protocol_digest` -> signed W5 `ExecutionAuthorization` & `ExecutionTelemetryEnvelope v2`; rejects backdating,
  post-authorization signing of a pre-committed unsigned draft, missing tokens, and wrong timestamps.
- `W6-05`: `HypothesisGraphEngine` & `W6TrustBundle` — strict epistemic gating (`SUPPORTS` only from
  `VERIFIED_POSITIVE` `verified_execution_evidence`, `REFUTES` only from `CLOSED_REFUTED` scientific refutation,
  rejecting `OPEN` and `CLOSED_OPERATIONAL_FAILURE`), provenance-derived `evidence_digest` & `independence_group_id`
  (`EXEC:<sha256(execution_id, output_digest)>` / `SRC:<origin_fingerprint>`, rejecting arbitrary spoofed IDs),
  immutable node statements, DAG acyclicity, project isolation (`W6-I01`), anti-echo-chamber zero repetition weight
  (`W6-I03`), role separation (`assert_disjoint_w6_roles`), and single-transaction atomic concurrency safety.
- `W6-06`: Crash recovery & full 6-table tamper detection (`W6-I11`) — interrupted episode deterministic replay,
  direct SQLite tamper detection across `w6_episodes`, `w6_predictions`, `w6_hypothesis_nodes`, `w6_checkpoints`,
  and `w6_episode_events` (even after dropping triggers), concurrent FSM transition atomicity,
  `UPKB/SCHEMA/checkpoint.schema.json`-valid checkpoint export, and honest `full_store_rollback_protected=False` /
  `external_anti_rollback=False`.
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
    CriticPolicy,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    HypothesisGraphEngine,
    IndependentCritic,
    IndependentVerificationGate,
    OriginIdentity,
    PipelineConfig,
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    VerificationGatePolicy,
    W6ExperienceStore,
    assert_disjoint_w6_roles,
    build_evidence_provenance_receipt,
    build_execution_binding_manifest,
    build_verified_artifact_bundle,
    compute_canonical_dataset_manifest,
    create_signed_w6_trust_bundle,
    derive_key_id,
    extract_preregistered_prediction_digest_from_spec,
    generate_ed25519_keypair,
    jcs_sha256,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_execution_telemetry_envelope,
    sign_preregistered_prediction,
    sign_source_actor_provenance,
    validate_w6_contract,
    verify_preregistration_before_execution,
)
from scientific_center.w5_execution_auth import _load_w5_contract_validator  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
    CRITIC_CODE_REV,
    SAMPLE_DATASET_FILES,
    SAMPLE_DATASET_FP,
    SANDBOX_POL_SHA,
    _make_key_bundle,
    _make_s3_trust_bundle,
    _make_s4_trust_bundle,
    _sha,
)
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    _create_migrated_upkb_db,
    _make_s5_keys,
    _make_s5_trust_bundle,
)
from test_w5_s5c_promotion_gate import _clean_tempdir  # noqa: E402

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


def _make_w6_role_keys() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for role in ("w6_root", "episode_author", "experience_synthesizer", "learning_critic", "learning_verifier"):
        priv, pub = generate_ed25519_keypair()
        out[role] = {"priv": priv, "pub": pub, "kid": derive_key_id(pub)}
    return out


def _make_w6_test_env() -> dict[str, Any]:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    fmt = lambda dt: dt.isoformat().replace("+00:00", "Z")
    ts = {
        "tb_iss": fmt(now - timedelta(minutes=20)),
        "tb_exp": fmt(now + timedelta(hours=2)),
        "rev_obs": fmt(now - timedelta(minutes=15)),
        "task_ts": fmt(now - timedelta(minutes=12)),
        "obs_ts": fmt(now - timedelta(minutes=11)),
        "asm_ts": fmt(now - timedelta(minutes=10)),
        "pred_ts": fmt(now - timedelta(minutes=8)),
        "auth_iss": fmt(now - timedelta(minutes=6)),
        "auth_exp": fmt(now + timedelta(minutes=30)),
        "started_at": fmt(now - timedelta(minutes=4)),
        "finished_at": fmt(now - timedelta(minutes=3)),
        "review_ts": fmt(now - timedelta(minutes=2)),
        "verify_ts": fmt(now - timedelta(minutes=1)),
        "now_iso": fmt(now),
    }
    w5_keys = _make_s5_keys(_make_key_bundle())
    s3_tb = _make_s3_trust_bundle(
        w5_keys,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        revocation_snapshot_observed_at=ts["rev_obs"],
    )
    s4_tb, s4_pinned_roots = _make_s4_trust_bundle(
        w5_keys,
        s3_tb,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        revocation_snapshot_observed_at=ts["rev_obs"],
    )
    s5_tb, s5_pinned_roots = _make_s5_trust_bundle(
        w5_keys,
        s4_tb,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        rev_obs_at=ts["rev_obs"],
    )
    w6_keys = _make_w6_role_keys()
    w6_tb, w6_roots = create_signed_w6_trust_bundle(
        s5_trust_bundle_digest=s5_tb.bundle_digest,
        trust_bundle_version="w6-tb-1.0.0",
        trust_bundle_epoch=1,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        max_age_seconds=7200.0,
        revocation_snapshot_version="w6-rev-1",
        revocation_snapshot_seq=1,
        revocation_snapshot_observed_at=ts["rev_obs"],
        pinned_episode_author_pubkeys={"W6-EP-AUTHOR-1": {w6_keys["episode_author"]["kid"]: w6_keys["episode_author"]["pub"]}},
        pinned_experience_synthesizer_pubkeys={
            "W6-SYNTH-1": {w6_keys["experience_synthesizer"]["kid"]: w6_keys["experience_synthesizer"]["pub"]}
        },
        pinned_learning_critic_pubkeys={"W6-CRITIC-1": {w6_keys["learning_critic"]["kid"]: w6_keys["learning_critic"]["pub"]}},
        pinned_learning_verifier_pubkeys={
            "W6-VERIFIER-1": {w6_keys["learning_verifier"]["kid"]: w6_keys["learning_verifier"]["pub"]}
        },
        trust_root_id="W6-TRUST-ROOT-1",
        trust_root_private_key_seed_hex=w6_keys["w6_root"]["priv"],
        s5_trust_bundle=s5_tb,
    )
    critic_policy = CriticPolicy(min_control_margin=0.05)
    critic = IndependentCritic(
        reviewer_identity="W5-CRITIC-1",
        critic_private_key_seed_hex=w5_keys["critic"]["priv"],
        trust_bundle=s4_tb,
        pinned_trust_root_pubkeys=s4_pinned_roots,
        policy=critic_policy,
        critic_code_revision=CRITIC_CODE_REV,
        clock=lambda: ts["review_ts"],
    )
    gate_policy = VerificationGatePolicy()
    gate = IndependentVerificationGate(
        verifier_agent_id="W5-VERIFIER-1",
        verifier_private_key_seed_hex=w5_keys["verifier"]["priv"],
        trust_bundle=s4_tb,
        pinned_trust_root_pubkeys=s4_pinned_roots,
        policy=gate_policy,
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
        clock=lambda: ts["verify_ts"],
    )
    return {
        "ts": ts,
        "w5_keys": w5_keys,
        "w6_keys": w6_keys,
        "s3_tb": s3_tb,
        "s4_tb": s4_tb,
        "s4_pinned_roots": s4_pinned_roots,
        "s5_tb": s5_tb,
        "s5_pinned_roots": s5_pinned_roots,
        "w6_tb": w6_tb,
        "w6_roots": w6_roots,
        "critic": critic,
        "gate_policy": gate_policy,
        "gate": gate,
    }


def _make_episode_manager(
    *,
    store: W6ExperienceStore,
    env: dict[str, Any],
    allowed_projects: frozenset[str] = frozenset({"UNIVERSAL_AI_FACTORY"}),
) -> CognitiveEpisodeManager:
    critic: IndependentCritic = env["critic"]
    return CognitiveEpisodeManager(
        store=store,
        w6_trust_bundle=env["w6_tb"],
        s5_trust_bundle=env["s5_tb"],
        pinned_s4_trust_root_pubkeys=env["s4_pinned_roots"],
        verification_gate_policy=env["gate_policy"],
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
        allowed_projects=allowed_projects,
        episode_author_id="W6-EP-AUTHOR-1",
        episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
        clock=lambda: env["ts"]["now_iso"],
    )


def _build_full_w5_s4_bundle_for_prediction(
    *,
    env: dict[str, Any],
    work_dir: Path,
    signed_prediction_digest: str,
    project_id: str = "UNIVERSAL_AI_FACTORY",
    execution_succeeded: bool = True,
    execution_id: str = "EXEC-W6A-1",
    seed: int = 101,
    holdout_f1: float = 0.92,
    neg_ctrl_f1: float = 0.45,
    split_leakage_detected: bool = False,
    run_s4: bool = True,
    force_refusal: bool = False,
) -> dict[str, Any]:
    """Build a genuine end-to-end W5-S1 -> S2 -> S3 -> S4-A (`IndependentCritic`) -> S4-B (`IndependentVerificationGate`) bundle."""
    ts = env["ts"]
    w5_keys = env["w5_keys"]
    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question=f"Does chronological holdout evaluation outperform negative control ({execution_id})?",
            project_id=project_id,
            allowed_projects=frozenset({project_id}),
            domains=("technological",),
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=({"criterion_id": "SC-W6A", "metric": "holdout_f1", "threshold": 0.80, "direction": "gte"},),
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
                    content_sha256=_sha(f"src:{execution_id}".encode("utf-8")),
                    license_id="CC-BY-4.0",
                    origin=OriginIdentity(kind="doi", identifier=f"10.1234/factory.2026.{execution_id.lower()}"),
                ),
            ),
            evidence_items=(
                EvidenceItemCandidate(
                    evidence_id=f"EV-{execution_id}",
                    source_id=f"SRC-{execution_id}",
                    evidence_role="supports",
                    excerpt="Pre-registered W6-A experiment bound to frozen W5 protocol.",
                    locator="sec:w6a",
                    artifact_sha256=_sha(f"ev:{execution_id}".encode("utf-8")),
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
    nonce_hex = hashlib.sha256(f"nonce:{execution_id}:{seed}".encode("utf-8")).hexdigest()[:32]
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
    metrics_obj = {
        "contract": "factory.w5.experiment-metrics-output",
        "contract_version": 1,
        "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": holdout_f1}],
        "control_observations": [
            {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": neg_ctrl_f1}
        ],
        "holdout_count": 4,
        "split_leakage_detected": split_leakage_detected,
        "out_of_distribution": False,
        "observed_domains": ["technological"],
        "causal_claim_type": "interventional",
        "claimed_epistemic_status": "observed",
    }
    out_artifacts = (
        {"experiment_metrics_output.json": json.dumps(metrics_obj, sort_keys=True).encode("utf-8")}
        if execution_succeeded
        else {}
    )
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
    telem_sha = jcs_sha256(telem)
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
            "execution_telemetry_envelope_sha256": telem_sha,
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
        if not force_refusal:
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
            critic_report=critic_res.critic_report if critic_res is not None else None,
            critic_review_envelope=critic_res.critic_review_envelope if critic_res is not None else None,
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
        "expected_input_digest": art_bundle.input_digest,
        "expected_output_digest": art_bundle.output_digest,
        "critic_res": critic_res,
        "gate_res": gate_res,
        "origin_fingerprint": bundle["independence_groups"][0]["origin_fingerprint"],
    }


def _record_outcome_from_bundle(
    mgr: CognitiveEpisodeManager,
    *,
    project_id: str,
    episode_id: str,
    w5: dict[str, Any],
    decision_envelope_override: dict[str, Any] | None = None,
    attestation_override: dict[str, Any] | None = None,
    use_attestation_override: bool = False,
) -> dict[str, Any]:
    critic_res = w5["critic_res"]
    gate_res = w5["gate_res"]
    dec_env = decision_envelope_override if decision_envelope_override is not None else gate_res.decision_envelope
    att = attestation_override if use_attestation_override else gate_res.verification_attestation
    return mgr.record_outcome(
        project_id=project_id,
        episode_id=episode_id,
        research_task=w5["task"],
        hypothesis_set=w5["hset"],
        evidence_bundle=w5["evidence_bundle"],
        experiment_spec=w5["spec"],
        manifest=w5["manifest"],
        execution_authorization=w5["auth"],
        telemetry_envelope=w5["telemetry"],
        execution_receipt=w5["receipt"],
        raw_provenance_receipt=w5["raw_provenance_receipt"],
        source_actor_provenance=w5["source_actor_provenance"],
        recording_provenance=w5["recording_provenance"],
        critic_report=critic_res.critic_report if critic_res is not None else None,
        critic_review_envelope=critic_res.critic_review_envelope if critic_res is not None else None,
        verification_decision_envelope=dec_env,
        verification_attestation=att,
        expected_input_digest=w5["expected_input_digest"],
        expected_output_digest=w5["expected_output_digest"],
        input_artifacts=w5["input_artifacts"],
        output_artifacts=w5["output_artifacts"],
    )


def _create_verified_episode(
    *,
    mgr: CognitiveEpisodeManager,
    env: dict[str, Any],
    work_dir: Path,
    episode_id: str,
    execution_id: str,
    seed: int = 101,
    holdout_f1: float = 0.92,
    neg_ctrl_f1: float = 0.45,
    split_leakage_detected: bool = False,
    close_refuted_category: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    pred = sign_preregistered_prediction(
        prediction_id=f"PRED-{execution_id}",
        episode_id=episode_id,
        project_id="UNIVERSAL_AI_FACTORY",
        hypothesis_id="HYP-1",
        prediction_kind="binary_event_probability",
        target_observable="criterion_met",
        predicted_probability=0.82,
        uncertainty_note=f"Pre-registered forecast for {episode_id}.",
        committed_at=env["ts"]["pred_ts"],
        episode_author_id="W6-EP-AUTHOR-1",
        episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
    )
    w5 = _build_full_w5_s4_bundle_for_prediction(
        env=env,
        work_dir=work_dir,
        signed_prediction_digest=pred["signed_prediction_digest"],
        execution_id=execution_id,
        seed=seed,
        holdout_f1=holdout_f1,
        neg_ctrl_f1=neg_ctrl_f1,
        split_leakage_detected=split_leakage_detected,
    )
    mgr.open_episode(
        episode_id=episode_id,
        project_id="UNIVERSAL_AI_FACTORY",
        research_task=w5["task"],
        hypothesis_set=w5["hset"],
        domains=("technological",),
        constraints=("budget_zero_usd",),
        tool_id=HANDLER_V2_TOOL_ID,
        tool_version=HANDLER_V2_VERSION,
        feature_schema_signature=_sha(b"5-col-csv-v2"),
    )
    mgr.record_context_retrieved(
        project_id="UNIVERSAL_AI_FACTORY", episode_id=episode_id, retrieval_digest=_sha(f"ret:{episode_id}".encode("utf-8"))
    )
    mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id=episode_id, prediction=pred)
    mgr.bind_experiment(
        project_id="UNIVERSAL_AI_FACTORY",
        episode_id=episode_id,
        experiment_spec=w5["spec"],
        execution_authorization=w5["auth"],
    )
    ep = _record_outcome_from_bundle(mgr, project_id="UNIVERSAL_AI_FACTORY", episode_id=episode_id, w5=w5)
    if close_refuted_category is not None:
        ep = mgr.record_scientific_refutation(
            project_id="UNIVERSAL_AI_FACTORY",
            episode_id=episode_id,
            failure_category=close_refuted_category,
        )
    return ep, w5


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W6-A conformance tests")
class TestW6AConformance(unittest.TestCase):
    """Canonical W6-0 Section 8.2 criteria W6-01 through W6-06 + Round 1 audit hardening."""

    # ------------------------------------------------------------------
    # W6-01: Draft 2020-12 schemas, closed additionalProperties, validate_upkb.py PASS
    # ------------------------------------------------------------------
    def test_w6_01_schemas_closed_nullable_fields_and_validate_upkb_pass(self) -> None:
        """W6-01: Draft 2020-12 W6 schemas, conditional validation, SUPPORTS/REFUTES schema gating, validate_upkb.py PASS."""
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed: {proc.stdout}\n{proc.stderr}")

        self.assertEqual(
            PipelineConfig(
                query="w6-01 freeze check",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT / "tmp_out",
            ).evidence_mode,
            "v1",
        )
        self.assertNotIn(HANDLER_V2_TOOL_ID, DEFAULT_TOOL_ALLOWLIST_REGISTRY.entries)

        env = _make_w6_test_env()
        bin_pred = sign_preregistered_prediction(
            prediction_id="PRED-W601-BIN",
            episode_id="EP-W601-1",
            project_id="UNIVERSAL_AI_FACTORY",
            hypothesis_id="HYP-1",
            prediction_kind="binary_event_probability",
            target_observable="criterion_met",
            predicted_probability=0.75,
            uncertainty_note="Binary pre-registered event forecast.",
            committed_at=env["ts"]["pred_ts"],
            episode_author_id="W6-EP-AUTHOR-1",
            episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
        )
        self.assertIsNone(bin_pred["predicted_point"])
        self.assertEqual(bin_pred["predicted_probability"], 0.75)

        cont_pred = sign_preregistered_prediction(
            prediction_id="PRED-W601-CONT",
            episode_id="EP-W601-1",
            project_id="UNIVERSAL_AI_FACTORY",
            hypothesis_id="HYP-1",
            prediction_kind="continuous_metric_interval",
            target_observable="holdout_f1",
            predicted_point=0.88,
            predicted_lower=0.80,
            predicted_upper=0.95,
            nominal_coverage=0.90,
            uncertainty_note="Continuous 90% interval forecast for holdout_f1.",
            committed_at=env["ts"]["pred_ts"],
            episode_author_id="W6-EP-AUTHOR-1",
            episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
        )
        self.assertIsNone(cont_pred["predicted_probability"])
        self.assertEqual(cont_pred["nominal_coverage"], 0.9)

        with self.assertRaises(ValueError):
            validate_w6_contract({**bin_pred, "rogue_field": 1})
        with self.assertRaises(ValueError):
            validate_w6_contract({**bin_pred, "target_observable": "holdout_f1"})
        with self.assertRaises(ValueError):
            validate_w6_contract({**cont_pred, "nominal_coverage": 0.73})

        base_edge = {
            "contract": "factory.w6.hypothesis-graph-edge",
            "contract_version": 1,
            "edge_id": "EDGE-BAD-1",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "from_node_id": "EP-1",
            "to_node_id": "HYP-1",
            "edge_kind": "REFUTES",
            "supporting_episode_id": "EP-1",
            "supporting_episode_state": "CLOSED_OPERATIONAL_FAILURE",
            "evidence_digest": "a" * 64,
            "independence_group_id": "EXEC:" + "c" * 64,
            "weight_claim": 1.0,
            "created_at": env["ts"]["now_iso"],
            "edge_digest": "b" * 64,
        }
        # Schema-level blocks: REFUTES from operational failure or CLOSED_ARCHIVED; SUPPORTS from OPEN!
        with self.assertRaises(ValueError):
            validate_w6_contract(base_edge)
        with self.assertRaises(ValueError):
            validate_w6_contract({**base_edge, "edge_kind": "REFUTES", "supporting_episode_state": "CLOSED_ARCHIVED"})
        with self.assertRaises(ValueError):
            validate_w6_contract({**base_edge, "edge_kind": "SUPPORTS", "supporting_episode_state": "OPEN"})
        with self.assertRaises(ValueError):
            validate_w6_contract({**base_edge, "edge_kind": "SUPPORTS", "supporting_episode_state": "CLOSED_REFUTED"})

    # ------------------------------------------------------------------
    # W6-02: Isolated W6ExperienceStore, WAL, hash-chain, symlink & authoritative-UPKB rejection
    # ------------------------------------------------------------------
    def test_w6_02_isolated_store_wal_symlink_and_authoritative_upkb_rejection(self) -> None:
        """W6-02: W6ExperienceStore rejects authoritative 0001-0006 UPKB DB with zero bytes modified & blocks symlinks."""
        with _clean_tempdir("w6_02_") as tmp:
            upkb_db = tmp / "authoritative_upkb.db"
            _create_migrated_upkb_db(upkb_db)
            bytes_before = upkb_db.read_bytes()
            with self.assertRaises(PermissionError):
                W6ExperienceStore(upkb_db)
            self.assertEqual(upkb_db.read_bytes(), bytes_before)

            foreign_db = tmp / "foreign.db"
            fconn = sqlite3.connect(str(foreign_db))
            fconn.execute("CREATE TABLE stray_table (id INTEGER PRIMARY KEY)")
            fconn.commit()
            fconn.close()
            f_before = foreign_db.read_bytes()
            with self.assertRaises(PermissionError):
                W6ExperienceStore(foreign_db)
            self.assertEqual(foreign_db.read_bytes(), f_before)

            store_path = tmp / "w6_experience.db"
            store = W6ExperienceStore(store_path)
            conn = sqlite3.connect(str(store_path))
            try:
                mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                self.assertEqual(mode, "wal")
            finally:
                conn.close()

            integ = store.verify_integrity()
            self.assertTrue(integ.ok)
            self.assertFalse(integ.full_store_rollback_protected)
            self.assertFalse(integ.external_anti_rollback)

            sym_path = tmp / "sym_w6.db"
            try:
                os.symlink(store_path, sym_path)
            except OSError:
                pass
            else:
                with self.assertRaises(PermissionError):
                    W6ExperienceStore(sym_path)

    # ------------------------------------------------------------------
    # W6-03: CognitiveEpisodeManager full FSM + P1-01 real W5 VerificationDecisionVerifier enforcement
    # ------------------------------------------------------------------
    def test_w6_03_episode_fsm_forbidden_transitions_and_segregated_outcomes(self) -> None:
        """W6-03 + P1-01: Real W5 VerificationDecisionVerifier blocks forged/foreign attestations & segregates outcomes."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_03_") as tmp:
            store = W6ExperienceStore(tmp / "w6_03.db")
            mgr = _make_episode_manager(store=store, env=env)

            pred = sign_preregistered_prediction(
                prediction_id="PRED-W603-1",
                episode_id="EP-W603-POS",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.82,
                uncertainty_note="Expected positive margin on holdout.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5 = _build_full_w5_s4_bundle_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["signed_prediction_digest"], execution_id="EXEC-W603-POS"
            )
            ep = mgr.open_episode(
                episode_id="EP-W603-POS",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"],
                hypothesis_set=w5["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
                fra182_reentry_authorization_digest=None,
                fra182_witness_evidence_digest=None,
                common_identity_schema_version=None,
            )
            self.assertEqual(ep["state"], "OPEN")

            # Forbidden skip: OPEN -> OUTCOME_RECORDED MUST fail closed
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                _record_outcome_from_bundle(mgr, project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", w5=w5)

            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", retrieval_digest=_sha(b"ret"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", prediction=pred)
            mgr.bind_experiment(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W603-POS",
                experiment_spec=w5["spec"],
                execution_authorization=w5["auth"],
            )
            # Forbidden post-hoc prediction from EXPERIMENT_BOUND
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", prediction=pred)

            # P1-01 Attack 1: Forged VerificationDecisionEnvelope signature MUST fail closed!
            forged_dec = {**dict(w5["gate_res"].decision_envelope), "signature": "0" * 128}
            with self.assertRaises(PermissionError):
                _record_outcome_from_bundle(
                    mgr,
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-POS",
                    w5=w5,
                    decision_envelope_override=forged_dec,
                )

            # P1-01 Attack 2: Forged/mutated VerificationAttestation signature (with authentic DecisionEnvelope!) MUST fail closed!
            forged_att = {**dict(w5["gate_res"].verification_attestation), "signature": "f" * 128}
            with self.assertRaises(PermissionError):
                _record_outcome_from_bundle(
                    mgr,
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-POS",
                    w5=w5,
                    attestation_override=forged_att,
                    use_attestation_override=True,
                )

            # P1-01 Attack 3: Minimal unverified fake attestation dict (former bypass!) MUST fail closed!
            fake_att = {"contract": "factory.w5.verification-attestation", "contract_version": 1, "verdict": "VERIFIED"}
            with self.assertRaises(PermissionError):
                _record_outcome_from_bundle(
                    mgr,
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-POS",
                    w5=w5,
                    attestation_override=fake_att,
                    use_attestation_override=True,
                )

            # P1-01 Attack 4: Authentic DecisionEnvelope + Attestation from a FOREIGN execution MUST fail closed!
            foreign_w5 = _build_full_w5_s4_bundle_for_prediction(
                env=env,
                work_dir=tmp,
                signed_prediction_digest=pred["signed_prediction_digest"],
                execution_id="EXEC-W603-FOREIGN",
                seed=202,
            )
            with self.assertRaises(PermissionError):
                _record_outcome_from_bundle(
                    mgr,
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-POS",
                    w5=w5,
                    decision_envelope_override=dict(foreign_w5["gate_res"].decision_envelope),
                    attestation_override=dict(foreign_w5["gate_res"].verification_attestation),
                    use_attestation_override=True,
                )

            # Authentic real W5-S4 VERIFIED_PROPOSAL passes full VerificationDecisionVerifier.verify()!
            out_ep = _record_outcome_from_bundle(mgr, project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", w5=w5)
            self.assertEqual(out_ep["epistemic_class"], "verified_execution_evidence")
            self.assertEqual(out_ep["outcome_status"], "VERIFIED_POSITIVE")
            self.assertEqual(out_ep["verification_attestation_digest"], w5["gate_res"].attestation_jcs_sha256)

            # Cannot turn a VERIFIED_POSITIVE episode into CLOSED_REFUTED
            with self.assertRaisesRegex(PermissionError, "w6_refutation_requires_verified_non_verification_audit"):
                mgr.record_scientific_refutation(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", failure_category="SCIENTIFIC_REFUTATION"
                )

            mgr.advance_verified_state(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", target_state="CONTRADICTIONS_CHECKED")
            mgr.advance_verified_state(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", target_state="LESSON_CANDIDATE_REVIEWED")
            closed = mgr.advance_verified_state(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", target_state="CLOSED_ARCHIVED")
            self.assertEqual(closed["state"], "CLOSED_ARCHIVED")
            self.assertEqual(closed["epistemic_class"], "verified_execution_evidence")

            # Segregated Operational Failure directly from OPEN -> CLOSED_OPERATIONAL_FAILURE
            mgr.open_episode(
                episode_id="EP-W603-OP-OPEN",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"],
                hypothesis_set=w5["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            op_ep = mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W603-OP-OPEN",
                failure_category="PRE_CONTEXT_OPERATIONAL_ERROR",
                error_code="RETRIEVER_UNAVAILABLE",
            )
            self.assertEqual(op_ep["state"], "CLOSED_OPERATIONAL_FAILURE")
            self.assertEqual(op_ep["epistemic_class"], "operational_failure_record")
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                mgr.record_scientific_refutation(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-OPEN", failure_category="SCIENTIFIC_REFUTATION"
                )

            # Segregated Operational Failure from EXPERIMENT_BOUND (sandbox crash with telemetry v2 execution_succeeded=False)
            pred_fail = sign_preregistered_prediction(
                prediction_id="PRED-W603-OP2",
                episode_id="EP-W603-OP-SBX",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.60,
                uncertainty_note="Sandbox failure test.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5_fail = _build_full_w5_s4_bundle_for_prediction(
                env=env,
                work_dir=tmp,
                signed_prediction_digest=pred_fail["signed_prediction_digest"],
                execution_succeeded=False,
                execution_id="EXEC-W603-SBXFAIL",
                run_s4=False,
            )
            mgr.open_episode(
                episode_id="EP-W603-OP-SBX",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_fail["task"],
                hypothesis_set=w5_fail["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-SBX", retrieval_digest=_sha(b"r2"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-SBX", prediction=pred_fail)
            mgr.bind_experiment(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-SBX", experiment_spec=w5_fail["spec"])
            with self.assertRaisesRegex(PermissionError, "w6_operational_failure_requires_telemetry_envelope_v2"):
                mgr.record_operational_failure(
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-OP-SBX",
                    failure_category="SANDBOX_EXIT_ERROR",
                    error_code="EXIT_92",
                )
            op_sbx = mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W603-OP-SBX",
                failure_category="SANDBOX_EXIT_ERROR",
                error_code="EXIT_92",
                telemetry_envelope=w5_fail["telemetry"],
                execution_receipt=w5_fail["receipt"],
            )
            self.assertEqual(op_sbx["state"], "CLOSED_OPERATIONAL_FAILURE")

            # Segregated Operational Failure from OUTCOME_RECORDED (VERIFIER_OPERATIONAL_REFUSAL via real gate refusal!)
            pred_refusal = sign_preregistered_prediction(
                prediction_id="PRED-W603-REFUSAL",
                episode_id="EP-W603-OP-REFUSAL",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.65,
                uncertainty_note="Operational refusal test.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5_refusal = _build_full_w5_s4_bundle_for_prediction(
                env=env,
                work_dir=tmp,
                signed_prediction_digest=pred_refusal["signed_prediction_digest"],
                execution_id="EXEC-W603-REFUSAL",
                seed=303,
                force_refusal=True,
            )
            self.assertEqual(w5_refusal["gate_res"].verdict, "REFUSED")
            self.assertIsNone(w5_refusal["gate_res"].verification_attestation)
            mgr.open_episode(
                episode_id="EP-W603-OP-REFUSAL",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_refusal["task"],
                hypothesis_set=w5_refusal["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-REFUSAL", retrieval_digest=_sha(b"rref"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-REFUSAL", prediction=pred_refusal)
            mgr.bind_experiment(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-REFUSAL", experiment_spec=w5_refusal["spec"])
            rec_refusal = _record_outcome_from_bundle(mgr, project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-REFUSAL", w5=w5_refusal)
            self.assertEqual(rec_refusal["outcome_status"], "PENDING")
            self.assertEqual(rec_refusal["epistemic_class"], "hypothesis")
            # Cannot close operational refusal as CLOSED_REFUTED!
            with self.assertRaisesRegex(PermissionError, "w6_refutation_requires_verified_non_verification_audit"):
                mgr.record_scientific_refutation(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-REFUSAL", failure_category="SCIENTIFIC_REFUTATION"
                )
            op_refused = mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W603-OP-REFUSAL",
                failure_category="VERIFIER_OPERATIONAL_REFUSAL",
                error_code="MISSING_CRITIC_REPORT",
                verification_decision_envelope=w5_refusal["gate_res"].decision_envelope,
            )
            self.assertEqual(op_refused["state"], "CLOSED_OPERATIONAL_FAILURE")

            # Segregated Scientific Refutation (CLOSED_REFUTED) via REAL W5 NON_VERIFICATION_AUDIT (negative control fail)
            ref_ep, _ = _create_verified_episode(
                mgr=mgr,
                env=env,
                work_dir=tmp,
                episode_id="EP-W603-REF",
                execution_id="EXEC-W603-REF",
                seed=404,
                holdout_f1=0.60,
                neg_ctrl_f1=0.70,  # Beats-negative-control fails -> real IndependentCritic REJECT + real Gate REJECTED!
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            self.assertEqual(ref_ep["state"], "CLOSED_REFUTED")
            self.assertEqual(ref_ep["epistemic_class"], "negative_experience")
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                mgr.advance_verified_state(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF", target_state="LESSON_CANDIDATE_REVIEWED"
                )

            # Epistemic Abstention from CONTEXT_RETRIEVED
            mgr.open_episode(
                episode_id="EP-W603-ABS",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"],
                hypothesis_set=w5["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-ABS", retrieval_digest=_sha(b"r4"))
            abs_ep = mgr.record_epistemic_abstention(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-ABS", failure_category="OOD"
            )
            self.assertEqual(abs_ep["state"], "CLOSED_ABSTAINED")
            self.assertTrue(store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)

    # ------------------------------------------------------------------
    # W6-04: Cryptographic Pre-Registration Anti-Backdating & Post-Authorization Signing Defense
    # ------------------------------------------------------------------
    def test_w6_04_cryptographic_preregistration_blocks_backdating_and_post_auth_signing(self) -> None:
        """W6-04: Signed prediction digest binds Ed25519 signature into protocol_digest -> auth & telemetry v2."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_04_") as tmp:
            pred = sign_preregistered_prediction(
                prediction_id="PRED-W604-1",
                episode_id="EP-W604-1",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="continuous_metric_interval",
                target_observable="holdout_f1",
                predicted_point=0.90,
                predicted_lower=0.82,
                predicted_upper=0.96,
                nominal_coverage=0.90,
                uncertainty_note="Continuous pre-registered interval.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5 = _build_full_w5_s4_bundle_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["signed_prediction_digest"], execution_id="EXEC-W604-1", run_s4=False
            )
            verified = verify_preregistration_before_execution(
                prediction=pred,
                experiment_spec=w5["spec"],
                execution_authorization=w5["auth"],
                telemetry_envelope=w5["telemetry"],
                execution_receipt=w5["receipt"],
                w6_trust_bundle=env["w6_tb"],
                s5_trust_bundle=env["s5_tb"],
                now_iso=env["ts"]["now_iso"],
            )
            self.assertEqual(verified["signed_prediction_digest"], extract_preregistered_prediction_digest_from_spec(w5["spec"]))

            # Attack A: Binding only `prediction_payload_digest` (unsigned body) MUST FAIL CLOSED
            w5_unsigned_bind = _build_full_w5_s4_bundle_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["prediction_payload_digest"], execution_id="EXEC-W604-UNSIG", run_s4=False
            )
            with self.assertRaisesRegex(PermissionError, "w6_preregistration_binding_invalid"):
                verify_preregistration_before_execution(
                    prediction=pred,
                    experiment_spec=w5_unsigned_bind["spec"],
                    execution_authorization=w5_unsigned_bind["auth"],
                    telemetry_envelope=w5_unsigned_bind["telemetry"],
                    execution_receipt=w5_unsigned_bind["receipt"],
                    w6_trust_bundle=env["w6_tb"],
                    s5_trust_bundle=env["s5_tb"],
                    now_iso=env["ts"]["now_iso"],
                )

            # Attack B: Post-hoc backdated prediction signed AFTER authorization.issued_at MUST FAIL CLOSED
            late_pred = sign_preregistered_prediction(
                prediction_id="PRED-W604-LATE",
                episode_id="EP-W604-1",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.99,
                uncertainty_note="Post-hoc late prediction.",
                committed_at=env["ts"]["finished_at"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5_late = _build_full_w5_s4_bundle_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=late_pred["signed_prediction_digest"], execution_id="EXEC-W604-LATE", run_s4=False
            )
            with self.assertRaisesRegex(PermissionError, "committed_at is after authorization.issued_at"):
                verify_preregistration_before_execution(
                    prediction=late_pred,
                    experiment_spec=w5_late["spec"],
                    execution_authorization=w5_late["auth"],
                    telemetry_envelope=w5_late["telemetry"],
                    execution_receipt=w5_late["receipt"],
                    w6_trust_bundle=env["w6_tb"],
                    s5_trust_bundle=env["s5_tb"],
                    now_iso=env["ts"]["now_iso"],
                )

            # Attack C: Tampered telemetry contract_version != 2 MUST FAIL CLOSED
            bad_tel = {**w5["telemetry"], "contract_version": 1}
            with self.assertRaisesRegex(PermissionError, "ExecutionTelemetryEnvelope v2"):
                verify_preregistration_before_execution(
                    prediction=pred,
                    experiment_spec=w5["spec"],
                    execution_authorization=w5["auth"],
                    telemetry_envelope=bad_tel,
                    execution_receipt=w5["receipt"],
                    w6_trust_bundle=env["w6_tb"],
                    s5_trust_bundle=env["s5_tb"],
                    now_iso=env["ts"]["now_iso"],
                )

    # ------------------------------------------------------------------
    # W6-05: HypothesisGraphEngine, W6TrustBundle, Epistemic Gating (P1-02), Provenance Independence & Atomic Concurrency (P2-02)
    # ------------------------------------------------------------------
    def test_w6_05_hypothesis_graph_dag_isolation_echo_chamber_and_trust_roles(self) -> None:
        """W6-05 + P1-02 + P2-01 + P2-02: Strict epistemic gating, provenance independence, immutable nodes & atomic concurrency."""
        env = _make_w6_test_env()

        # 1. Additive W6TrustBundle enforces pairwise-distinct canonical agent IDs & pubkeys across all 4 W6 roles
        assert_disjoint_w6_roles(
            role_assignments={
                "episode_author": ("W6-EP-AUTHOR-1", env["w6_keys"]["episode_author"]["kid"]),
                "experience_synthesizer": ("W6-SYNTH-1", env["w6_keys"]["experience_synthesizer"]["kid"]),
                "learning_critic": ("W6-CRITIC-1", env["w6_keys"]["learning_critic"]["kid"]),
                "learning_verifier": ("W6-VERIFIER-1", env["w6_keys"]["learning_verifier"]["kid"]),
            },
            trust_bundle=env["w6_tb"],
            now_iso=env["ts"]["now_iso"],
        )
        with self.assertRaisesRegex(PermissionError, "w6_role_separation_violation"):
            assert_disjoint_w6_roles(
                role_assignments={
                    "episode_author": ("W6-EP-AUTHOR-1", env["w6_keys"]["episode_author"]["kid"]),
                    "learning_critic": ("w6-ep-author-1", env["w6_keys"]["episode_author"]["kid"]),
                },
                trust_bundle=env["w6_tb"],
                now_iso=env["ts"]["now_iso"],
            )

        with _clean_tempdir("w6_05_") as tmp:
            store = W6ExperienceStore(tmp / "w6_05.db")
            mgr = _make_episode_manager(
                store=store, env=env, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY", "OTHER_PROJECT"})
            )
            graph = HypothesisGraphEngine(
                store=store,
                w6_trust_bundle=env["w6_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                clock=lambda: env["ts"]["now_iso"],
            )

            # Create 4 episodes covering distinct epistemic states:
            # (a) OPEN episode (unverified)
            # (b) CLOSED_OPERATIONAL_FAILURE episode
            # (c) TWO genuinely independent VERIFIED_POSITIVE episodes (real W5-S4 verified!)
            # (d) ONE genuinely verified CLOSED_REFUTED episode (real W5-S4 NON_VERIFICATION_AUDIT!)
            ver_ep1, w5_ver1 = _create_verified_episode(
                mgr=mgr, env=env, work_dir=tmp, episode_id="EP-W605-VER1", execution_id="EXEC-W605-VER1", seed=111
            )
            ver_ep2, w5_ver2 = _create_verified_episode(
                mgr=mgr, env=env, work_dir=tmp, episode_id="EP-W605-VER2", execution_id="EXEC-W605-VER2", seed=222, holdout_f1=0.94
            )
            ref_ep, _ = _create_verified_episode(
                mgr=mgr,
                env=env,
                work_dir=tmp,
                episode_id="EP-W605-REF1",
                execution_id="EXEC-W605-REF1",
                seed=333,
                holdout_f1=0.55,
                neg_ctrl_f1=0.68,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            open_ep = mgr.open_episode(
                episode_id="EP-W605-OPEN",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_ver1["task"],
                hypothesis_set=w5_ver1["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.open_episode(
                episode_id="EP-W605-OPFAIL",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_ver1["task"],
                hypothesis_set=w5_ver1["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W605-OPFAIL",
                failure_category="PRE_CONTEXT_OPERATIONAL_ERROR",
                error_code="DISK_IO",
            )

            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-A", statement="Hypothesis A")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-B", statement="Hypothesis B")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-C", statement="Hypothesis C")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="EV-NODE-1", statement="Verified evidence node")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-RACE-1", statement="Race node 1")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-RACE-2", statement="Race node 2")

            # P2-01: Node statement is IMMUTABLE once registered; silent overwrite MUST fail closed!
            with self.assertRaisesRegex(PermissionError, "w6_hypothesis_node_statement_immutable"):
                graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-A", statement="Silently mutated statement")
            # Explicit status update with identical statement IS allowed and hash-chained
            upd_node = graph.register_node(
                project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-A", statement="Hypothesis A", status="CONTESTED"
            )
            self.assertEqual(upd_node["status"], "CONTESTED")

            # 2. Project isolation: OTHER_PROJECT rejected fail-closed
            with self.assertRaisesRegex(PermissionError, "w6_project_isolation_violation"):
                graph.register_node(project_id="OTHER_PROJECT", node_id="HYP-X", statement="Foreign project")

            # 3. DAG acyclicity on SUPERSEDES: A -> B -> C ok, C -> A MUST raise ValueError!
            graph.add_edge(
                edge_id="EDGE-DAG-1",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="HYP-A",
                to_node_id="HYP-B",
                edge_kind="SUPERSEDES",
                supporting_episode_id="EP-W605-OPEN",
                weight_claim=1.0,
            )
            graph.add_edge(
                edge_id="EDGE-DAG-2",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="HYP-B",
                to_node_id="HYP-C",
                edge_kind="SUPERSEDES",
                supporting_episode_id="EP-W605-OPEN",
                weight_claim=1.0,
            )
            with self.assertRaisesRegex(ValueError, "w6_hypothesis_graph_cycle_forbidden"):
                graph.add_edge(
                    edge_id="EDGE-DAG-CYCLE",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="HYP-C",
                    to_node_id="HYP-A",
                    edge_kind="SUPERSEDES",
                    supporting_episode_id="EP-W605-OPEN",
                    weight_claim=1.0,
                )

            # 4. P1-02 Epistemic Gating: OPEN episode CANNOT create SUPPORTS or REFUTES!
            with self.assertRaisesRegex(PermissionError, "w6_unverified_episode_cannot_support"):
                graph.add_edge(
                    edge_id="EDGE-OPEN-SUP",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=open_ep["episode_id"],
                    weight_claim=0.8,
                )
            with self.assertRaisesRegex(PermissionError, "w6_unverified_episode_cannot_refute"):
                graph.add_edge(
                    edge_id="EDGE-OPEN-REF",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="REFUTES",
                    supporting_episode_id=open_ep["episode_id"],
                    weight_claim=0.8,
                )

            # Operational failure CANNOT create REFUTES or SUPPORTS!
            with self.assertRaisesRegex(PermissionError, "w6_operational_failure_cannot_refute_or_support"):
                graph.add_edge(
                    edge_id="EDGE-OP-REFUTE",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="REFUTES",
                    supporting_episode_id="EP-W605-OPFAIL",
                    weight_claim=1.0,
                )

            # Positive verified episode CANNOT create REFUTES; refuted episode CANNOT create SUPPORTS!
            with self.assertRaisesRegex(PermissionError, "w6_unverified_episode_cannot_refute"):
                graph.add_edge(
                    edge_id="EDGE-POS-REF",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="REFUTES",
                    supporting_episode_id=ver_ep1["episode_id"],
                    weight_claim=0.8,
                )
            with self.assertRaisesRegex(PermissionError, "w6_unverified_episode_cannot_support"):
                graph.add_edge(
                    edge_id="EDGE-REF-SUP",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=ref_ep["episode_id"],
                    weight_claim=0.8,
                )

            # 5. P1-02 Provenance Binding: spoofed independence_group_id OR unlinked evidence_digest MUST FAIL CLOSED!
            with self.assertRaisesRegex(PermissionError, "w6_graph_unverified_independence_group"):
                graph.add_edge(
                    edge_id="EDGE-SPOOF-IG",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=ver_ep1["episode_id"],
                    independence_group_id="IG-SPOOFED-CALLER-GROUP",
                    weight_claim=0.8,
                )
            with self.assertRaisesRegex(PermissionError, "w6_graph_evidence_not_bound_to_episode"):
                graph.add_edge(
                    edge_id="EDGE-SPOOF-EV",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=ver_ep1["episode_id"],
                    evidence_digest=_sha(b"unrelated-fake-digest"),
                    weight_claim=0.8,
                )
            with self.assertRaisesRegex(PermissionError, "w6_graph_unverified_source_origin_fingerprint"):
                graph.add_edge(
                    edge_id="EDGE-SPOOF-SRC",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=ver_ep1["episode_id"],
                    provenance_basis="source_origin",
                    source_origin_fingerprint="forged-origin-fp",
                    weight_claim=0.8,
                )

            # 6. Anti-Echo-Chamber (W6-I03): 10 repeated SUPPORTS from same verified execution -> 0.0 incremental weight!
            first = graph.add_edge(
                edge_id="EDGE-ECHO-0",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="EV-NODE-1",
                to_node_id="HYP-A",
                edge_kind="SUPPORTS",
                supporting_episode_id=ver_ep1["episode_id"],
                weight_claim=0.8,
            )
            self.assertEqual(first["weight_claim"], 0.8)
            expected_ig1 = HypothesisGraphEngine.derive_execution_independence_group(
                w5_ver1["receipt"]["execution_id"], w5_ver1["receipt"]["output_digest"]
            )
            self.assertEqual(first["independence_group_id"], expected_ig1)

            for k in range(1, 10):
                rep = graph.add_edge(
                    edge_id=f"EDGE-ECHO-{k}",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-A",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=ver_ep1["episode_id"],
                    weight_claim=0.8,
                )
                self.assertEqual(rep["weight_claim"], 0.0)

            # Second genuinely independent verified execution DOES add a second independent support group!
            second = graph.add_edge(
                edge_id="EDGE-INDEP-2",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="EV-NODE-1",
                to_node_id="HYP-A",
                edge_kind="SUPPORTS",
                supporting_episode_id=ver_ep2["episode_id"],
                weight_claim=0.7,
            )
            self.assertEqual(second["weight_claim"], 0.7)
            self.assertNotEqual(second["independence_group_id"], first["independence_group_id"])

            # Verified CLOSED_REFUTED episode legitimately adds REFUTES edge!
            ref_edge = graph.add_edge(
                edge_id="EDGE-REFUTE-REAL",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="EV-NODE-1",
                to_node_id="HYP-A",
                edge_kind="REFUTES",
                supporting_episode_id=ref_ep["episode_id"],
                weight_claim=0.9,
            )
            self.assertEqual(ref_edge["weight_claim"], 0.9)

            # Verified source_origin basis passes with real origin_fingerprint from EvidenceBundle
            src_edge = graph.add_edge(
                edge_id="EDGE-SRC-ORIG",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="EV-NODE-1",
                to_node_id="HYP-B",
                edge_kind="SUPPORTS",
                supporting_episode_id=ver_ep1["episode_id"],
                provenance_basis="source_origin",
                source_origin_fingerprint=w5_ver1["origin_fingerprint"],
                weight_claim=0.6,
            )
            self.assertEqual(src_edge["weight_claim"], 0.6)
            self.assertEqual(src_edge["independence_group_id"], f"SRC:{w5_ver1['origin_fingerprint']}")

            summary = graph.compute_hypothesis_support_summary(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-A")
            self.assertEqual(summary["independent_support_groups"], 2)
            self.assertEqual(summary["effective_support_weight"], 1.5)
            self.assertEqual(summary["independent_refute_groups"], 1)
            self.assertEqual(summary["effective_refute_weight"], 0.9)
            self.assertEqual(summary["zero_weight_repetitions"], 9)

            # 7. P2-02 Concurrency Test A: Simultaneous opposite SUPERSEDES edges (cycle race!) -> strictly 1 succeeds!
            barrier_dag = threading.Barrier(2)

            def _try_dag_edge(eid: str, src: str, dst: str) -> str:
                barrier_dag.wait(timeout=10.0)
                try:
                    graph.add_edge(
                        edge_id=eid,
                        project_id="UNIVERSAL_AI_FACTORY",
                        from_node_id=src,
                        to_node_id=dst,
                        edge_kind="SUPERSEDES",
                        supporting_episode_id="EP-W605-OPEN",
                        weight_claim=1.0,
                    )
                    return "OK"
                except ValueError as exc:
                    if "w6_hypothesis_graph_cycle_forbidden" in str(exc):
                        return "CYCLE_BLOCKED"
                    raise

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_try_dag_edge, "EDGE-RACE-AB", "HYP-RACE-1", "HYP-RACE-2")
                f2 = pool.submit(_try_dag_edge, "EDGE-RACE-BA", "HYP-RACE-2", "HYP-RACE-1")
                dag_outcomes = sorted([f1.result(timeout=30.0), f2.result(timeout=30.0)])
            self.assertEqual(dag_outcomes, ["CYCLE_BLOCKED", "OK"])

            # 8. P2-02 Concurrency Test B: 6 simultaneous SUPPORTS from same execution -> strictly 1 non-zero weight!
            barrier_echo = threading.Barrier(6)

            def _try_echo(idx: int) -> float:
                barrier_echo.wait(timeout=10.0)
                ed = graph.add_edge(
                    edge_id=f"EDGE-CONC-ECHO-{idx}",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-C",
                    edge_kind="SUPPORTS",
                    supporting_episode_id=ver_ep1["episode_id"],
                    weight_claim=0.75,
                )
                return float(ed["weight_claim"])

            with ThreadPoolExecutor(max_workers=6) as pool:
                weights = sorted(pool.map(_try_echo, range(6)))
            self.assertEqual(weights, [0.0, 0.0, 0.0, 0.0, 0.0, 0.75])
            self.assertTrue(store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)

            # 9. P1-02 Adversarial Tamper & Full Hash-Chain Rewrite Tests (Graph MUST NOT trust unverified SQLite state!):
            from scientific_center.w6_episode_graph import GENESIS_EVENT_HASH, _compute_event_hash

            store_path = tmp / "w6_05.db"

            # 9a. Direct SQLite tamper on w6_episodes (trying to promote OPEN -> VERIFIED_POSITIVE) -> add_edge MUST fail closed!
            orig_open_row = None
            conn = sqlite3.connect(str(store_path))
            try:
                orig_open_row = conn.execute(
                    "SELECT state, epistemic_class, outcome_status, episode_json, provenance_json FROM w6_episodes WHERE episode_id = 'EP-W605-OPEN'"
                ).fetchone()
                conn.execute(
                    "UPDATE w6_episodes SET state = 'OUTCOME_RECORDED', epistemic_class = 'verified_execution_evidence', outcome_status = 'VERIFIED_POSITIVE' WHERE episode_id = 'EP-W605-OPEN'"
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                graph.add_edge(
                    edge_id="EDGE-TAMPER-DIRECT-EP",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-C",
                    edge_kind="SUPPORTS",
                    supporting_episode_id="EP-W605-OPEN",
                    weight_claim=0.8,
                )
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute(
                    "UPDATE w6_episodes SET state = ?, epistemic_class = ?, outcome_status = ?, episode_json = ?, provenance_json = ? WHERE episode_id = 'EP-W605-OPEN'",
                    orig_open_row,
                )
                conn.commit()
            finally:
                conn.close()

            # 9b. Direct SQLite tamper on provenance_json (mutating execution_id to try to spoof a new independence group) -> add_edge MUST fail closed!
            conn = sqlite3.connect(str(store_path))
            try:
                orig_prov_raw = str(
                    conn.execute(
                        "SELECT provenance_json FROM w6_episodes WHERE episode_id = 'EP-W605-VER1'"
                    ).fetchone()[0]
                )
                tampered_prov_obj = {**json.loads(orig_prov_raw), "execution_id": "EXEC-FORGED-BYPASS-999"}
                conn.execute(
                    "UPDATE w6_episodes SET provenance_json = ? WHERE episode_id = 'EP-W605-VER1'",
                    (json.dumps(tampered_prov_obj, sort_keys=True, separators=(",", ":")),),
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                graph.add_edge(
                    edge_id="EDGE-TAMPER-DIRECT-PROV",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-C",
                    edge_kind="SUPPORTS",
                    supporting_episode_id="EP-W605-VER1",
                    weight_claim=0.8,
                )
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute(
                    "UPDATE w6_episodes SET provenance_json = ? WHERE episode_id = 'EP-W605-VER1'",
                    (orig_prov_raw,),
                )
                conn.commit()
            finally:
                conn.close()

            # Helper to simulate an attacker with full local SQLite write access rewriting the ENTIRE unkeyed hash-chain cleanly!
            def _rewrite_entire_hash_chain(db_p: Path, mutator_fn: Any) -> None:
                c = sqlite3.connect(str(db_p))
                try:
                    c.execute("DROP TRIGGER IF EXISTS w6_episode_events_no_update")
                    mutator_fn(c)
                    rows = c.execute(
                        "SELECT sequence_no, event_id, project_id, episode_id, transition_id, idempotency_key, actor_id, actor_role, occurred_at, payload_json FROM w6_episode_events ORDER BY sequence_no ASC"
                    ).fetchall()
                    prev = GENESIS_EVENT_HASH
                    for r in rows:
                        seq, ev_id, prj, ep_i, tr_i, idem, aid, arole, occ, pjson = r
                        ev_h = _compute_event_hash(
                            event_id=ev_id,
                            project_id=prj,
                            episode_id=ep_i,
                            transition_id=tr_i,
                            idempotency_key=idem,
                            actor_id=aid,
                            actor_role=arole,
                            occurred_at=occ,
                            payload_json=pjson,
                            previous_hash=prev,
                        )
                        c.execute(
                            "UPDATE w6_episode_events SET previous_hash = ?, event_hash = ? WHERE sequence_no = ?",
                            (prev, ev_h, seq),
                        )
                        prev = ev_h
                    c.execute(
                        "CREATE TRIGGER w6_episode_events_no_update BEFORE UPDATE ON w6_episode_events BEGIN SELECT RAISE(ABORT, 'w6_episode_events is append-only'); END;"
                    )
                    c.commit()
                finally:
                    c.close()

            # 9c. Full hash-chain rewrite attack #1: Mutate provenance_json (execution_id) inside BOTH w6_episodes AND w6_episode_events,
            #     recomputing the entire hash-chain cleanly so unkeyed verify_integrity() passes -> add_edge MUST STILL FAIL CLOSED
            #     via signed CognitiveEpisode.outcome_provenance_digest + Ed25519 provenance signature!
            rewrite_db_1 = tmp / "w6_05_rewrite_prov.db"
            store_path_bytes = store_path.read_bytes()
            # Ensure WAL flushed before copying clean DB snapshot
            chk_conn = sqlite3.connect(str(store_path))
            try:
                chk_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                chk_conn.close()
            rewrite_db_1.write_bytes(store_path.read_bytes())

            def _mutate_prov_in_chain(c: sqlite3.Connection) -> None:
                row = c.execute(
                    "SELECT sequence_no, payload_json FROM w6_episode_events WHERE episode_id = 'EP-W605-VER1' AND transition_id = 'E04_EXPERIMENT_TO_OUTCOME_RECORDED'"
                ).fetchone()
                seq_no, pjson = row
                pl = json.loads(pjson)
                pl["outcome_provenance"]["execution_id"] = "EXEC-REWRITTEN-CHAIN-SPOOF"
                new_pjson = json.dumps(pl, sort_keys=True, separators=(",", ":"), allow_nan=False)
                new_prov_json = json.dumps(pl["outcome_provenance"], sort_keys=True, separators=(",", ":"), allow_nan=False)
                c.execute("UPDATE w6_episode_events SET payload_json = ? WHERE sequence_no = ?", (new_pjson, seq_no))
                c.execute("UPDATE w6_episodes SET provenance_json = ? WHERE episode_id = 'EP-W605-VER1'", (new_prov_json,))

            _rewrite_entire_hash_chain(rewrite_db_1, _mutate_prov_in_chain)
            rw_store_1 = W6ExperienceStore(rewrite_db_1)
            # Confirm unkeyed hash-chain itself is internally consistent (proving attack bypassed hash-chain!)
            self.assertTrue(rw_store_1.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)
            rw_graph_1 = HypothesisGraphEngine(
                store=rw_store_1,
                w6_trust_bundle=env["w6_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                clock=lambda: env["ts"]["now_iso"],
            )
            with self.assertRaisesRegex(PermissionError, "w6_outcome_provenance_digest_mismatch"):
                rw_graph_1.add_edge(
                    edge_id="EDGE-RW-PROV-SPOOF",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-C",
                    edge_kind="SUPPORTS",
                    supporting_episode_id="EP-W605-VER1",
                    weight_claim=0.8,
                )

            # 9d. Full hash-chain rewrite attack #2: Forge a brand-new episode state (OPEN -> CLOSED_REFUTED / VERIFIED_POSITIVE)
            #     with recomputed episode_digest & rewritten hash-chain (without author's Ed25519 private key!) ->
            #     BOTH SUPPORTS and REFUTES MUST FAIL CLOSED on Ed25519 verification!
            rewrite_db_2 = tmp / "w6_05_rewrite_ep.db"
            rewrite_db_2.write_bytes(store_path.read_bytes())

            def _mutate_open_ep_in_chain(c: sqlite3.Connection) -> None:
                row = c.execute(
                    "SELECT sequence_no, payload_json FROM w6_episode_events WHERE episode_id = 'EP-W605-OPEN' AND transition_id = 'E00_OPEN_EPISODE' ORDER BY sequence_no DESC LIMIT 1"
                ).fetchone()
                seq_no, pjson = row
                pl = json.loads(pjson)
                forged_ep = dict(pl["episode"])
                forged_ep["state"] = "OUTCOME_RECORDED"
                forged_ep["epistemic_class"] = "verified_execution_evidence"
                forged_ep["outcome_status"] = "VERIFIED_POSITIVE"
                forged_ep["execution_receipt_digest"] = "a" * 64
                forged_ep["verification_attestation_digest"] = "b" * 64
                forged_core = {k: v for k, v in forged_ep.items() if k != "episode_digest"}
                forged_ep["episode_digest"] = jcs_sha256(forged_core)
                pl["episode"] = forged_ep
                pl["last_nonterminal_state"] = "OUTCOME_RECORDED"
                new_pjson = json.dumps(pl, sort_keys=True, separators=(",", ":"), allow_nan=False)
                new_ep_json = json.dumps(forged_ep, sort_keys=True, separators=(",", ":"), allow_nan=False)
                c.execute("UPDATE w6_episode_events SET payload_json = ? WHERE sequence_no = ?", (new_pjson, seq_no))
                c.execute(
                    """
                    UPDATE w6_episodes
                    SET state = 'OUTCOME_RECORDED', epistemic_class = 'verified_execution_evidence',
                        outcome_status = 'VERIFIED_POSITIVE', last_nonterminal_state = 'OUTCOME_RECORDED',
                        episode_digest = ?, episode_json = ?
                    WHERE episode_id = 'EP-W605-OPEN'
                    """,
                    (forged_ep["episode_digest"], new_ep_json),
                )

            _rewrite_entire_hash_chain(rewrite_db_2, _mutate_open_ep_in_chain)
            rw_store_2 = W6ExperienceStore(rewrite_db_2)
            self.assertTrue(rw_store_2.verify_integrity(project_id="UNIVERSAL_AI_FACTORY").ok)
            rw_graph_2 = HypothesisGraphEngine(
                store=rw_store_2,
                w6_trust_bundle=env["w6_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                clock=lambda: env["ts"]["now_iso"],
            )
            with self.assertRaisesRegex(PermissionError, "w6_invalid_role_signature"):
                rw_graph_2.add_edge(
                    edge_id="EDGE-RW-FORGED-SUP",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-C",
                    edge_kind="SUPPORTS",
                    supporting_episode_id="EP-W605-OPEN",
                    weight_claim=0.8,
                )
            with self.assertRaisesRegex(PermissionError, "w6_invalid_role_signature"):
                rw_graph_2.add_edge(
                    edge_id="EDGE-RW-FORGED-REF",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1",
                    to_node_id="HYP-C",
                    edge_kind="REFUTES",
                    supporting_episode_id="EP-W605-OPEN",
                    weight_claim=0.8,
                )

    # ------------------------------------------------------------------
    # W6-06: Crash Recovery, Full 6-Table SQLite Tamper Detection (P2-01), Concurrent FSM Atomicity (P2-02) & Checkpoint Export
    # ------------------------------------------------------------------
    def test_w6_06_crash_recovery_sqlite_tamper_detection_and_checkpoint_export(self) -> None:
        """W6-06 + P2-01 + P2-02: Recovery, tamper detection on ALL 6 tables, concurrent FSM atomicity, checkpoint export."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_06_") as tmp:
            store_path = tmp / "w6_06.db"
            store = W6ExperienceStore(store_path)
            mgr = _make_episode_manager(store=store, env=env)
            graph = HypothesisGraphEngine(
                store=store,
                w6_trust_bundle=env["w6_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                clock=lambda: env["ts"]["now_iso"],
            )
            pred = sign_preregistered_prediction(
                prediction_id="PRED-W606-1",
                episode_id="EP-W606-REC",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.77,
                uncertainty_note="Crash recovery test.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5 = _build_full_w5_s4_bundle_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["signed_prediction_digest"], execution_id="EXEC-W606-1", run_s4=False
            )
            mgr.open_episode(
                episode_id="EP-W606-REC",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"],
                hypothesis_set=w5["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
                fra182_reentry_authorization_digest=_sha(b"future-fra182-auth"),
                fra182_witness_evidence_digest=_sha(b"future-fra182-witness"),
                common_identity_schema_version="1.0.0",
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC", retrieval_digest=_sha(b"ret"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC", prediction=pred)
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-W606", statement="Node under integrity audit")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-W606-B", statement="Target node under integrity audit")
            graph.add_edge(
                edge_id="EDGE-W606-AUDIT",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="HYP-W606",
                to_node_id="HYP-W606-B",
                edge_kind="SUPERSEDES",
                supporting_episode_id="EP-W606-REC",
                weight_claim=1.0,
            )

            # Simulate crash -> INTERRUPTED_RECOVERY_PENDING, export hash-chained checkpoint, reopen & recover!
            interrupted = mgr.mark_interrupted(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC")
            self.assertEqual(interrupted["state"], "INTERRUPTED_RECOVERY_PENDING")

            cp_doc, cp_dig = mgr.export_episode_checkpoint(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W606-REC",
                checkpoint_id="CP-W606-1",
                last_commit="767bd40186aa126d8c402a872135e5372f4fbf72",
            )
            self.assertEqual(len(cp_dig), 64)
            self.assertEqual(cp_doc["blocked_tasks"], ["EP-W606-REC"])
            self.assertIn("full_store_rollback_protected=false", cp_doc["environment_state"])
            self.assertIn("external_anti_rollback=false", cp_doc["environment_state"])

            reopened_store = W6ExperienceStore(store_path)
            reopened_mgr = _make_episode_manager(store=reopened_store, env=env)
            rec = reopened_mgr.recover_episode(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC")
            self.assertEqual(rec.recovered_to_state, "PREDICTION_PREREGISTERED")
            self.assertFalse(rec.full_store_rollback_protected)
            self.assertFalse(rec.external_anti_rollback)
            self.assertEqual(rec.episode["fra182_reentry_authorization_digest"], _sha(b"future-fra182-auth"))
            self.assertEqual(rec.episode["common_identity_schema_version"], "1.0.0")

            # P2-02: Concurrent FSM transitions on a fresh episode -> strictly 1 succeeds, other fails closed!
            reopened_mgr.open_episode(
                episode_id="EP-W606-RACE",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"],
                hypothesis_set=w5["hset"],
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID,
                tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            barrier_fsm = threading.Barrier(2)

            def _race_context(tag: str) -> str:
                barrier_fsm.wait(timeout=10.0)
                try:
                    reopened_mgr.record_context_retrieved(
                        project_id="UNIVERSAL_AI_FACTORY",
                        episode_id="EP-W606-RACE",
                        retrieval_digest=_sha(tag.encode("utf-8")),
                    )
                    return "OK"
                except PermissionError as exc:
                    if "w6_forbidden_episode_transition" in str(exc):
                        return "BLOCKED"
                    raise

            with ThreadPoolExecutor(max_workers=2) as pool:
                r1 = pool.submit(_race_context, "ctx-A")
                r2 = pool.submit(_race_context, "ctx-B")
                fsm_outcomes = sorted([r1.result(timeout=30.0), r2.result(timeout=30.0)])
            self.assertEqual(fsm_outcomes, ["BLOCKED", "OK"])

            integ = reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            self.assertTrue(integ.ok)
            self.assertGreaterEqual(integ.episodes_verified, 2)
            self.assertEqual(integ.predictions_verified, 1)
            self.assertEqual(integ.nodes_verified, 2)
            self.assertEqual(integ.edges_verified, 1)
            self.assertEqual(integ.checkpoints_verified, 1)

            # P2-01 Tamper 1: Direct SQLite tamper on w6_episodes MUST be detected!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_episodes SET state = 'CLOSED_ARCHIVED' WHERE episode_id = 'EP-W606-REC'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_episodes SET state = 'PREDICTION_PREREGISTERED' WHERE episode_id = 'EP-W606-REC'")
                conn.commit()
            finally:
                conn.close()

            # P2-01 Tamper 2: Direct SQLite tamper on w6_hypothesis_nodes MUST be detected!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_hypothesis_nodes SET statement = 'TAMPERED' WHERE node_id = 'HYP-W606'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_hypothesis_nodes SET statement = 'Node under integrity audit' WHERE node_id = 'HYP-W606'")
                conn.commit()
            finally:
                conn.close()

            # P2-01 Tamper 3: Direct SQLite tamper on w6_predictions (after dropping trigger) MUST be detected!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("DROP TRIGGER w6_predictions_no_update")
                conn.execute("UPDATE w6_predictions SET prediction_kind = 'tampered' WHERE prediction_id = 'PRED-W606-1'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            # Restore trigger & value, then verify Tamper 4 on w6_checkpoints
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_predictions SET prediction_kind = 'binary_event_probability' WHERE prediction_id = 'PRED-W606-1'")
                conn.execute(
                    "CREATE TRIGGER w6_predictions_no_update BEFORE UPDATE ON w6_predictions BEGIN SELECT RAISE(ABORT, 'w6_predictions is append-only'); END;"
                )
                conn.execute("DROP TRIGGER w6_checkpoints_no_update")
                conn.execute("UPDATE w6_checkpoints SET chain_tip_hash = 'f' WHERE checkpoint_id = 'CP-W606-1'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")

            # Restore checkpoints trigger & value, then P2-01 Tamper 5: Direct SQLite tamper on w6_hypothesis_edges MUST be detected!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute(
                    "UPDATE w6_checkpoints SET chain_tip_hash = ? WHERE checkpoint_id = 'CP-W606-1'",
                    (cp_doc["evidence"][1].split(":", 1)[1],),
                )
                conn.execute(
                    "CREATE TRIGGER w6_checkpoints_no_update BEFORE UPDATE ON w6_checkpoints BEGIN SELECT RAISE(ABORT, 'w6_checkpoints is append-only'); END;"
                )
                conn.execute("DROP TRIGGER w6_hypothesis_edges_no_update")
                conn.execute("UPDATE w6_hypothesis_edges SET weight_claim = 0.0 WHERE edge_id = 'EDGE-W606-AUDIT'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            # Restore edges trigger & value before final w6_episode_events tamper test
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_hypothesis_edges SET weight_claim = 1.0 WHERE edge_id = 'EDGE-W606-AUDIT'")
                conn.execute(
                    "CREATE TRIGGER w6_hypothesis_edges_no_update BEFORE UPDATE ON w6_hypothesis_edges BEGIN SELECT RAISE(ABORT, 'w6_hypothesis_edges is append-only'); END;"
                )
                conn.commit()
            finally:
                conn.close()

            # P2-01 Tamper 6: Drop event trigger & tamper w6_episode_events MUST be detected!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("DROP TRIGGER w6_episode_events_no_update")
                conn.execute("UPDATE w6_episode_events SET actor_id = 'EVIL-ACTOR' WHERE sequence_no = 1")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")


if __name__ == "__main__":
    unittest.main()
