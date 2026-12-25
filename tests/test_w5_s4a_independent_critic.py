"""W5-S4-A Conformance & Security Suite: Independent Critic Engine, W5S4TrustBundle & T07 Guard.

Covers every W5-S4-A requirement frozen in
`docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md` on both Linux and Windows:
- Strict canonical ASCII agent IDs, Unicode confusable/zero-width/whitespace rejection, case-alias
  collision detection, and reserved placeholder rejection (`W5-CRITIC-PENDING`, `TBD`, `UNKNOWN`).
- Root-authenticated, recursively deep-frozen `W5S4TrustBundle` with monotonic `trust_bundle_epoch`
  and `revocation_snapshot_seq`, cross-role agent ID disjointness across all 6 roles, cross-role
  AND intra-role Ed25519 public-key disjointness, and revocation/staleness/rollback fail-closed checks.
- Immutable `CriticPolicy` (zero policy exemptions for missing `primary=true` or `negative_control`).
- Closed `ExperimentMetricsOutput v1` contract (`control_id -> metric_id -> observed_value`).
- Exclusive Critic trusted clock (zero caller-supplied timestamp override on `review_execution()`,
  monotonic regression detection, clock outage fail-closed).
- Pre-review fail-closed `CRITIC_CHK_01_S3_DAG` & `CRITIC_CHK_02_EXECUTION_OUTCOME` gate emitting
  `PermissionError("CRITIC_REVIEW_REFUSED: ...")` and ZERO `CriticReport v1` on tampered DAGs or
  failed/crashed/timed-out executions (`S4-13`, `S4-16`).
- Deterministic scientific checks `CRITIC_CHK_03`–`07`:
  - Bidirectional `ResearchTask.success_criteria <-> ExperimentSpec.metrics[primary=true]` binding
  - Unconditional `negative_control` evaluation across ALL 3 directions (`gte`, `lte`, `eq`)
  - Unit alignment, conjunctive `AND` multi-criteria evaluation, confounder/leakage detection,
    OOD/unsupported domain `ABSTAIN` (`W5-C20`), and `fact` overclaim rejection (`W5-C15`).
- Independent `verify_critic_review(...)` (`T07` guard): Ed25519 signature, 7-of-7 check completeness,
  finding/recommendation consistency, policy/code/evaluator digest pinning, and causal timestamp bounds.
- Live end-to-end `W5-S1 -> S2 -> S3 (ControlledSandboxSupervisor on real OS sandbox) -> W5-S4-A`.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import inspect
from itertools import combinations
import json
from pathlib import Path
import sys
import tempfile
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from scientific_center import (  # noqa: E402
    CANONICAL_CRITIC_CHECKS,
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    DOMAIN_CRITIC_REVIEW_ENVELOPE_V1,
    DOMAIN_EXECUTION_RECORDING_PROVENANCE_V1,
    DOMAIN_S4_TRUST_BUNDLE_V1,
    DOMAIN_SOURCE_ACTOR_PROVENANCE_V1,
    ControlledSandboxSupervisor,
    CriticPolicy,
    CriticReviewVerifier,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExecutionLedgerStore,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    IndependentCritic,
    OriginIdentity,
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    TrustBundle,
    W5S4TrustBundle,
    build_evidence_provenance_receipt,
    build_execution_binding_manifest,
    build_verified_artifact_bundle,
    compute_canonical_dataset_manifest,
    derive_key_id,
    generate_ed25519_keypair,
    jcs_sha256,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_execution_telemetry_envelope,
    sign_source_actor_provenance,
    sign_w5_s4_trust_bundle,
    validate_canonical_agent_id,
    validate_experiment_metrics_output,
    verify_critic_review,
    verify_execution_recording_provenance,
    verify_source_actor_provenance,
)
from scientific_center.w5_execution_auth import (  # noqa: E402
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _load_w5_contract_validator,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

SAMPLE_DATASET_FILES = {
    "data/chronological.csv": (
        b"ts,x,y\n"
        b"1,0.10,0\n"
        b"2,0.15,0\n"
        b"3,0.85,1\n"
        b"4,0.90,1\n"
        b"5,0.20,0\n"
        b"6,0.88,1\n"
        b"7,0.12,0\n"
        b"8,0.92,1\n"
    ),
}
_, SAMPLE_DATASET_FP = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)

FIXED_TASK_TS = "2026-12-25T10:00:00Z"
FIXED_OBS_TS = "2026-12-25T10:05:00Z"
FIXED_ASSEMBLED_TS = "2026-12-25T10:10:00Z"
FIXED_BUNDLE_ISSUED = "2026-12-25T10:15:00Z"
FIXED_BUNDLE_EXPIRES = "2026-12-25T18:15:00Z"
FIXED_REV_OBS = "2026-12-25T10:19:00Z"
FIXED_AUTH_ISSUED = "2026-12-25T10:20:00Z"
FIXED_AUTH_EXPIRES = "2026-12-25T11:20:00Z"
FIXED_STARTED_AT = "2026-12-25T10:24:00Z"
FIXED_FINISHED_AT = "2026-12-25T10:25:00Z"
FIXED_REVIEW_TS = "2026-12-25T10:26:00Z"
FIXED_VERIFY_TS = "2026-12-25T10:27:00Z"

SANDBOX_POL_SHA = hashlib.sha256(b"w5-s4a-sandbox-policy-v1").hexdigest()
ATTESTOR_POL_SHA = hashlib.sha256(b"w5-s4a-attestor-policy-v1").hexdigest()
AUTH_POL_SHA = hashlib.sha256(b"w5-s4a-auth-policy-v1").hexdigest()
CRITIC_CODE_REV = "a" * 40


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_key_bundle() -> dict[str, Any]:
    """Generate 6 completely distinct Ed25519 keypairs for all 6 operational roles + trust root."""
    roles = ("trust_root", "authorizer", "attestor", "provenance_issuer", "critic", "critic_alt", "verifier")
    out: dict[str, dict[str, str]] = {}
    for r in roles:
        priv, pub = generate_ed25519_keypair()
        out[r] = {"priv": priv, "pub": pub, "kid": derive_key_id(pub)}
    return out


def _make_s3_trust_bundle(keys: dict[str, dict[str, str]], **overrides: Any) -> TrustBundle:
    kwargs: dict[str, Any] = {
        "trust_bundle_version": "s3-tb-v1",
        "issued_at": FIXED_BUNDLE_ISSUED,
        "expires_at": FIXED_BUNDLE_EXPIRES,
        "max_age_seconds": 3600.0,
        "pinned_authorizer_pubkeys": {
            "W5-AUTHORIZER-1": {keys["authorizer"]["kid"]: keys["authorizer"]["pub"]}
        },
        "pinned_attestor_pubkeys": {
            "W5-ATTESTOR-1": {keys["attestor"]["kid"]: keys["attestor"]["pub"]}
        },
        "pinned_provenance_issuer_pubkeys": {
            "W5-PROV-ISSUER-1": keys["provenance_issuer"]["pub"]
        },
        "revocation_snapshot_version": "s3-rev-v1",
        "revocation_snapshot_observed_at": FIXED_REV_OBS,
    }
    kwargs.update(overrides)
    return TrustBundle(**kwargs)


def _make_s4_trust_bundle(
    keys: dict[str, dict[str, str]],
    s3_tb: TrustBundle | None = None,
    **overrides: Any,
) -> tuple[W5S4TrustBundle, Any]:
    if s3_tb is None:
        s3_tb = _make_s3_trust_bundle(keys)
    kwargs: dict[str, Any] = {
        "s3_trust_bundle": s3_tb,
        "trust_bundle_version": "s4-tb-v1",
        "trust_bundle_epoch": 1,
        "issued_at": FIXED_BUNDLE_ISSUED,
        "expires_at": FIXED_BUNDLE_EXPIRES,
        "max_age_seconds": 3600.0,
        "revocation_snapshot_version": "s4-rev-v1",
        "revocation_snapshot_seq": 1,
        "revocation_snapshot_observed_at": FIXED_REV_OBS,
        "pinned_critic_pubkeys": {
            "W5-CRITIC-1": {keys["critic"]["kid"]: keys["critic"]["pub"]},
            "W5-CRITIC-2": {keys["critic_alt"]["kid"]: keys["critic_alt"]["pub"]},
        },
        "pinned_verifier_pubkeys": {
            "W5-VERIFIER-1": {keys["verifier"]["kid"]: keys["verifier"]["pub"]},
        },
        "trust_root_id": "W5-TRUST-ROOT-1",
        "trust_root_private_key_seed_hex": keys["trust_root"]["priv"],
    }
    kwargs.update(overrides)
    return sign_w5_s4_trust_bundle(**kwargs)


def _build_synthetic_s3_execution_bundle(
    *,
    keys: dict[str, dict[str, str]],
    s3_tb: TrustBundle,
    metrics_output_obj: dict[str, Any] | None = None,
    raw_output_artifacts: dict[str, bytes] | None = None,
    success_criteria: tuple[dict[str, Any], ...] = (
        {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.80, "direction": "gte"},
    ),
    controls: tuple[dict[str, Any], ...] = (
        {"control_id": "CTRL-NEG-1", "control_kind": "negative_control", "description": "Shuffled labels negative control."},
    ),
    metrics_spec: tuple[dict[str, Any], ...] = (
        {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
    ),
    domains: tuple[str, ...] = ("technological",),
    design_type: str = "interventional",
    execution_succeeded: bool = True,
    exit_status: int = 0,
    termination_reason: str = "COMPLETED",
    created_by: str = "W5-PLANNER-1",
    executor_id: str = "W5-EXECUTOR-1",
    prebound_critic_id: str = "W5-CRITIC-PENDING",
    source_id: str = "SRC-S4A-1",
    source_actor_id: str = "W5-SRC-ACTOR-1",
    recording_actor_id: str = "W5-RECORDER-1",
    finished_at: str = FIXED_FINISHED_AT,
    seed: int = 42,
) -> dict[str, Any]:
    """Build a cryptographically valid W5-S1 -> S2 -> S3 Receipt DAG bundle with configurable metrics output."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        s1 = run_w5_s1_readonly_slice(
            ResearchTaskRequest(
                question="Does chronological holdout evaluation outperform the negative control?",
                project_id="UNIVERSAL_AI_FACTORY",
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                domains=domains,
                out_of_scope=("production_writes",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                success_criteria=success_criteria,
                budget={"max_wall_seconds": 30.0, "max_experiments": 2, "max_cost_usd": 0.0},
                created_by=created_by,
                seed=seed,
                created_at=FIXED_TASK_TS,
            )
        )
        task = s1.planned.task
        hset = s1.hypotheses.hypothesis_set
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]

        s2_store = EphemeralW5S2Store(tmp / "s2_ephemeral.sqlite3")
        bundle = EvidenceRouter(store=s2_store).route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(
                    SourceCandidate(
                        source_id=source_id,
                        project_id="UNIVERSAL_AI_FACTORY",
                        source_type="paper",
                        canonical_uri="https://doi.org/10.1234/factory.2026.s4a",
                        observed_at=FIXED_OBS_TS,
                        content_sha256=_sha(b"s4a paper source"),
                        license_id="CC-BY-4.0",
                        origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s4a"),
                    ),
                ),
                evidence_items=(
                    EvidenceItemCandidate(
                        evidence_id="EV-S4A-1",
                        source_id=source_id,
                        evidence_role="supports",
                        excerpt="Deterministic chronological holdout evidence.",
                        locator="sec:1",
                        artifact_sha256=_sha(b"s4a excerpt"),
                        hypothesis_id=target_hyp,
                    ),
                ),
                seed=seed,
                assembled_at=FIXED_ASSEMBLED_TS,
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
                protocol_id="PROTO-S4A-EVAL",
                design_type=design_type,
                steps=("Run deterministic chronological holdout evaluation against negative control.",),
                controls=controls,
                metrics=metrics_spec,
                dataset_fingerprint=SAMPLE_DATASET_FP,
                budget={"max_wall_seconds": 15.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
                stop_conditions=("wall_seconds_exceeded",),
                seed=seed,
                allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                tool_parameters=tool_params,
            )
        ).spec

        _, ds_fp = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)
        assert ds_fp == SAMPLE_DATASET_FP
        ds_manifest_obj, _ = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)
        ds_manifest_sha = jcs_sha256(ds_manifest_obj)
        res_policy = PlatformResourcePolicy(
            max_wall_seconds=30.0,
            max_memory_mb=512,
            max_cost_usd=0.0,
            max_cpu_seconds=20.0,
            max_processes=16,
            max_input_bytes=10 * 1024 * 1024,
            max_output_bytes=10 * 1024 * 1024,
        )
        w5_val = _load_w5_contract_validator()
        manifest = build_execution_binding_manifest(
            research_task=task,
            hypothesis_set=hset,
            evidence_bundle=bundle,
            experiment_spec=spec,
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            tool_parameters=tool_params,
            dataset_manifest_digest=ds_manifest_sha,
            attestor_id="W5-ATTESTOR-1",
            attestor_policy_digest=ATTESTOR_POL_SHA,
            sandbox_mode="isolated_tempdir",
            sandbox_policy_digest=SANDBOX_POL_SHA,
            resource_policy_digest=res_policy.digest(),
        )
        auth = sign_execution_authorization(
            authorization_id="AUTH-S4A-1",
            nonce="11112222333344445555666677778888",
            issued_by="W5-AUTHORIZER-1",
            issued_at=FIXED_AUTH_ISSUED,
            expires_at=FIXED_AUTH_EXPIRES,
            audience="factory.w5.sandbox.ci",
            executor_id=executor_id,
            manifest=manifest,
            max_wall_seconds=15.0,
            max_memory_mb=256,
            max_cost_usd=0.0,
            authorization_policy_digest=AUTH_POL_SHA,
            key_id=keys["authorizer"]["kid"],
            authorizer_private_key_seed_hex=keys["authorizer"]["priv"],
        )
        auth_digest = jcs_sha256(auth)

        if raw_output_artifacts is not None:
            out_artifacts = dict(raw_output_artifacts)
        else:
            if metrics_output_obj is None:
                metrics_output_obj = {
                    "contract": "factory.w5.experiment-metrics-output",
                    "contract_version": 1,
                    "metrics": [
                        {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92},
                    ],
                    "control_observations": [
                        {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45},
                    ],
                    "holdout_count": 4,
                    "split_leakage_detected": False,
                    "out_of_distribution": False,
                    "observed_domains": list(domains),
                    "causal_claim_type": design_type if design_type in {"observational", "interventional"} else "none",
                    "claimed_epistemic_status": "inferred",
                }
            out_artifacts = {
                "experiment_metrics_output.json": json.dumps(metrics_output_obj, sort_keys=True).encode("utf-8")
            }

        artifact_bundle = build_verified_artifact_bundle(
            input_artifacts=SAMPLE_DATASET_FILES,
            output_artifacts=out_artifacts,
        )
        execution_id = "EXEC-S4A-1"

        telem_env = sign_execution_telemetry_envelope(
            execution_id=execution_id,
            experiment_id=spec["experiment_id"],
            project_id=spec["project_id"],
            executor_id=executor_id,
            attestor_id="W5-ATTESTOR-1",
            authorization_id=auth["authorization_id"],
            nonce=auth["nonce"],
            authorization_digest=auth_digest,
            experiment_spec_digest=manifest["experiment_spec_digest"],
            protocol_digest=manifest["protocol_digest"],
            tool_registry_digest=manifest["tool_registry_digest"],
            execution_request_digest=manifest["execution_request_digest"],
            sandbox_policy_digest=SANDBOX_POL_SHA,
            resource_policy_digest=res_policy.digest(),
            attestor_policy_digest=ATTESTOR_POL_SHA,
            input_digest=artifact_bundle.input_digest,
            output_digest=artifact_bundle.output_digest,
            termination_reason=termination_reason,
            exit_status=exit_status,
            execution_succeeded=execution_succeeded,
            started_at=FIXED_STARTED_AT,
            finished_at=finished_at,
            resource_usage={
                "wall_seconds": 0.25,
                "cpu_seconds": 0.12,
                "peak_memory_mb": 32.0,
                "output_bytes": sum(len(v) for v in out_artifacts.values()),
                "artifact_count": len(out_artifacts),
            },
            artifact_manifests=artifact_bundle.to_manifest_list(),
            authorization_verification_result={
                "verified": True,
                "key_id": keys["authorizer"]["kid"],
                "trust_bundle_version": s3_tb.trust_bundle_version,
                "revocation_snapshot_version": s3_tb.revocation_snapshot_version,
                "checked_at": FIXED_STARTED_AT,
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
            key_id=keys["attestor"]["kid"],
            attestor_private_key_seed_hex=keys["attestor"]["priv"],
            verified_artifact_bundle=artifact_bundle,
        )
        telem_sha = jcs_sha256(telem_env)

        raw_prov = build_evidence_provenance_receipt(
            project_id=spec["project_id"],
            subject=spec["experiment_id"],
            predicate=(
                "sandbox_execution_completed"
                if execution_succeeded
                else f"sandbox_execution_{termination_reason.lower()}"
            ),
            executor_id=executor_id,
            critic_id=prebound_critic_id,
            author_id=hset["author_id"],
            evidence_payload={
                "execution_id": execution_id,
                "experiment_id": spec["experiment_id"],
                "project_id": spec["project_id"],
                "executor_id": executor_id,
                "attestor_id": "W5-ATTESTOR-1",
                "input_digest": artifact_bundle.input_digest,
                "output_digest": artifact_bundle.output_digest,
                "execution_telemetry_envelope_sha256": telem_sha,
            },
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            issued_at=finished_at,
        )
        raw_prov_str = raw_prov if isinstance(raw_prov, str) else json.dumps(raw_prov, sort_keys=True, separators=(",", ":"))
        prov_sha = hashlib.sha256(raw_prov_str.encode("utf-8")).hexdigest()

        execution_receipt = {
            "contract": "factory.w5.execution-receipt",
            "contract_version": 1,
            "execution_id": execution_id,
            "experiment_id": spec["experiment_id"],
            "project_id": spec["project_id"],
            "executor_id": executor_id,
            "tool_identity": {
                "tool_id": manifest["tool_id"],
                "version": manifest["tool_version"],
                "code_revision": manifest["tool_code_revision"],
            },
            "input_digest": artifact_bundle.input_digest,
            "output_digest": artifact_bundle.output_digest,
            "environment_manifest": {
                "os": "linux",
                "runtime": "python-3.12",
                "seed": seed,
                "sandbox_mode": "isolated_tempdir",
            },
            "started_at": FIXED_STARTED_AT,
            "finished_at": finished_at,
            "exit_status": exit_status,
            "evidence_provenance_receipt_sha256": prov_sha,
        }
        w5_val.require_valid_w5_contract(execution_receipt)

        source_actor_provenance = sign_source_actor_provenance(
            evidence_bundle=bundle,
            entries=[
                {
                    "source_id": src["source_id"],
                    "content_sha256": src["content_sha256"],
                    "source_actor_id": source_actor_id,
                    "actor_role": "source_author",
                }
                for src in bundle["sources"]
            ],
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            issued_at=FIXED_ASSEMBLED_TS,
        )
        recording_provenance = sign_execution_recording_provenance(
            execution_receipt=execution_receipt,
            raw_provenance_receipt=raw_prov_str,
            recording_actor_id=recording_actor_id,
            recorded_at=finished_at,
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )

        return {
            "research_task": task,
            "hypothesis_set": hset,
            "evidence_bundle": bundle,
            "experiment_spec": spec,
            "manifest": manifest,
            "authorization": auth,
            "authorization_digest": auth_digest,
            "execution_receipt": execution_receipt,
            "raw_provenance_receipt": raw_prov_str,
            "telemetry_envelope": telem_env,
            "source_actor_provenance": source_actor_provenance,
            "recording_provenance": recording_provenance,
            "input_artifacts": SAMPLE_DATASET_FILES,
            "output_artifacts": out_artifacts,
            "author_id": hset["author_id"],
            "issued_by": "W5-AUTHORIZER-1",
            "executor_id": executor_id,
            "attestor_id": "W5-ATTESTOR-1",
            "provenance_issuer_id": "W5-PROV-ISSUER-1",
        }


class TestW5S4ATrustPolicyAndCanonicalIdentity(unittest.TestCase):
    """Schema-independent unit tests for Canonical Identity, W5S4TrustBundle, CriticPolicy & MetricsOutput."""

    def test_canonical_agent_id_rejects_unicode_confusables_zwsp_whitespace_and_placeholders(self) -> None:
        self.assertEqual(validate_canonical_agent_id("W5-CRITIC-1", "critic"), "W5-CRITIC-1")
        # Non-ASCII Cyrillic 'С' (U+0421) homoglyph looks like ASCII 'C' -> MUST be rejected!
        for bad_id in (
            "W5-\u0421RITIC-1",
            "W5-CRITIC-1\u200b",
            " W5-CRITIC-1",
            "W5-CRITIC-1 ",
            "W5 CRITIC 1",
            "W5-CRITIC-1\n",
            "",
            "A",
            "-LEADING-DASH",
        ):
            with self.assertRaises(ValueError, msg=f"bad_id={bad_id!r} must be rejected"):
                validate_canonical_agent_id(bad_id, "critic")
        # Reserved placeholders rejected when forbid_placeholders=True
        for ph in ("W5-CRITIC-PENDING", "w5-critic-pending", "TBD", "UNKNOWN", "pending", "NONE"):
            with self.assertRaises(PermissionError, msg=f"placeholder={ph!r} must be rejected"):
                validate_canonical_agent_id(ph, "critic", forbid_placeholders=True)

    def test_s4_04_trust_bundle_cross_role_and_intra_role_key_and_id_disjointness_and_deep_freeze(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        mut_critics = {"W5-CRITIC-1": {keys["critic"]["kid"]: keys["critic"]["pub"]}}
        mut_verifiers = {"W5-VERIFIER-1": {keys["verifier"]["kid"]: keys["verifier"]["pub"]}}
        s4_tb, pinned_roots = _make_s4_trust_bundle(
            keys,
            s3_tb,
            pinned_critic_pubkeys=mut_critics,
            pinned_verifier_pubkeys=mut_verifiers,
        )

        # Mutating caller dictionaries after construction MUST NOT mutate frozen W5S4TrustBundle!
        mut_critics["W5-CRITIC-1"]["0" * 64] = "1" * 64
        mut_critics["W5-EVIL"] = {"2" * 64: "3" * 64}
        self.assertNotIn("W5-EVIL", s4_tb.pinned_critic_pubkeys)
        self.assertEqual(len(s4_tb.pinned_critic_pubkeys["W5-CRITIC-1"]), 1)
        with self.assertRaises(TypeError):
            s4_tb.pinned_critic_pubkeys["W5-CRITIC-1"]["a" * 64] = "b" * 64  # type: ignore[index]
        with self.assertRaises(AttributeError):
            s4_tb.trust_bundle_epoch = 99  # type: ignore[misc]

        # Re-verification against pinned root passes
        s4_tb.assert_fresh_and_authenticated(
            reference_time=FIXED_REVIEW_TS,
            pinned_trust_root_pubkeys=pinned_roots,
        )

        # Cross-role key reuse: Critic reusing Trust Root key -> PermissionError
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={"W5-CRITIC-1": {keys["trust_root"]["kid"]: keys["trust_root"]["pub"]}},
            )
        # Cross-role key reuse: Critic reusing Attestor key -> PermissionError
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={"W5-CRITIC-1": {keys["attestor"]["kid"]: keys["attestor"]["pub"]}},
            )
        # Cross-role key reuse: Critic reusing Verifier key -> PermissionError
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={"W5-CRITIC-1": {keys["verifier"]["kid"]: keys["verifier"]["pub"]}},
            )
        # Intra-role key reuse: Two distinct Critics sharing one Ed25519 key -> PermissionError
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={
                    "W5-CRITIC-1": {keys["critic"]["kid"]: keys["critic"]["pub"]},
                    "W5-CRITIC-2": {keys["critic"]["kid"]: keys["critic"]["pub"]},
                },
            )
        # Cross-role agent ID collision (case-insensitive!): Critic == Verifier
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={"w5-verifier-1": {keys["critic"]["kid"]: keys["critic"]["pub"]}},
            )
        # Cross-role agent ID collision: Critic == S3 Attestor
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={"w5-attestor-1": {keys["critic"]["kid"]: keys["critic"]["pub"]}},
            )
        # Cross-role agent ID collision: Verifier == Trust Root
        with self.assertRaises(PermissionError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_verifier_pubkeys={"w5-trust-root-1": {keys["verifier"]["kid"]: keys["verifier"]["pub"]}},
            )
        # Key-ID derivation mismatch (key_id != sha256(pubkey_hex)) -> ValueError
        with self.assertRaises(ValueError):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_critic_pubkeys={"W5-CRITIC-1": {"f" * 64: keys["critic"]["pub"]}},
            )

    def test_s4_05_06_07_trust_bundle_signature_rollback_staleness_and_revocation(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(
            keys,
            s3_tb,
            trust_bundle_epoch=3,
            revocation_snapshot_seq=5,
        )

        # Forged root signature -> TRUST_ANCHOR_UNAUTHENTICATED
        with self.assertRaises(PermissionError):
            W5S4TrustBundle(
                s3_trust_bundle=s3_tb,
                trust_bundle_version="s4-tb-forged",
                trust_bundle_epoch=1,
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=3600.0,
                revocation_snapshot_version="s4-rev-v1",
                revocation_snapshot_seq=1,
                revocation_snapshot_observed_at=FIXED_REV_OBS,
                pinned_critic_pubkeys={"W5-CRITIC-1": {keys["critic"]["kid"]: keys["critic"]["pub"]}},
                pinned_verifier_pubkeys={"W5-VERIFIER-1": {keys["verifier"]["kid"]: keys["verifier"]["pub"]}},
                trust_root_id="W5-TRUST-ROOT-1",
                trust_root_key_id=keys["trust_root"]["kid"],
                signature="0" * 128,
                pinned_trust_root_pubkeys=pinned_roots,
            )

        # Wrong pinned trust root on re-verification -> TRUST_ANCHOR_UNAUTHENTICATED
        wrong_priv, wrong_pub = generate_ed25519_keypair()
        del wrong_priv
        wrong_roots = {"W5-TRUST-ROOT-1": {derive_key_id(wrong_pub): wrong_pub}}
        with self.assertRaises(PermissionError):
            s4_tb.assert_fresh_and_authenticated(
                reference_time=FIXED_REVIEW_TS,
                pinned_trust_root_pubkeys=wrong_roots,
            )

        # Epoch rollback -> TRUST_BUNDLE_ROLLBACK_DETECTED
        with self.assertRaisesRegex(PermissionError, "TRUST_BUNDLE_ROLLBACK_DETECTED"):
            s4_tb.assert_fresh_and_authenticated(
                reference_time=FIXED_REVIEW_TS,
                pinned_trust_root_pubkeys=pinned_roots,
                min_bundle_epoch=4,
            )

        # Revocation sequence rollback -> TRUST_BUNDLE_ROLLBACK_DETECTED
        with self.assertRaisesRegex(PermissionError, "TRUST_BUNDLE_ROLLBACK_DETECTED"):
            s4_tb.assert_fresh_and_authenticated(
                reference_time=FIXED_REVIEW_TS,
                pinned_trust_root_pubkeys=pinned_roots,
                min_revocation_seq=6,
            )

        # Stale revocation snapshot (> max_age_seconds) -> TRUST_ANCHOR_STALE_OR_UNAVAILABLE
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_STALE_OR_UNAVAILABLE"):
            s4_tb.assert_fresh_and_authenticated(
                reference_time="2026-12-25T13:30:00Z",
                pinned_trust_root_pubkeys=pinned_roots,
            )

        # Expired trust bundle -> TRUST_ANCHOR_STALE_OR_UNAVAILABLE
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_STALE_OR_UNAVAILABLE"):
            s4_tb.assert_fresh_and_authenticated(
                reference_time="2026-12-25T19:00:00Z",
                pinned_trust_root_pubkeys=pinned_roots,
            )

        # Revoked critic key_id, pubkey, and critic_report_id
        s4_rev_kid, _ = _make_s4_trust_bundle(keys, s3_tb, revoked_critic_key_ids=[keys["critic"]["kid"]])
        with self.assertRaisesRegex(PermissionError, "critic_key_revoked"):
            s4_rev_kid.resolve_critic_pubkey(critic_id="W5-CRITIC-1", key_id=keys["critic"]["kid"])

        s4_rev_pub, _ = _make_s4_trust_bundle(keys, s3_tb, revoked_critic_pubkeys=[keys["critic"]["pub"]])
        with self.assertRaisesRegex(PermissionError, "critic_key_revoked"):
            s4_rev_pub.resolve_critic_pubkey(critic_id="W5-CRITIC-1", key_id=keys["critic"]["kid"])

        s4_rev_rep, _ = _make_s4_trust_bundle(keys, s3_tb, revoked_critic_report_ids=["CRIT-REVOKED-1"])
        with self.assertRaisesRegex(PermissionError, "critic_report_revoked"):
            s4_rev_rep.resolve_critic_pubkey(
                critic_id="W5-CRITIC-1", key_id=keys["critic"]["kid"], critic_report_id="CRIT-REVOKED-1"
            )

    def test_p1_1_all_15_pairs_of_six_roles_reject_agent_id_collision(self) -> None:
        """P1-1: Exhaustively test ALL C(6,2)=15 pairwise role agent-ID collisions across all 6 roles."""
        keys = _make_key_bundle()
        roles = ("trust_root", "authorizer", "attestor", "provenance_issuer", "critic", "verifier")
        for r1, r2 in combinations(roles, 2):
            shared_id = "W5-SHARED-COLLIDING-ID"
            ids = {
                "trust_root": "W5-TRUST-ROOT-1",
                "authorizer": "W5-AUTHORIZER-1",
                "attestor": "W5-ATTESTOR-1",
                "provenance_issuer": "W5-PROV-ISSUER-1",
                "critic": "W5-CRITIC-1",
                "verifier": "W5-VERIFIER-1",
            }
            ids[r1] = shared_id
            # Use lowercase on r2 to verify case-insensitive pairwise collision detection too!
            ids[r2] = shared_id.lower()
            s3_tb = _make_s3_trust_bundle(
                keys,
                pinned_authorizer_pubkeys={ids["authorizer"]: {keys["authorizer"]["kid"]: keys["authorizer"]["pub"]}},
                pinned_attestor_pubkeys={ids["attestor"]: {keys["attestor"]["kid"]: keys["attestor"]["pub"]}},
                pinned_provenance_issuer_pubkeys={ids["provenance_issuer"]: keys["provenance_issuer"]["pub"]},
            )
            with self.assertRaisesRegex(
                PermissionError,
                "cross_role_agent_collision",
                msg=f"Pair ({r1}, {r2}) MUST reject shared canonical agent ID",
            ):
                _make_s4_trust_bundle(
                    keys,
                    s3_tb,
                    trust_root_id=ids["trust_root"],
                    pinned_critic_pubkeys={ids["critic"]: {keys["critic"]["kid"]: keys["critic"]["pub"]}},
                    pinned_verifier_pubkeys={ids["verifier"]: {keys["verifier"]["kid"]: keys["verifier"]["pub"]}},
                )

    def test_critic_policy_immutability_and_p1_4_production_anti_rollback_guard(self) -> None:
        pol = CriticPolicy()
        self.assertEqual(len(pol.digest()), 64)
        self.assertEqual(pol.trust_tier, "ci_same_host_supervisor")
        self.assertFalse(pol.external_anti_rollback)
        with self.assertRaises(AttributeError):
            pol.min_control_margin = -1.0  # type: ignore[misc]
        # Cross-domain skew > 5.0s and future skew > 300.0s forbidden per W5-S4-0
        with self.assertRaises(ValueError):
            CriticPolicy(max_cross_domain_clock_skew_s=5.1)
        with self.assertRaises(ValueError):
            CriticPolicy(max_future_skew_s=300.1)
        # P1-4: Production tier & external_anti_rollback=True MUST fail closed in W5-S4-A until real external checkpoint exists!
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            CriticPolicy(trust_tier="isolated_privileged_service", external_anti_rollback=False)
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            CriticPolicy(trust_tier="isolated_privileged_service", external_anti_rollback=True)
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            CriticPolicy(trust_tier="ci_same_host_supervisor", external_anti_rollback=True)

    def test_experiment_metrics_output_closed_contract_rejects_extra_keys_nan_and_dups(self) -> None:
        base = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "M1", "name": "holdout_f1", "unit": "", "value": 0.9}],
            "control_observations": [{"control_id": "C1", "metric_id": "M1", "unit": "", "observed_value": 0.4}],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": False,
            "observed_domains": ["technological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        valid = validate_experiment_metrics_output(base)
        self.assertEqual(valid["metrics"][0]["unit"], "")

        extra = dict(base, extra_field=123)
        with self.assertRaises(ValueError):
            validate_experiment_metrics_output(extra)

        nan_m = copy.deepcopy(base)
        nan_m["metrics"][0]["value"] = float("nan")
        with self.assertRaises(ValueError):
            validate_experiment_metrics_output(nan_m)

        bool_m = copy.deepcopy(base)
        bool_m["metrics"][0]["value"] = True
        with self.assertRaises(ValueError):
            validate_experiment_metrics_output(bool_m)


class TestW5S4AIndependentCriticAndT07Guard(unittest.TestCase):
    """Full W5-S4-A Critic Engine, Scientific Checks, Security & Live OS Sandbox E2E Suite."""

    def _make_critic(
        self,
        keys: dict[str, dict[str, str]],
        s4_tb: W5S4TrustBundle,
        pinned_roots: Any,
        *,
        reviewer_identity: str = "W5-CRITIC-1",
        critic_key_slot: str = "critic",
        policy: CriticPolicy | None = None,
        clock: Any = None,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
    ) -> IndependentCritic:
        return IndependentCritic(
            reviewer_identity=reviewer_identity,
            critic_private_key_seed_hex=keys[critic_key_slot]["priv"],
            trust_bundle=s4_tb,
            pinned_trust_root_pubkeys=pinned_roots,
            policy=policy or CriticPolicy(),
            critic_code_revision=CRITIC_CODE_REV,
            clock=clock or (lambda: FIXED_REVIEW_TS),
            min_bundle_epoch=min_bundle_epoch,
            min_revocation_seq=min_revocation_seq,
        )

    def _run_review(
        self,
        critic: IndependentCritic,
        bundle: dict[str, Any],
        *,
        critic_report_id: str = "CRIT-S4A-1",
        source_actor_provenance: Any = None,
        recording_provenance: Any = None,
        use_none_source_prov: bool = False,
        use_none_recording_prov: bool = False,
    ):
        src_prov = None if use_none_source_prov else (
            bundle["source_actor_provenance"] if source_actor_provenance is None else source_actor_provenance
        )
        rec_prov = None if use_none_recording_prov else (
            bundle["recording_provenance"] if recording_provenance is None else recording_provenance
        )
        return critic.review_execution(
            critic_report_id=critic_report_id,
            research_task=bundle["research_task"],
            hypothesis_set=bundle["hypothesis_set"],
            evidence_bundle=bundle["evidence_bundle"],
            experiment_spec=bundle["experiment_spec"],
            manifest=bundle["manifest"],
            execution_receipt=bundle["execution_receipt"],
            raw_provenance_receipt=bundle["raw_provenance_receipt"],
            telemetry_envelope=bundle["telemetry_envelope"],
            source_actor_provenance=src_prov,
            recording_provenance=rec_prov,
            input_artifacts=bundle["input_artifacts"],
            output_artifacts=bundle["output_artifacts"],
            expected_authorization_digest=bundle["authorization_digest"],
            expected_provenance_issuer_id=bundle["provenance_issuer_id"],
            expected_attestor_id=bundle["attestor_id"],
            expected_executor_id=bundle["executor_id"],
            author_id=bundle["author_id"],
            issued_by=bundle["issued_by"],
        )

    def _verify_result(
        self,
        res: Any,
        bundle: dict[str, Any],
        s4_tb: W5S4TrustBundle,
        pinned_roots: Any,
        critic: IndependentCritic,
        *,
        verifier_clock: Any = None,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        **overrides: Any,
    ):
        w5_val = _load_w5_contract_validator()
        verifier = CriticReviewVerifier(
            trust_bundle=s4_tb,
            pinned_trust_root_pubkeys=pinned_roots,
            clock=verifier_clock or (lambda: FIXED_VERIFY_TS),
            min_bundle_epoch=min_bundle_epoch,
            min_revocation_seq=min_revocation_seq,
        )
        kwargs: dict[str, Any] = {
            "critic_report": res.critic_report,
            "critic_review_envelope": res.critic_review_envelope,
            "research_task": bundle["research_task"],
            "hypothesis_set": bundle["hypothesis_set"],
            "evidence_bundle": bundle["evidence_bundle"],
            "manifest": bundle["manifest"],
            "execution_receipt": bundle["execution_receipt"],
            "raw_provenance_receipt": bundle["raw_provenance_receipt"],
            "telemetry_envelope": bundle["telemetry_envelope"],
            "source_actor_provenance": bundle["source_actor_provenance"],
            "recording_provenance": bundle["recording_provenance"],
            "expected_project_id": bundle["research_task"]["project_id"],
            "expected_research_task_id": bundle["research_task"]["task_id"],
            "expected_hypothesis_id": bundle["experiment_spec"]["hypothesis_id"],
            "expected_experiment_id": bundle["experiment_spec"]["experiment_id"],
            "expected_execution_id": bundle["execution_receipt"]["execution_id"],
            "expected_experiment_spec_digest": w5_val.canonical_contract_digest(bundle["experiment_spec"]),
            "expected_protocol_digest": bundle["experiment_spec"]["protocol"]["protocol_digest"],
            "expected_evidence_bundle_digest": w5_val.canonical_contract_digest(bundle["evidence_bundle"]),
            "expected_execution_receipt_digest": res.verified_s3_dag.execution_receipt_digest,
            "expected_provenance_receipt_sha256": res.verified_s3_dag.provenance_receipt_sha256,
            "expected_telemetry_envelope_digest": res.verified_s3_dag.telemetry_envelope_sha256,
            "expected_input_digest": bundle["execution_receipt"]["input_digest"],
            "expected_output_digest": bundle["execution_receipt"]["output_digest"],
            "expected_finished_at": bundle["execution_receipt"]["finished_at"],
            "expected_critic_policy_digest": critic.policy.digest(),
            "expected_critic_code_revision": critic.critic_code_revision,
            "expected_evaluator_config_digest": critic.evaluator_config_digest,
        }
        kwargs.update(overrides)
        return verifier.verify(**kwargs)

    def test_s4_01_happy_path_approve_for_verification_and_t07_guard(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)

        res = self._run_review(critic, bundle)
        self.assertFalse(res.state_committed)
        self.assertEqual(res.proposed_transition, "T07_EXECUTED_TO_CRITIC_REVIEWED")
        self.assertEqual(res.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")
        self.assertEqual(res.critic_report["protocol_findings"], [])
        self.assertEqual(res.critic_report["confounders"], [])
        self.assertEqual(res.critic_report["overclaim_findings"], [])
        self.assertEqual(tuple(res.critic_review_envelope["checks_executed"]), CANONICAL_CRITIC_CHECKS)
        self.assertTrue(res.critic_review_envelope["negative_control_evaluated"])
        self.assertFalse(res.critic_review_envelope["out_of_distribution_detected"])

        verified = self._verify_result(res, bundle, s4_tb, pinned_roots, critic)
        self.assertEqual(verified.recommendation, "APPROVE_FOR_VERIFICATION")
        self.assertEqual(verified.failed_check_ids, ())
        self.assertEqual(verified.abstained_check_ids, ())
        self.assertEqual(verified.reviewer_identity, "W5-CRITIC-1")

    def test_s4_02_critic_identity_collisions_including_case_aliases_and_sources(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)

        # Collide with executor (case-alias 'w5-critic-1' == 'W5-CRITIC-1')
        b_exec = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, executor_id="w5-critic-1")
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            self._run_review(critic, b_exec)

        # Collide with task creator / author
        b_plan = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, created_by="W5-CRITIC-1")
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            self._run_review(critic, b_plan)

        # Collide with signed source_actor_provenance (case-alias 'w5-critic-1')
        b_src_actor = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, source_actor_id="w5-critic-1")
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            self._run_review(critic, b_src_actor)

        # Collide with signed recording_provenance (recording_actor_id)
        b_rec_actor = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, recording_actor_id="W5-CRITIC-1")
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            self._run_review(critic, b_rec_actor)

        # Collide with evidence_bundle.sources[].source_id
        b_src = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, source_id="W5-CRITIC-1")
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            self._run_review(critic, b_src)

    def test_s4_08_exclusive_trusted_clock_no_caller_override_regression_and_outage(self) -> None:
        sig = inspect.signature(IndependentCritic.review_execution)
        self.assertNotIn("reference_time", sig.parameters)
        self.assertNotIn("reviewed_at", sig.parameters)
        self.assertNotIn("now", sig.parameters)

        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)

        # Clock regression between pre-review and pre-sign MUST abort with PermissionError("clock_regression")
        ticks = iter(["2026-12-25T10:26:05Z", "2026-12-25T10:26:00Z"])
        critic_reg = self._make_critic(keys, s4_tb, pinned_roots, clock=lambda: next(ticks))
        with self.assertRaisesRegex(PermissionError, "clock_regression"):
            self._run_review(critic_reg, bundle)

        # Failing clock MUST abort with RuntimeError("trusted_clock_unavailable")
        def _broken_clock() -> str:
            raise OSError("hardware clock down")

        critic_broken = self._make_critic(keys, s4_tb, pinned_roots, clock=_broken_clock)
        with self.assertRaisesRegex(RuntimeError, "trusted_clock_unavailable"):
            self._run_review(critic_broken, bundle)

        # Causal timestamp violation (reviewed_at < finished_at) -> CRITIC_REVIEW_REFUSED
        critic_early = self._make_critic(
            keys, s4_tb, pinned_roots, clock=lambda: "2026-12-25T10:24:30Z"
        )
        with self.assertRaisesRegex(PermissionError, "causal_timestamp_violation"):
            self._run_review(critic_early, bundle)

    def test_s4_09_prebound_critic_id_and_policy_code_evaluator_pinning(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)

        # Provenance pre-bound to W5-CRITIC-2, but W5-CRITIC-1 attempts to review -> REFUSED!
        b_bound = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, prebound_critic_id="W5-CRITIC-2"
        )
        critic_1 = self._make_critic(keys, s4_tb, pinned_roots, reviewer_identity="W5-CRITIC-1", critic_key_slot="critic")
        with self.assertRaisesRegex(PermissionError, "pre-bound critic_id"):
            self._run_review(critic_1, b_bound)

        # W5-CRITIC-2 succeeds on its pre-bound provenance receipt
        critic_2 = self._make_critic(keys, s4_tb, pinned_roots, reviewer_identity="W5-CRITIC-2", critic_key_slot="critic_alt")
        res = self._run_review(critic_2, b_bound)

        # verify_critic_review rejects mismatched policy_digest, code_revision, evaluator_config_digest, or prebound_critic_id
        with self.assertRaisesRegex(PermissionError, "critic_policy_digest"):
            self._verify_result(res, b_bound, s4_tb, pinned_roots, critic_2, expected_critic_policy_digest="0" * 64)
        with self.assertRaisesRegex(PermissionError, "critic_code_revision"):
            self._verify_result(res, b_bound, s4_tb, pinned_roots, critic_2, expected_critic_code_revision="b" * 40)
        with self.assertRaisesRegex(PermissionError, "evaluator_config_digest"):
            self._verify_result(res, b_bound, s4_tb, pinned_roots, critic_2, expected_evaluator_config_digest="0" * 64)
        with self.assertRaisesRegex(PermissionError, "prebound_critic_mismatch"):
            self._verify_result(res, b_bound, s4_tb, pinned_roots, critic_2, expected_prebound_critic_id="W5-CRITIC-1")

    def test_s4_10_12_13_14_tampering_unsigned_report_and_s3_dag_refusal(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)
        res = self._run_review(critic, bundle)

        # Unsigned standalone CriticReport v1 (envelope=None) MUST fail closed for T07!
        with self.assertRaisesRegex(PermissionError, "missing_signed_critic_envelope"):
            self._verify_result(res, bundle, s4_tb, pinned_roots, critic, critic_review_envelope=None)

        # Single-field mutation on CriticReport v1 -> digest mismatch!
        tampered_rep = copy.deepcopy(res.critic_report)
        tampered_rep["recommendation"] = "REJECT"
        with self.assertRaises(PermissionError):
            self._verify_result(res, bundle, s4_tb, pinned_roots, critic, critic_report=tampered_rep)

        # Single-field mutation on CriticReviewEnvelope v1 -> invalid Ed25519 signature!
        tampered_env = copy.deepcopy(res.critic_review_envelope)
        tampered_env["envelope_id"] = "CRE-TAMPERED-SIG-TEST"
        with self.assertRaisesRegex(PermissionError, "invalid_critic_signature"):
            self._verify_result(res, bundle, s4_tb, pinned_roots, critic, critic_review_envelope=tampered_env)

        # Tampered W5-S3 output artifact bytes -> CRITIC_REVIEW_REFUSED (CRITIC_CHK_01_S3_DAG, NO CriticReport!)
        tampered_bundle = copy.deepcopy(bundle)
        tampered_bundle["output_artifacts"] = {
            "experiment_metrics_output.json": b'{"tampered": true}'
        }
        with self.assertRaisesRegex(PermissionError, "CRITIC_REVIEW_REFUSED: CRITIC_CHK_01_S3_DAG"):
            self._run_review(critic, tampered_bundle)

        # Tampered manifest.experiment_spec_digest -> CRITIC_REVIEW_REFUSED
        bad_manifest_bundle = copy.deepcopy(bundle)
        bad_manifest_bundle["manifest"]["experiment_spec_digest"] = "0" * 64
        with self.assertRaisesRegex(PermissionError, "CRITIC_REVIEW_REFUSED"):
            self._run_review(critic, bad_manifest_bundle)

    def test_s4_16_failed_or_timed_out_sandbox_execution_refused_without_critic_report(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)

        # Timed-out execution -> CRITIC_REVIEW_REFUSED (NEVER scientific REJECT!)
        b_timeout = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            execution_succeeded=False,
            exit_status=-9,
            termination_reason="TIMEOUT",
        )
        with self.assertRaisesRegex(PermissionError, "CRITIC_REVIEW_REFUSED: non_interpretable_execution"):
            self._run_review(critic, b_timeout)

        # Non-zero exit code / crash -> CRITIC_REVIEW_REFUSED
        b_fail = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            execution_succeeded=False,
            exit_status=1,
            termination_reason="CRASH",
        )
        with self.assertRaisesRegex(PermissionError, "CRITIC_REVIEW_REFUSED: non_interpretable_execution"):
            self._run_review(critic, b_fail)

    def test_s4_17_18_directional_gain_all_three_directions_gte_lte_eq_and_conjunctive_and(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        policy = CriticPolicy(min_control_margin=0.05, eq_tolerance=0.02)
        critic = self._make_critic(keys, s4_tb, pinned_roots, policy=policy)

        # 1. gte + conjunctive AND (two gte criteria on holdout_f1: >= 0.80 AND >= 0.88)
        gte_criteria = (
            {"criterion_id": "SC-GTE-1", "metric": "holdout_f1", "threshold": 0.80, "direction": "gte"},
            {"criterion_id": "SC-GTE-2", "metric": "holdout_f1", "threshold": 0.88, "direction": "gte"},
        )
        gte_spec = ({"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},)
        gte_out_pass = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.90}],
            "control_observations": [
                {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.50}
            ],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": False,
            "observed_domains": ["technological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        b_gte_pass = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=gte_out_pass, success_criteria=gte_criteria, metrics_spec=gte_spec
        )
        res_gte_pass = self._run_review(critic, b_gte_pass, critic_report_id="CRIT-DIR-GTE-PASS")
        self.assertEqual(res_gte_pass.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")
        self._verify_result(res_gte_pass, b_gte_pass, s4_tb, pinned_roots, critic)

        # Conjunctive AND fail: passes SC-GTE-1 (0.84 >= 0.80) but fails SC-GTE-2 (0.84 < 0.88) -> REJECT
        gte_out_half = copy.deepcopy(gte_out_pass)
        gte_out_half["metrics"][0]["value"] = 0.84
        b_gte_half = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=gte_out_half, success_criteria=gte_criteria, metrics_spec=gte_spec
        )
        res_gte_half = self._run_review(critic, b_gte_half, critic_report_id="CRIT-DIR-GTE-HALF")
        self.assertEqual(res_gte_half.critic_review_envelope["check_results"]["CRITIC_CHK_07_OVERCLAIM"], "FAIL")
        self.assertEqual(res_gte_half.critic_report["recommendation"], "REJECT")

        # 2. lte direction: PASS when treatment < control - margin, FAIL when negative control beats treatment!
        lte_criteria = (
            {"criterion_id": "SC-LTE", "metric": "brier_score", "threshold": 0.15, "direction": "lte"},
        )
        lte_spec = ({"metric_id": "MET-BRIER", "name": "brier_score", "unit": "score", "primary": True},)
        lte_out_pass = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "MET-BRIER", "name": "brier_score", "unit": "score", "value": 0.10}],
            "control_observations": [
                {"control_id": "CTRL-NEG-1", "metric_id": "MET-BRIER", "unit": "score", "observed_value": 0.30}
            ],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": False,
            "observed_domains": ["technological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        b_lte_pass = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=lte_out_pass, success_criteria=lte_criteria, metrics_spec=lte_spec
        )
        res_lte_pass = self._run_review(critic, b_lte_pass, critic_report_id="CRIT-DIR-LTE-PASS")
        self.assertEqual(res_lte_pass.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")
        self._verify_result(res_lte_pass, b_lte_pass, s4_tb, pinned_roots, critic)

        lte_out_fail = copy.deepcopy(lte_out_pass)
        lte_out_fail["control_observations"][0]["observed_value"] = 0.08
        b_lte_fail = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=lte_out_fail, success_criteria=lte_criteria, metrics_spec=lte_spec
        )
        res_lte_fail = self._run_review(critic, b_lte_fail, critic_report_id="CRIT-DIR-LTE-FAIL")
        self.assertEqual(res_lte_fail.critic_review_envelope["check_results"]["CRITIC_CHK_04_CONTROLS"], "FAIL")
        self.assertEqual(res_lte_fail.critic_report["recommendation"], "CHALLENGE")
        self._verify_result(res_lte_fail, b_lte_fail, s4_tb, pinned_roots, critic)

        # 3. eq direction: PASS when |c - target| - |p - target| > margin AND |p - target| <= eq_tolerance
        eq_criteria = (
            {"criterion_id": "SC-EQ", "metric": "calibration_slope", "threshold": 1.00, "direction": "eq"},
        )
        eq_spec = ({"metric_id": "MET-SLOPE", "name": "calibration_slope", "unit": "slope", "primary": True},)
        eq_out_pass = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "MET-SLOPE", "name": "calibration_slope", "unit": "slope", "value": 1.01}],
            "control_observations": [
                {"control_id": "CTRL-NEG-1", "metric_id": "MET-SLOPE", "unit": "slope", "observed_value": 1.25}
            ],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": False,
            "observed_domains": ["technological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        b_eq_pass = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=eq_out_pass, success_criteria=eq_criteria, metrics_spec=eq_spec
        )
        res_eq_pass = self._run_review(critic, b_eq_pass, critic_report_id="CRIT-DIR-EQ-PASS")
        self.assertEqual(res_eq_pass.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")
        self._verify_result(res_eq_pass, b_eq_pass, s4_tb, pinned_roots, critic)

        # eq negative control closer to 1.00 than treatment -> CHALLENGE (CHK_04)
        eq_out_ctrl_fail = copy.deepcopy(eq_out_pass)
        eq_out_ctrl_fail["control_observations"][0]["observed_value"] = 1.005
        b_eq_ctrl = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=eq_out_ctrl_fail, success_criteria=eq_criteria, metrics_spec=eq_spec
        )
        res_eq_ctrl = self._run_review(critic, b_eq_ctrl, critic_report_id="CRIT-DIR-EQ-CTRL-FAIL")
        self.assertEqual(res_eq_ctrl.critic_review_envelope["check_results"]["CRITIC_CHK_04_CONTROLS"], "FAIL")
        self.assertEqual(res_eq_ctrl.critic_report["recommendation"], "CHALLENGE")

        # eq threshold exceeded (|1.05 - 1.00| = 0.05 > eq_tolerance=0.02) -> REJECT (CHK_07)
        eq_out_thr_fail = copy.deepcopy(eq_out_pass)
        eq_out_thr_fail["metrics"][0]["value"] = 1.05
        b_eq_thr = _build_synthetic_s3_execution_bundle(
            keys=keys, s3_tb=s3_tb, metrics_output_obj=eq_out_thr_fail, success_criteria=eq_criteria, metrics_spec=eq_spec
        )
        res_eq_thr = self._run_review(critic, b_eq_thr, critic_report_id="CRIT-DIR-EQ-THR-FAIL")
        self.assertEqual(res_eq_thr.critic_review_envelope["check_results"]["CRITIC_CHK_07_OVERCLAIM"], "FAIL")
        self.assertEqual(res_eq_thr.critic_report["recommendation"], "REJECT")

    def test_s4_18_vacuous_pass_attempts_missing_negative_control_secondary_criterion_and_unit_mismatch(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)

        # 1. Baseline-only control (ZERO negative_control!) -> FAIL (REJECT, zero vacuous pass!)
        out_base_only = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.95}],
            "control_observations": [
                {"control_id": "CTRL-BASE-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.50}
            ],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": False,
            "observed_domains": ["technological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        b_no_neg = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            controls=(
                {"control_id": "CTRL-BASE-1", "control_kind": "baseline_control", "description": "Baseline only."},
            ),
            metrics_output_obj=out_base_only,
        )
        res_no_neg = self._run_review(critic, b_no_neg, critic_report_id="CRIT-NO-NEG-CTRL")
        self.assertEqual(res_no_neg.critic_review_envelope["check_results"]["CRITIC_CHK_04_CONTROLS"], "FAIL")
        self.assertFalse(res_no_neg.critic_review_envelope["negative_control_evaluated"])
        self.assertEqual(res_no_neg.critic_report["recommendation"], "REJECT")

        # 2. success_criterion targeting secondary (primary=false) metric -> FAIL (REJECT!)
        b_sec = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            success_criteria=(
                {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.80, "direction": "gte"},
                {"criterion_id": "SC-SEC", "metric": "aux_latency", "threshold": 5.0, "direction": "lte"},
            ),
            metrics_spec=(
                {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                {"metric_id": "MET-LAT", "name": "aux_latency", "unit": "ms", "primary": False},
            ),
            metrics_output_obj={
                "contract": "factory.w5.experiment-metrics-output",
                "contract_version": 1,
                "metrics": [
                    {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92},
                    {"metric_id": "MET-LAT", "name": "aux_latency", "unit": "ms", "value": 2.0},
                ],
                "control_observations": [
                    {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45}
                ],
                "holdout_count": 4,
                "split_leakage_detected": False,
                "out_of_distribution": False,
                "observed_domains": ["technological"],
                "causal_claim_type": "interventional",
                "claimed_epistemic_status": "inferred",
            },
        )
        res_sec = self._run_review(critic, b_sec, critic_report_id="CRIT-SEC-CRIT")
        self.assertEqual(res_sec.critic_review_envelope["check_results"]["CRITIC_CHK_04_CONTROLS"], "FAIL")
        self.assertEqual(res_sec.critic_report["recommendation"], "REJECT")

        # 3. Unit mismatch between control observation and metric -> FAIL (REJECT!)
        b_unit = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            metrics_output_obj={
                "contract": "factory.w5.experiment-metrics-output",
                "contract_version": 1,
                "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92}],
                "control_observations": [
                    {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "percent", "observed_value": 45.0}
                ],
                "holdout_count": 4,
                "split_leakage_detected": False,
                "out_of_distribution": False,
                "observed_domains": ["technological"],
                "causal_claim_type": "interventional",
                "claimed_epistemic_status": "inferred",
            },
        )
        res_unit = self._run_review(critic, b_unit, critic_report_id="CRIT-UNIT-MISMATCH")
        self.assertEqual(res_unit.critic_review_envelope["check_results"]["CRITIC_CHK_04_CONTROLS"], "FAIL")
        self.assertEqual(res_unit.critic_report["recommendation"], "REJECT")

    def test_s4_19_20_21_confounders_overclaim_fact_ood_abstain_and_incomplete_check_guard(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)

        # 1. W5-C15: Claiming unverified hypothesis as 'fact' -> REJECT
        b_fact = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            metrics_output_obj={
                "contract": "factory.w5.experiment-metrics-output",
                "contract_version": 1,
                "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92}],
                "control_observations": [
                    {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45}
                ],
                "holdout_count": 4,
                "split_leakage_detected": False,
                "out_of_distribution": False,
                "observed_domains": ["technological"],
                "causal_claim_type": "interventional",
                "claimed_epistemic_status": "fact",
            },
        )
        res_fact = self._run_review(critic, b_fact, critic_report_id="CRIT-FACT-OVERCLAIM")
        self.assertEqual(res_fact.critic_review_envelope["check_results"]["CRITIC_CHK_07_OVERCLAIM"], "FAIL")
        self.assertEqual(res_fact.critic_report["recommendation"], "REJECT")
        self._verify_result(res_fact, b_fact, s4_tb, pinned_roots, critic)

        # 2. Confounders: split_leakage_detected=True -> CHALLENGE
        b_leak = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            metrics_output_obj={
                "contract": "factory.w5.experiment-metrics-output",
                "contract_version": 1,
                "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92}],
                "control_observations": [
                    {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45}
                ],
                "holdout_count": 4,
                "split_leakage_detected": True,
                "out_of_distribution": False,
                "observed_domains": ["technological"],
                "causal_claim_type": "interventional",
                "claimed_epistemic_status": "inferred",
            },
        )
        res_leak = self._run_review(critic, b_leak, critic_report_id="CRIT-LEAKAGE")
        self.assertEqual(res_leak.critic_review_envelope["check_results"]["CRITIC_CHK_05_CONFOUNDERS"], "FAIL")
        self.assertEqual(res_leak.critic_report["recommendation"], "CHALLENGE")
        self._verify_result(res_leak, b_leak, s4_tb, pinned_roots, critic)

        # 3. W5-C20: Out-of-distribution / unsupported domain -> ABSTAIN
        b_ood = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            metrics_output_obj={
                "contract": "factory.w5.experiment-metrics-output",
                "contract_version": 1,
                "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92}],
                "control_observations": [
                    {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45}
                ],
                "holdout_count": 4,
                "split_leakage_detected": False,
                "out_of_distribution": True,
                "observed_domains": ["technological", "biological"],
                "causal_claim_type": "interventional",
                "claimed_epistemic_status": "inferred",
            },
        )
        res_ood = self._run_review(critic, b_ood, critic_report_id="CRIT-OOD-ABSTAIN")
        self.assertEqual(res_ood.critic_review_envelope["check_results"]["CRITIC_CHK_06_OOD_SUPPORT"], "ABSTAIN")
        self.assertTrue(res_ood.critic_review_envelope["out_of_distribution_detected"])
        self.assertEqual(res_ood.critic_report["recommendation"], "ABSTAIN")
        self._verify_result(res_ood, b_ood, s4_tb, pinned_roots, critic)

        # 4. S4-21 (P1-6): Properly signed envelope with only 6/7 checks_executed MUST be rejected by verify_critic_review!
        b_ok = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        res_ok = self._run_review(critic, b_ok, critic_report_id="CRIT-FORGED-6-OF-7")
        forged_env = copy.deepcopy(res_ok.critic_review_envelope)
        forged_env["checks_executed"] = list(CANONICAL_CRITIC_CHECKS[:-1])
        unsigned = {k: v for k, v in forged_env.items() if k != "signature"}
        forged_env["signature"] = _ed25519_sign_payload(
            keys["critic"]["priv"],
            _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, unsigned),
        )
        with self.assertRaisesRegex(PermissionError, "incomplete_or_noncanonical_critic_checks"):
            self._verify_result(res_ok, b_ok, s4_tb, pinned_roots, critic, critic_review_envelope=forged_env)

        # 5. Properly signed envelope claiming APPROVE_FOR_VERIFICATION while negative_control_evaluated=False -> REJECTED!
        forged_nc = copy.deepcopy(res_ok.critic_review_envelope)
        forged_nc["negative_control_evaluated"] = False
        unsigned_nc = {k: v for k, v in forged_nc.items() if k != "signature"}
        forged_nc["signature"] = _ed25519_sign_payload(
            keys["critic"]["priv"],
            _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, unsigned_nc),
        )
        with self.assertRaisesRegex(PermissionError, "negative_control_evaluated"):
            self._verify_result(res_ok, b_ok, s4_tb, pinned_roots, critic, critic_review_envelope=forged_nc)

    def test_live_e2e_w5_s1_s2_s3_os_sandbox_into_independent_critic_and_t07_guard(self) -> None:
        """Full LIVE end-to-end chain: W5-S1 -> S2 -> S3 (real Linux bwrap / Windows AppContainer) -> W5-S4-A Critic."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = tmp / "dataset_src"
            for rel, content in SAMPLE_DATASET_FILES.items():
                p = ds_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)

            keys = _make_key_bundle()
            now_dt = datetime.now(timezone.utc).replace(microsecond=0)
            iso = lambda dt: dt.isoformat().replace("+00:00", "Z")  # noqa: E731
            live_task_ts = iso(now_dt - timedelta(minutes=20))
            live_obs_ts = iso(now_dt - timedelta(minutes=15))
            live_asm_ts = iso(now_dt - timedelta(minutes=12))
            live_tb_iss = iso(now_dt - timedelta(minutes=10))
            live_tb_exp = iso(now_dt + timedelta(hours=2))
            live_rev_obs = iso(now_dt - timedelta(minutes=2))
            live_auth_iss = iso(now_dt - timedelta(minutes=5))
            live_auth_exp = iso(now_dt + timedelta(minutes=30))

            s3_tb = _make_s3_trust_bundle(
                keys,
                issued_at=live_tb_iss,
                expires_at=live_tb_exp,
                revocation_snapshot_observed_at=live_rev_obs,
            )
            s4_tb, pinned_roots = _make_s4_trust_bundle(
                keys,
                s3_tb,
                issued_at=live_tb_iss,
                expires_at=live_tb_exp,
                revocation_snapshot_observed_at=live_rev_obs,
            )

            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Does chronological holdout eval beat shuffled-label negative control in live sandbox?",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-LIVE-F1", "metric": "holdout_f1", "threshold": 0.50, "direction": "gte"},
                    ),
                    budget={"max_wall_seconds": 30.0, "max_experiments": 2, "max_cost_usd": 0.0},
                    created_by="W5-PLANNER-LIVE",
                    seed=101,
                    created_at=live_task_ts,
                )
            )
            task = s1.planned.task
            hset = s1.hypotheses.hypothesis_set
            target_hyp = hset["hypotheses"][0]["hypothesis_id"]

            s2_store = EphemeralW5S2Store(tmp / "s2_live.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-LIVE-S4A-1",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.live.s4a",
                            observed_at=live_obs_ts,
                            content_sha256=_sha(b"live s4a paper"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.live.s4a"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-LIVE-S4A-1",
                            source_id="SRC-LIVE-S4A-1",
                            evidence_role="supports",
                            excerpt="Live sandbox run should pass Critic checks.",
                            locator="sec:3",
                            artifact_sha256=_sha(b"live s4a excerpt"),
                            hypothesis_id=target_hyp,
                        ),
                    ),
                    seed=101,
                    assembled_at=live_asm_ts,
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
                    protocol_id="PROTO-LIVE-S4A",
                    design_type="interventional",
                    steps=("Run chronological_holdout_eval in OS sandbox.",),
                    controls=(
                        {"control_id": "CTRL-NEG-LIVE", "control_kind": "negative_control", "description": "Shuffled labels."},
                    ),
                    metrics=(
                        {"metric_id": "MET-LIVE-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=SAMPLE_DATASET_FP,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 384, "max_cost_usd": 0.0},
                    stop_conditions=("wall_seconds_exceeded",),
                    seed=101,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec

            ds_manifest_obj, _ = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)
            res_policy = PlatformResourcePolicy(
                max_wall_seconds=30.0,
                max_memory_mb=512,
                max_cost_usd=0.0,
                max_cpu_seconds=20.0,
                max_processes=16,
                max_input_bytes=10 * 1024 * 1024,
                max_output_bytes=10 * 1024 * 1024,
            )
            manifest = build_execution_binding_manifest(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                tool_parameters=tool_params,
                dataset_manifest_digest=jcs_sha256(ds_manifest_obj),
                attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA,
                sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA,
                resource_policy_digest=res_policy.digest(),
            )
            auth = sign_execution_authorization(
                authorization_id="AUTH-LIVE-S4A-1",
                nonce="aaaa1111bbbb2222cccc3333dddd4444",
                issued_by="W5-AUTHORIZER-1",
                issued_at=live_auth_iss,
                expires_at=live_auth_exp,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id=keys["authorizer"]["kid"],
                authorizer_private_key_seed_hex=keys["authorizer"]["priv"],
            )
            ledger = ExecutionLedgerStore(tmp / "s3_live_ledger.sqlite3")
            supervisor = ControlledSandboxSupervisor(
                ledger=ledger,
                trust_bundle=s3_tb,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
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
                execution_id="EXEC-LIVE-S4A-1",
                authorization=auth,
                manifest=manifest,
                experiment_spec=spec,
                dataset_source_dir=ds_dir,
                author_id=hset["author_id"],
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertTrue(s3_res.execution_succeeded, s3_res.sandbox_result.stderr)
            self.assertEqual(s3_res.termination_reason, "COMPLETED")
            self.assertIn("metrics.json", s3_res.sandbox_result.output_artifacts)

            # Now feed the REAL OS sandbox outputs directly into IndependentCritic -> verify_critic_review (live UTC clock)!
            # P1-3: Legacy S3 `chronological_holdout_eval` `metrics.json` does NOT report `out_of_distribution`,
            # `observed_domains`, or `split_leakage_detected` -> Critic MUST NEVER fabricate PASS/APPROVE;
            # it MUST honestly emit ABSTAIN on CHK_05 & CHK_06 while passing CHK_01..04 & CHK_07!
            live_src_prov = sign_source_actor_provenance(
                evidence_bundle=bundle,
                entries=[
                    {
                        "source_id": src["source_id"],
                        "content_sha256": src["content_sha256"],
                        "source_actor_id": "W5-LIVE-SRC-ACTOR-1",
                        "actor_role": "source_author",
                    }
                    for src in bundle["sources"]
                ],
                issuer_agent_id="W5-PROV-ISSUER-1",
                issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
                issued_at=live_asm_ts,
            )
            live_rec_prov = sign_execution_recording_provenance(
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                recording_actor_id="W5-LIVE-RECORDER-1",
                recorded_at=s3_res.execution_receipt["finished_at"],
                issuer_agent_id="W5-PROV-ISSUER-1",
                issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            )
            critic = IndependentCritic(
                reviewer_identity="W5-CRITIC-1",
                critic_private_key_seed_hex=keys["critic"]["priv"],
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                policy=CriticPolicy(min_control_margin=0.0),
                critic_code_revision=CRITIC_CODE_REV,
            )
            critic_res = critic.review_execution(
                critic_report_id="CRIT-LIVE-S4A-1",
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                manifest=manifest,
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                telemetry_envelope=s3_res.telemetry_envelope,
                source_actor_provenance=live_src_prov,
                recording_provenance=live_rec_prov,
                input_artifacts=SAMPLE_DATASET_FILES,
                output_artifacts=s3_res.sandbox_result.output_artifacts,
                expected_authorization_digest=jcs_sha256(auth),
                expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_executor_id="W5-EXECUTOR-1",
                author_id=hset["author_id"],
                issued_by="W5-AUTHORIZER-1",
            )
            self.assertFalse(critic_res.state_committed)
            self.assertEqual(critic_res.critic_report["recommendation"], "ABSTAIN")
            chk = critic_res.critic_review_envelope["check_results"]
            self.assertEqual(chk["CRITIC_CHK_01_S3_DAG"], "PASS")
            self.assertEqual(chk["CRITIC_CHK_02_EXECUTION_OUTCOME"], "PASS")
            self.assertEqual(chk["CRITIC_CHK_03_PROTOCOL_METRICS"], "PASS")
            self.assertEqual(chk["CRITIC_CHK_04_CONTROLS"], "PASS")
            self.assertEqual(chk["CRITIC_CHK_05_CONFOUNDERS"], "ABSTAIN")
            self.assertEqual(chk["CRITIC_CHK_06_OOD_SUPPORT"], "ABSTAIN")
            self.assertEqual(chk["CRITIC_CHK_07_OVERCLAIM"], "PASS")

            w5_val = _load_w5_contract_validator()
            verified = verify_critic_review(
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                manifest=manifest,
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                telemetry_envelope=s3_res.telemetry_envelope,
                source_actor_provenance=live_src_prov,
                recording_provenance=live_rec_prov,
                expected_project_id=task["project_id"],
                expected_research_task_id=task["task_id"],
                expected_hypothesis_id=spec["hypothesis_id"],
                expected_experiment_id=spec["experiment_id"],
                expected_execution_id=s3_res.execution_receipt["execution_id"],
                expected_experiment_spec_digest=w5_val.canonical_contract_digest(spec),
                expected_protocol_digest=spec["protocol"]["protocol_digest"],
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(bundle),
                expected_execution_receipt_digest=s3_res.verified_dag.execution_receipt_digest,
                expected_provenance_receipt_sha256=s3_res.verified_dag.provenance_receipt_sha256,
                expected_telemetry_envelope_digest=s3_res.verified_dag.telemetry_envelope_sha256,
                expected_input_digest=s3_res.execution_receipt["input_digest"],
                expected_output_digest=s3_res.execution_receipt["output_digest"],
                expected_finished_at=s3_res.execution_receipt["finished_at"],
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
            )
            self.assertEqual(verified.recommendation, "ABSTAIN")
            self.assertEqual(verified.failed_check_ids, ())
            self.assertEqual(
                verified.abstained_check_ids,
                ("CRITIC_CHK_05_CONFOUNDERS", "CRITIC_CHK_06_OOD_SUPPORT"),
            )

    def test_p1_2_verifier_rejects_caller_reference_time_stale_revocation_and_clock_regression(self) -> None:
        """P1-2: Public T07 APIs MUST NOT accept caller-supplied reference_time and MUST fail closed on stale revocation."""
        # 1. Inspect public signatures: ZERO caller time override parameters!
        for fn in (verify_critic_review, CriticReviewVerifier.verify):
            params = inspect.signature(fn).parameters
            for forbidden in ("reference_time", "now", "checked_at", "current_time"):
                self.assertNotIn(forbidden, params, f"{fn.__qualname__} must not accept {forbidden!r}")

        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic = self._make_critic(keys, s4_tb, pinned_roots)
        res = self._run_review(critic, bundle, critic_report_id="CRIT-P1-2-TIME")

        # 2. Attempting to pass reference_time=... to verify_critic_review or CriticReviewVerifier.verify -> TypeError!
        with self.assertRaises(TypeError):
            verify_critic_review(reference_time=FIXED_VERIFY_TS)  # type: ignore[call-arg]
        verifier = CriticReviewVerifier(
            trust_bundle=s4_tb,
            pinned_trust_root_pubkeys=pinned_roots,
            clock=lambda: FIXED_VERIFY_TS,
        )
        with self.assertRaises(TypeError):
            verifier.verify(reference_time=FIXED_VERIFY_TS)  # type: ignore[call-arg]

        # 3. Stale revocation snapshot relative to internal trusted verifier clock -> TRUST_ANCHOR_STALE_OR_UNAVAILABLE
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_STALE_OR_UNAVAILABLE"):
            self._verify_result(
                res,
                bundle,
                s4_tb,
                pinned_roots,
                critic,
                verifier_clock=lambda: "2026-12-25T13:30:00Z",
            )

        # 4. Verifier internal clock regression -> clock_regression
        reg_ticks = iter(["2026-12-25T10:27:05Z", "2026-12-25T10:27:00Z"])
        v_reg = CriticReviewVerifier(
            trust_bundle=s4_tb,
            pinned_trust_root_pubkeys=pinned_roots,
            clock=lambda: next(reg_ticks),
        )
        w5_val = _load_w5_contract_validator()
        v_kwargs = {
            "critic_report": res.critic_report,
            "critic_review_envelope": res.critic_review_envelope,
            "research_task": bundle["research_task"],
            "hypothesis_set": bundle["hypothesis_set"],
            "evidence_bundle": bundle["evidence_bundle"],
            "manifest": bundle["manifest"],
            "execution_receipt": bundle["execution_receipt"],
            "raw_provenance_receipt": bundle["raw_provenance_receipt"],
            "telemetry_envelope": bundle["telemetry_envelope"],
            "source_actor_provenance": bundle["source_actor_provenance"],
            "recording_provenance": bundle["recording_provenance"],
            "expected_project_id": bundle["research_task"]["project_id"],
            "expected_research_task_id": bundle["research_task"]["task_id"],
            "expected_hypothesis_id": bundle["experiment_spec"]["hypothesis_id"],
            "expected_experiment_id": bundle["experiment_spec"]["experiment_id"],
            "expected_execution_id": bundle["execution_receipt"]["execution_id"],
            "expected_experiment_spec_digest": w5_val.canonical_contract_digest(bundle["experiment_spec"]),
            "expected_protocol_digest": bundle["experiment_spec"]["protocol"]["protocol_digest"],
            "expected_evidence_bundle_digest": w5_val.canonical_contract_digest(bundle["evidence_bundle"]),
            "expected_execution_receipt_digest": res.verified_s3_dag.execution_receipt_digest,
            "expected_provenance_receipt_sha256": res.verified_s3_dag.provenance_receipt_sha256,
            "expected_telemetry_envelope_digest": res.verified_s3_dag.telemetry_envelope_sha256,
            "expected_input_digest": bundle["execution_receipt"]["input_digest"],
            "expected_output_digest": bundle["execution_receipt"]["output_digest"],
            "expected_finished_at": bundle["execution_receipt"]["finished_at"],
            "expected_critic_policy_digest": critic.policy.digest(),
            "expected_critic_code_revision": critic.critic_code_revision,
            "expected_evaluator_config_digest": critic.evaluator_config_digest,
        }
        v_reg.verify(**v_kwargs)
        with self.assertRaisesRegex(PermissionError, "clock_regression"):
            v_reg.verify(**v_kwargs)

        # 5. Live system UTC clock verify_critic_review(): fresh bundle passes; stale bundle fails closed!
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        iso = lambda dt: dt.isoformat().replace("+00:00", "Z")  # noqa: E731
        live_s3_tb = _make_s3_trust_bundle(
            keys,
            issued_at=iso(now_dt - timedelta(minutes=10)),
            expires_at=iso(now_dt + timedelta(hours=2)),
            revocation_snapshot_observed_at=iso(now_dt - timedelta(minutes=1)),
        )
        live_s4_tb, live_roots = _make_s4_trust_bundle(
            keys,
            live_s3_tb,
            issued_at=iso(now_dt - timedelta(minutes=10)),
            expires_at=iso(now_dt + timedelta(hours=2)),
            revocation_snapshot_observed_at=iso(now_dt - timedelta(minutes=1)),
        )
        live_bundle = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=live_s3_tb,
            finished_at=iso(now_dt - timedelta(seconds=30)),
        )
        live_critic = self._make_critic(
            keys, live_s4_tb, live_roots, clock=lambda: iso(now_dt - timedelta(seconds=5))
        )
        live_res = self._run_review(live_critic, live_bundle, critic_report_id="CRIT-LIVE-UTC")
        live_verified = verify_critic_review(
            critic_report=live_res.critic_report,
            critic_review_envelope=live_res.critic_review_envelope,
            trust_bundle=live_s4_tb,
            pinned_trust_root_pubkeys=live_roots,
            research_task=live_bundle["research_task"],
            hypothesis_set=live_bundle["hypothesis_set"],
            evidence_bundle=live_bundle["evidence_bundle"],
            manifest=live_bundle["manifest"],
            execution_receipt=live_bundle["execution_receipt"],
            raw_provenance_receipt=live_bundle["raw_provenance_receipt"],
            telemetry_envelope=live_bundle["telemetry_envelope"],
            source_actor_provenance=live_bundle["source_actor_provenance"],
            recording_provenance=live_bundle["recording_provenance"],
            expected_project_id=live_bundle["research_task"]["project_id"],
            expected_research_task_id=live_bundle["research_task"]["task_id"],
            expected_hypothesis_id=live_bundle["experiment_spec"]["hypothesis_id"],
            expected_experiment_id=live_bundle["experiment_spec"]["experiment_id"],
            expected_execution_id=live_bundle["execution_receipt"]["execution_id"],
            expected_experiment_spec_digest=w5_val.canonical_contract_digest(live_bundle["experiment_spec"]),
            expected_protocol_digest=live_bundle["experiment_spec"]["protocol"]["protocol_digest"],
            expected_evidence_bundle_digest=w5_val.canonical_contract_digest(live_bundle["evidence_bundle"]),
            expected_execution_receipt_digest=live_res.verified_s3_dag.execution_receipt_digest,
            expected_provenance_receipt_sha256=live_res.verified_s3_dag.provenance_receipt_sha256,
            expected_telemetry_envelope_digest=live_res.verified_s3_dag.telemetry_envelope_sha256,
            expected_input_digest=live_bundle["execution_receipt"]["input_digest"],
            expected_output_digest=live_bundle["execution_receipt"]["output_digest"],
            expected_finished_at=live_bundle["execution_receipt"]["finished_at"],
            expected_critic_policy_digest=live_critic.policy.digest(),
            expected_critic_code_revision=live_critic.critic_code_revision,
            expected_evaluator_config_digest=live_critic.evaluator_config_digest,
        )
        self.assertEqual(live_verified.recommendation, "APPROVE_FOR_VERIFICATION")

        # Stale revocation snapshot against live system UTC clock -> rejected fail-closed!
        stale_s4_tb, stale_roots = _make_s4_trust_bundle(
            keys,
            live_s3_tb,
            issued_at=iso(now_dt - timedelta(hours=3)),
            expires_at=iso(now_dt + timedelta(hours=2)),
            max_age_seconds=60.0,
            revocation_snapshot_observed_at=iso(now_dt - timedelta(hours=2)),
        )
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_STALE_OR_UNAVAILABLE"):
            verify_critic_review(
                critic_report=live_res.critic_report,
                critic_review_envelope=live_res.critic_review_envelope,
                trust_bundle=stale_s4_tb,
                pinned_trust_root_pubkeys=stale_roots,
                research_task=live_bundle["research_task"],
                hypothesis_set=live_bundle["hypothesis_set"],
                evidence_bundle=live_bundle["evidence_bundle"],
                manifest=live_bundle["manifest"],
                execution_receipt=live_bundle["execution_receipt"],
                raw_provenance_receipt=live_bundle["raw_provenance_receipt"],
                telemetry_envelope=live_bundle["telemetry_envelope"],
                source_actor_provenance=live_bundle["source_actor_provenance"],
                recording_provenance=live_bundle["recording_provenance"],
                expected_project_id=live_bundle["research_task"]["project_id"],
                expected_research_task_id=live_bundle["research_task"]["task_id"],
                expected_hypothesis_id=live_bundle["experiment_spec"]["hypothesis_id"],
                expected_experiment_id=live_bundle["experiment_spec"]["experiment_id"],
                expected_execution_id=live_bundle["execution_receipt"]["execution_id"],
                expected_experiment_spec_digest=w5_val.canonical_contract_digest(live_bundle["experiment_spec"]),
                expected_protocol_digest=live_bundle["experiment_spec"]["protocol"]["protocol_digest"],
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(live_bundle["evidence_bundle"]),
                expected_execution_receipt_digest=live_res.verified_s3_dag.execution_receipt_digest,
                expected_provenance_receipt_sha256=live_res.verified_s3_dag.provenance_receipt_sha256,
                expected_telemetry_envelope_digest=live_res.verified_s3_dag.telemetry_envelope_sha256,
                expected_input_digest=live_bundle["execution_receipt"]["input_digest"],
                expected_output_digest=live_bundle["execution_receipt"]["output_digest"],
                expected_finished_at=live_bundle["execution_receipt"]["finished_at"],
                expected_critic_policy_digest=live_critic.policy.digest(),
                expected_critic_code_revision=live_critic.critic_code_revision,
                expected_evaluator_config_digest=live_critic.evaluator_config_digest,
            )

    def test_p1_3_p1_4_p2_1_p2_2_legacy_abstain_prod_envelope_block_tb_pinning_and_dag_identity_derivation(self) -> None:
        """Verify P1-3 (legacy metrics.json -> ABSTAIN), P1-4 (prod envelope rejected), P2-1 (TB metadata match), P2-2 (DAG identity derivation)."""
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(
            keys, s3_tb, trust_bundle_version="s4-tb-v2", trust_bundle_epoch=2, revocation_snapshot_seq=4
        )
        critic = self._make_critic(keys, s4_tb, pinned_roots, min_bundle_epoch=2, min_revocation_seq=4)

        # P1-3: Legacy W5-S3 metrics.json lacking OOD/observed_domains/split_leakage MUST emit ABSTAIN (never APPROVE!)
        legacy_metrics = {
            "handler": "scientific_center.chronological_holdout_eval",
            "seed": 42,
            "holdout_count": 4,
            "holdout_f1": 0.92,
            "negative_control_f1": 0.40,
        }
        b_legacy = _build_synthetic_s3_execution_bundle(
            keys=keys,
            s3_tb=s3_tb,
            raw_output_artifacts={"metrics.json": json.dumps(legacy_metrics, sort_keys=True).encode("utf-8")},
        )
        res_legacy = self._run_review(critic, b_legacy, critic_report_id="CRIT-P1-3-LEGACY")
        self.assertEqual(res_legacy.critic_report["recommendation"], "ABSTAIN")
        self.assertEqual(res_legacy.critic_review_envelope["check_results"]["CRITIC_CHK_05_CONFOUNDERS"], "ABSTAIN")
        self.assertEqual(res_legacy.critic_review_envelope["check_results"]["CRITIC_CHK_06_OOD_SUPPORT"], "ABSTAIN")
        self._verify_result(res_legacy, b_legacy, s4_tb, pinned_roots, critic, min_bundle_epoch=2, min_revocation_seq=4)

        # Build a clean APPROVE_FOR_VERIFICATION review for P1-4, P2-1, P2-2 envelope tests
        b_ok = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        res_ok = self._run_review(critic, b_ok, critic_report_id="CRIT-P2-CHECK")

        def _resign(env: dict[str, Any]) -> dict[str, Any]:
            unsigned = {k: v for k, v in env.items() if k != "signature"}
            out = dict(unsigned)
            out["signature"] = _ed25519_sign_payload(
                keys["critic"]["priv"],
                _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, unsigned),
            )
            return out

        # P1-4: Signed envelope claiming isolated_privileged_service or external_anti_rollback=True MUST fail closed!
        for mut in (
            {"trust_tier": "isolated_privileged_service", "external_anti_rollback": True},
            {"trust_tier": "ci_same_host_supervisor", "external_anti_rollback": True},
        ):
            forged = _resign(dict(res_ok.critic_review_envelope, **mut))
            with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
                self._verify_result(
                    res_ok, b_ok, s4_tb, pinned_roots, critic,
                    critic_review_envelope=forged, min_bundle_epoch=2, min_revocation_seq=4,
                )

        # P2-1: Signed envelope whose trust_bundle_version / epoch / revocation_snapshot_seq disagrees with authenticated bundle MUST fail closed!
        for field_name, wrong_val in (
            ("trust_bundle_version", "s4-tb-other"),
            ("trust_bundle_epoch", 1),
            ("revocation_snapshot_seq", 3),
        ):
            forged_tb = _resign(dict(res_ok.critic_review_envelope, **{field_name: wrong_val}))
            with self.assertRaisesRegex(PermissionError, "trust_bundle_metadata_mismatch"):
                self._verify_result(
                    res_ok, b_ok, s4_tb, pinned_roots, critic,
                    critic_review_envelope=forged_tb, min_bundle_epoch=2, min_revocation_seq=4,
                )

        # P2-2: Even with ZERO caller-supplied extra_upstream_participant_ids, T07 verifier derives ALL 8 upstream
        # roles directly from the cryptographically digest-bound S3 DAG + manifest + telemetry_envelope + trust_bundle!
        b_colliding_exec = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, executor_id="w5-critic-1")
        w5_val = _load_w5_contract_validator()
        forged_colliding_env = _resign(
            dict(
                res_ok.critic_review_envelope,
                research_task_digest=w5_val.canonical_contract_digest(b_colliding_exec["research_task"]),
                hypothesis_set_digest=w5_val.canonical_contract_digest(b_colliding_exec["hypothesis_set"]),
                execution_request_digest=b_colliding_exec["manifest"]["execution_request_digest"],
                execution_receipt_digest=w5_val.canonical_contract_digest(b_colliding_exec["execution_receipt"]),
                provenance_receipt_sha256=hashlib.sha256(
                    b_colliding_exec["raw_provenance_receipt"].encode("utf-8")
                ).hexdigest(),
                telemetry_envelope_digest=jcs_sha256(b_colliding_exec["telemetry_envelope"]),
                evidence_bundle_digest=w5_val.canonical_contract_digest(b_colliding_exec["evidence_bundle"]),
            )
        )
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            CriticReviewVerifier(
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                clock=lambda: FIXED_VERIFY_TS,
                min_bundle_epoch=2,
                min_revocation_seq=4,
            ).verify(
                critic_report=res_ok.critic_report,
                critic_review_envelope=forged_colliding_env,
                research_task=b_colliding_exec["research_task"],
                hypothesis_set=b_colliding_exec["hypothesis_set"],
                evidence_bundle=b_colliding_exec["evidence_bundle"],
                manifest=b_colliding_exec["manifest"],
                execution_receipt=b_colliding_exec["execution_receipt"],
                raw_provenance_receipt=b_colliding_exec["raw_provenance_receipt"],
                telemetry_envelope=b_colliding_exec["telemetry_envelope"],
                source_actor_provenance=b_colliding_exec["source_actor_provenance"],
                recording_provenance=b_colliding_exec["recording_provenance"],
                expected_project_id=b_colliding_exec["research_task"]["project_id"],
                expected_research_task_id=b_colliding_exec["research_task"]["task_id"],
                expected_hypothesis_id=b_colliding_exec["experiment_spec"]["hypothesis_id"],
                expected_experiment_id=b_colliding_exec["experiment_spec"]["experiment_id"],
                expected_execution_id=b_colliding_exec["execution_receipt"]["execution_id"],
                expected_experiment_spec_digest=w5_val.canonical_contract_digest(b_colliding_exec["experiment_spec"]),
                expected_protocol_digest=b_colliding_exec["experiment_spec"]["protocol"]["protocol_digest"],
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(b_colliding_exec["evidence_bundle"]),
                expected_execution_receipt_digest=w5_val.canonical_contract_digest(b_colliding_exec["execution_receipt"]),
                expected_provenance_receipt_sha256=hashlib.sha256(
                    b_colliding_exec["raw_provenance_receipt"].encode("utf-8")
                ).hexdigest(),
                expected_telemetry_envelope_digest=jcs_sha256(b_colliding_exec["telemetry_envelope"]),
                expected_input_digest=b_colliding_exec["execution_receipt"]["input_digest"],
                expected_output_digest=b_colliding_exec["execution_receipt"]["output_digest"],
                expected_finished_at=b_colliding_exec["execution_receipt"]["finished_at"],
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
                extra_upstream_participant_ids=(),
            )

        # P2-2a: Mutating ONLY research_task.created_by (preserving task_id, project_id & schema!) -> digest mismatch!
        spoofed_task = copy.deepcopy(b_ok["research_task"])
        spoofed_task["created_by"] = "W5-SPOOFED-PLANNER"
        with self.assertRaisesRegex(PermissionError, "research_task digest != manifest.research_task_digest"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                research_task=spoofed_task, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2b: Mutating ONLY hypothesis_set.author_id (preserving IDs & schema!) -> digest mismatch!
        spoofed_hset = copy.deepcopy(b_ok["hypothesis_set"])
        spoofed_hset["author_id"] = "W5-SPOOFED-AUTHOR"
        with self.assertRaisesRegex(PermissionError, "hypothesis_set digest != manifest.hypothesis_set_digest"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                hypothesis_set=spoofed_hset, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2c: Mutating manifest to match spoofed_task -> caught by telemetry_envelope.execution_request_digest!
        spoofed_manifest = copy.deepcopy(b_ok["manifest"])
        spoofed_manifest["research_task_digest"] = w5_val.canonical_contract_digest(spoofed_task)
        m_unsigned = {k: v for k, v in spoofed_manifest.items() if k != "execution_request_digest"}
        spoofed_manifest["execution_request_digest"] = jcs_sha256(m_unsigned)
        with self.assertRaisesRegex(
            PermissionError, "manifest execution_request_digest != telemetry_envelope.execution_request_digest"
        ):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                research_task=spoofed_task, manifest=spoofed_manifest, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2d: Swapping execution_receipt -> rejected!
        spoofed_rcpt = copy.deepcopy(b_ok["execution_receipt"])
        spoofed_rcpt["executor_id"] = "W5-SPOOFED-EXEC"
        with self.assertRaisesRegex(PermissionError, "upstream_dag_mismatch"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                execution_receipt=spoofed_rcpt, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2e: Verify ZERO raw caller-supplied recording_actor_id / source_actor_ids parameters exist on public APIs!
        for fn in (IndependentCritic.review_execution, CriticReviewVerifier.verify, verify_critic_review):
            params = inspect.signature(fn).parameters
            for forbidden in (
                "recording_actor_id",
                "source_actor_ids",
                "expected_recording_actor_id",
                "expected_source_actor_ids",
            ):
                self.assertNotIn(forbidden, params, f"{fn.__qualname__} must not accept raw caller {forbidden!r}")

        # P2-2f: Missing (None) authenticated provenance records MUST fail closed in both Critic and Verifier!
        with self.assertRaisesRegex(PermissionError, "missing_source_actor_provenance"):
            self._run_review(critic, b_ok, critic_report_id="CRIT-NO-SRC-PROV", use_none_source_prov=True)
        with self.assertRaisesRegex(PermissionError, "missing_recording_provenance"):
            self._run_review(critic, b_ok, critic_report_id="CRIT-NO-REC-PROV", use_none_recording_prov=True)
        with self.assertRaisesRegex(PermissionError, "missing_source_actor_provenance"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                source_actor_provenance=None, min_bundle_epoch=2, min_revocation_seq=4,
            )
        with self.assertRaisesRegex(PermissionError, "missing_recording_provenance"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                recording_provenance=None, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2g: Anti-collusion test (GPT): even if Critic+caller collude to re-sign CriticReviewEnvelope with a
        # spoofed recording_actor_id or source_actor_ids, the unchanged trusted provenance records catch it!
        forged_rec_spoof = _resign(dict(res_ok.critic_review_envelope, recording_actor_id="W5-FAKE-RECORDER"))
        with self.assertRaisesRegex(PermissionError, "critic_binding_mismatch: recording_actor_id"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                critic_review_envelope=forged_rec_spoof, min_bundle_epoch=2, min_revocation_seq=4,
            )
        forged_src_spoof = _resign(dict(res_ok.critic_review_envelope, source_actor_ids=["W5-FAKE-SRC-ACTOR"]))
        with self.assertRaisesRegex(PermissionError, "critic_binding_mismatch: source_actor_ids"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                critic_review_envelope=forged_src_spoof, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2h: Forging provenance records with Critic's key (instead of pinned provenance_issuer) MUST fail closed!
        bad_sig_src = copy.deepcopy(b_ok["source_actor_provenance"])
        bad_sig_src["entries"][0]["source_actor_id"] = "W5-FORGED-ACTOR"
        bad_sig_src["signature"] = _ed25519_sign_payload(
            keys["critic"]["priv"],
            _domain_signing_bytes(
                DOMAIN_SOURCE_ACTOR_PROVENANCE_V1, {k: v for k, v in bad_sig_src.items() if k != "signature"}
            ),
        )
        with self.assertRaisesRegex(PermissionError, "invalid_source_actor_provenance_signature"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                source_actor_provenance=bad_sig_src, min_bundle_epoch=2, min_revocation_seq=4,
            )
        bad_sig_rec = copy.deepcopy(b_ok["recording_provenance"])
        bad_sig_rec["recording_actor_id"] = "W5-FORGED-RECORDER"
        bad_sig_rec["signature"] = _ed25519_sign_payload(
            keys["critic"]["priv"],
            _domain_signing_bytes(
                DOMAIN_EXECUTION_RECORDING_PROVENANCE_V1, {k: v for k, v in bad_sig_rec.items() if k != "signature"}
            ),
        )
        with self.assertRaisesRegex(PermissionError, "invalid_recording_provenance_signature"):
            self._verify_result(
                res_ok, b_ok, s4_tb, pinned_roots, critic,
                recording_provenance=bad_sig_rec, min_bundle_epoch=2, min_revocation_seq=4,
            )

        # P2-2i: Incomplete, duplicate, dangling, or content_sha256-mismatched SourceActorProvenance entries -> fail closed!
        def _issuer_sign_raw_src_prov(unsigned_doc: dict[str, Any]) -> dict[str, Any]:
            signed = dict(unsigned_doc)
            signed["signature"] = _ed25519_sign_payload(
                keys["provenance_issuer"]["priv"],
                _domain_signing_bytes(DOMAIN_SOURCE_ACTOR_PROVENANCE_V1, unsigned_doc),
            )
            return signed

        base_unsigned_src = {k: v for k, v in b_ok["source_actor_provenance"].items() if k != "signature"}
        # 1. Empty / incomplete entries
        inc_prov = _issuer_sign_raw_src_prov(dict(base_unsigned_src, entries=[]))
        with self.assertRaisesRegex(PermissionError, "incomplete_source_actor_provenance"):
            verify_source_actor_provenance(
                source_actor_provenance=inc_prov,
                evidence_bundle=b_ok["evidence_bundle"],
                trust_bundle=s4_tb,
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(b_ok["evidence_bundle"]),
            )
        # 2. Duplicate source_id entries
        e0 = dict(base_unsigned_src["entries"][0])
        dup_prov = _issuer_sign_raw_src_prov(dict(base_unsigned_src, entries=[e0, dict(e0, source_actor_id="W5-OTHER")]))
        with self.assertRaisesRegex(PermissionError, "duplicate_source_actor_entry"):
            verify_source_actor_provenance(
                source_actor_provenance=dup_prov,
                evidence_bundle=b_ok["evidence_bundle"],
                trust_bundle=s4_tb,
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(b_ok["evidence_bundle"]),
            )
        # 3. Dangling unknown source_id entry
        extra_prov = _issuer_sign_raw_src_prov(
            dict(base_unsigned_src, entries=[e0, dict(e0, source_id="SRC-UNKNOWN-999")])
        )
        with self.assertRaisesRegex(PermissionError, "unexpected_source_actor_entry"):
            verify_source_actor_provenance(
                source_actor_provenance=extra_prov,
                evidence_bundle=b_ok["evidence_bundle"],
                trust_bundle=s4_tb,
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(b_ok["evidence_bundle"]),
            )
        # 4. Content SHA-256 mismatch against EvidenceBundle
        bad_sha_prov = _issuer_sign_raw_src_prov(
            dict(base_unsigned_src, entries=[dict(e0, content_sha256="f" * 64)])
        )
        with self.assertRaisesRegex(PermissionError, "source_content_sha256_mismatch"):
            verify_source_actor_provenance(
                source_actor_provenance=bad_sha_prov,
                evidence_bundle=b_ok["evidence_bundle"],
                trust_bundle=s4_tb,
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(b_ok["evidence_bundle"]),
            )

        # P2-2j: ExecutionRecordingProvenance with colliding recording_actor_id OR causal timestamp violation -> fail closed!
        b_coll_rec = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, recording_actor_id="w5-critic-1")
        with self.assertRaisesRegex(PermissionError, "critic_identity_collision"):
            self._run_review(critic, b_coll_rec, critic_report_id="CRIT-REC-COLL")

        early_rec_prov = sign_execution_recording_provenance(
            execution_receipt=b_ok["execution_receipt"],
            raw_provenance_receipt=b_ok["raw_provenance_receipt"],
            recording_actor_id="W5-RECORDER-1",
            recorded_at="2026-12-25T10:20:00Z",
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        with self.assertRaisesRegex(PermissionError, "recording_provenance_causal_violation"):
            verify_execution_recording_provenance(
                recording_provenance=early_rec_prov,
                execution_receipt=b_ok["execution_receipt"],
                trust_bundle=s4_tb,
                expected_execution_receipt_digest=w5_val.canonical_contract_digest(b_ok["execution_receipt"]),
                expected_provenance_receipt_sha256=hashlib.sha256(
                    b_ok["raw_provenance_receipt"].encode("utf-8")
                ).hexdigest(),
            )

        # P2-2k: Properly signed ExecutionRecordingProvenance with future recorded_at (years in the future) MUST be
        # rejected by BOTH IndependentCritic AND CriticReviewVerifier!
        future_rec_prov = sign_execution_recording_provenance(
            execution_receipt=b_ok["execution_receipt"],
            raw_provenance_receipt=b_ok["raw_provenance_receipt"],
            recording_actor_id="W5-RECORDER-1",
            recorded_at="2030-01-01T00:00:00Z",
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        with self.assertRaisesRegex(PermissionError, "recording_provenance_future_timestamp"):
            self._run_review(critic, b_ok, critic_report_id="CRIT-FUTURE-REC", recording_provenance=future_rec_prov)
        forged_future_rec_env = _resign(
            dict(res_ok.critic_review_envelope, recording_provenance_digest=jcs_sha256(future_rec_prov))
        )
        with self.assertRaisesRegex(PermissionError, "recording_provenance_future_timestamp"):
            self._verify_result(
                res_ok,
                b_ok,
                s4_tb,
                pinned_roots,
                critic,
                critic_review_envelope=forged_future_rec_env,
                recording_provenance=future_rec_prov,
                min_bundle_epoch=2,
                min_revocation_seq=4,
            )

        # P2-2l: Properly signed ExecutionRecordingProvenance with recorded_at AFTER critic.reviewed_at (within future skew
        # of verifier clock, but violating execution.finished_at <= recording.recorded_at <= critic.reviewed_at) -> rejected!
        post_review_rec_prov = sign_execution_recording_provenance(
            execution_receipt=b_ok["execution_receipt"],
            raw_provenance_receipt=b_ok["raw_provenance_receipt"],
            recording_actor_id="W5-RECORDER-1",
            recorded_at="2026-12-25T10:26:30Z",
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        with self.assertRaisesRegex(PermissionError, "recording_provenance_causal_violation"):
            self._run_review(critic, b_ok, critic_report_id="CRIT-POST-REV-REC", recording_provenance=post_review_rec_prov)
        forged_post_rev_env = _resign(
            dict(res_ok.critic_review_envelope, recording_provenance_digest=jcs_sha256(post_review_rec_prov))
        )
        with self.assertRaisesRegex(PermissionError, "recording_provenance_causal_violation"):
            self._verify_result(
                res_ok,
                b_ok,
                s4_tb,
                pinned_roots,
                critic,
                critic_review_envelope=forged_post_rev_env,
                recording_provenance=post_review_rec_prov,
                min_bundle_epoch=2,
                min_revocation_seq=4,
            )

        # P2-2m: Properly signed SourceActorProvenance with issued_at far in the future -> rejected by BOTH Critic & Verifier!
        future_src_prov = sign_source_actor_provenance(
            evidence_bundle=b_ok["evidence_bundle"],
            entries=[
                {
                    "source_id": src["source_id"],
                    "content_sha256": src["content_sha256"],
                    "source_actor_id": "W5-SRC-ACTOR-1",
                    "actor_role": "source_author",
                }
                for src in b_ok["evidence_bundle"]["sources"]
            ],
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            issued_at="2030-01-01T00:00:00Z",
        )
        with self.assertRaisesRegex(PermissionError, "source_actor_provenance_future_timestamp"):
            self._run_review(critic, b_ok, critic_report_id="CRIT-FUTURE-SRC", source_actor_provenance=future_src_prov)
        forged_future_src_env = _resign(
            dict(res_ok.critic_review_envelope, source_actor_provenance_digest=jcs_sha256(future_src_prov))
        )
        with self.assertRaisesRegex(PermissionError, "source_actor_provenance_future_timestamp"):
            self._verify_result(
                res_ok,
                b_ok,
                s4_tb,
                pinned_roots,
                critic,
                critic_review_envelope=forged_future_src_env,
                source_actor_provenance=future_src_prov,
                min_bundle_epoch=2,
                min_revocation_seq=4,
            )

        # Problem A: Direct calls to public verify_source_actor_provenance() and verify_execution_recording_provenance()
        # MUST ALWAYS enforce trusted UTC clock future-timestamp bounds (zero optional trusted_clock_dt=None bypass!)
        for pub_fn in (verify_source_actor_provenance, verify_execution_recording_provenance):
            params = inspect.signature(pub_fn).parameters
            for forbidden in ("trusted_clock_dt", "reference_time", "max_future_skew_s", "max_cross_domain_clock_skew_s"):
                self.assertNotIn(forbidden, params, f"{pub_fn.__qualname__} must not accept bypass param {forbidden!r}")
        with self.assertRaisesRegex(PermissionError, "source_actor_provenance_future_timestamp"):
            verify_source_actor_provenance(
                source_actor_provenance=future_src_prov,
                evidence_bundle=b_ok["evidence_bundle"],
                trust_bundle=s4_tb,
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(b_ok["evidence_bundle"]),
            )
        with self.assertRaisesRegex(PermissionError, "recording_provenance_future_timestamp"):
            verify_execution_recording_provenance(
                recording_provenance=future_rec_prov,
                execution_receipt=b_ok["execution_receipt"],
                trust_bundle=s4_tb,
                expected_execution_receipt_digest=w5_val.canonical_contract_digest(b_ok["execution_receipt"]),
                expected_provenance_receipt_sha256=hashlib.sha256(
                    b_ok["raw_provenance_receipt"].encode("utf-8")
                ).hexdigest(),
            )
        with self.assertRaises(TypeError):
            verify_source_actor_provenance(trusted_clock_dt=None)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            verify_execution_recording_provenance(trusted_clock_dt=None)  # type: ignore[call-arg]

        # Problem B: CriticReviewVerifier.verify() and verify_critic_review() MUST NOT accept per-call max_future_skew_s
        # or max_cross_domain_clock_skew_s, and CriticReviewVerifier.__init__ MUST reject unbounded skew (>300s / >5s)!
        for fn in (CriticReviewVerifier.verify, verify_critic_review):
            params = inspect.signature(fn).parameters
            for forbidden in ("max_future_skew_s", "max_cross_domain_clock_skew_s"):
                self.assertNotIn(forbidden, params, f"{fn.__qualname__} must not accept caller skew param {forbidden!r}")
        with self.assertRaises(TypeError):
            verify_critic_review(max_future_skew_s=1e9)  # type: ignore[call-arg]
        with self.assertRaises(ValueError):
            CriticReviewVerifier(
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                max_future_skew_s=301.0,
            )
        with self.assertRaises(ValueError):
            CriticReviewVerifier(
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                max_cross_domain_clock_skew_s=5.1,
            )


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    del tests, pattern
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestW5S4ATrustPolicyAndCanonicalIdentity))
    if HAS_JSONSCHEMA:
        suite.addTests(loader.loadTestsFromTestCase(TestW5S4AIndependentCriticAndT07Guard))
    return suite


if __name__ == "__main__":
    unittest.main()
