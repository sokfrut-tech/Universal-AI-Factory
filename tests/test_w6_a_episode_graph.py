"""W6-A Conformance Tests: Episode Model, W6TrustBundle, Isolated W6ExperienceStore & Hypothesis Graph (W6-01..W6-06).

Verifies all 6 canonical Stage A criteria specified in `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`:
- `W6-01`: Draft 2020-12 W6 schema validation (`cognitive_episode`, `hypothesis_graph_edge`,
  `preregistered_prediction`), closed `additionalProperties: false`, unified nullable optional fields,
  conditional binary vs continuous schema validation, and `UPKB/tools/validate_upkb.py` PASS with zero edits to `w5/*`.
- `W6-02`: `W6ExperienceStore` isolation — SQLite WAL, append-only hash-chain, symlink/reparse-point guard,
  and fail-closed rejection of real `0001–0006` authoritative UPKB DB with ZERO bytes modified.
- `W6-03`: `CognitiveEpisodeManager` full FSM enforcement (including segregated `CLOSED_REFUTED`,
  `CLOSED_ABSTAINED`, and stage-specific `CLOSED_OPERATIONAL_FAILURE` from `OPEN` through `OUTCOME_RECORDED`)
  plus rejection of all forbidden transitions.
- `W6-04`: Cryptographic pre-registration (`W6-I04`) — signed `PreRegisteredPrediction v1` (`signed_prediction_digest`
  covering signature + key ID + algorithm + `committed_at`) bound into frozen `ExperimentSpec.protocol.steps` ->
  `protocol_digest` -> signed W5 `ExecutionAuthorization` & `ExecutionTelemetryEnvelope v2`; rejects backdating,
  post-authorization signing of a pre-committed unsigned draft, missing tokens, and wrong timestamps.
- `W6-05`: `HypothesisGraphEngine` & `W6TrustBundle` — typed edges, DAG acyclicity on `SUPERSEDES`/`DEPENDS_ON`,
  project isolation (`W6-I01`), anti-echo-chamber zero repetition weight (`W6-I03`, 10x repeated claim -> 0.0 gain),
  role separation (`assert_disjoint_w6_roles`), and hard ban on `SUPPORTS`/`REFUTES` from `CLOSED_OPERATIONAL_FAILURE`.
- `W6-06`: Crash recovery & tamper detection (`W6-I11`) — interrupted episode deterministic replay, direct SQLite
  tamper detection after dropping triggers, `UPKB/SCHEMA/checkpoint.schema.json`-valid checkpoint export,
  and honest `full_store_rollback_protected=False` / `external_anti_rollback=False`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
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
    W5_S3_HANDLER_V2_TOOL_REGISTRY,
    CognitiveEpisodeManager,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    HypothesisGraphEngine,
    OriginIdentity,
    PipelineConfig,
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    W6ExperienceStore,
    W6TrustBundle,
    assert_disjoint_w6_roles,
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
    sign_execution_telemetry_envelope,
    sign_preregistered_prediction,
    validate_w6_contract,
    verify_preregistered_prediction,
    verify_preregistration_before_execution,
)
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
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
        "now_iso": fmt(now),
    }
    w5_keys = _make_s5_keys(_make_key_bundle())
    s3_tb = _make_s3_trust_bundle(
        w5_keys,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        revocation_snapshot_observed_at=ts["rev_obs"],
    )
    s4_tb, _ = _make_s4_trust_bundle(
        w5_keys,
        s3_tb,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        revocation_snapshot_observed_at=ts["rev_obs"],
    )
    s5_tb, _ = _make_s5_trust_bundle(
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
    return {
        "ts": ts,
        "w5_keys": w5_keys,
        "w6_keys": w6_keys,
        "s3_tb": s3_tb,
        "s4_tb": s4_tb,
        "s5_tb": s5_tb,
        "w6_tb": w6_tb,
        "w6_roots": w6_roots,
    }


def _build_w5_spec_auth_telemetry_for_prediction(
    *,
    env: dict[str, Any],
    work_dir: Path,
    signed_prediction_digest: str,
    project_id: str = "UNIVERSAL_AI_FACTORY",
    execution_succeeded: bool = True,
    execution_id: str = "EXEC-W6A-1",
) -> dict[str, Any]:
    ts = env["ts"]
    w5_keys = env["w5_keys"]
    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question="Does W6-A episode pre-registration bind into frozen W5 protocol_digest?",
            project_id=project_id,
            allowed_projects=frozenset({project_id}),
            domains=("technological",),
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=({"criterion_id": "SC-W6A", "metric": "holdout_f1", "threshold": 0.55, "direction": "gte"},),
            budget={"max_wall_seconds": 60.0, "max_experiments": 2, "max_cost_usd": 0.0},
            created_by="W5-PLANNER-1",
            seed=101,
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
            seed=101,
            assembled_at=ts["asm_ts"],
        )
    ).bundle

    ds_files = {"data/sample.csv": b"ts,x,y,entity_id,domain\n1,0.9,1,E1,technological\n"}
    ds_man, ds_fp = compute_canonical_dataset_manifest(ds_files)
    tool_params = {
        "holdout_fraction": 0.25,
        "min_train_rows": 4,
        "min_holdout_rows": 4,
        "negative_control_mode": "shuffled_labels",
        "primary_metric_id": "MET-F1",
        "brier_metric_id": "MET-BRIER",
        "negative_control_id": "CTRL-NEG-W6A",
        "ood_max_z_score": 3.5,
        "ood_range_margin": 0.25,
    }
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
            steps=(
                f"Declarative chronological holdout v2 protocol with preregistered_prediction_digest={signed_prediction_digest}",
            ),
            controls=(
                {
                    "control_id": "CTRL-NEG-W6A",
                    "control_kind": "negative_control",
                    "description": "Pre-declared negative_control_mode=shuffled_labels.",
                },
            ),
            metrics=(
                {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                {"metric_id": "MET-BRIER", "name": "brier_score", "unit": "ratio", "primary": False},
            ),
            dataset_fingerprint=ds_fp,
            budget={"max_wall_seconds": 30.0, "max_memory_mb": 384, "max_cost_usd": 0.0},
            stop_conditions=("wall_seconds_exceeded",),
            seed=101,
            allowlisted_tool_id=HANDLER_V2_TOOL_ID,
            tool_parameters=tool_params,
        )
    ).spec

    rp = PlatformResourcePolicy(
        max_wall_seconds=45.0,
        max_memory_mb=512,
        max_cost_usd=0.0,
        max_cpu_seconds=30.0,
        max_processes=16,
        max_input_bytes=10 * 1024 * 1024,
        max_output_bytes=10 * 1024 * 1024,
    )
    man = build_execution_binding_manifest(
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        experiment_spec=spec,
        tool_registry=W5_S3_HANDLER_V2_TOOL_REGISTRY,
        tool_parameters=tool_params,
        dataset_manifest_digest=jcs_sha256(ds_man),
        attestor_id="W5-ATTESTOR-1",
        attestor_policy_digest=ATTESTOR_POL_SHA,
        sandbox_mode="isolated_tempdir",
        sandbox_policy_digest=SANDBOX_POL_SHA,
        resource_policy_digest=rp.digest(),
    )
    auth = sign_execution_authorization(
        authorization_id=f"AUTH-{execution_id}",
        nonce="11223344556677889900aabbccddeeff",
        issued_by="W5-AUTHORIZER-1",
        issued_at=ts["auth_iss"],
        expires_at=ts["auth_exp"],
        audience="factory.w5.sandbox.ci",
        executor_id="W5-EXECUTOR-1",
        manifest=man,
        max_wall_seconds=30.0,
        max_memory_mb=384,
        max_cost_usd=0.0,
        authorization_policy_digest=AUTH_POL_SHA,
        key_id=w5_keys["authorizer"]["kid"],
        authorizer_private_key_seed_hex=w5_keys["authorizer"]["priv"],
    )
    out_artifacts = {"experiment_metrics_output.json": b'{"ok":true}\n'} if execution_succeeded else {}
    art_bundle = build_verified_artifact_bundle(input_artifacts=ds_files, output_artifacts=out_artifacts)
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
            "wall_seconds": 0.2,
            "cpu_seconds": 0.1,
            "peak_memory_mb": 16.0,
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
            "os": "windows" if sys.platform == "win32" else "linux",
            "backend_id": "windows-appcontainer-job-v1" if sys.platform == "win32" else "linux-bwrap-v1",
            "sandbox_mode": "isolated_tempdir",
            "trust_tier": "ci_same_host_supervisor",
            "external_anti_rollback": False,
            "enforced_controls": ["network_isolation"],
            "unenforced_controls": ["external_anti_rollback"],
        },
        key_id=w5_keys["attestor"]["kid"],
        attestor_private_key_seed_hex=w5_keys["attestor"]["priv"],
        verified_artifact_bundle=art_bundle,
    )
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
            "os": "windows" if sys.platform == "win32" else "linux",
            "runtime": "python-3.12",
            "seed": 101,
            "sandbox_mode": "isolated_tempdir",
        },
        "started_at": ts["started_at"],
        "finished_at": ts["finished_at"],
        "exit_status": 0 if execution_succeeded else 92,
        "evidence_provenance_receipt_sha256": _sha(b"prov"),
    }
    from scientific_center.w5_execution_auth import _domain_signing_bytes, _ed25519_sign_payload
    from scientific_center.w5_verification_gate import DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1

    def _sign_w5_decision(verdict: str, *, attestation_id: str | None) -> dict[str, Any]:
        unsigned = {
            "contract": "factory.w5.verification-decision-envelope",
            "contract_version": 1,
            "execution_id": execution_id,
            "experiment_id": spec["experiment_id"],
            "project_id": project_id,
            "verdict": verdict,
            "attestation_id": attestation_id,
            "verifier_agent_id": "W5-VERIFIER-1",
            "verifier_key_id": w5_keys["verifier"]["kid"],
            "signature_algorithm": "Ed25519",
            "decided_at": ts["finished_at"],
        }
        sig = _ed25519_sign_payload(
            w5_keys["verifier"]["priv"],
            _domain_signing_bytes(DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1, unsigned),
        )
        return {**unsigned, "signature": sig}

    return {
        "task": task,
        "hset": hset,
        "target_hyp": target_hyp,
        "spec": spec,
        "auth": auth,
        "telemetry": telem,
        "receipt": receipt,
        "critic_report": {"contract": "factory.w5.critic-report", "contract_version": 1, "recommendation": "APPROVE_FOR_VERIFICATION"},
        "decision_verified": _sign_w5_decision("VERIFIED", attestation_id=f"VATT-{execution_id}"),
        "decision_rejected": _sign_w5_decision("REJECTED", attestation_id=f"VATT-REJ-{execution_id}"),
        "decision_refused": _sign_w5_decision("REFUSED", attestation_id=None),
        "attestation": {"contract": "factory.w5.verification-attestation", "contract_version": 1, "verdict": "VERIFIED"},
    }


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W6-A conformance tests")
class TestW6AConformance(unittest.TestCase):
    """Canonical W6-0 Section 8.2 criteria W6-01 through W6-06."""

    # ------------------------------------------------------------------
    # W6-01: Draft 2020-12 schemas, closed additionalProperties, validate_upkb.py PASS
    # ------------------------------------------------------------------
    def test_w6_01_schemas_closed_nullable_fields_and_validate_upkb_pass(self) -> None:
        """W6-01: Draft 2020-12 W6 schemas, conditional validation, unified nullable fields, and validate_upkb.py PASS."""
        # 1. validate_upkb.py checks all 29 schemas (including 3 new w6/* and all untouched w5/*)
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed: {proc.stdout}\n{proc.stderr}")

        # 2. Verify frozen PipelineConfig.evidence_mode == "v1" and DEFAULT_TOOL_ALLOWLIST_REGISTRY untouched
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

        # 3. PreRegisteredPrediction conditional binary vs continuous + closed additionalProperties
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

        # Reject extra properties, mixed binary/continuous fields, and invalid nominal_coverage
        with self.assertRaises(ValueError):
            validate_w6_contract({**bin_pred, "rogue_field": 1})
        with self.assertRaises(ValueError):
            validate_w6_contract({**bin_pred, "target_observable": "holdout_f1"})
        with self.assertRaises(ValueError):
            validate_w6_contract({**cont_pred, "nominal_coverage": 0.73})

        # Operational failure CANNOT create SUPPORTS/REFUTES edge even at schema level
        bad_edge = {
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
            "independence_group_id": "IG-1",
            "weight_claim": 1.0,
            "created_at": env["ts"]["now_iso"],
            "edge_digest": "b" * 64,
        }
        with self.assertRaises(ValueError):
            validate_w6_contract(bad_edge)

    # ------------------------------------------------------------------
    # W6-02: Isolated W6ExperienceStore, WAL, hash-chain, symlink & authoritative-UPKB rejection
    # ------------------------------------------------------------------
    def test_w6_02_isolated_store_wal_symlink_and_authoritative_upkb_rejection(self) -> None:
        """W6-02: W6ExperienceStore rejects authoritative 0001-0006 UPKB DB with zero bytes modified & blocks symlinks."""
        with _clean_tempdir("w6_02_") as tmp:
            # 1. Real 0001-0006 authoritative UPKB DB MUST be rejected with ZERO bytes modified!
            upkb_db = tmp / "authoritative_upkb.db"
            _create_migrated_upkb_db(upkb_db)
            bytes_before = upkb_db.read_bytes()
            with self.assertRaises(PermissionError):
                W6ExperienceStore(upkb_db)
            self.assertEqual(upkb_db.read_bytes(), bytes_before)

            # 2. Foreign non-empty SQLite DB MUST be rejected with ZERO bytes modified
            foreign_db = tmp / "foreign.db"
            fconn = sqlite3.connect(str(foreign_db))
            fconn.execute("CREATE TABLE stray_table (id INTEGER PRIMARY KEY)")
            fconn.commit()
            fconn.close()
            f_before = foreign_db.read_bytes()
            with self.assertRaises(PermissionError):
                W6ExperienceStore(foreign_db)
            self.assertEqual(foreign_db.read_bytes(), f_before)

            # 3. Clean W6ExperienceStore initializes in WAL mode with append-only triggers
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

            # 4. Symlink DB path rejected fail-closed (POSIX or Windows when symlink privilege available)
            sym_path = tmp / "sym_w6.db"
            try:
                os.symlink(store_path, sym_path)
            except OSError:
                pass
            else:
                with self.assertRaises(PermissionError):
                    W6ExperienceStore(sym_path)

    # ------------------------------------------------------------------
    # W6-03: CognitiveEpisodeManager full FSM + segregated operational vs scientific negative outcomes
    # ------------------------------------------------------------------
    def test_w6_03_episode_fsm_forbidden_transitions_and_segregated_outcomes(self) -> None:
        """W6-03: Full FSM transitions, forbidden transition blocking, and stage-specific operational failure closure."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_03_") as tmp:
            store = W6ExperienceStore(tmp / "w6_03.db")
            mgr = CognitiveEpisodeManager(
                store=store,
                w6_trust_bundle=env["w6_tb"],
                s5_trust_bundle=env["s5_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
                clock=lambda: env["ts"]["now_iso"],
            )

            # Positive full path: OPEN -> CONTEXT_RETRIEVED -> PREDICTION_PREREGISTERED -> EXPERIMENT_BOUND
            # -> OUTCOME_RECORDED -> CONTRADICTIONS_CHECKED -> LESSON_CANDIDATE_REVIEWED -> CLOSED_ARCHIVED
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
            w5 = _build_w5_spec_auth_telemetry_for_prediction(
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
                mgr.record_outcome(
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-POS",
                    experiment_spec=w5["spec"],
                    execution_authorization=w5["auth"],
                    telemetry_envelope=w5["telemetry"],
                    execution_receipt=w5["receipt"],
                    critic_report=w5["critic_report"],
                    verification_decision_envelope=w5["decision_verified"],
                    verification_attestation=w5["attestation"],
                )

            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", retrieval_digest=_sha(b"ret"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", prediction=pred)
            mgr.bind_experiment(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS",
                experiment_spec=w5["spec"], execution_authorization=w5["auth"],
            )
            # Forbidden post-hoc prediction from EXPERIMENT_BOUND!
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", prediction=pred)

            # Forged VerificationDecisionEnvelope signature MUST fail closed!
            with self.assertRaisesRegex(PermissionError, "w6_invalid_w5_decision_envelope_signature"):
                mgr.record_outcome(
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_id="EP-W603-POS",
                    experiment_spec=w5["spec"],
                    execution_authorization=w5["auth"],
                    telemetry_envelope=w5["telemetry"],
                    execution_receipt=w5["receipt"],
                    critic_report=w5["critic_report"],
                    verification_decision_envelope={**w5["decision_verified"], "signature": "0" * 128},
                    verification_attestation=w5["attestation"],
                )

            mgr.record_outcome(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="EP-W603-POS",
                experiment_spec=w5["spec"],
                execution_authorization=w5["auth"],
                telemetry_envelope=w5["telemetry"],
                execution_receipt=w5["receipt"],
                critic_report=w5["critic_report"],
                verification_decision_envelope=w5["decision_verified"],
                verification_attestation=w5["attestation"],
            )
            mgr.advance_verified_state(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", target_state="CONTRADICTIONS_CHECKED")
            mgr.advance_verified_state(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", target_state="LESSON_CANDIDATE_REVIEWED")
            closed = mgr.advance_verified_state(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-POS", target_state="CLOSED_ARCHIVED")
            self.assertEqual(closed["state"], "CLOSED_ARCHIVED")
            self.assertEqual(closed["epistemic_class"], "verified_execution_evidence")

            # Segregated Operational Failure directly from OPEN (no ExperimentSpec yet) -> CLOSED_OPERATIONAL_FAILURE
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
            # Forbidden: CLOSED_OPERATIONAL_FAILURE -> CLOSED_REFUTED or LESSON_CANDIDATE_REVIEWED
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                mgr.record_scientific_refutation(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-OPEN", failure_category="SCIENTIFIC_REFUTATION"
                )

            # Segregated Operational Failure from EXPERIMENT_BOUND (sandbox non-zero exit with telemetry v2 execution_succeeded=False)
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
            w5_fail = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred_fail["signed_prediction_digest"],
                execution_succeeded=False, execution_id="EXEC-W603-SBXFAIL",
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
            # Missing telemetry v2 MUST fail closed
            with self.assertRaisesRegex(PermissionError, "w6_operational_failure_requires_telemetry_envelope_v2"):
                mgr.record_operational_failure(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-SBX",
                    failure_category="SANDBOX_EXIT_ERROR", error_code="EXIT_92",
                )
            op_sbx = mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-OP-SBX",
                failure_category="SANDBOX_EXIT_ERROR", error_code="EXIT_92",
                telemetry_envelope=w5_fail["telemetry"], execution_receipt=w5_fail["receipt"],
            )
            self.assertEqual(op_sbx["state"], "CLOSED_OPERATIONAL_FAILURE")

            # Segregated Scientific Refutation (CLOSED_REFUTED) & Epistemic Abstention (CLOSED_ABSTAINED)
            pred_ref = sign_preregistered_prediction(
                prediction_id="PRED-W603-REF",
                episode_id="EP-W603-REF",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="beats_negative_control",
                predicted_probability=0.70,
                uncertainty_note="Refutation branch test.",
                committed_at=env["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5_ref = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred_ref["signed_prediction_digest"], execution_id="EXEC-W603-REF"
            )
            mgr.open_episode(
                episode_id="EP-W603-REF", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_ref["task"], hypothesis_set=w5_ref["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF", retrieval_digest=_sha(b"r3"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF", prediction=pred_ref)
            mgr.bind_experiment(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF", experiment_spec=w5_ref["spec"])
            mgr.record_outcome(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF",
                experiment_spec=w5_ref["spec"], execution_authorization=w5_ref["auth"],
                telemetry_envelope=w5_ref["telemetry"], execution_receipt=w5_ref["receipt"],
                critic_report=w5_ref["critic_report"], verification_decision_envelope=w5_ref["decision_rejected"],
            )
            ref_ep = mgr.record_scientific_refutation(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF", failure_category="NEGATIVE_CONTROL_FAIL"
            )
            self.assertEqual(ref_ep["state"], "CLOSED_REFUTED")
            self.assertEqual(ref_ep["epistemic_class"], "negative_experience")
            # Terminal CLOSED_REFUTED cannot transition to LESSON_CANDIDATE_REVIEWED or CLOSED_ARCHIVED
            with self.assertRaisesRegex(PermissionError, "w6_forbidden_episode_transition"):
                mgr.advance_verified_state(
                    project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W603-REF", target_state="LESSON_CANDIDATE_REVIEWED"
                )

            # Epistemic Abstention from CONTEXT_RETRIEVED
            mgr.open_episode(
                episode_id="EP-W603-ABS", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"], hypothesis_set=w5["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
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
            w5 = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["signed_prediction_digest"], execution_id="EXEC-W604-1"
            )
            # 1. Valid pre-registered binding passes cleanly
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

            # 2. Attack A (Round 2 P1-1): Binding only `prediction_payload_digest` (unsigned body) instead of
            # `signed_prediction_digest` MUST FAIL CLOSED!
            w5_unsigned_bind = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["prediction_payload_digest"], execution_id="EXEC-W604-UNSIG"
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

            # 3. Attack B: Post-hoc backdated prediction signed AFTER authorization.issued_at MUST FAIL CLOSED!
            late_pred = sign_preregistered_prediction(
                prediction_id="PRED-W604-LATE",
                episode_id="EP-W604-1",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="HYP-1",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.99,
                uncertainty_note="Post-hoc late prediction.",
                committed_at=env["ts"]["finished_at"],  # AFTER auth.issued_at and started_at!
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
            )
            w5_late = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=late_pred["signed_prediction_digest"], execution_id="EXEC-W604-LATE"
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

            # 4. Attack C: Tampered telemetry contract_version != 2 MUST FAIL CLOSED!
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
    # W6-05: HypothesisGraphEngine, W6TrustBundle, DAG, Project Isolation, Anti-Echo-Chamber
    # ------------------------------------------------------------------
    def test_w6_05_hypothesis_graph_dag_isolation_echo_chamber_and_trust_roles(self) -> None:
        """W6-05: DAG acyclicity, project isolation, 10x echo-chamber zero weight, role separation, & op-failure ban."""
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
        # Same agent ID in two roles MUST fail closed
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
            mgr = CognitiveEpisodeManager(
                store=store,
                w6_trust_bundle=env["w6_tb"],
                s5_trust_bundle=env["s5_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY", "OTHER_PROJECT"}),
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
                clock=lambda: env["ts"]["now_iso"],
            )
            graph = HypothesisGraphEngine(
                store=store,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                clock=lambda: env["ts"]["now_iso"],
            )

            w5 = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest="a" * 64, execution_id="EXEC-W605-1"
            )
            mgr.open_episode(
                episode_id="EP-W605-OK", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"], hypothesis_set=w5["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.open_episode(
                episode_id="EP-W605-OPFAIL", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"], hypothesis_set=w5["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
            )
            mgr.record_operational_failure(
                project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W605-OPFAIL",
                failure_category="PRE_CONTEXT_OPERATIONAL_ERROR", error_code="DISK_IO",
            )

            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-A", statement="Hypothesis A")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-B", statement="Hypothesis B")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-C", statement="Hypothesis C")
            graph.register_node(project_id="UNIVERSAL_AI_FACTORY", node_id="EV-NODE-1", statement="Verified evidence node")

            # 2. Project isolation: OTHER_PROJECT rejected fail-closed
            with self.assertRaisesRegex(PermissionError, "w6_project_isolation_violation"):
                graph.register_node(project_id="OTHER_PROJECT", node_id="HYP-X", statement="Foreign project")

            # 3. DAG acyclicity on SUPERSEDES: A -> B -> C ok, C -> A MUST raise ValueError!
            graph.add_edge(
                edge_id="EDGE-DAG-1", project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="HYP-A", to_node_id="HYP-B", edge_kind="SUPERSEDES",
                supporting_episode_id="EP-W605-OK", evidence_digest=_sha(b"dag1"),
                independence_group_id="IG-DAG-1", weight_claim=1.0,
            )
            graph.add_edge(
                edge_id="EDGE-DAG-2", project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="HYP-B", to_node_id="HYP-C", edge_kind="SUPERSEDES",
                supporting_episode_id="EP-W605-OK", evidence_digest=_sha(b"dag2"),
                independence_group_id="IG-DAG-2", weight_claim=1.0,
            )
            with self.assertRaisesRegex(ValueError, "w6_hypothesis_graph_cycle_forbidden"):
                graph.add_edge(
                    edge_id="EDGE-DAG-CYCLE", project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="HYP-C", to_node_id="HYP-A", edge_kind="SUPERSEDES",
                    supporting_episode_id="EP-W605-OK", evidence_digest=_sha(b"dag3"),
                    independence_group_id="IG-DAG-3", weight_claim=1.0,
                )

            # 4. Operational failure CANNOT create REFUTES or SUPPORTS edge!
            with self.assertRaisesRegex(PermissionError, "w6_operational_failure_cannot_refute_or_support"):
                graph.add_edge(
                    edge_id="EDGE-OP-REFUTE", project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1", to_node_id="HYP-A", edge_kind="REFUTES",
                    supporting_episode_id="EP-W605-OPFAIL", evidence_digest=_sha(b"opfail"),
                    independence_group_id="IG-OP-1", weight_claim=1.0,
                )

            # 5. Anti-Echo-Chamber (W6-I03): 10 repeated claims in same independence_group -> 0.0 incremental weight!
            first = graph.add_edge(
                edge_id="EDGE-ECHO-0", project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="EV-NODE-1", to_node_id="HYP-A", edge_kind="SUPPORTS",
                supporting_episode_id="EP-W605-OK", evidence_digest=_sha(b"ev-0"),
                independence_group_id="IG-MODEL-ECHO", weight_claim=0.8,
            )
            self.assertEqual(first["weight_claim"], 0.8)
            for k in range(1, 10):
                rep = graph.add_edge(
                    edge_id=f"EDGE-ECHO-{k}", project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="EV-NODE-1", to_node_id="HYP-A", edge_kind="SUPPORTS",
                    supporting_episode_id="EP-W605-OK", evidence_digest=_sha(f"ev-echo-{k}".encode("utf-8")),
                    independence_group_id="IG-MODEL-ECHO", weight_claim=0.8,
                )
                self.assertEqual(rep["weight_claim"], 0.0)

            summary = graph.compute_hypothesis_support_summary(project_id="UNIVERSAL_AI_FACTORY", node_id="HYP-A")
            self.assertEqual(summary["independent_support_groups"], 1)
            self.assertEqual(summary["effective_support_weight"], 0.8)
            self.assertEqual(summary["zero_weight_repetitions"], 9)

    # ------------------------------------------------------------------
    # W6-06: Crash Recovery, Direct SQLite Tamper Detection & Checkpoint Export
    # ------------------------------------------------------------------
    def test_w6_06_crash_recovery_sqlite_tamper_detection_and_checkpoint_export(self) -> None:
        """W6-06: Interrupted episode recovers deterministically, trigger-drop tamper is caught, checkpoint validates."""
        env = _make_w6_test_env()
        with _clean_tempdir("w6_06_") as tmp:
            store_path = tmp / "w6_06.db"
            store = W6ExperienceStore(store_path)
            mgr = CognitiveEpisodeManager(
                store=store,
                w6_trust_bundle=env["w6_tb"],
                s5_trust_bundle=env["s5_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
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
            w5 = _build_w5_spec_auth_telemetry_for_prediction(
                env=env, work_dir=tmp, signed_prediction_digest=pred["signed_prediction_digest"], execution_id="EXEC-W606-1"
            )
            mgr.open_episode(
                episode_id="EP-W606-REC", project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5["task"], hypothesis_set=w5["hset"],
                domains=("technological",), constraints=("budget_zero_usd",),
                tool_id=HANDLER_V2_TOOL_ID, tool_version=HANDLER_V2_VERSION,
                feature_schema_signature=_sha(b"5-col-csv-v2"),
                fra182_reentry_authorization_digest=_sha(b"future-fra182-auth"),
                fra182_witness_evidence_digest=_sha(b"future-fra182-witness"),
                common_identity_schema_version="1.0.0",
            )
            mgr.record_context_retrieved(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC", retrieval_digest=_sha(b"ret"))
            mgr.preregister_prediction(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC", prediction=pred)

            # Simulate crash -> INTERRUPTED_RECOVERY_PENDING, then reopen fresh store & recover!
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
            reopened_mgr = CognitiveEpisodeManager(
                store=reopened_store,
                w6_trust_bundle=env["w6_tb"],
                s5_trust_bundle=env["s5_tb"],
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
                clock=lambda: env["ts"]["now_iso"],
            )
            rec = reopened_mgr.recover_episode(project_id="UNIVERSAL_AI_FACTORY", episode_id="EP-W606-REC")
            self.assertEqual(rec.recovered_to_state, "PREDICTION_PREREGISTERED")
            self.assertFalse(rec.full_store_rollback_protected)
            self.assertFalse(rec.external_anti_rollback)
            self.assertEqual(rec.episode["fra182_reentry_authorization_digest"], _sha(b"future-fra182-auth"))
            self.assertEqual(rec.episode["common_identity_schema_version"], "1.0.0")

            # Direct SQLite tamper on materialized w6_episodes MUST be detected by verify_integrity()!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_episodes SET state = 'CLOSED_ARCHIVED' WHERE episode_id = 'EP-W606-REC'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")

            # Restore materialized state, then DROP append-only trigger & tamper w6_episode_events -> MUST be caught!
            conn = sqlite3.connect(str(store_path))
            try:
                conn.execute("UPDATE w6_episodes SET state = 'PREDICTION_PREREGISTERED' WHERE episode_id = 'EP-W606-REC'")
                conn.execute("DROP TRIGGER w6_episode_events_no_update")
                conn.execute("UPDATE w6_episode_events SET actor_id = 'EVIL-ACTOR' WHERE sequence_no = 1")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaisesRegex(PermissionError, "w6_store_integrity_tamper_detected"):
                reopened_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY")


if __name__ == "__main__":
    unittest.main()
