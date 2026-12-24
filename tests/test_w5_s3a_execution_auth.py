"""Acceptance & adversarial security test suite for W5-S3-A (Auth, Binding, Ledger, Acyclic Receipt DAG).

Directly verifies every W5-S3-A requirement and negative scenario from
docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md:
- Strict JSON parser (rejects duplicate keys at root/nested levels, NaN, Infinity) &
  true RFC 8785 JCS canonicalization (Appendix B vectors: UTF-16 code-unit sorting including
  surrogate-pair emoji `"😀"` before `"\ufb33"`, ES2015 IEEE 754 shortest round-trip numbers
  including `-0.0`, `1.0`, `1e20`, `1e21`, `1e-6`, `1e-7`, `333333333.33333329`, `5e-324`,
  control-char escaping, lone surrogate rejection, unsafe >2^53-1 integer rejection).
- Deeply immutable `TrustBundle` (external pinned keys, `MappingProxyType`, `__slots__`,
  input mutation immunity, freshness, expired/stale/future-skewed bundle & revocation checks).
- Authorization & Anti-Replay (`S3-01`..`S3-10`, `S3-12` restart persistence):
  valid Ed25519 grant, single-field mutation, unpinned key, revoked key ID & pubkey,
  revoked `authorization_id` (valid key), expired grant, future `issued_at`, TTL exceeded,
  three-role collisions (`issued_by`, `executor_id`, `attestor_id`), mismatched audience /
  executor / attestor / attestor_policy_digest / authorization_policy_digest,
  duplicate `authorization_id` and duplicate `nonce` replay across DB reopen.
- Immutable Binding (`S3-14`..`S3-21`):
  `experiment_spec_digest`, independently recomputed `protocol_digest`, `tool_registry_digest`,
  `tool_version` / `tool_code_revision`, `tool_parameters`, `dataset_fingerprint` /
  `dataset_manifest_digest`, four-tier exact `Decimal` resource ceilings (`Spec`, `Tool`,
  `Auth`, `Platform`), and post-auth policy digest mismatches.
- Persistent `ExecutionLedgerStore` (`S3-10`, `S3-12`, `S3-28`, `S3-32`):
  refuses `:memory:` and SQLite `file:` / `mode=memory` URIs, refuses authoritative UPKB
  (`0001-0006`) / WorldKnowledgeStore / foreign DBs via read-only `?mode=ro` preflight
  without touching bytes, enforces monotonic grant states (`RESERVED -> STARTED -> CONSUMED|BURNED`),
  owner-token enforcement, single-active `experiment_id` lock, and incompatible schema detection.
- Acyclic 3-Step Receipt DAG (`S3-29`, `S3-30`, `S3-31`, `S3-32`):
  `ExecutionReceipt v1 -> factory.evidence-provenance-receipt v2 (UTF-8 bytes) ->
  ExecutionTelemetryEnvelope v2` verified against independent expected anchors, tampered
  provenance / telemetry / signatures / cross-DAG fields / output artifacts, false-success
  rejection on non-zero exit or non-COMPLETED termination, and zero edits to `evidence_mode="v1"`.
- Strict W5-S3-A static AST scope guard: ZERO `subprocess`, shell, or arbitrary code execution.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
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
)

from scientific_center import (  # noqa: E402
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    EffectiveResourceLimits,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExecutionLedgerStore,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    OriginIdentity,
    PipelineConfig,
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    ToolAllowlistEntry,
    ToolAllowlistRegistry,
    ToolLimits,
    TrustBundle,
    VerifiedArtifactBundle,
    WorldKnowledgeStore,
    build_evidence_provenance_receipt,
    build_execution_binding_manifest,
    build_verified_artifact_bundle,
    compute_canonical_dataset_manifest,
    compute_four_tier_effective_limits,
    generate_ed25519_keypair,
    jcs_canonical_utf8,
    jcs_canonicalize,
    jcs_sha256,
    parse_strict_json,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    sign_execution_telemetry_envelope,
    verify_execution_authorization,
    verify_execution_binding_manifest,
    verify_execution_receipt_dag,
)

FIXED_TASK_TS = "2026-12-24T10:00:00Z"
FIXED_OBS_TS = "2026-12-24T10:05:00Z"
FIXED_ASSEMBLED_TS = "2026-12-24T10:10:00Z"
FIXED_BUNDLE_ISSUED = "2026-12-24T10:15:00Z"
FIXED_BUNDLE_EXPIRES = "2026-12-24T12:15:00Z"
FIXED_REV_OBS = "2026-12-24T10:19:00Z"
FIXED_AUTH_ISSUED = "2026-12-24T10:20:00Z"
FIXED_AUTH_EXPIRES = "2026-12-24T10:50:00Z"
FIXED_NOW = "2026-12-24T10:25:00Z"
FIXED_STARTED = "2026-12-24T10:25:05Z"
FIXED_FINISHED = "2026-12-24T10:25:45Z"
FIXED_PROV_ISSUED = "2026-12-24T10:25:46Z"

DATASET_INPUT_ARTIFACTS = {
    "dataset/train.csv": b"ts,x,y\n1,0.1,0\n2,0.9,1\n",
    "dataset/holdout.csv": b"ts,x,y\n3,0.2,0\n4,0.8,1\n",
}
_, DATASET_FP = compute_canonical_dataset_manifest(DATASET_INPUT_ARTIFACTS)
SANDBOX_POL_SHA = hashlib.sha256(b"w5-s3a-sandbox-policy-v1").hexdigest()
ATTESTOR_POL_SHA = hashlib.sha256(b"w5-s3a-attestor-policy-v1").hexdigest()
AUTH_POL_SHA = hashlib.sha256(b"w5-s3a-auth-policy-v1").hexdigest()
VALID_REV_40 = "1643739730a8ada0229970af8d3bb1964668dcb1"
NONCE_1 = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
NONCE_2 = "09f8e7d6c5b4a39281706f5e4d3c2b1a"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_authoritative_migrator():
    migrate_path = ROOT / "UPKB" / "SQL" / "migrate.py"
    spec = importlib.util.spec_from_file_location("upkb_sql_migrate_s3a", migrate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load authoritative migrator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


def _build_w5_s2_context(tmpdir: str, project_id: str = "UNIVERSAL_AI_FACTORY"):
    """Build genuine W5-S1 + W5-S2-A + W5-S2-B artifacts + keys + TrustBundle + BindingManifest."""
    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question="Does chronological holdout preserve E0 generalization without leakage?",
            project_id=project_id,
            allowed_projects=frozenset({project_id}),
            domains=("technological",),
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=(
                {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
            ),
            budget={"max_wall_seconds": 180.0, "max_experiments": 3, "max_cost_usd": 0.0},
            created_by="W5-PLANNER-S3A",
            seed=42,
            created_at=FIXED_TASK_TS,
        )
    )
    task = s1.planned.task
    hset = s1.hypotheses.hypothesis_set
    target_hyp = hset["hypotheses"][0]["hypothesis_id"]

    ev_store = EphemeralW5S2Store(Path(tmpdir) / "s2_ephemeral.sqlite3")
    ev_req = EvidenceRouteRequest(
        research_task=task,
        hypothesis_set=hset,
        target_hypothesis_id=target_hyp,
        sources=(
            SourceCandidate(
                source_id="SRC-S3A-1",
                project_id=project_id,
                source_type="paper",
                canonical_uri="https://doi.org/10.1234/factory.2026.s3a",
                observed_at=FIXED_OBS_TS,
                content_sha256=_sha(b"s3a paper content"),
                license_id="CC-BY-4.0",
                origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s3a"),
            ),
        ),
        evidence_items=(
            EvidenceItemCandidate(
                evidence_id="EV-S3A-1",
                source_id="SRC-S3A-1",
                evidence_role="supports",
                excerpt="Chronological split removes temporal leakage.",
                locator="section:2.1",
                artifact_sha256=_sha(b"s3a excerpt"),
                hypothesis_id=target_hyp,
            ),
        ),
        seed=42,
        assembled_at=FIXED_ASSEMBLED_TS,
    )
    bundle = EvidenceRouter(store=ev_store).route_evidence(ev_req).bundle

    tool_params = {"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"}
    sched_req = ExperimentScheduleRequest(
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        target_hypothesis_id=target_hyp,
        protocol_id="PROTO-S3A-01",
        design_type="interventional",
        steps=(
            "Partition dataset chronologically into train and holdout subsets.",
            "Evaluate model and baseline on identical holdout records.",
            "Run shuffled-label negative control and compare metrics.",
        ),
        controls=(
            {
                "control_id": "CTRL-NEG-1",
                "control_kind": "negative_control",
                "description": "Shuffled-label negative control.",
            },
            {
                "control_id": "CTRL-BASE-1",
                "control_kind": "baseline_control",
                "description": "Unmodified uniform baseline.",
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
            "Stop if negative control exceeds zero false discovery.",
        ),
        seed=2026,
        allowlisted_tool_id="scientific_center.chronological_holdout_eval",
        tool_parameters=tool_params,
    )
    spec = ExperimentScheduler(
        tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
        store=ev_store,
    ).schedule_experiment(sched_req).spec

    platform_policy = PlatformResourcePolicy(
        max_wall_seconds=300.0,
        max_memory_mb=512,
        max_cost_usd=0.0,
        max_cpu_seconds=300.0,
        allowed_sandbox_modes=("readonly_fixture", "isolated_tempdir"),
    )

    auth_priv, auth_pub = generate_ed25519_keypair()
    att_priv, att_pub = generate_ed25519_keypair()
    prov_priv, prov_pub = generate_ed25519_keypair()

    trust_bundle = TrustBundle(
        trust_bundle_version="tb-2026-12-24-v1",
        issued_at=FIXED_BUNDLE_ISSUED,
        expires_at=FIXED_BUNDLE_EXPIRES,
        max_age_seconds=900.0,
        pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": auth_pub}},
        pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": att_pub}},
        pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": prov_pub},
        revocation_snapshot_version="rev-2026-12-24-001",
        revocation_snapshot_observed_at=FIXED_REV_OBS,
    )

    manifest = build_execution_binding_manifest(
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        experiment_spec=spec,
        tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
        tool_parameters=tool_params,
        dataset_manifest_digest=DATASET_FP,
        attestor_id="W5-ATTESTOR-1",
        attestor_policy_digest=ATTESTOR_POL_SHA,
        sandbox_mode="isolated_tempdir",
        sandbox_policy_digest=SANDBOX_POL_SHA,
        resource_policy_digest=platform_policy.digest(),
    )

    auth = sign_execution_authorization(
        authorization_id="AUTH-S3A-0001",
        nonce=NONCE_1,
        issued_by="W5-AUTHORIZER-1",
        issued_at=FIXED_AUTH_ISSUED,
        expires_at=FIXED_AUTH_EXPIRES,
        audience="factory.w5.sandbox.ci",
        executor_id="W5-EXECUTOR-1",
        manifest=manifest,
        max_wall_seconds=150.0,
        max_memory_mb=384,
        max_cost_usd=0.0,
        authorization_policy_digest=AUTH_POL_SHA,
        key_id="auth-k1",
        authorizer_private_key_seed_hex=auth_priv,
    )

    return {
        "task": task,
        "hset": hset,
        "bundle": bundle,
        "spec": spec,
        "tool_params": tool_params,
        "platform_policy": platform_policy,
        "auth_priv": auth_priv,
        "auth_pub": auth_pub,
        "att_priv": att_priv,
        "att_pub": att_pub,
        "prov_priv": prov_priv,
        "prov_pub": prov_pub,
        "trust_bundle": trust_bundle,
        "manifest": manifest,
        "auth": auth,
    }


def _build_valid_receipt_dag(ctx: dict, verified_auth, *, execution_id: str = "EXEC-S3A-0001"):
    """Construct the strict 3-step acyclic Receipt DAG (Telemetry -> Provenance -> ExecutionReceipt)."""
    out_artifacts = {
        "metrics/summary.json": b'{"holdout_f1":0.91,"brier_score":0.08}\n',
        "logs/run.txt": b"deterministic holdout run ok\n",
    }
    artifact_manifests = sorted(
        [
            {
                "relative_path": rel,
                "size_bytes": len(raw),
                "sha256": _sha(raw),
            }
            for rel, raw in out_artifacts.items()
        ],
        key=lambda e: e["relative_path"],
    )
    output_digest = jcs_sha256(artifact_manifests)
    input_digest = DATASET_FP
    spec = ctx["spec"]
    manifest = ctx["manifest"]
    tb: TrustBundle = ctx["trust_bundle"]

    # Step 1 (DAG root): ExecutionTelemetryEnvelope v2 signed FIRST by attestor_id
    verified_artifacts = build_verified_artifact_bundle(
        input_artifacts=DATASET_INPUT_ARTIFACTS,
        output_artifacts=out_artifacts,
    )
    telemetry = sign_execution_telemetry_envelope(
        execution_id=execution_id,
        experiment_id=spec["experiment_id"],
        project_id=spec["project_id"],
        executor_id="W5-EXECUTOR-1",
        attestor_id="W5-ATTESTOR-1",
        authorization_id=verified_auth.authorization_id,
        nonce=verified_auth.nonce,
        authorization_digest=verified_auth.authorization_digest,
        experiment_spec_digest=manifest["experiment_spec_digest"],
        protocol_digest=manifest["protocol_digest"],
        tool_registry_digest=manifest["tool_registry_digest"],
        execution_request_digest=manifest["execution_request_digest"],
        sandbox_policy_digest=manifest["sandbox_policy_digest"],
        resource_policy_digest=manifest["resource_policy_digest"],
        attestor_policy_digest=manifest["attestor_policy_digest"],
        input_digest=input_digest,
        output_digest=output_digest,
        termination_reason="COMPLETED",
        exit_status=0,
        execution_succeeded=True,
        started_at=FIXED_STARTED,
        finished_at=FIXED_FINISHED,
        resource_usage={
            "wall_seconds": 12.4,
            "cpu_seconds": 10.1,
            "peak_memory_mb": 64.5,
            "output_bytes": sum(len(b) for b in out_artifacts.values()),
            "artifact_count": len(out_artifacts),
        },
        artifact_manifests=artifact_manifests,
        authorization_verification_result={
            "verified": True,
            "key_id": "auth-k1",
            "trust_bundle_version": tb.trust_bundle_version,
            "revocation_snapshot_version": tb.revocation_snapshot_version,
            "checked_at": FIXED_NOW,
        },
        sandbox_capability_report={
            "os": "linux",
            "backend_id": "linux-unshare-v1",
            "sandbox_mode": "isolated_tempdir",
            "trust_tier": "ci_same_host_supervisor",
            "external_anti_rollback": False,
            "enforced_controls": ["mount_ns", "net_ns", "rlimit_as"],
            "unenforced_controls": ["hardware_tee"],
        },
        key_id="att-k1",
        attestor_private_key_seed_hex=ctx["att_priv"],
        verified_artifact_bundle=verified_artifacts,
    )
    telemetry_sha = jcs_sha256(telemetry)

    # Step 2: factory.evidence-provenance-receipt v2 signed SECOND embedding telemetry_envelope_sha256
    raw_provenance = build_evidence_provenance_receipt(
        project_id=spec["project_id"],
        subject=spec["experiment_id"],
        predicate="sandbox_execution_completed",
        executor_id="W5-EXECUTOR-1",
        critic_id="W5-CRITIC-PENDING",
        author_id="W5-PLANNER-S3A",
        evidence_payload={
            "execution_id": execution_id,
            "experiment_id": spec["experiment_id"],
            "project_id": spec["project_id"],
            "executor_id": "W5-EXECUTOR-1",
            "attestor_id": "W5-ATTESTOR-1",
            "input_digest": input_digest,
            "output_digest": output_digest,
            "execution_telemetry_envelope_sha256": telemetry_sha,
        },
        issuer_agent_id="W5-PROVENANCE-ISSUER-1",
        issuer_private_key_seed_hex=ctx["prov_priv"],
        issued_at=FIXED_PROV_ISSUED,
    )
    provenance_sha = hashlib.sha256(raw_provenance.encode("utf-8")).hexdigest()

    # Step 3: Frozen W5-S0 ExecutionReceipt v1 emitted THIRD pointing to provenance_sha
    tool_entry = DEFAULT_TOOL_ALLOWLIST_REGISTRY.resolve_active_tool(spec["allowlisted_tool_id"])
    execution_receipt = {
        "contract": "factory.w5.execution-receipt",
        "contract_version": 1,
        "execution_id": execution_id,
        "experiment_id": spec["experiment_id"],
        "project_id": spec["project_id"],
        "executor_id": "W5-EXECUTOR-1",
        "tool_identity": {
            "tool_id": tool_entry.tool_id,
            "version": tool_entry.version,
            "code_revision": tool_entry.code_revision,
        },
        "input_digest": input_digest,
        "output_digest": output_digest,
        "environment_manifest": {
            "os": "linux",
            "runtime": "python-3.12-isolated",
            "seed": spec["seed"],
            "sandbox_mode": "isolated_tempdir",
        },
        "started_at": FIXED_STARTED,
        "finished_at": FIXED_FINISHED,
        "exit_status": 0,
        "evidence_provenance_receipt_sha256": provenance_sha,
    }
    return execution_receipt, raw_provenance, telemetry, out_artifacts


class TestW5S3AJCSAndTrustBundle(unittest.TestCase):
    """RFC 8785 JCS Appendix B vectors, strict JSON parser, and TrustBundle immutability."""

    def test_rfc8785_appendix_b_number_and_utf16_sorting_vectors(self) -> None:
        # RFC 8785 Appendix B IEEE 754 number formatting vectors
        self.assertEqual(jcs_canonicalize(0), "0")
        self.assertEqual(jcs_canonicalize(0.0), "0")
        self.assertEqual(jcs_canonicalize(-0.0), "0")
        self.assertEqual(jcs_canonicalize(1.0), "1")
        self.assertEqual(jcs_canonicalize(4.50), "4.5")
        self.assertEqual(jcs_canonicalize(2e-3), "0.002")
        self.assertEqual(jcs_canonicalize(1e-6), "0.000001")
        self.assertEqual(jcs_canonicalize(1e-7), "1e-7")
        self.assertEqual(jcs_canonicalize(1e20), "100000000000000000000")
        self.assertEqual(jcs_canonicalize(1e21), "1e+21")
        self.assertEqual(jcs_canonicalize(1e30), "1e+30")
        self.assertEqual(jcs_canonicalize(333333333.33333329), "333333333.3333333")
        self.assertEqual(jcs_canonicalize(0.000000000000000000000000001), "1e-27")
        self.assertEqual(jcs_canonicalize(5e-324), "5e-324")

        # RFC 8785 Section 3.2.3 UTF-16 code-unit sorting!
        # U+1F600 ("😀") encodes in UTF-16 as surrogate pair 0xD83D 0xDE00, which MUST sort
        # BEFORE U+FB33 ("\ufb33"), whereas naive Python Unicode code-point sorting reverses them!
        sample = {
            "\r": "Carriage Return",
            "1": "One",
            "b": "Two",
            "a": "Three",
            "\u0080": "Control",
            "\ufb33": "Hebrew Letter Dalet With Dagesh",
            "😀": "Emoji: Grinning Face",
            "\u00f6": "Latin Small Letter O With Diaeresis",
        }
        canonical = jcs_canonicalize(sample)
        expected_order = ['"\\r"', '"1"', '"a"', '"b"', '"\u0080"', '"\u00f6"', '"😀"', '"\ufb33"']
        positions = [canonical.index(tok) for tok in expected_order]
        self.assertEqual(positions, sorted(positions))
        # Control char < 0x20 escaping (\u0000, \b, \t, \n, \f, \r, \u001f)
        self.assertEqual(jcs_canonicalize("\x00\b\t\n\f\r\x1f"), '"\\u0000\\b\\t\\n\\f\\r\\u001f"')

    def test_strict_json_and_jcs_fail_closed_rejections(self) -> None:
        # Duplicate JSON keys at root and nested levels MUST fail closed
        with self.assertRaises(ValueError):
            parse_strict_json('{"a": 1, "a": 2}')
        with self.assertRaises(ValueError):
            parse_strict_json('{"outer": {"x": 1, "x": 2}}')
        # NaN / Infinity constants MUST fail closed
        for bad_const in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaises(ValueError):
                parse_strict_json(f'{{"v": {bad_const}}}')
        # Non-finite floats, lone surrogates, and >2^53-1 unsafe integers MUST fail closed
        with self.assertRaises(ValueError):
            jcs_canonicalize(float("nan"))
        with self.assertRaises(ValueError):
            jcs_canonicalize(float("inf"))
        with self.assertRaises(ValueError):
            jcs_canonicalize("\ud800")
        with self.assertRaises(ValueError):
            jcs_canonicalize({"\udc00": 1})
        with self.assertRaises(ValueError):
            jcs_canonicalize(1 << 53)
        with self.assertRaises(ValueError):
            jcs_canonicalize(-(1 << 53))
        # Boundary IEEE 754 safe integer passes
        self.assertEqual(jcs_canonicalize((1 << 53) - 1), "9007199254740991")

    def test_trust_bundle_deep_immutability_and_freshness(self) -> None:
        _, pub1 = generate_ed25519_keypair()
        _, pub2 = generate_ed25519_keypair()
        _, pub3 = generate_ed25519_keypair()
        raw_auth = {"AUTH-1": {"k1": pub1}}
        raw_att = {"ATT-1": {"k1": pub2}}
        raw_prov = {"PROV-1": pub3}
        raw_rev = ["rev-k0"]

        tb = TrustBundle(
            trust_bundle_version="tb-v1",
            issued_at=FIXED_BUNDLE_ISSUED,
            expires_at=FIXED_BUNDLE_EXPIRES,
            max_age_seconds=600.0,
            pinned_authorizer_pubkeys=raw_auth,
            pinned_attestor_pubkeys=raw_att,
            pinned_provenance_issuer_pubkeys=raw_prov,
            revocation_snapshot_version="rev-v1",
            revocation_snapshot_observed_at=FIXED_REV_OBS,
            revoked_key_ids=raw_rev,
        )
        orig_digest = tb.bundle_digest
        # Mutating caller inputs MUST NOT affect frozen TrustBundle
        raw_auth["AUTH-1"]["k1"] = "0" * 64
        raw_auth["ROGUE"] = {"k2": pub1}
        raw_att["ATT-1"]["k1"] = "0" * 64
        raw_prov["PROV-1"] = "0" * 64
        raw_rev.append("k1")
        self.assertEqual(tb.pinned_authorizer_pubkeys["AUTH-1"]["k1"], pub1)
        self.assertNotIn("ROGUE", tb.pinned_authorizer_pubkeys)
        self.assertEqual(tb.bundle_digest, orig_digest)

        # Direct attribute or proxy mutation MUST raise
        with self.assertRaises(AttributeError):
            tb.trust_bundle_version = "hacked"  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            del tb.trust_bundle_version  # type: ignore[misc]
        with self.assertRaises(TypeError):
            tb.pinned_authorizer_pubkeys["AUTH-1"] = {}  # type: ignore[index]
        with self.assertRaises(TypeError):
            tb.pinned_authorizer_pubkeys["AUTH-1"]["k1"] = "0" * 64  # type: ignore[index]

        # Freshness checks: valid, expired, stale revocation snapshot, future-skewed
        tb.assert_fresh(reference_time=FIXED_NOW)
        with self.assertRaises(PermissionError):
            tb.assert_fresh(reference_time="2026-12-24T12:15:01Z")  # expired
        with self.assertRaises(PermissionError):
            tb.assert_fresh(reference_time="2026-12-24T10:30:01Z")  # >600s after FIXED_REV_OBS (10:19:00Z)
        with self.assertRaises(PermissionError):
            tb.assert_fresh(reference_time="2026-12-24T10:10:00Z")  # issued_at in future beyond 60s skew


class TestW5S3AAuthorizationAndBinding(unittest.TestCase):
    """Covers S3-01..S3-10 and S3-14..S3-21 fail-closed authorization & binding invariants."""

    def test_s3_01_valid_authorization_and_s3_02_single_field_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = _build_w5_s2_context(tmpdir)
            res = verify_execution_authorization(
                authorization=ctx["auth"],
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                trust_bundle=ctx["trust_bundle"],
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
                expected_dataset_manifest_digest=DATASET_FP,
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_resource_policy_digest=ctx["platform_policy"].digest(),
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertEqual(res.authorization_id, "AUTH-S3A-0001")
            self.assertEqual(res.effective_limits.max_wall_seconds, 120.0)
            self.assertEqual(res.effective_limits.max_memory_mb, 256)
            self.assertEqual(res.effective_limits.max_cost_usd, 0.0)

            # S3-02: Single-field mutation of signed grant MUST fail signature check
            tampered = copy.deepcopy(ctx["auth"])
            tampered["max_wall_seconds"] = 149.0
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=tampered,
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    trust_bundle=ctx["trust_bundle"],
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.ci",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    reference_time=FIXED_NOW,
                )

            # Unknown extra field on closed schema MUST fail closed
            extra_field = copy.deepcopy(ctx["auth"])
            extra_field["override"] = True
            with self.assertRaises(ValueError):
                verify_execution_authorization(
                    authorization=extra_field,
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    trust_bundle=ctx["trust_bundle"],
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.ci",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    reference_time=FIXED_NOW,
                )

    def test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = _build_w5_s2_context(tmpdir)
            common = dict(
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
            )

            # S3-03: Unknown / unpinned authorizer key
            rogue_priv, _ = generate_ed25519_keypair()
            rogue_auth = sign_execution_authorization(
                authorization_id="AUTH-S3A-ROGUE",
                nonce=NONCE_2,
                issued_by="W5-AUTHORIZER-UNKNOWN",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=ctx["manifest"],
                max_wall_seconds=150.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="rogue-k1",
                authorizer_private_key_seed_hex=rogue_priv,
            )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(authorization=rogue_auth, trust_bundle=ctx["trust_bundle"], **common)

            # S3-04: Revoked authorizer key_id AND revoked pubkey
            tb_rev_kid = TrustBundle(
                trust_bundle_version="tb-rev-kid",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=900.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": ctx["auth_pub"]}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": ctx["att_pub"]}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": ctx["prov_pub"]},
                revocation_snapshot_version="rev-002",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
                revoked_key_ids=("auth-k1",),
            )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(authorization=ctx["auth"], trust_bundle=tb_rev_kid, **common)

            tb_rev_pub = TrustBundle(
                trust_bundle_version="tb-rev-pub",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=900.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": ctx["auth_pub"]}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": ctx["att_pub"]}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": ctx["prov_pub"]},
                revocation_snapshot_version="rev-003",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
                revoked_pubkeys=(ctx["auth_pub"],),
            )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(authorization=ctx["auth"], trust_bundle=tb_rev_pub, **common)

            # Also reject if attestor has only revoked keys in TrustBundle!
            tb_rev_att = TrustBundle(
                trust_bundle_version="tb-rev-att",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=900.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": ctx["auth_pub"]}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": ctx["att_pub"]}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": ctx["prov_pub"]},
                revocation_snapshot_version="rev-003b",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
                revoked_key_ids=("att-k1",),
            )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(authorization=ctx["auth"], trust_bundle=tb_rev_att, **common)

            # S3-05: Revoked authorization_id (with valid non-revoked key)
            tb_rev_aid = TrustBundle(
                trust_bundle_version="tb-rev-aid",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=900.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": ctx["auth_pub"]}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": ctx["att_pub"]}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": ctx["prov_pub"]},
                revocation_snapshot_version="rev-004",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
                revoked_authorization_ids=("AUTH-S3A-0001",),
            )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(authorization=ctx["auth"], trust_bundle=tb_rev_aid, **common)

            # S3-06: Expired grant (now > expires_at)
            tb_long = TrustBundle(
                trust_bundle_version="tb-long",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at="2026-12-24T15:00:00Z",
                max_age_seconds=7200.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": ctx["auth_pub"]}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": ctx["att_pub"]}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": ctx["prov_pub"]},
                revocation_snapshot_version="rev-long",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
            )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=tb_long,
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.ci",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    reference_time="2026-12-24T10:50:01Z",
                )

            # S3-07: Future issued_at beyond allowed skew & TTL cap exceeded
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=tb_long,
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.ci",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    reference_time="2026-12-24T10:18:00Z",  # 120s before issued_at > 60s skew
                )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=ctx["trust_bundle"],
                    max_grant_ttl_seconds=600.0,  # grant TTL is 1800s > 600s
                    **common,
                )

            # S3-08: Three-role identity collisions MUST fail at signing AND verification
            for bad_issuer, bad_exec in (
                ("W5-EXECUTOR-1", "W5-EXECUTOR-1"),  # issued_by == executor_id
                ("W5-ATTESTOR-1", "W5-EXECUTOR-1"),  # issued_by == attestor_id
                ("W5-AUTHORIZER-1", "W5-ATTESTOR-1"),  # attestor_id == executor_id
            ):
                with self.assertRaises(PermissionError):
                    sign_execution_authorization(
                        authorization_id="AUTH-S3A-ROLE",
                        nonce=NONCE_2,
                        issued_by=bad_issuer,
                        issued_at=FIXED_AUTH_ISSUED,
                        expires_at=FIXED_AUTH_EXPIRES,
                        audience="factory.w5.sandbox.ci",
                        executor_id=bad_exec,
                        manifest=ctx["manifest"],
                        max_wall_seconds=150.0,
                        max_memory_mb=384,
                        max_cost_usd=0.0,
                        authorization_policy_digest=AUTH_POL_SHA,
                        key_id="auth-k1",
                        authorizer_private_key_seed_hex=ctx["auth_priv"],
                    )

            # S3-09: Mismatched audience, executor_id, attestor_id, attestor_policy_digest
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=ctx["trust_bundle"],
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.prod",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    reference_time=FIXED_NOW,
                )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=ctx["trust_bundle"],
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.ci",
                    expected_executor_id="W5-EXECUTOR-OTHER",
                    expected_attestor_id="W5-ATTESTOR-1",
                    reference_time=FIXED_NOW,
                )
            with self.assertRaises(PermissionError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=ctx["trust_bundle"],
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    platform_policy=ctx["platform_policy"],
                    expected_audience="factory.w5.sandbox.ci",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-OTHER",
                    reference_time=FIXED_NOW,
                )
            with self.assertRaises(ValueError):
                verify_execution_authorization(
                    authorization=ctx["auth"],
                    trust_bundle=ctx["trust_bundle"],
                    expected_attestor_policy_digest=_sha(b"different-attestor-policy"),
                    **common,
                )

    def test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = _build_w5_s2_context(tmpdir)

            # S3-14: ExperimentSpec modified post-manifest -> experiment_spec_digest mismatch
            mutated_spec = copy.deepcopy(ctx["spec"])
            mutated_spec["seed"] = 9999
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=ctx["manifest"],
                    experiment_spec=mutated_spec,
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                )

            # S3-15: Independently recomputed protocol_digest mismatch (forged spec+manifest with fake protocol_digest)
            forged_spec = copy.deepcopy(ctx["spec"])
            forged_spec["protocol"]["protocol_digest"] = "0" * 64
            forged_manifest = copy.deepcopy(ctx["manifest"])
            forged_manifest["experiment_spec_digest"] = canonical_contract_digest(forged_spec)
            forged_manifest["protocol_digest"] = "0" * 64
            unsigned_m = {k: v for k, v in forged_manifest.items() if k != "execution_request_digest"}
            forged_manifest["execution_request_digest"] = jcs_sha256(unsigned_m)
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=forged_manifest,
                    experiment_spec=forged_spec,
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                )

            # S3-16 & S3-17: ToolAllowlistRegistry digest / version / code_revision mismatch
            orig_tool = DEFAULT_TOOL_ALLOWLIST_REGISTRY.resolve_active_tool(ctx["spec"]["allowlisted_tool_id"])
            mutated_registry = ToolAllowlistRegistry(
                registry_version="w5-tool-allowlist-mutated",
                entries=(
                    ToolAllowlistEntry(
                        tool_id=orig_tool.tool_id,
                        version="9.9.9",
                        code_revision=VALID_REV_40,
                        status=orig_tool.status,
                        deterministic=True,
                        capabilities=orig_tool.capabilities,
                        parameter_schema=orig_tool.parameter_schema,
                        limits=ToolLimits(max_wall_seconds=300.0, max_memory_mb=512, max_cost_usd=0.0),
                    ),
                ),
            )
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=mutated_registry,
                )

            # S3-18: Altered tool_parameters vs execution_request_digest
            altered_params_manifest = copy.deepcopy(ctx["manifest"])
            altered_params_manifest["tool_parameters"]["holdout_fraction"] = 0.5
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=altered_params_manifest,
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                )

            # S3-19 & S3-21: Altered dataset_manifest_digest, sandbox_policy_digest, resource_policy_digest
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    expected_dataset_manifest_digest=_sha(b"tampered-dataset"),
                )
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    expected_sandbox_policy_digest=_sha(b"tampered-sandbox-policy"),
                )
            with self.assertRaises(ValueError):
                verify_execution_binding_manifest(
                    manifest=ctx["manifest"],
                    experiment_spec=ctx["spec"],
                    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                    expected_resource_policy_digest=_sha(b"tampered-resource-policy"),
                )

            # S3-20: Four-tier exact Decimal resource limit enforcement (Spec vs Tool, Auth, Platform)
            tight_platform = PlatformResourcePolicy(
                max_wall_seconds=100.0,  # spec asks 120s > 100s -> MUST FAIL
                max_memory_mb=512,
                max_cost_usd=0.0,
            )
            with self.assertRaises(ValueError):
                compute_four_tier_effective_limits(
                    experiment_spec=ctx["spec"],
                    tool_limits_wall=300.0,
                    tool_limits_memory=512,
                    tool_limits_cost=0.0,
                    auth_wall=150.0,
                    auth_memory=384,
                    auth_cost=0.0,
                    sandbox_mode="isolated_tempdir",
                    platform_policy=tight_platform,
                )
            # Spec exceeds Auth ceiling -> MUST FAIL
            with self.assertRaises(ValueError):
                compute_four_tier_effective_limits(
                    experiment_spec=ctx["spec"],
                    tool_limits_wall=300.0,
                    tool_limits_memory=512,
                    tool_limits_cost=0.0,
                    auth_wall=119.999999,
                    auth_memory=384,
                    auth_cost=0.0,
                    sandbox_mode="isolated_tempdir",
                    platform_policy=ctx["platform_policy"],
                )
            # Spec exceeds Tool ceiling -> MUST FAIL
            with self.assertRaises(ValueError):
                compute_four_tier_effective_limits(
                    experiment_spec=ctx["spec"],
                    tool_limits_wall=300.0,
                    tool_limits_memory=128,  # spec asks 256MB > 128MB
                    tool_limits_cost=0.0,
                    auth_wall=150.0,
                    auth_memory=384,
                    auth_cost=0.0,
                    sandbox_mode="isolated_tempdir",
                    platform_policy=ctx["platform_policy"],
                )
            # Tool allowed_sandbox_modes intersection check + min(Tool, Platform) for procs/bytes
            with self.assertRaises(ValueError):
                compute_four_tier_effective_limits(
                    experiment_spec=ctx["spec"],
                    tool_limits_wall=300.0,
                    tool_limits_memory=512,
                    tool_limits_cost=0.0,
                    auth_wall=150.0,
                    auth_memory=384,
                    auth_cost=0.0,
                    sandbox_mode="isolated_tempdir",
                    platform_policy=ctx["platform_policy"],
                    tool_allowed_sandbox_modes=("readonly_fixture",),
                )
            eff = compute_four_tier_effective_limits(
                experiment_spec=ctx["spec"],
                tool_limits_wall=300.0,
                tool_limits_memory=512,
                tool_limits_cost=0.0,
                auth_wall=150.0,
                auth_memory=384,
                auth_cost=0.0,
                sandbox_mode="isolated_tempdir",
                platform_policy=ctx["platform_policy"],
                tool_max_processes=2,
                tool_max_input_bytes=1024,
                tool_max_output_bytes=2048,
                tool_allowed_sandbox_modes=("isolated_tempdir",),
            )
            self.assertIsInstance(eff, EffectiveResourceLimits)
            self.assertEqual(eff.max_processes, 2)
            self.assertEqual(eff.max_input_bytes, 1024)
            self.assertEqual(eff.max_output_bytes, 2048)


class TestW5S3APersistentLedgerAndReceiptDAG(unittest.TestCase):
    """Covers ExecutionLedgerStore (S3-10, S3-12, S3-28, S3-32), Acyclic Receipt DAG (S3-29..S3-31), and AST guard."""

    def test_ledger_refuses_memory_and_authoritative_databases_without_touching_bytes(self) -> None:
        # Must refuse :memory:, empty, and SQLite memory URIs
        for bad_path in ("", ":memory:", "file:memdb1?mode=memory&cache=shared", "file:/tmp/x.db?mode=memory"):
            with self.assertRaises(ValueError):
                ExecutionLedgerStore(bad_path)

        with tempfile.TemporaryDirectory() as tmpdir:
            # S3-32: Authoritative UPKB SQL Core (real migrations 0001-0006) MUST be rejected untouched
            upkb_db = Path(tmpdir) / "authoritative_upkb.sqlite3"
            migrate = _load_authoritative_migrator()
            migrate(upkb_db)
            before_upkb = upkb_db.read_bytes()
            with self.assertRaises(PermissionError):
                ExecutionLedgerStore(upkb_db)
            self.assertEqual(upkb_db.read_bytes(), before_upkb)

            # WorldKnowledgeStore DB MUST be rejected untouched
            world_db = Path(tmpdir) / "world_memory.sqlite3"
            WorldKnowledgeStore(world_db)
            before_world = world_db.read_bytes()
            with self.assertRaises(PermissionError):
                ExecutionLedgerStore(world_db)
            self.assertEqual(world_db.read_bytes(), before_world)

            # Arbitrary foreign SQLite table MUST be rejected untouched
            foreign_db = Path(tmpdir) / "foreign.sqlite3"
            conn = sqlite3.connect(str(foreign_db))
            conn.execute("CREATE TABLE unrelated_secrets(id INTEGER PRIMARY KEY)")
            conn.commit()
            conn.close()
            before_foreign = foreign_db.read_bytes()
            with self.assertRaises(PermissionError):
                ExecutionLedgerStore(foreign_db)
            self.assertEqual(foreign_db.read_bytes(), before_foreign)

            # Legacy / altered incompatible ledger schema MUST be rejected fail-closed
            bad_schema_db = Path(tmpdir) / "bad_ledger.sqlite3"
            conn = sqlite3.connect(str(bad_schema_db))
            conn.execute("CREATE TABLE w5_s3_authorizations(authorization_id TEXT PRIMARY KEY, state TEXT)")
            conn.commit()
            conn.close()
            with self.assertRaises(RuntimeError):
                ExecutionLedgerStore(bad_schema_db)

    def test_s3_10_s3_12_s3_28_persistent_anti_replay_monotonic_lifecycle_and_active_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = _build_w5_s2_context(tmpdir)
            verified_1 = verify_execution_authorization(
                authorization=ctx["auth"],
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                trust_bundle=ctx["trust_bundle"],
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
            )

            ledger_path = Path(tmpdir) / "w5_s3_ledger.sqlite3"
            ledger = ExecutionLedgerStore(ledger_path)
            exp_id = ctx["spec"]["experiment_id"]
            proj_id = ctx["spec"]["project_id"]

            # Reserve grant + acquire single-active lock
            ledger.reserve_authorization_and_lock(
                verified_auth=verified_1,
                experiment_id=exp_id,
                project_id=proj_id,
                execution_id="EXEC-S3A-1",
                owner_pid=4242,
                owner_token="tok-owner-1",
                reserved_at=FIXED_NOW,
            )
            self.assertEqual(ledger.get_grant_state("AUTH-S3A-0001"), "RESERVED")
            self.assertTrue(ledger.is_experiment_locked(exp_id))

            # S3-12: Reopen ledger from disk (simulating process restart) -> replay MUST fail!
            reopened = ExecutionLedgerStore(ledger_path)
            with self.assertRaises(PermissionError):
                reopened.reserve_authorization_and_lock(
                    verified_auth=verified_1,
                    experiment_id=exp_id,
                    project_id=proj_id,
                    execution_id="EXEC-S3A-REPLAY",
                    owner_pid=4243,
                    owner_token="tok-owner-2",
                    reserved_at=FIXED_NOW,
                )

            # S3-10: New authorization_id reusing SAME nonce MUST fail!
            auth_dup_nonce = sign_execution_authorization(
                authorization_id="AUTH-S3A-0002",
                nonce=NONCE_1,
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=ctx["manifest"],
                max_wall_seconds=150.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=ctx["auth_priv"],
            )
            verified_dup_nonce = verify_execution_authorization(
                authorization=auth_dup_nonce,
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                trust_bundle=ctx["trust_bundle"],
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
            )
            with self.assertRaises(PermissionError):
                reopened.reserve_authorization_and_lock(
                    verified_auth=verified_dup_nonce,
                    experiment_id=exp_id,
                    project_id=proj_id,
                    execution_id="EXEC-S3A-DUP-NONCE",
                    owner_pid=4244,
                    owner_token="tok-owner-3",
                    reserved_at=FIXED_NOW,
                )

            # S3-28: Distinct valid authorization + fresh nonce MUST still be rejected while experiment lock is active!
            auth_fresh = sign_execution_authorization(
                authorization_id="AUTH-S3A-0003",
                nonce=NONCE_2,
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=ctx["manifest"],
                max_wall_seconds=150.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=ctx["auth_priv"],
            )
            verified_fresh = verify_execution_authorization(
                authorization=auth_fresh,
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                trust_bundle=ctx["trust_bundle"],
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
            )
            with self.assertRaises(PermissionError):
                reopened.reserve_authorization_and_lock(
                    verified_auth=verified_fresh,
                    experiment_id=exp_id,
                    project_id=proj_id,
                    execution_id="EXEC-S3A-CONCURRENT",
                    owner_pid=4245,
                    owner_token="tok-owner-4",
                    reserved_at=FIXED_NOW,
                )

            # Owner token mismatch & illegal transitions MUST fail
            with self.assertRaises(PermissionError):
                reopened.transition_grant_state(
                    authorization_id="AUTH-S3A-0001",
                    new_state="STARTED",
                    owner_token="wrong-token",
                    updated_at=FIXED_STARTED,
                )
            with self.assertRaises(ValueError):
                # Cannot jump straight from RESERVED -> CONSUMED
                reopened.transition_grant_state(
                    authorization_id="AUTH-S3A-0001",
                    new_state="CONSUMED",
                    owner_token="tok-owner-1",
                    updated_at=FIXED_STARTED,
                )
            with self.assertRaises(PermissionError):
                # Cannot release a DIFFERENT experiment_id lock
                reopened.transition_grant_state(
                    authorization_id="AUTH-S3A-0001",
                    new_state="BURNED",
                    owner_token="tok-owner-1",
                    updated_at=FIXED_STARTED,
                    release_experiment_id="EXP-OTHER",
                )

            # Valid monotonic transition: RESERVED -> STARTED -> CONSUMED + lock release
            reopened.transition_grant_state(
                authorization_id="AUTH-S3A-0001",
                new_state="STARTED",
                owner_token="tok-owner-1",
                updated_at=FIXED_STARTED,
            )
            self.assertEqual(reopened.get_grant_state("AUTH-S3A-0001"), "STARTED")
            reopened.transition_grant_state(
                authorization_id="AUTH-S3A-0001",
                new_state="CONSUMED",
                owner_token="tok-owner-1",
                updated_at=FIXED_FINISHED,
                release_experiment_id=exp_id,
            )
            self.assertEqual(reopened.get_grant_state("AUTH-S3A-0001"), "CONSUMED")
            self.assertFalse(reopened.is_experiment_locked(exp_id))

            # Terminal state CONSUMED is strictly irreversible
            with self.assertRaises(ValueError):
                reopened.transition_grant_state(
                    authorization_id="AUTH-S3A-0001",
                    new_state="BURNED",
                    owner_token="tok-owner-1",
                    updated_at=FIXED_FINISHED,
                )

    def test_s3_29_s3_30_s3_31_acyclic_receipt_dag_verification_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = _build_w5_s2_context(tmpdir)
            verified_auth = verify_execution_authorization(
                authorization=ctx["auth"],
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                trust_bundle=ctx["trust_bundle"],
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
            )
            receipt, raw_prov, telemetry, out_artifacts = _build_valid_receipt_dag(ctx, verified_auth)
            expected_anchors = dict(
                trust_bundle=ctx["trust_bundle"],
                reference_time=FIXED_NOW,
                expected_project_id=ctx["spec"]["project_id"],
                expected_experiment_id=ctx["spec"]["experiment_id"],
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                expected_experiment_spec_digest=ctx["manifest"]["experiment_spec_digest"],
                expected_protocol_digest=ctx["manifest"]["protocol_digest"],
                expected_tool_registry_digest=ctx["manifest"]["tool_registry_digest"],
                expected_authorization_digest=verified_auth.authorization_digest,
                expected_input_digest=DATASET_FP,
            )

            # S3-29: Happy path verifies full acyclic DAG + staged input & output artifact bytes
            dag_res = verify_execution_receipt_dag(
                execution_receipt=receipt,
                raw_provenance_receipt=raw_prov,
                telemetry_envelope=telemetry,
                expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                expected_output_artifacts=out_artifacts,
                **expected_anchors,
            )
            self.assertTrue(dag_res.execution_succeeded)
            self.assertEqual(dag_res.proposed_state, "EXECUTED")
            self.assertFalse(dag_res.state_committed)  # S3-32: never auto-commits state

            # Record verified receipt into persistent ExecutionLedgerStore
            ledger = ExecutionLedgerStore(Path(tmpdir) / "dag_ledger.sqlite3")
            ledger.record_verified_receipt(verified_dag=dag_res, recorded_at=FIXED_PROV_ISSUED)

            # TelemetryEnvelope v2 MUST NOT have evidence_provenance_receipt_sha256 (zero cycle!)
            self.assertNotIn("evidence_provenance_receipt_sha256", telemetry)

            # Missing evidence_provenance_receipt_sha256 in ExecutionReceipt MUST fail
            receipt_no_prov = {k: v for k, v in receipt.items() if k != "evidence_provenance_receipt_sha256"}
            with self.assertRaises(ValueError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt_no_prov,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    **expected_anchors,
                )

            # Tampered provenance bytes MUST fail digest check
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov + " ",
                    telemetry_envelope=telemetry,
                    **expected_anchors,
                )

            # Tampered telemetry envelope MUST fail provenance->telemetry link check
            tampered_telem = copy.deepcopy(telemetry)
            tampered_telem["resource_usage"]["wall_seconds"] = 0.01
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=tampered_telem,
                    **expected_anchors,
                )

            # Independent expected anchor mismatch MUST fail even on valid signatures!
            bad_anchors = dict(expected_anchors)
            bad_anchors["expected_protocol_digest"] = "0" * 64
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    **bad_anchors,
                )

            # S3-30: Post-execution output artifact tamper MUST fail
            tampered_outputs = dict(out_artifacts)
            tampered_outputs["metrics/summary.json"] = b'{"holdout_f1":0.99,"brier_score":0.01}\n'
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts=tampered_outputs,
                    **expected_anchors,
                )

            # S3-31: False-success semantics (execution_succeeded=True with TIMEOUT or exit_status!=0) MUST fail
            with self.assertRaises(ValueError):
                sign_execution_telemetry_envelope(
                    execution_id="EXEC-S3A-FAIL",
                    experiment_id=ctx["spec"]["experiment_id"],
                    project_id=ctx["spec"]["project_id"],
                    executor_id="W5-EXECUTOR-1",
                    attestor_id="W5-ATTESTOR-1",
                    authorization_id=verified_auth.authorization_id,
                    nonce=verified_auth.nonce,
                    authorization_digest=verified_auth.authorization_digest,
                    experiment_spec_digest=ctx["manifest"]["experiment_spec_digest"],
                    protocol_digest=ctx["manifest"]["protocol_digest"],
                    tool_registry_digest=ctx["manifest"]["tool_registry_digest"],
                    execution_request_digest=ctx["manifest"]["execution_request_digest"],
                    sandbox_policy_digest=ctx["manifest"]["sandbox_policy_digest"],
                    resource_policy_digest=ctx["manifest"]["resource_policy_digest"],
                    attestor_policy_digest=ctx["manifest"]["attestor_policy_digest"],
                    input_digest=DATASET_FP,
                    output_digest=jcs_sha256([]),
                    termination_reason="TIMEOUT",
                    exit_status=0,
                    execution_succeeded=True,
                    started_at=FIXED_STARTED,
                    finished_at=FIXED_FINISHED,
                    resource_usage={"wall_seconds": 120.0, "cpu_seconds": 119.0, "peak_memory_mb": 64.0, "output_bytes": 0, "artifact_count": 0},
                    artifact_manifests=[],
                    authorization_verification_result={
                        "verified": True,
                        "key_id": "auth-k1",
                        "trust_bundle_version": ctx["trust_bundle"].trust_bundle_version,
                        "revocation_snapshot_version": ctx["trust_bundle"].revocation_snapshot_version,
                        "checked_at": FIXED_NOW,
                    },
                    sandbox_capability_report={
                        "os": "linux",
                        "backend_id": "linux-unshare-v1",
                        "sandbox_mode": "isolated_tempdir",
                        "trust_tier": "ci_same_host_supervisor",
                        "external_anti_rollback": False,
                        "enforced_controls": ["mount_ns"],
                        "unenforced_controls": [],
                    },
                    key_id="att-k1",
                    attestor_private_key_seed_hex=ctx["att_priv"],
                )

            # Path traversal in artifact_manifests MUST be rejected
            with self.assertRaises(ValueError):
                sign_execution_telemetry_envelope(
                    execution_id="EXEC-S3A-TRAV",
                    experiment_id=ctx["spec"]["experiment_id"],
                    project_id=ctx["spec"]["project_id"],
                    executor_id="W5-EXECUTOR-1",
                    attestor_id="W5-ATTESTOR-1",
                    authorization_id=verified_auth.authorization_id,
                    nonce=verified_auth.nonce,
                    authorization_digest=verified_auth.authorization_digest,
                    experiment_spec_digest=ctx["manifest"]["experiment_spec_digest"],
                    protocol_digest=ctx["manifest"]["protocol_digest"],
                    tool_registry_digest=ctx["manifest"]["tool_registry_digest"],
                    execution_request_digest=ctx["manifest"]["execution_request_digest"],
                    sandbox_policy_digest=ctx["manifest"]["sandbox_policy_digest"],
                    resource_policy_digest=ctx["manifest"]["resource_policy_digest"],
                    attestor_policy_digest=ctx["manifest"]["attestor_policy_digest"],
                    input_digest=DATASET_FP,
                    output_digest=jcs_sha256([]),
                    termination_reason="COMPLETED",
                    exit_status=0,
                    execution_succeeded=True,
                    started_at=FIXED_STARTED,
                    finished_at=FIXED_FINISHED,
                    resource_usage={"wall_seconds": 1.0, "cpu_seconds": 1.0, "peak_memory_mb": 16.0, "output_bytes": 10, "artifact_count": 1},
                    artifact_manifests=[{"relative_path": "../escape.txt", "size_bytes": 10, "sha256": "0" * 64}],
                    authorization_verification_result={
                        "verified": True,
                        "key_id": "auth-k1",
                        "trust_bundle_version": ctx["trust_bundle"].trust_bundle_version,
                        "revocation_snapshot_version": ctx["trust_bundle"].revocation_snapshot_version,
                        "checked_at": FIXED_NOW,
                    },
                    sandbox_capability_report={
                        "os": "linux",
                        "backend_id": "linux-unshare-v1",
                        "sandbox_mode": "isolated_tempdir",
                        "trust_tier": "ci_same_host_supervisor",
                        "external_anti_rollback": False,
                        "enforced_controls": ["mount_ns"],
                        "unenforced_controls": [],
                    },
                    key_id="att-k1",
                    attestor_private_key_seed_hex=ctx["att_priv"],
                )

    def test_p1_1_mandatory_artifact_byte_proof_and_p2_canonical_provenance(self) -> None:
        """P1-1 & P2 regression suite covering every artifact-proof and provenance-canonicality failure mode."""
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = _build_w5_s2_context(tmpdir)
            verified_auth = verify_execution_authorization(
                authorization=ctx["auth"],
                manifest=ctx["manifest"],
                experiment_spec=ctx["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                trust_bundle=ctx["trust_bundle"],
                platform_policy=ctx["platform_policy"],
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                reference_time=FIXED_NOW,
            )
            receipt, raw_prov, telemetry, out_artifacts = _build_valid_receipt_dag(ctx, verified_auth)
            expected_anchors = dict(
                trust_bundle=ctx["trust_bundle"],
                reference_time=FIXED_NOW,
                expected_project_id=ctx["spec"]["project_id"],
                expected_experiment_id=ctx["spec"]["experiment_id"],
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                expected_experiment_spec_digest=ctx["manifest"]["experiment_spec_digest"],
                expected_protocol_digest=ctx["manifest"]["protocol_digest"],
                expected_tool_registry_digest=ctx["manifest"]["tool_registry_digest"],
                expected_authorization_digest=verified_auth.authorization_digest,
                expected_input_digest=DATASET_FP,
            )

            # 0. VerifiedArtifactBundle immutability check (both input_entries and artifact_manifests)
            bundle = build_verified_artifact_bundle(
                input_artifacts=DATASET_INPUT_ARTIFACTS,
                output_artifacts=out_artifacts,
            )
            self.assertIsInstance(bundle, VerifiedArtifactBundle)
            self.assertEqual(bundle.input_digest, DATASET_FP)
            with self.assertRaises(AttributeError):
                bundle.output_digest = "0" * 64  # type: ignore[misc]
            with self.assertRaises(TypeError):
                bundle.artifact_manifests[0]["sha256"] = "0" * 64  # type: ignore[index]
            with self.assertRaises(TypeError):
                bundle.input_entries[0]["sha256"] = "0" * 64  # type: ignore[index]

            # 1. P1-1 (Signer): exit_status==0 + COMPLETED WITHOUT verified_artifact_bundle MUST fail closed
            common_sign_kwargs = dict(
                execution_id="EXEC-S3A-NO-PROOF",
                experiment_id=ctx["spec"]["experiment_id"],
                project_id=ctx["spec"]["project_id"],
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                authorization_id=verified_auth.authorization_id,
                nonce=verified_auth.nonce,
                authorization_digest=verified_auth.authorization_digest,
                experiment_spec_digest=ctx["manifest"]["experiment_spec_digest"],
                protocol_digest=ctx["manifest"]["protocol_digest"],
                tool_registry_digest=ctx["manifest"]["tool_registry_digest"],
                execution_request_digest=ctx["manifest"]["execution_request_digest"],
                sandbox_policy_digest=ctx["manifest"]["sandbox_policy_digest"],
                resource_policy_digest=ctx["manifest"]["resource_policy_digest"],
                attestor_policy_digest=ctx["manifest"]["attestor_policy_digest"],
                input_digest=DATASET_FP,
                output_digest=bundle.output_digest,
                termination_reason="COMPLETED",
                exit_status=0,
                execution_succeeded=True,
                started_at=FIXED_STARTED,
                finished_at=FIXED_FINISHED,
                resource_usage={
                    "wall_seconds": 10.0,
                    "cpu_seconds": 9.0,
                    "peak_memory_mb": 48.0,
                    "output_bytes": sum(len(b) for b in out_artifacts.values()),
                    "artifact_count": len(out_artifacts),
                },
                artifact_manifests=bundle.to_manifest_list(),
                authorization_verification_result={
                    "verified": True,
                    "key_id": "auth-k1",
                    "trust_bundle_version": ctx["trust_bundle"].trust_bundle_version,
                    "revocation_snapshot_version": ctx["trust_bundle"].revocation_snapshot_version,
                    "checked_at": FIXED_NOW,
                },
                sandbox_capability_report={
                    "os": "linux",
                    "backend_id": "linux-unshare-v1",
                    "sandbox_mode": "isolated_tempdir",
                    "trust_tier": "ci_same_host_supervisor",
                    "external_anti_rollback": False,
                    "enforced_controls": ["mount_ns"],
                    "unenforced_controls": [],
                },
                key_id="att-k1",
                attestor_private_key_seed_hex=ctx["att_priv"],
            )
            with self.assertRaises(PermissionError):
                sign_execution_telemetry_envelope(**common_sign_kwargs)  # verified_artifact_bundle omitted!

            # 2. P1-1 (Signer): manifest has wrong SHA-256 vs verified_artifact_bundle -> MUST fail
            wrong_sha_manifests = bundle.to_manifest_list()
            wrong_sha_manifests[0]["sha256"] = "f" * 64
            with self.assertRaises(PermissionError):
                sign_execution_telemetry_envelope(
                    **{
                        **common_sign_kwargs,
                        "artifact_manifests": wrong_sha_manifests,
                        "output_digest": jcs_sha256(wrong_sha_manifests),
                        "verified_artifact_bundle": bundle,
                    }
                )

            # 3. P1-1 (Signer): manifest has wrong size_bytes vs verified_artifact_bundle -> MUST fail
            wrong_size_manifests = bundle.to_manifest_list()
            wrong_size_manifests[0]["size_bytes"] = wrong_size_manifests[0]["size_bytes"] + 1
            with self.assertRaises(PermissionError):
                sign_execution_telemetry_envelope(
                    **{
                        **common_sign_kwargs,
                        "artifact_manifests": wrong_size_manifests,
                        "output_digest": jcs_sha256(wrong_size_manifests),
                        "resource_usage": {
                            **common_sign_kwargs["resource_usage"],
                            "output_bytes": common_sign_kwargs["resource_usage"]["output_bytes"] + 1,
                        },
                        "verified_artifact_bundle": bundle,
                    }
                )

            # 3b. P1-1 (Signer): input bytes modified by 1 byte while claimed input_digest unchanged -> MUST fail!
            tampered_inputs = dict(DATASET_INPUT_ARTIFACTS)
            tampered_inputs["dataset/holdout.csv"] = b"ts,x,y\n3,0.2,1\n4,0.8,1\n"
            tampered_input_bundle = build_verified_artifact_bundle(
                input_artifacts=tampered_inputs,
                output_artifacts=out_artifacts,
            )
            with self.assertRaises(PermissionError):
                sign_execution_telemetry_envelope(
                    **{
                        **common_sign_kwargs,
                        "verified_artifact_bundle": tampered_input_bundle,
                    }
                )

            # 4a. P1-1 (Verifier): execution_succeeded=True WITHOUT expected_input_artifacts MUST fail closed!
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=None,
                    expected_output_artifacts=out_artifacts,
                    **expected_anchors,
                )

            # 4b. P1-1 (Verifier): execution_succeeded=True WITHOUT expected_output_artifacts MUST fail closed!
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts=None,
                    **expected_anchors,
                )

            # 4c. P1-1 (Verifier): staged input bytes tampered while claimed input_digest unchanged -> MUST fail!
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=tampered_inputs,
                    expected_output_artifacts=out_artifacts,
                    **expected_anchors,
                )

            # 4d. P1-1 (Verifier): missing input file while claimed input_digest unchanged -> MUST fail!
            missing_input = {"dataset/train.csv": DATASET_INPUT_ARTIFACTS["dataset/train.csv"]}
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=missing_input,
                    expected_output_artifacts=out_artifacts,
                    **expected_anchors,
                )

            # 5. P1-1 (Verifier): missing output file in expected_output_artifacts -> MUST fail
            missing_file = {"logs/run.txt": out_artifacts["logs/run.txt"]}
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts=missing_file,
                    **expected_anchors,
                )

            # 6. P1-1 (Verifier): replaced file with DIFFERENT size_bytes -> MUST fail
            wrong_size_bytes = dict(out_artifacts)
            wrong_size_bytes["logs/run.txt"] = out_artifacts["logs/run.txt"] + b"extra"
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts=wrong_size_bytes,
                    **expected_anchors,
                )

            # 7. P1-1 (Verifier): replaced file with SAME size_bytes but different SHA-256 -> MUST fail
            same_size_tamper = dict(out_artifacts)
            orig_log = out_artifacts["logs/run.txt"]
            same_size_tamper["logs/run.txt"] = b"X" + orig_log[1:]
            self.assertEqual(len(same_size_tamper["logs/run.txt"]), len(orig_log))
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts=same_size_tamper,
                    **expected_anchors,
                )

            # 8. P1-1 (Failed execution): execution_succeeded=False (CRASH/non-zero exit) verifies cleanly
            # without output artifacts and NEVER returns execution_succeeded=True!
            failed_telem = sign_execution_telemetry_envelope(
                **{
                    **common_sign_kwargs,
                    "execution_id": "EXEC-S3A-CRASH",
                    "termination_reason": "CRASH",
                    "exit_status": 137,
                    "execution_succeeded": False,
                    "output_digest": jcs_sha256([]),
                    "artifact_manifests": [],
                    "resource_usage": {
                        "wall_seconds": 3.0,
                        "cpu_seconds": 2.5,
                        "peak_memory_mb": 256.0,
                        "output_bytes": 0,
                        "artifact_count": 0,
                    },
                }
            )
            failed_prov = build_evidence_provenance_receipt(
                project_id=ctx["spec"]["project_id"],
                subject=ctx["spec"]["experiment_id"],
                predicate="sandbox_execution_failed",
                executor_id="W5-EXECUTOR-1",
                critic_id="W5-CRITIC-PENDING",
                author_id="W5-PLANNER-S3A",
                evidence_payload={
                    "execution_id": "EXEC-S3A-CRASH",
                    "experiment_id": ctx["spec"]["experiment_id"],
                    "project_id": ctx["spec"]["project_id"],
                    "executor_id": "W5-EXECUTOR-1",
                    "attestor_id": "W5-ATTESTOR-1",
                    "input_digest": DATASET_FP,
                    "output_digest": jcs_sha256([]),
                    "execution_telemetry_envelope_sha256": jcs_sha256(failed_telem),
                },
                issuer_agent_id="W5-PROVENANCE-ISSUER-1",
                issuer_private_key_seed_hex=ctx["prov_priv"],
                issued_at=FIXED_PROV_ISSUED,
            )
            failed_receipt = copy.deepcopy(receipt)
            failed_receipt["execution_id"] = "EXEC-S3A-CRASH"
            failed_receipt["exit_status"] = 137
            failed_receipt["output_digest"] = jcs_sha256([])
            failed_receipt["evidence_provenance_receipt_sha256"] = _sha(failed_prov.encode("utf-8"))
            failed_dag = verify_execution_receipt_dag(
                execution_receipt=failed_receipt,
                raw_provenance_receipt=failed_prov,
                telemetry_envelope=failed_telem,
                expected_output_artifacts=None,
                **expected_anchors,
            )
            self.assertFalse(failed_dag.execution_succeeded)
            self.assertEqual(failed_dag.termination_reason, "CRASH")
            self.assertEqual(failed_dag.exit_status, 137)

            # 9. P1-1 (Adversarial forged telemetry): telemetry signed manually claiming execution_succeeded=True
            # on exit_status=1 (bypassing signer) MUST be rejected by verify_execution_receipt_dag!
            from scientific_center.w5_execution_auth import (  # noqa: PLC0415
                TELEMETRY_DOMAIN_TAG,
                _domain_signing_bytes,
                _ed25519_sign_payload,
            )

            forged_unsigned = {k: v for k, v in failed_telem.items() if k != "signature"}
            forged_unsigned["execution_succeeded"] = True
            forged_telem = dict(forged_unsigned)
            forged_telem["signature"] = _ed25519_sign_payload(
                ctx["att_priv"],
                _domain_signing_bytes(TELEMETRY_DOMAIN_TAG, forged_unsigned),
            )
            forged_prov = build_evidence_provenance_receipt(
                project_id=ctx["spec"]["project_id"],
                subject=ctx["spec"]["experiment_id"],
                predicate="sandbox_execution_forged",
                executor_id="W5-EXECUTOR-1",
                critic_id="W5-CRITIC-PENDING",
                author_id="W5-PLANNER-S3A",
                evidence_payload={
                    "execution_id": "EXEC-S3A-CRASH",
                    "experiment_id": ctx["spec"]["experiment_id"],
                    "project_id": ctx["spec"]["project_id"],
                    "executor_id": "W5-EXECUTOR-1",
                    "attestor_id": "W5-ATTESTOR-1",
                    "input_digest": DATASET_FP,
                    "output_digest": jcs_sha256([]),
                    "execution_telemetry_envelope_sha256": jcs_sha256(forged_telem),
                },
                issuer_agent_id="W5-PROVENANCE-ISSUER-1",
                issuer_private_key_seed_hex=ctx["prov_priv"],
                issued_at=FIXED_PROV_ISSUED,
            )
            forged_receipt = copy.deepcopy(failed_receipt)
            forged_receipt["evidence_provenance_receipt_sha256"] = _sha(forged_prov.encode("utf-8"))
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=forged_receipt,
                    raw_provenance_receipt=forged_prov,
                    telemetry_envelope=forged_telem,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts={},
                    **expected_anchors,
                )

            # 10. P2: Non-canonical provenance receipt JSON (pretty-printed, even with matching hash in receipt) MUST fail!
            prov_obj = json.loads(raw_prov)
            non_canonical_prov = json.dumps(prov_obj, indent=2, sort_keys=True, ensure_ascii=False)
            self.assertNotEqual(non_canonical_prov, raw_prov)
            non_canon_receipt = copy.deepcopy(receipt)
            non_canon_receipt["evidence_provenance_receipt_sha256"] = _sha(non_canonical_prov.encode("utf-8"))
            with self.assertRaises(PermissionError):
                verify_execution_receipt_dag(
                    execution_receipt=non_canon_receipt,
                    raw_provenance_receipt=non_canonical_prov,
                    telemetry_envelope=telemetry,
                    expected_input_artifacts=DATASET_INPUT_ARTIFACTS,
                    expected_output_artifacts=out_artifacts,
                    **expected_anchors,
                )

    def test_w5_s3a_strict_static_scope_guard_and_pipeline_v1_preserved(self) -> None:
        """W5-S3-A MUST contain ZERO subprocess/shell/exec/eval imports or calls, and keep evidence_mode=='v1'."""
        src_path = ROOT / "scientific_center" / "w5_execution_auth.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
        forbidden_modules = {"subprocess", "pty", "shlex", "multiprocessing", "ctypes"}
        forbidden_builtins = {"eval", "exec", "compile"}
        forbidden_attr_calls = {"system", "popen", "spawnl", "spawnv", "Popen", "check_call", "check_output"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertNotIn(top, forbidden_modules, f"forbidden import {alias.name!r} in W5-S3-A")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                self.assertNotIn(top, forbidden_modules, f"forbidden from-import {node.module!r} in W5-S3-A")
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, forbidden_builtins, f"forbidden call {node.func.id!r} in W5-S3-A")
                elif isinstance(node.func, ast.Attribute):
                    self.assertNotIn(
                        node.func.attr,
                        forbidden_attr_calls,
                        f"forbidden attr call {node.func.attr!r} in W5-S3-A",
                    )

        if PipelineConfig is not None:
            cfg = PipelineConfig(
                query="health",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT,
            )
            self.assertEqual(cfg.evidence_mode, "v1")


if __name__ == "__main__":
    unittest.main()
