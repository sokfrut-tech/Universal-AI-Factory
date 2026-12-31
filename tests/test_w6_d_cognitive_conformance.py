"""W6-D Independent Cognitive Conformance Benchmarks & Live 24-Node Matrix (W6-19..W6-24).

Implements all 6 canonical Stage D criteria specified in
`docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md` plus live
isolated execution of ALL 24 unique W6 nodes (`W6-01`..`W6-24`) from committed Git `HEAD`:
- `W6-19`: End-to-end cognitive benchmark (positive retrieval + analogy distinction +
  contradiction detection/resolution + strictly segregated calibration) driven strictly by
  **live real OS sandbox `W5-S3 Handler v2` receipts** (Linux `bubblewrap` / Windows
  `AppContainer`, zero synthetic receipts, mandatory capability probes, source pins,
  `verify_execution_receipt_dag()`, and `verify_handler_v2_evidence_diagnostics()`).
- `W6-20`: End-to-end adversarial benchmark: 10x anti-echo-chamber (0 confidence gain),
  backdated/post-hoc prediction rejection (`W6-I04`), operational-failure non-refutation,
  and refuted-approach anti-repeat enforcement with persisted signed `W6ProtocolRevision`.
- `W6-21`: End-to-end crash-recovery continuity benchmark across freshly reopened
  `W6ExperienceStore` & `W6MemoryStore` restoring exact hypothesis graph, pending outbox
  reconciliation, contradictions, calibration snapshots, signed protocol revisions,
  interrupted episode recovery, checkpoint export, and pending review stages while
  reporting honest `full_store_rollback_protected=False` and `external_anti_rollback=False`.
- `W6-22`: Dual-path live OS sandbox governance handoff (zero synthetic receipts):
  - Path A (Positive): live OS sandbox `W5-S3 Handler v2` -> `W5-S4 (VERIFIED)` ->
    `W6` `CandidateLesson v1` (`APPROVED_CANDIDATE_ONLY`, `authoritative_upkb_committed=False`) ->
    `build_w5_s5_proposal_inputs_from_candidate_lesson` -> frozen `W5-S5-A` (`T10`, 0 UPKB bytes changed) ->
    frozen `W5-S5-B` (`T11` on fresh temporary migrated `0001-0006` SQLite DB, verifying
    `PublicationReceiptVerifier` + `verify_upkb_world_integrity()` PASS).
  - Path B (Fail-Closed): live OS sandbox `W5-S3 Handler v2` on OOD dataset -> honest `W5-S4`
    non-verified `ABSTAIN` -> fails closed at `LearningReviewGate`, W6->W5 adapter, and `T10`/`T11`
    with zero staging rows and zero bytes modified in temp `0001-0006` DB.
- `W6-23`: Frozen boundaries & regression verification (`UPKB_DDL_MANIFEST_V0006`=57 objects,
  `PipelineConfig.evidence_mode=="v1"`, all 3 Handler v2 literal source pins, frozen
  `DEFAULT_TOOL_ALLOWLIST_REGISTRY` exclusion, `validate_upkb.py` 33/33 PASS, and zero-byte
  UPKB rejection in `W6ExperienceStore` & `W6MemoryStore`).
- `W6-24`: Conformance matrix governance & anti-tamper (`ALL_24_W6_CRITERIA`, distinct
  64-hex `evidence_sha256` vs 40-hex `git_revision`, anti-redirection, `git_revision` mismatch,
  and zero-exemption dirty/untracked/ignored worktree rejection).
- `TestW6LiveIsolatedConformanceMatrix`: Live isolated execution of all 24 unique canonical
  nodes (`W6-01`..`W6-24`) from a single `git -c core.autocrlf=false archive <HEAD>` snapshot.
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
from unittest import mock
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scientific_center import (  # noqa: E402
    ALL_24_W6_CRITERIA,
    CANONICAL_CRITIC_CHECKS,
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    HANDLER_V2_TOOL_ID,
    HANDLER_V2_VERSION,
    PINNED_HANDLER_V2_SOURCE_SHA256,
    PINNED_LINUX_WORKER_ENTRYPOINT_SHA256,
    PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256,
    UPKB_DDL_MANIFEST_V0006,
    UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    W5_S3_HANDLER_V2_TOOL_REGISTRY,
    CognitiveEpisodeManager,
    ContradictionEngine,
    ControlledSandboxSupervisor,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceMemoryIndex,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExecutionLedgerStore,
    ExperienceQueryContext,
    ExperienceRetriever,
    ExperimentCandidate,
    ExperimentPrioritizer,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    HypothesisGraphEngine,
    IndependentCritic,
    IndependentVerificationGate,
    KnowledgeProposalEngine,
    LearningReviewGate,
    LinuxSandboxBackend,
    OriginIdentity,
    PipelineConfig,
    PlatformResourcePolicy,
    ProposalPolicy,
    PublicationPolicy,
    PublicationReceiptVerifier,
    ResearchTaskRequest,
    SourceCandidate,
    UPKBSQLBridge,
    UncertaintyCalibrator,
    VerificationGatePolicy,
    W5S4ReviewLedgerStore,
    W5S5BridgeExecutorContext,
    W5S5PublicationStagingStore,
    W6ExperienceStore,
    W6FullConformanceRecord,
    W6MemoryStore,
    W6PrimaryVerifiedW5Bundle,
    WindowsSandboxBackend,
    assert_disjoint_w6_roles,
    build_default_w6_criterion_specs,
    build_execution_binding_manifest,
    build_w5_s5_proposal_inputs_from_candidate_lesson,
    compute_canonical_dataset_manifest,
    create_signed_w6_trust_bundle,
    execute_w6_full_conformance_matrix,
    jcs_sha256,
    protocol_delta_ref_from_revision,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_preregistered_prediction,
    sign_publication_authorization,
    sign_source_actor_provenance,
    validate_handler_v2_experiment_spec,
    verify_execution_receipt_dag,
    verify_handler_v2_evidence_diagnostics,
    verify_handler_v2_source_pin,
    verify_preregistration_before_execution,
    verify_protocol_revision,
    verify_upkb_world_integrity,
)
from scientific_center.w5_independent_critic import CriticPolicy  # noqa: E402
from scientific_center.w5_linux_sandbox import _verify_linux_worker_entrypoint_bytes  # noqa: E402
from scientific_center.w5_windows_sandbox import _verify_windows_worker_entrypoint_bytes  # noqa: E402
from test_w5_s3_handler_v2_e2e import (  # noqa: E402
    _clean_v2_dataset,
    _csv_bytes,
    _default_v2_params,
    _make_live_trust_stack,
    _run_s4_review_and_gate,
)
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
    CRITIC_CODE_REV,
    SANDBOX_POL_SHA,
    _make_key_bundle,
    _sha,
)
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    _create_migrated_upkb_db,
    _make_s5_keys,
)
from test_w5_s5b_publication_bridge import (  # noqa: E402
    G5_PROOF_SHA,
    G6_PROOF_SHA,
    _seed_upkb_project_and_verifier,
)
from test_w5_s5c_promotion_gate import _clean_tempdir  # noqa: E402
from test_w6_a_episode_graph import _make_w6_role_keys  # noqa: E402
from test_w6_c_calibration_prioritizer import (  # noqa: E402
    _make_w6c_stack,
    _seed_w6_episode,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None
HV2_FEATURE_SCHEMA_SIG = _sha(b"handler_v2_5col_csv_ts_x_y_entity_id_domain")


def _get_node_status(db_path: Path, project_id: str, node_id: str) -> str:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON;")
        row = conn.execute(
            "SELECT status FROM w6_hypothesis_nodes WHERE project_id = ? AND node_id = ?",
            (project_id, node_id),
        ).fetchone()
        assert row is not None, f"Node not found: {project_id}/{node_id}"
        return str(row[0])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Live OS Sandbox Capability, Pin & Single-Receipt Helpers (ZERO Synthetic!)
# ---------------------------------------------------------------------------


def _assert_real_os_sandbox_available_and_pins_valid(test_case: unittest.TestCase) -> str:
    """Mandatorily verify real OS sandbox driver + all 3 literal Handler v2 source pins.

    FAILS CLOSED if the OS sandbox driver is unavailable (ZERO skips/mocks/fallbacks).
    """
    handler_sha = verify_handler_v2_source_pin()
    test_case.assertEqual(handler_sha, PINNED_HANDLER_V2_SOURCE_SHA256)
    test_case.assertEqual(_verify_linux_worker_entrypoint_bytes(), PINNED_LINUX_WORKER_ENTRYPOINT_SHA256)
    test_case.assertEqual(_verify_windows_worker_entrypoint_bytes(), PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256)

    if sys.platform == "linux":
        caps = LinuxSandboxBackend().probe_capabilities()
        test_case.assertTrue(
            caps.available,
            f"Real Linux bubblewrap sandbox MUST be available (zero fallback): {caps.reason}",
        )
        return caps.backend_id
    if sys.platform == "win32":
        caps = WindowsSandboxBackend().probe_capabilities()
        test_case.assertTrue(
            caps.available,
            f"Real Windows AppContainer sandbox MUST be available (zero fallback): {caps.reason}",
        )
        return caps.backend_id
    raise AssertionError(f"Unsupported platform for live OS sandbox W6-D benchmark: {sys.platform!r}")


def _make_live_w6_and_w5_env() -> dict[str, Any]:
    """Create strictly disjoint Ed25519 key bundles & signed trust bundles for W5-S3..S5 + W6."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    fmt = lambda dt: dt.isoformat().replace("+00:00", "Z")
    ts = {
        "task_ts": fmt(now - timedelta(minutes=20)),
        "obs_ts": fmt(now - timedelta(minutes=16)),
        "asm_ts": fmt(now - timedelta(minutes=14)),
        "tb_iss": fmt(now - timedelta(minutes=12)),
        "rev_obs": fmt(now - timedelta(minutes=10)),
        "pred_ts": fmt(now - timedelta(minutes=8)),
        "auth_iss": fmt(now - timedelta(minutes=4)),
        "now_iso": fmt(now + timedelta(minutes=5)),
        "auth_exp": fmt(now + timedelta(minutes=45)),
        "tb_exp": fmt(now + timedelta(hours=2)),
    }
    w5_keys = _make_s5_keys(_make_key_bundle())
    trust = _make_live_trust_stack(w5_keys, ts)

    w6_keys = _make_w6_role_keys()
    w6_tb, _w6_roots = create_signed_w6_trust_bundle(
        s5_trust_bundle_digest=trust["s5_tb"].bundle_digest,
        trust_bundle_version="w6-tb-live-d-1.0.0",
        trust_bundle_epoch=1,
        issued_at=ts["tb_iss"],
        expires_at=ts["tb_exp"],
        max_age_seconds=7200.0,
        revocation_snapshot_version="w6-rev-live-d-1",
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
        s5_trust_bundle=trust["s5_tb"],
    )
    assert_disjoint_w6_roles(
        role_assignments={
            "episode_author": ("W6-EP-AUTHOR-1", w6_keys["episode_author"]["kid"]),
            "experience_synthesizer": ("W6-SYNTH-1", w6_keys["experience_synthesizer"]["kid"]),
            "learning_critic": ("W6-CRITIC-1", w6_keys["learning_critic"]["kid"]),
            "learning_verifier": ("W6-VERIFIER-1", w6_keys["learning_verifier"]["kid"]),
        },
        trust_bundle=w6_tb,
        now_iso=ts["now_iso"],
    )

    ref_critic = IndependentCritic(
        reviewer_identity="W5-CRITIC-1",
        critic_private_key_seed_hex=w5_keys["critic"]["priv"],
        trust_bundle=trust["s4_tb"],
        pinned_trust_root_pubkeys=trust["s4_roots"],
        policy=CriticPolicy(min_control_margin=0.0),
        critic_code_revision=CRITIC_CODE_REV,
    )
    return {
        "ts": ts,
        "w5_keys": w5_keys,
        "trust": trust,
        "w6_keys": w6_keys,
        "w6_tb": w6_tb,
        "ref_critic": ref_critic,
        "gate_policy": VerificationGatePolicy(),
    }


def _make_live_w6_stack(
    work_dir: Path,
    live_env: dict[str, Any],
    *,
    allowed_projects: frozenset[str] = frozenset({"UNIVERSAL_AI_FACTORY"}),
) -> dict[str, Any]:
    """Instantiate a full W6-A + W6-B + W6-C stack bound to the live W5-S3 Handler v2 trust stack."""
    exp_store = W6ExperienceStore(work_dir / "w6_live_exp.sqlite3")
    mem_store = W6MemoryStore(work_dir / "w6_live_mem.sqlite3")
    now_clock = lambda: live_env["ts"]["now_iso"]
    ep_mgr = CognitiveEpisodeManager(
        store=exp_store,
        w6_trust_bundle=live_env["w6_tb"],
        s5_trust_bundle=live_env["trust"]["s5_tb"],
        pinned_s4_trust_root_pubkeys=live_env["trust"]["s4_roots"],
        verification_gate_policy=live_env["gate_policy"],
        expected_critic_policy_digest=live_env["ref_critic"].policy.digest(),
        expected_critic_code_revision=CRITIC_CODE_REV,
        expected_evaluator_config_digest=live_env["ref_critic"].evaluator_config_digest,
        allowed_projects=allowed_projects,
        episode_author_id="W6-EP-AUTHOR-1",
        episode_author_private_key_seed_hex=live_env["w6_keys"]["episode_author"]["priv"],
        clock=now_clock,
    )
    graph = HypothesisGraphEngine(
        store=exp_store,
        w6_trust_bundle=live_env["w6_tb"],
        allowed_projects=allowed_projects,
        clock=now_clock,
    )
    mem_idx = EvidenceMemoryIndex(
        memory_store=mem_store,
        experience_store=exp_store,
        w6_trust_bundle=live_env["w6_tb"],
        s5_trust_bundle=live_env["trust"]["s5_tb"],
        allowed_projects=allowed_projects,
        synthesizer_id="W6-SYNTH-1",
        synthesizer_private_key_seed_hex=live_env["w6_keys"]["experience_synthesizer"]["priv"],
        verification_gate_policy=live_env["gate_policy"],
        clock=now_clock,
    )
    retriever = ExperienceRetriever(
        memory_index=mem_idx,
        allowed_projects=allowed_projects,
        clock=now_clock,
    )
    contra = ContradictionEngine(
        memory_index=mem_idx,
        allowed_projects=allowed_projects,
        clock=now_clock,
    )
    calibrator = UncertaintyCalibrator(
        memory_index=mem_idx,
        contradiction_engine=contra,
        allowed_projects=allowed_projects,
        synthesizer_id="W6-SYNTH-1",
        synthesizer_private_key_seed_hex=live_env["w6_keys"]["experience_synthesizer"]["priv"],
        clock=now_clock,
    )
    prioritizer = ExperimentPrioritizer(
        memory_index=mem_idx,
        contradiction_engine=contra,
        allowed_projects=allowed_projects,
        clock=now_clock,
    )
    review_gate = LearningReviewGate(
        memory_index=mem_idx,
        contradiction_engine=contra,
        allowed_projects=allowed_projects,
        clock=now_clock,
    )
    return {
        "env": live_env,
        "exp_store": exp_store,
        "mem_store": mem_store,
        "ep_mgr": ep_mgr,
        "graph": graph,
        "mem_idx": mem_idx,
        "retriever": retriever,
        "contra": contra,
        "calibrator": calibrator,
        "prioritizer": prioritizer,
        "review_gate": review_gate,
        "registered_nodes": set(),
    }


def _leakage_v2_dataset(*, domain: str = "technological", rel_path: str = "data/chronological_v2.csv") -> dict[str, bytes]:
    """Build a 5-column CSV with real train/holdout entity overlap (causes real Handler v2 leakage FAIL)."""
    rows: list[tuple[Any, Any, Any, str, str]] = []
    for i in range(1, 25):
        y = i % 2
        x = round((0.86 + (i % 5) * 0.02) if y == 1 else (0.10 + (i % 5) * 0.02), 4)
        rows.append((i, f"{x:.4f}", y, f"ENT-TR-{i:03d}", domain))
    # Holdout deliberately reuses ENT-TR-001 -> Handler v2 detects real entity_overlap leakage!
    for idx, y in enumerate([1, 0, 1, 0, 1, 0, 1, 0], start=1):
        x = round((0.91 - (idx % 3) * 0.01) if y == 1 else (0.11 + (idx % 3) * 0.01), 4)
        ent = "ENT-TR-001" if idx == 1 else f"ENT-HO-{idx:03d}"
        rows.append((24 + idx, f"{x:.4f}", y, ent, domain))
    return {rel_path: _csv_bytes(rows)}


def _run_live_os_sandbox_handler_v2_w6_episode(
    test_case: unittest.TestCase,
    *,
    stack: dict[str, Any],
    work_dir: Path,
    episode_id: str,
    prediction_id: str,
    execution_id: str,
    node_id: str,
    dataset_files: dict[str, bytes],
    nonce_hex: str,
    seed: int,
    domains: tuple[str, ...] = ("technological",),
    predicted_probability: float = 0.85,
    protocol_note: str = "Declarative chronological holdout v2 protocol with real leakage and OOD diagnostics.",
    negative_control_mode: str = "shuffled_labels",
) -> dict[str, Any]:
    """Execute ONE full live OS sandbox Handler v2 run -> W5-S4 -> W6 Episode + Memory Index.

    ZERO synthetic execution receipts:
    1. Signs PreRegisteredPrediction BEFORE ExperimentSpec creation (`W6-I04`).
    2. Embeds `preregistered_prediction_digest=<64-hex>` into `ExperimentSpec.protocol.steps`.
    3. Runs real `ControlledSandboxSupervisor` (`bubblewrap` on Linux / `AppContainer` on Windows).
    4. Independently verifies `verify_execution_receipt_dag()` AND `verify_handler_v2_evidence_diagnostics()`.
    5. Runs real `IndependentCritic` + `IndependentVerificationGate`.
    6. Records outcome into `CognitiveEpisodeManager` and indexes into `EvidenceMemoryIndex`.
    """
    live_env = stack["env"]
    ts = live_env["ts"]
    w5_keys = live_env["w5_keys"]
    trust = live_env["trust"]
    w6_keys = live_env["w6_keys"]
    ep_mgr: CognitiveEpisodeManager = stack["ep_mgr"]
    graph: HypothesisGraphEngine = stack["graph"]
    mem_idx: EvidenceMemoryIndex = stack["mem_idx"]
    project_id = "UNIVERSAL_AI_FACTORY"

    if (project_id, node_id) not in stack["registered_nodes"]:
        graph.register_node(
            project_id=project_id,
            node_id=node_id,
            statement=f"Live OS sandbox Handler v2 hypothesis node {node_id}.",
        )
        stack["registered_nodes"].add((project_id, node_id))

    # 1. W5-S1 Read-Only Planning + W5-S2 Evidence Routing
    run_dir = work_dir / f"live_{execution_id}"
    ds_dir = run_dir / "dataset_src"
    for rel, raw in dataset_files.items():
        p = ds_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    ds_manifest_obj, ds_fp = compute_canonical_dataset_manifest(dataset_files)

    s1 = run_w5_s1_readonly_slice(
        ResearchTaskRequest(
            question=f"Does chronological holdout v2 beat negative control ({execution_id})?",
            project_id=project_id,
            allowed_projects=frozenset({project_id}),
            domains=domains,
            out_of_scope=("production_writes",),
            constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
            success_criteria=(
                {
                    "criterion_id": "SC-W6D-F1",
                    "metric": "holdout_f1",
                    "threshold": 0.55,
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
                    project_id=project_id,
                    source_type="paper",
                    canonical_uri=f"https://doi.org/10.1234/factory.w6d.{execution_id.lower()}",
                    observed_at=ts["obs_ts"],
                    content_sha256=_sha(f"src:{execution_id}".encode("utf-8")),
                    license_id="CC-BY-4.0",
                    origin=OriginIdentity(
                        kind="doi",
                        identifier=f"10.1234/factory.w6d.{execution_id.lower()}",
                    ),
                ),
            ),
            evidence_items=(
                EvidenceItemCandidate(
                    evidence_id=f"EV-{execution_id}",
                    source_id=f"SRC-{execution_id}",
                    evidence_role="supports",
                    excerpt="Real OS sandbox Handler v2 chronological holdout evaluation.",
                    locator="sec:w6d",
                    artifact_sha256=_sha(f"ev:{execution_id}".encode("utf-8")),
                    hypothesis_id=target_hyp,
                ),
            ),
            seed=seed,
            assembled_at=ts["asm_ts"],
        )
    ).bundle

    # 2. Open W6 Episode -> Retrieve Context -> Cryptographically Pre-Register Prediction BEFORE ExperimentSpec!
    ep_mgr.open_episode(
        episode_id=episode_id,
        project_id=project_id,
        research_task=task,
        hypothesis_set=hset,
        domains=domains,
        constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
        tool_id=HANDLER_V2_TOOL_ID,
        tool_version=HANDLER_V2_VERSION,
        feature_schema_signature=HV2_FEATURE_SCHEMA_SIG,
    )
    ep_mgr.record_context_retrieved(
        project_id=project_id,
        episode_id=episode_id,
        retrieval_digest=_sha(f"retrieval:{episode_id}".encode("utf-8")),
    )
    signed_pred = sign_preregistered_prediction(
        prediction_id=prediction_id,
        episode_id=episode_id,
        project_id=project_id,
        hypothesis_id=node_id,
        prediction_kind="binary_event_probability",
        target_observable="criterion_met",
        predicted_probability=predicted_probability,
        uncertainty_note=f"Live OS sandbox Handler v2 pre-registered prediction for {episode_id}.",
        committed_at=ts["pred_ts"],
        episode_author_id="W6-EP-AUTHOR-1",
        episode_author_private_key_seed_hex=w6_keys["episode_author"]["priv"],
    )
    ep_mgr.preregister_prediction(
        project_id=project_id,
        episode_id=episode_id,
        prediction=signed_pred,
    )

    # 3. Schedule Handler v2 ExperimentSpec embedding preregistered_prediction_digest -> Manifest -> Authorization
    params = _default_v2_params(negative_control_mode=negative_control_mode)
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
                protocol_note,
                f"preregistered_prediction_digest={signed_pred['signed_prediction_digest']}",
            ),
            controls=(
                {
                    "control_id": str(params["negative_control_id"]),
                    "control_kind": "negative_control",
                    "description": f"Pre-declared negative control with negative_control_mode={negative_control_mode}.",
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
        max_output_bytes=10 * 1024 * 1024,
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
        key_id=w5_keys["authorizer"]["kid"],
        authorizer_private_key_seed_hex=w5_keys["authorizer"]["priv"],
    )
    ep_mgr.bind_experiment(
        project_id=project_id,
        episode_id=episode_id,
        experiment_spec=spec,
        execution_authorization=auth,
    )

    # 4. Execute LIVE inside Real OS Sandbox (`bubblewrap` on Linux / `AppContainer` on Windows)
    supervisor = ControlledSandboxSupervisor(
        ledger=ExecutionLedgerStore(run_dir / "s3_ledger.sqlite3"),
        trust_bundle=trust["s3_tb"],
        tool_registry=W5_S3_HANDLER_V2_TOOL_REGISTRY,
        platform_policy=res_policy,
        audience="factory.w5.sandbox.ci",
        executor_id="W5-EXECUTOR-1",
        attestor_id="W5-ATTESTOR-1",
        attestor_key_id=w5_keys["attestor"]["kid"],
        attestor_private_key_seed_hex=w5_keys["attestor"]["priv"],
        provenance_issuer_id="W5-PROV-ISSUER-1",
        provenance_issuer_private_key_seed_hex=w5_keys["provenance_issuer"]["priv"],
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
    test_case.assertTrue(s3_res.execution_succeeded, f"Real OS sandbox run failed: {s3_res}")
    out_artifacts = dict(s3_res.sandbox_result.output_artifacts)

    # 5. Mandatory Cryptographic Pre-Registration Check (`W6-I04`) + Receipt DAG + Handler v2 Diagnostics Verifier!
    verify_preregistration_before_execution(
        prediction=signed_pred,
        experiment_spec=spec,
        execution_authorization=auth,
        telemetry_envelope=s3_res.telemetry_envelope,
        execution_receipt=s3_res.execution_receipt,
        w6_trust_bundle=live_env["w6_tb"],
        s5_trust_bundle=trust["s5_tb"],
        now_iso=ts["now_iso"],
    )
    dag_ver = verify_execution_receipt_dag(
        execution_receipt=s3_res.execution_receipt,
        raw_provenance_receipt=s3_res.raw_provenance_receipt,
        telemetry_envelope=s3_res.telemetry_envelope,
        trust_bundle=trust["s3_tb"],
        reference_time=ts["now_iso"],
        expected_project_id=project_id,
        expected_experiment_id=spec["experiment_id"],
        expected_executor_id="W5-EXECUTOR-1",
        expected_attestor_id="W5-ATTESTOR-1",
        expected_experiment_spec_digest=manifest["experiment_spec_digest"],
        expected_protocol_digest=manifest["protocol_digest"],
        expected_tool_registry_digest=manifest["tool_registry_digest"],
        expected_authorization_digest=jcs_sha256(auth),
        expected_input_digest=s3_res.execution_receipt["input_digest"],
        expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        expected_input_artifacts=dataset_files,
        expected_output_artifacts=out_artifacts,
    )
    test_case.assertEqual(dag_ver.execution_id, execution_id)

    hv2_diag = verify_handler_v2_evidence_diagnostics(
        research_task=task,
        experiment_spec=spec,
        tool_parameters=params,
        execution_receipt=s3_res.execution_receipt,
        telemetry_envelope=s3_res.telemetry_envelope,
        input_artifacts=dataset_files,
        output_artifacts=out_artifacts,
    )
    test_case.assertTrue(hv2_diag.verified)
    test_case.assertEqual(hv2_diag.handler_source_sha256, PINNED_HANDLER_V2_SOURCE_SHA256)

    # 6. Sign W5 Provenance + Run Real W5-S4 IndependentCritic & IndependentVerificationGate
    src_prov = sign_source_actor_provenance(
        evidence_bundle=bundle,
        entries=[
            {
                "source_id": src["source_id"],
                "content_sha256": src["content_sha256"],
                "source_actor_id": "W5-W6D-SRC-ACTOR-1",
                "actor_role": "source_author",
            }
            for src in bundle["sources"]
        ],
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=w5_keys["provenance_issuer"]["priv"],
        issued_at=ts["asm_ts"],
    )
    rec_prov = sign_execution_recording_provenance(
        execution_receipt=s3_res.execution_receipt,
        raw_provenance_receipt=s3_res.raw_provenance_receipt,
        recording_actor_id="W5-W6D-RECORDER-1",
        recorded_at=s3_res.execution_receipt["finished_at"],
        issuer_agent_id="W5-PROV-ISSUER-1",
        issuer_private_key_seed_hex=w5_keys["provenance_issuer"]["priv"],
    )
    run_bundle = {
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
        "output_artifacts": out_artifacts,
        "dataset_fingerprint": ds_fp,
        "hv2_diag": hv2_diag,
    }
    critic, critic_res, gate, gate_res = _run_s4_review_and_gate(
        run=run_bundle,
        keys=w5_keys,
        trust=trust,
        work_dir=run_dir,
        critic_report_id=f"CRIT-{execution_id}",
        min_control_margin=0.0,
    )

    # 7. Record Outcome into W6 CognitiveEpisodeManager & Index into EvidenceMemoryIndex
    ep = ep_mgr.record_outcome(
        project_id=project_id,
        episode_id=episode_id,
        execution_authorization=auth,
        execution_receipt=s3_res.execution_receipt,
        telemetry_envelope=s3_res.telemetry_envelope,
        verification_decision_envelope=gate_res.decision_envelope,
        verification_attestation=gate_res.verification_attestation,
        research_task=task,
        hypothesis_set=hset,
        evidence_bundle=bundle,
        experiment_spec=spec,
        manifest=manifest,
        raw_provenance_receipt=s3_res.raw_provenance_receipt,
        source_actor_provenance=src_prov,
        recording_provenance=rec_prov,
        critic_report=critic_res.critic_report,
        critic_review_envelope=critic_res.critic_review_envelope,
        expected_input_digest=s3_res.execution_receipt["input_digest"],
        expected_output_digest=s3_res.execution_receipt["output_digest"],
        input_artifacts=dataset_files,
        output_artifacts=out_artifacts,
    )

    verdict = gate_res.decision_envelope["verdict"]
    if hv2_diag.evidence_diagnostics["leakage_diagnostics"]["split_leakage_detected"]:
        test_case.assertNotEqual(verdict, "VERIFIED")
        ep = ep_mgr.record_scientific_refutation(
            project_id=project_id,
            episode_id=episode_id,
            failure_category="LEAKAGE",
        )
    elif hv2_diag.evidence_diagnostics["ood_diagnostics"]["out_of_distribution"]:
        test_case.assertNotEqual(verdict, "VERIFIED")
        ep = ep_mgr.record_epistemic_abstention(
            project_id=project_id,
            episode_id=episode_id,
            failure_category="OOD",
        )

    indexed = mem_idx.index_episode(
        project_id=project_id,
        episode_id=episode_id,
        target_hypothesis_id=node_id,
        execution_receipt=s3_res.execution_receipt,
        telemetry_envelope=s3_res.telemetry_envelope,
        verification_decision_envelope=gate_res.decision_envelope,
        verification_attestation=gate_res.verification_attestation,
        evidence_bundle=bundle,
        critic_report=critic_res.critic_report,
        critic_review_envelope=critic_res.critic_review_envelope,
        raw_provenance_receipt=s3_res.raw_provenance_receipt,
        metrics_output_bytes=out_artifacts.get("experiment_metrics_output.json"),
        handler_v2_research_task=task,
        handler_v2_experiment_spec=spec,
        handler_v2_tool_parameters=params,
        handler_v2_input_artifacts=dataset_files,
        handler_v2_output_artifacts=out_artifacts,
        expected_input_digest=s3_res.execution_receipt["input_digest"],
    )
    return {
        "prediction": signed_pred,
        "run": run_bundle,
        "critic": critic,
        "critic_res": critic_res,
        "gate": gate,
        "gate_res": gate_res,
        "episode": ep,
        "indexed": indexed,
        "hv2_diag": hv2_diag,
    }


# ---------------------------------------------------------------------------
# Canonical W6-D Acceptance Criteria (`W6-19`..`W6-24`)
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W6-D cognitive conformance benchmarks")
class TestW6DCognitiveConformance(unittest.TestCase):
    """Canonical W6-D criteria (`W6-19`..`W6-24`) under frozen W5 & W6-A/B/C boundaries."""

    # ------------------------------------------------------------------
    # W6-19: Live OS Sandbox Handler v2 End-to-End Cognitive Benchmark
    # ------------------------------------------------------------------
    def test_w6_19_live_os_sandbox_handler_v2_cognitive_benchmark(self) -> None:
        """W6-19: Real OS sandbox Handler v2 receipts -> retrieval, analogy, contradiction resolution & calibration."""
        backend_id = _assert_real_os_sandbox_available_and_pins_valid(self)
        self.assertTrue(bool(backend_id))

        with _clean_tempdir("w6_19_live_cog_") as td:
            live_env = _make_live_w6_and_w5_env()
            stack = _make_live_w6_stack(td, live_env)
            retriever: ExperienceRetriever = stack["retriever"]
            contra: ContradictionEngine = stack["contra"]
            calibrator: UncertaintyCalibrator = stack["calibrator"]

            # 1. Run 5 real VERIFIED OS sandbox Handler v2 episodes across 2 distinct domains/independence groups
            verified_ids: list[str] = []
            specs_to_run = (
                ("W6E-LIVE19-1", "W6P-LIVE19-1", "EXEC-LIVE19-1", "W6N-LIVE19-TECH", ("technological",), 301, "a1" * 16),
                ("W6E-LIVE19-2", "W6P-LIVE19-2", "EXEC-LIVE19-2", "W6N-LIVE19-TECH", ("technological",), 302, "a2" * 16),
                ("W6E-LIVE19-3", "W6P-LIVE19-3", "EXEC-LIVE19-3", "W6N-LIVE19-TECH", ("technological",), 303, "a3" * 16),
                ("W6E-LIVE19-4", "W6P-LIVE19-4", "EXEC-LIVE19-4", "W6N-LIVE19-COG", ("cognitive",), 304, "a4" * 16),
                ("W6E-LIVE19-5", "W6P-LIVE19-5", "EXEC-LIVE19-5", "W6N-LIVE19-COG", ("cognitive",), 305, "a5" * 16),
            )
            for eid, pid, xid, nid, doms, seed_v, nonce_v in specs_to_run:
                res = _run_live_os_sandbox_handler_v2_w6_episode(
                    self,
                    stack=stack,
                    work_dir=td,
                    episode_id=eid,
                    prediction_id=pid,
                    execution_id=xid,
                    node_id=nid,
                    dataset_files=_clean_v2_dataset(domain=doms[0]),
                    nonce_hex=nonce_v,
                    seed=seed_v,
                    domains=doms,
                    predicted_probability=0.90,
                )
                self.assertEqual(res["gate_res"].decision_envelope["verdict"], "VERIFIED")
                self.assertIsNotNone(res["gate_res"].verification_attestation)
                self.assertEqual(
                    set(res["critic_res"].critic_review_envelope["check_results"].keys()),
                    set(CANONICAL_CRITIC_CHECKS),
                )
                self.assertTrue(
                    all(v == "PASS" for v in res["critic_res"].critic_review_envelope["check_results"].values())
                )
                self.assertEqual(res["episode"]["state"], "OUTCOME_RECORDED")
                verified_ids.append(eid)

            # 2. Context-aware retrieval: EXACT_CONTEXT_MATCH (technological) vs PARTIAL_CONTEXT_ANALOGY (cognitive)
            ret = retriever.retrieve(
                retrieval_id="W6RET-LIVE19-1",
                query=ExperienceQueryContext(
                    project_id="UNIVERSAL_AI_FACTORY",
                    domains=("technological",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    tool_id=HANDLER_V2_TOOL_ID,
                    tool_version=HANDLER_V2_VERSION,
                    feature_schema_signature=HV2_FEATURE_SCHEMA_SIG,
                ),
            )
            by_id = {m["episode_id"]: m for m in ret["matches"]}
            exact_ids = {eid for eid, m in by_id.items() if m["match_tier"] == "EXACT_CONTEXT_MATCH"}
            analogy_ids = {eid for eid, m in by_id.items() if m["match_tier"] == "PARTIAL_CONTEXT_ANALOGY"}
            self.assertEqual(exact_ids, {"W6E-LIVE19-1", "W6E-LIVE19-2", "W6E-LIVE19-3"})
            self.assertEqual(analogy_ids, {"W6E-LIVE19-4", "W6E-LIVE19-5"})
            for aid in analogy_ids:
                an = by_id[aid]
                self.assertFalse(an["equivalence_claim"])
                self.assertGreater(len(an["context_deltas"]), 0)
                self.assertGreater(len(an["applicability_warnings"]), 0)

            # 3. Real OS sandbox leakage run -> real Critic FAIL -> CLOSED_REFUTED -> HIGH Contradiction -> CONTESTED
            ref_res = _run_live_os_sandbox_handler_v2_w6_episode(
                self,
                stack=stack,
                work_dir=td,
                episode_id="W6E-LIVE19-REFUTED",
                prediction_id="W6P-LIVE19-REFUTED",
                execution_id="EXEC-LIVE19-REFUTED",
                node_id="W6N-LIVE19-TECH",
                dataset_files=_leakage_v2_dataset(domain="technological"),
                nonce_hex="a6" * 16,
                seed=306,
                domains=("technological",),
                predicted_probability=0.90,
            )
            self.assertEqual(ref_res["episode"]["state"], "CLOSED_REFUTED")
            self.assertEqual(ref_res["episode"]["failure_category"], "LEAKAGE")
            self.assertNotEqual(ref_res["gate_res"].decision_envelope["verdict"], "VERIFIED")
            if ref_res["gate_res"].verification_attestation is not None:
                self.assertNotEqual(ref_res["gate_res"].verification_attestation["verdict"], "VERIFIED")

            detected = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_a_id="W6E-LIVE19-1",
                episode_b_id="W6E-LIVE19-REFUTED",
            )
            self.assertGreaterEqual(len(detected), 1)
            high_rec = next(c for c in detected if c["severity"] == "HIGH")
            self.assertEqual(high_rec["contradiction_kind"], "POLARITY_REVERSAL")
            self.assertEqual(
                _get_node_status(stack["exp_store"].db_path, "UNIVERSAL_AI_FACTORY", "W6N-LIVE19-TECH"),
                "CONTESTED",
            )

            # Unresolved HIGH contradiction MUST force honest INSUFFICIENT_EVIDENCE abstention in calibrator!
            snap_contested = calibrator.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-LIVE19-CONTESTED",
                episode_ids=verified_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap_contested.status, "INSUFFICIENT_EVIDENCE")
            self.assertTrue(snap_contested.abstain)
            self.assertIsNone(snap_contested.brier_score)

            # 4. Resolve HIGH contradiction using a fresh verified real OS sandbox Handler v2 run (non-destructive!)
            res_ep = _run_live_os_sandbox_handler_v2_w6_episode(
                self,
                stack=stack,
                work_dir=td,
                episode_id="W6E-LIVE19-RESOLVE",
                prediction_id="W6P-LIVE19-RESOLVE",
                execution_id="EXEC-LIVE19-RESOLVE",
                node_id="W6N-LIVE19-TECH",
                dataset_files=_clean_v2_dataset(domain="technological"),
                nonce_hex="a7" * 16,
                seed=307,
                domains=("technological",),
                predicted_probability=0.90,
                protocol_note="Deduplicated entity-isolated chronological holdout v2 protocol resolving leakage conflict.",
            )
            self.assertEqual(res_ep["gate_res"].decision_envelope["verdict"], "VERIFIED")

            resolved = contra.resolve_contradiction(
                project_id="UNIVERSAL_AI_FACTORY",
                contradiction_id=high_rec["contradiction_id"],
                resolution_status="RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
                resolving_episode_id="W6E-LIVE19-RESOLVE",
                resolution_rationale="Live OS sandbox Handler v2 entity-isolated rerun confirmed clean holdout F1 without leakage.",
                experiment_spec=res_ep["run"]["experiment_spec"],
                execution_authorization=res_ep["run"]["authorization"],
                telemetry_envelope=res_ep["run"]["telemetry_envelope"],
                execution_receipt=res_ep["run"]["execution_receipt"],
                raw_provenance_receipt=res_ep["run"]["raw_provenance_receipt"],
                expected_input_digest=res_ep["run"]["execution_receipt"]["input_digest"],
                input_artifacts=res_ep["run"]["input_artifacts"],
                output_artifacts=res_ep["run"]["output_artifacts"],
            )
            self.assertEqual(resolved["resolution_status"], "RESOLVED_BY_DISCRIMINATING_EXPERIMENT")
            self.assertEqual(
                _get_node_status(stack["exp_store"].db_path, "UNIVERSAL_AI_FACTORY", "W6N-LIVE19-TECH"),
                "ACTIVE",
            )

            # 5. Strictly segregated Mode A binary calibration succeeds on live OS sandbox receipts
            snap_cal = calibrator.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-LIVE19-OK",
                episode_ids=verified_ids + ["W6E-LIVE19-RESOLVE"],
                min_calibration_samples=5,
            )
            self.assertEqual(snap_cal.status, "CALIBRATED")
            self.assertFalse(snap_cal.abstain)
            self.assertEqual(snap_cal.sample_count, 6)
            self.assertGreaterEqual(snap_cal.independence_group_count, 2)
            self.assertIsNotNone(snap_cal.brier_score)
            self.assertIsNotNone(snap_cal.ece)
            self.assertIsNotNone(snap_cal.overconfidence_gap)
            self.assertIsNone(snap_cal.mae)
            self.assertIsNone(snap_cal.rmse)
            self.assertIsNone(snap_cal.empirical_coverage)

            # Mixed-kind segregation: feeding binary episodes into continuous snapshot MUST fail closed!
            with self.assertRaisesRegex(PermissionError, "w6_calibration_mixed_prediction_kind_rejected"):
                calibrator.compute_continuous_snapshot(
                    project_id="UNIVERSAL_AI_FACTORY",
                    snapshot_id="W6CAL-LIVE19-MIXED-REJECT",
                    episode_ids=verified_ids,
                )

    # ------------------------------------------------------------------
    # W6-20: End-to-End Adversarial Benchmark
    # ------------------------------------------------------------------
    def test_w6_20_adversarial_echo_chamber_harking_opfail_and_antirepeat(self) -> None:
        """W6-20: Anti-echo-chamber (10x repeat = 0 gain), HARKing rejection, opfail non-refutation & anti-repeat."""
        with _clean_tempdir("w6_20_adv_") as td:
            stack = _make_w6c_stack(td)
            e = stack["env"]
            graph: HypothesisGraphEngine = stack["graph"]
            contra: ContradictionEngine = stack["contra"]
            cal: UncertaintyCalibrator = stack["calibrator"]
            prio: ExperimentPrioritizer = stack["prioritizer"]

            # Seed 5 verified calibration episodes across 2 independence groups
            cal_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-ADV-CAL-{idx}"
                _seed_w6_episode(
                    stack,
                    td,
                    episode_id=eid,
                    prediction_id=f"W6P-ADV-CAL-{idx}",
                    execution_id=f"EXEC-ADV-CAL-{idx}",
                    node_id="W6N-ADV-BASE-1" if idx <= 3 else "W6N-ADV-BASE-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=600 + idx,
                    predicted_probability=0.85,
                )
                cal_ids.append(eid)
            snap_ok = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-ADV-OK",
                episode_ids=cal_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap_ok.status, "CALIBRATED")

            # --- Attack 1: 10x Anti-Echo-Chamber (same provenance/model repeats -> 0 confidence/group gain) ---
            graph.register_node(
                project_id="UNIVERSAL_AI_FACTORY",
                node_id="W6N-ADV-SRC",
                statement="Primary supporting observation node.",
            )
            graph.register_node(
                project_id="UNIVERSAL_AI_FACTORY",
                node_id="W6N-ADV-ECHO",
                statement="Target node under 10x echo-chamber repetition attack.",
            )
            first_ep = stack["exp_store"].get_episode(project_id="UNIVERSAL_AI_FACTORY", episode_id="W6E-ADV-CAL-1")
            assert first_ep is not None
            ev_dig = str(first_ep["execution_receipt_digest"])
            graph.add_edge(
                edge_id="W6EDG-ADV-ECHO-0",
                project_id="UNIVERSAL_AI_FACTORY",
                from_node_id="W6N-ADV-SRC",
                to_node_id="W6N-ADV-ECHO",
                edge_kind="SUPPORTS",
                supporting_episode_id="W6E-ADV-CAL-1",
                weight_claim=0.80,
                evidence_digest=ev_dig,
            )
            baseline_summary = graph.compute_hypothesis_support_summary(
                project_id="UNIVERSAL_AI_FACTORY",
                node_id="W6N-ADV-ECHO",
            )
            self.assertEqual(baseline_summary["independent_support_groups"], 1)

            # Attempt 10x repeated echo claims sharing the same provenance/group -> 0 gain in independent groups or weight!
            for rep_i in range(1, 11):
                graph.add_edge(
                    edge_id=f"W6EDG-ADV-ECHO-REP-{rep_i}",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="W6N-ADV-SRC",
                    to_node_id="W6N-ADV-ECHO",
                    edge_kind="SUPPORTS",
                    supporting_episode_id="W6E-ADV-CAL-1",
                    weight_claim=0.99,
                    evidence_digest=ev_dig,
                )
            after_echo_summary = graph.compute_hypothesis_support_summary(
                project_id="UNIVERSAL_AI_FACTORY",
                node_id="W6N-ADV-ECHO",
            )
            self.assertEqual(
                after_echo_summary["independent_support_groups"],
                baseline_summary["independent_support_groups"],
            )
            self.assertAlmostEqual(
                after_echo_summary["effective_support_weight"],
                baseline_summary["effective_support_weight"],
                places=9,
            )

            # --- Attack 2: Backdated / Post-hoc Prediction (HARKing, W6-I04) ---
            live_ep = _seed_w6_episode(
                stack,
                td,
                episode_id="W6E-ADV-HARK-REF",
                prediction_id="W6P-ADV-HARK-REF",
                execution_id="EXEC-ADV-HARK-REF",
                node_id="W6N-ADV-HARK",
                domains=("technological",),
                seed=620,
                predicted_probability=0.80,
            )
            post_hoc_pred = sign_preregistered_prediction(
                prediction_id="W6P-ADV-POSTHOC",
                episode_id="W6E-ADV-HARK-REF",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="W6N-ADV-HARK",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.99,
                uncertainty_note="Post-hoc prediction signed AFTER ExecutionAuthorization.",
                committed_at=e["ts"]["now_iso"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=e["w6_keys"]["episode_author"]["priv"],
            )
            with self.assertRaises((PermissionError, ValueError)):
                verify_preregistration_before_execution(
                    prediction=post_hoc_pred,
                    experiment_spec=live_ep["bundle"]["spec"],
                    execution_authorization=live_ep["bundle"]["auth"],
                    telemetry_envelope=live_ep["bundle"]["telemetry"],
                    execution_receipt=live_ep["bundle"]["receipt"],
                    w6_trust_bundle=e["w6_tb"],
                    s5_trust_bundle=e["s5_tb"],
                    now_iso=e["ts"]["now_iso"],
                )

            # --- Attack 3: Operational Failure Non-Refutation ---
            op_res = _seed_w6_episode(
                stack,
                td,
                episode_id="W6E-ADV-OPFAIL",
                prediction_id="W6P-ADV-OPFAIL",
                execution_id="EXEC-ADV-OPFAIL",
                node_id="W6N-ADV-BASE-1",
                domains=("technological",),
                seed=630,
                predicted_probability=0.85,
                operational_failure=True,
            )
            self.assertEqual(op_res["episode"]["state"], "CLOSED_OPERATIONAL_FAILURE")
            with self.assertRaises((PermissionError, ValueError)):
                graph.add_edge(
                    edge_id="W6EDG-ADV-OPFAIL-REFUTE",
                    project_id="UNIVERSAL_AI_FACTORY",
                    from_node_id="W6N-ADV-SRC",
                    to_node_id="W6N-ADV-BASE-1",
                    edge_kind="REFUTES",
                    supporting_episode_id="W6E-ADV-OPFAIL",
                    weight_claim=0.90,
                    evidence_digest=_sha(b"opfail-not-scientific"),
                )
            # Operational failure MUST NOT create false contradiction against verified episode!
            self.assertEqual(
                contra.detect_and_record(
                    project_id="UNIVERSAL_AI_FACTORY",
                    episode_a_id="W6E-ADV-CAL-1",
                    episode_b_id="W6E-ADV-OPFAIL",
                ),
                [],
            )

            # --- Attack 4: Refuted-Approach Anti-Repeat Enforcement ---
            ref_res = _seed_w6_episode(
                stack,
                td,
                episode_id="W6E-ADV-REFUTED",
                prediction_id="W6P-ADV-REFUTED",
                execution_id="EXEC-ADV-REFUTED",
                node_id="W6N-ADV-REF",
                domains=("technological",),
                seed=640,
                predicted_probability=0.85,
                holdout_f1=0.40,
                neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            ref_fsig = str(ref_res["episode"]["context_profile"]["feature_schema_signature"])
            op_fsig = str(op_res["episode"]["context_profile"]["feature_schema_signature"])

            cand_repeat_ungrounded = ExperimentCandidate(
                candidate_id="CAND-ADV-UNGROUNDED",
                target_hypothesis_ids=("W6N-ADV-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-adv-repeat",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Try again with unpersisted fake protocol delta ref.",
                rationale_change_refs=("refuted_episode:W6E-ADV-REFUTED", f"protocol_delta:{_sha(b'fake-unpersisted')}"),
            )
            signed_rev = prio.register_protocol_revision(
                project_id="UNIVERSAL_AI_FACTORY",
                revision_id="W6PREV-ADV-001",
                refuted_episode_id="W6E-ADV-REFUTED",
                new_protocol_sig="proto-adv-fixed-v2",
                protocol_changes=({"field": "negative_control_mode", "old": "shuffled_labels", "new": "time_shifted"},),
                rationale="Switched to time-shifted negative control after W6E-ADV-REFUTED failed shuffled control.",
                author_role="experience_synthesizer",
                author_id="W6-SYNTH-1",
                author_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            verify_protocol_revision(
                signed_rev, trust_bundle=e["w6_tb"], now_iso=e["ts"]["now_iso"], expected_project_id="UNIVERSAL_AI_FACTORY"
            )
            cand_grounded = ExperimentCandidate(
                candidate_id="CAND-ADV-GROUNDED",
                target_hypothesis_ids=("W6N-ADV-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-adv-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Persisted signed protocol revision switches negative control mode after W6E-ADV-REFUTED.",
                rationale_change_refs=("refuted_episode:W6E-ADV-REFUTED", protocol_delta_ref_from_revision(signed_rev)),
            )
            cand_after_opfail = ExperimentCandidate(
                candidate_id="CAND-ADV-OPFAIL-CLEAR",
                target_hypothesis_ids=("W6N-ADV-BASE-1",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=op_fsig,
                protocol_sig="proto-adv-op-retry",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
            )
            plan = prio.prioritize(
                project_id="UNIVERSAL_AI_FACTORY",
                plan_id="W6PLAN-ADV-1",
                calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                candidates=[cand_repeat_ungrounded, cand_grounded, cand_after_opfail],
                max_budget_usd=0.0,
            )
            by_id = {r["candidate_id"]: r for r in plan["ranked_candidates"]}
            self.assertEqual(by_id["CAND-ADV-UNGROUNDED"]["anti_repeat_status"], "BLOCKED_REFUTED_NO_NEW_RATIONALE")
            self.assertEqual(by_id["CAND-ADV-GROUNDED"]["anti_repeat_status"], "ALLOWED_WITH_NEW_RATIONALE")
            self.assertEqual(by_id["CAND-ADV-OPFAIL-CLEAR"]["anti_repeat_status"], "CLEAR")

    # ------------------------------------------------------------------
    # W6-21: End-to-End Crash-Recovery Continuity Benchmark
    # ------------------------------------------------------------------
    def test_w6_21_crash_recovery_continuity_across_reopened_stores(self) -> None:
        """W6-21: Reopen fresh stores after mid-loop crash -> exact graph, outbox, calibration, revisions & reviews."""
        with _clean_tempdir("w6_21_recovery_") as td:
            stack1 = _make_w6c_stack(td)
            e = stack1["env"]

            # 1. Seed 5 verified episodes across 2 independence groups + calibrated snapshot
            cal_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-REC-{idx}"
                _seed_w6_episode(
                    stack1,
                    td,
                    episode_id=eid,
                    prediction_id=f"W6P-REC-{idx}",
                    execution_id=f"EXEC-REC-{idx}",
                    node_id="W6N-REC-A" if idx <= 3 else "W6N-REC-B",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=700 + idx,
                    predicted_probability=0.88,
                )
                cal_ids.append(eid)
            snap = stack1["calibrator"].compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-REC-1",
                episode_ids=cal_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap.status, "CALIBRATED")

            # 2. Seed refuted episode + register signed protocol revision + record contradiction with sync_graph=False (simulated crash before outbox delivery!)
            ref_res = _seed_w6_episode(
                stack1,
                td,
                episode_id="W6E-REC-REF",
                prediction_id="W6P-REC-REF",
                execution_id="EXEC-REC-REF",
                node_id="W6N-REC-CONFLICT",
                domains=("technological",),
                seed=720,
                predicted_probability=0.85,
                holdout_f1=0.40,
                neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            _seed_w6_episode(
                stack1,
                td,
                episode_id="W6E-REC-POS-CONFLICT",
                prediction_id="W6P-REC-POS-CONFLICT",
                execution_id="EXEC-REC-POS-CONFLICT",
                node_id="W6N-REC-CONFLICT",
                domains=("technological",),
                seed=721,
                predicted_probability=0.85,
                holdout_f1=0.92,
                neg_ctrl_f1=0.45,
            )
            detected = stack1["contra"].detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_a_id="W6E-REC-POS-CONFLICT",
                episode_b_id="W6E-REC-REF",
                sync_graph=False,
            )
            self.assertGreaterEqual(len(detected), 1)
            self.assertEqual(
                _get_node_status(stack1["exp_store"].db_path, "UNIVERSAL_AI_FACTORY", "W6N-REC-CONFLICT"),
                "ACTIVE",
            )
            signed_rev = stack1["prioritizer"].register_protocol_revision(
                project_id="UNIVERSAL_AI_FACTORY",
                revision_id="W6PREV-REC-1",
                refuted_episode_id="W6E-REC-REF",
                new_protocol_sig="proto-rec-recovered-v2",
                protocol_changes=({"field": "holdout_fraction", "old": "0.25", "new": "0.30"},),
                rationale="Expanded holdout window after W6E-REC-REF failed negative control.",
                author_role="experience_synthesizer",
                author_id="W6-SYNTH-1",
                author_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )

            # 3. Create mid-episode interrupted run + export checkpoint
            mid_pred = sign_preregistered_prediction(
                prediction_id="W6P-REC-MID",
                episode_id="W6E-REC-MID",
                project_id="UNIVERSAL_AI_FACTORY",
                hypothesis_id="W6N-REC-A",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.80,
                uncertainty_note="Mid-episode run interrupted right after prediction pre-registration.",
                committed_at=e["ts"]["pred_ts"],
                episode_author_id="W6-EP-AUTHOR-1",
                episode_author_private_key_seed_hex=e["w6_keys"]["episode_author"]["priv"],
            )
            sample_w5 = ref_res["bundle"]
            stack1["ep_mgr"].open_episode(
                episode_id="W6E-REC-MID",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=sample_w5["task"],
                hypothesis_set=sample_w5["hset"],
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=str(ref_res["episode"]["context_profile"]["feature_schema_signature"]),
            )
            stack1["ep_mgr"].record_context_retrieved(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="W6E-REC-MID",
                retrieval_digest=_sha(b"ret:mid"),
            )
            stack1["ep_mgr"].preregister_prediction(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="W6E-REC-MID",
                prediction=mid_pred,
            )
            stack1["ep_mgr"].mark_interrupted(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="W6E-REC-MID",
                error_code="SIMULATED_PROCESS_CRASH",
            )
            ckpt_doc, ckpt_digest = stack1["ep_mgr"].export_episode_checkpoint(
                project_id="UNIVERSAL_AI_FACTORY",
                episode_id="W6E-REC-MID",
                checkpoint_id="CKPT-W6D-REC-1",
            )
            self.assertEqual(ckpt_doc["checkpoint_id"], "CKPT-W6D-REC-1")
            self.assertEqual(len(ckpt_digest), 64)

            # 4. Leave 2 lesson reviews mid-flight (Stage 1 DRAFT_PENDING_CRITIC & Stage 2 CRITIC_REVIEWED_PENDING_VERIFIER)
            for lid in ("W6L-REC-DRAFT", "W6L-REC-CRITIC"):
                stack1["review_gate"].synthesize_draft(
                    project_id="UNIVERSAL_AI_FACTORY",
                    lesson_id=lid,
                    target_subject="world_model:recovery_v1",
                    target_predicate="survives_restart",
                    target_layer="cognitive",
                    statement=f"Crash-recovery test lesson {lid}.",
                    domains=("technological",),
                    constraints=("budget_zero_usd",),
                    out_of_scope=("production_writes",),
                    supporting_episode_ids=("W6E-REC-1", "W6E-REC-2"),
                    primary_verified_episode_id="W6E-REC-1",
                    primary_calibration_kind="binary_event_probability",
                    binary_calibration_snapshot_digest=snap.calibration_snapshot_digest,
                    synthesizer_id="W6-SYNTH-1",
                    synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
                )
            stack1["review_gate"].submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-REC-CRITIC",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Verified before simulated restart.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )

            # 5. Simulate process restart: instantiate brand-new stack from the SAME SQLite files on disk!
            del stack1
            stack2 = _make_w6c_stack(td, env=e)

            exp_int = stack2["exp_store"].verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            mem_int = stack2["mem_store"].verify_integrity(project_id="UNIVERSAL_AI_FACTORY")
            self.assertTrue(exp_int.ok)
            self.assertFalse(exp_int.full_store_rollback_protected)
            self.assertFalse(exp_int.external_anti_rollback)
            self.assertTrue(mem_int.ok)
            self.assertFalse(mem_int.full_store_rollback_protected)
            self.assertFalse(mem_int.external_anti_rollback)

            # Recover mid-episode run back to PREDICTION_PREREGISTERED
            rec_res = stack2["ep_mgr"].recover_episode(project_id="UNIVERSAL_AI_FACTORY", episode_id="W6E-REC-MID")
            self.assertEqual(rec_res.recovered_to_state, "PREDICTION_PREREGISTERED")
            self.assertFalse(rec_res.full_store_rollback_protected)
            self.assertFalse(rec_res.external_anti_rollback)

            # Reconcile pending contradiction outbox -> W6N-REC-CONFLICT transitions cleanly to CONTESTED!
            sync_rep = stack2["contra"].reconcile_pending_graph_sync(project_id="UNIVERSAL_AI_FACTORY")
            self.assertGreaterEqual(sync_rep.delivered_count, 1)
            self.assertEqual(sync_rep.remaining_pending_count, 0)
            self.assertEqual(
                _get_node_status(stack2["exp_store"].db_path, "UNIVERSAL_AI_FACTORY", "W6N-REC-CONFLICT"),
                "CONTESTED",
            )

            # Verify calibration snapshot & persisted signed protocol revision survived restart intact!
            restored_snap = stack2["calibrator"].get_verified_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                calibration_snapshot_digest=snap.calibration_snapshot_digest,
            )
            self.assertEqual(restored_snap.calibration_snapshot_digest, snap.calibration_snapshot_digest)
            self.assertEqual(restored_snap.status, "CALIBRATED")

            plan_after_restart = stack2["prioritizer"].prioritize(
                project_id="UNIVERSAL_AI_FACTORY",
                plan_id="W6PLAN-REC-AFTER-RESTART",
                calibration_snapshot_digest=restored_snap.calibration_snapshot_digest,
                candidates=[
                    ExperimentCandidate(
                        candidate_id="CAND-REC-REV",
                        target_hypothesis_ids=("W6N-REC-CONFLICT",),
                        domains=("technological",),
                        constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                        tool_id="scientific_center.chronological_holdout_eval",
                        tool_version="1.0.0",
                        feature_schema_signature=str(ref_res["episode"]["context_profile"]["feature_schema_signature"]),
                        protocol_sig="proto-rec-recovered-v2",
                        p_prior=0.50,
                        estimated_cost_usd=0.0,
                        risk_score=0.05,
                        new_rationale="Expanded holdout window persisted in signed W6ProtocolRevision before restart.",
                        rationale_change_refs=("refuted_episode:W6E-REC-REF", protocol_delta_ref_from_revision(signed_rev)),
                    )
                ],
                max_budget_usd=0.0,
            )
            self.assertEqual(
                plan_after_restart["ranked_candidates"][0]["anti_repeat_status"],
                "ALLOWED_WITH_NEW_RATIONALE",
            )

            # Verify pending lesson review stages restored accurately and can be finalized post-restart!
            pending = {r["lesson_id"]: r["lifecycle_state"] for r in stack2["review_gate"].list_pending_reviews(project_id="UNIVERSAL_AI_FACTORY")}
            self.assertEqual(pending["W6L-REC-DRAFT"], "DRAFT_PENDING_CRITIC")
            self.assertEqual(pending["W6L-REC-CRITIC"], "CRITIC_REVIEWED_PENDING_VERIFIER")

            finalized = stack2["review_gate"].verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-REC-CRITIC",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(finalized["review_verdict"], "APPROVED_CANDIDATE_ONLY")
            self.assertFalse(finalized["authoritative_upkb_committed"])

    # ------------------------------------------------------------------
    # W6-22: Dual-Path Live OS Sandbox Governance Handoff (T10 + T11)
    # ------------------------------------------------------------------
    def test_w6_22_dual_path_live_os_sandbox_governance_handoff_t10_t11(self) -> None:
        """W6-22: Path A real OS sandbox -> W6 -> T10 -> T11 (temp 0001-0006 DB); Path B real OOD -> 0 writes."""
        _assert_real_os_sandbox_available_and_pins_valid(self)

        with _clean_tempdir("w6_22_handoff_") as td:
            live_env = _make_live_w6_and_w5_env()
            ts = live_env["ts"]
            w5_keys = live_env["w5_keys"]
            trust = live_env["trust"]
            w6_keys = live_env["w6_keys"]
            stack = _make_live_w6_stack(td, live_env)

            # ==========================================================
            # PATH A (Positive): Real OS Sandbox Handler v2 -> W5-S4 (VERIFIED) -> W6 -> T10 -> T11
            # ==========================================================
            verified_runs: dict[str, dict[str, Any]] = {}
            verified_ids: list[str] = []
            path_a_specs = (
                ("W6E-H22-1", "W6P-H22-1", "EXEC-H22-1", "W6N-H22-TECH", ("technological",), 401, "b1" * 16),
                ("W6E-H22-2", "W6P-H22-2", "EXEC-H22-2", "W6N-H22-TECH", ("technological",), 402, "b2" * 16),
                ("W6E-H22-3", "W6P-H22-3", "EXEC-H22-3", "W6N-H22-TECH", ("technological",), 403, "b3" * 16),
                ("W6E-H22-4", "W6P-H22-4", "EXEC-H22-4", "W6N-H22-COG", ("cognitive",), 404, "b4" * 16),
                ("W6E-H22-5", "W6P-H22-5", "EXEC-H22-5", "W6N-H22-COG", ("cognitive",), 405, "b5" * 16),
            )
            for eid, pid, xid, nid, doms, seed_v, nonce_v in path_a_specs:
                res = _run_live_os_sandbox_handler_v2_w6_episode(
                    self,
                    stack=stack,
                    work_dir=td,
                    episode_id=eid,
                    prediction_id=pid,
                    execution_id=xid,
                    node_id=nid,
                    dataset_files=_clean_v2_dataset(domain=doms[0]),
                    nonce_hex=nonce_v,
                    seed=seed_v,
                    domains=doms,
                    predicted_probability=0.90,
                )
                self.assertEqual(res["gate_res"].decision_envelope["verdict"], "VERIFIED")
                verified_runs[eid] = res
                verified_ids.append(eid)

            snap_a = stack["calibrator"].compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-H22-OK",
                episode_ids=verified_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap_a.status, "CALIBRATED")

            # 4-role LearningReviewGate -> CandidateLesson v1 (zero direct authority)
            stack["review_gate"].synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H22-LIVE",
                target_subject="world_model:handler_v2_chronological_eval",
                target_predicate="beats_negative_control_in_live_os_sandbox",
                target_layer="cognitive",
                statement="Real OS sandbox Handler v2 chronological holdout beats shuffled-label control without leakage.",
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-H22-1", "W6E-H22-2"),
                primary_verified_episode_id="W6E-H22-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_a.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=w6_keys["experience_synthesizer"]["priv"],
            )
            stack["review_gate"].submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H22-LIVE",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Live OS sandbox receipts & calibration verified; safe for T10 staging.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=w6_keys["learning_critic"]["priv"],
            )
            lesson_a = stack["review_gate"].verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H22-LIVE",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=w6_keys["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_a["review_verdict"], "APPROVED_CANDIDATE_ONLY")
            self.assertFalse(lesson_a["authoritative_upkb_committed"])
            self.assertFalse(lesson_a["active_weights_mutated"])

            p1 = verified_runs["W6E-H22-1"]
            primary_bundle_a = W6PrimaryVerifiedW5Bundle(
                decision_envelope=p1["gate_res"].decision_envelope,
                verification_attestation=p1["gate_res"].verification_attestation,
                research_task=p1["run"]["research_task"],
                hypothesis_set=p1["run"]["hypothesis_set"],
                evidence_bundle=p1["run"]["evidence_bundle"],
                experiment_spec=p1["run"]["experiment_spec"],
                manifest=p1["run"]["manifest"],
                execution_receipt=p1["run"]["execution_receipt"],
                raw_provenance_receipt=p1["run"]["raw_provenance_receipt"],
                telemetry_envelope=p1["run"]["telemetry_envelope"],
                source_actor_provenance=p1["run"]["source_actor_provenance"],
                recording_provenance=p1["run"]["recording_provenance"],
                critic_report=p1["critic_res"].critic_report,
                critic_review_envelope=p1["critic_res"].critic_review_envelope,
                input_artifacts=p1["run"]["input_artifacts"],
                output_artifacts=p1["run"]["output_artifacts"],
            )
            proposal_kwargs = build_w5_s5_proposal_inputs_from_candidate_lesson(
                candidate_lesson=lesson_a,
                primary_bundle=primary_bundle_a,
                experience_store=stack["exp_store"],
                w6_trust_bundle=live_env["w6_tb"],
                now_iso=ts["now_iso"],
                contradiction_engine=stack["contra"],
                proposal_id="W5PROP-W6D-H22-LIVE-1",
            )
            self.assertEqual(
                set(proposal_kwargs["extra_upstream_participant_ids"]),
                {"W6-EP-AUTHOR-1", "W6-SYNTH-1", "W6-CRITIC-1", "W6-VERIFIER-1"},
            )

            # Isolated fresh temporary 0001-0006 UPKB DB inside _clean_tempdir() ONLY!
            temp_upkb_db = td / "temp_migrated_0001_0006_upkb.sqlite3"
            _seed_upkb_project_and_verifier(
                temp_upkb_db,
                project_id="UNIVERSAL_AI_FACTORY",
                verifier_agent_id="W5-VERIFIER-1",
                verifier_pubkey_hex=w5_keys["verifier"]["pub"],
            )
            upkb_bytes_before_t10 = temp_upkb_db.read_bytes()

            # T10: Frozen W5-S5-A KnowledgeProposalEngine -> PROPOSAL_READY (0 bytes changed in UPKB DB!)
            staging_a = W5S5PublicationStagingStore(td / "w5_s5_staging_h22_a.sqlite3")
            pub_policy = PublicationPolicy(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            prop_policy = ProposalPolicy(required_approval_policy_digest=pub_policy.digest)
            s5_engine = KnowledgeProposalEngine(
                proposal_author_id="W5-PROPOSAL-AUTHOR-1",
                proposal_author_private_key_seed_hex=w5_keys["proposal_author"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                policy=prop_policy,
                verification_gate_policy=p1["gate"].policy,
                expected_critic_policy_digest=p1["critic"].policy.digest(),
                expected_critic_code_revision=p1["critic"].critic_code_revision,
                expected_evaluator_config_digest=p1["critic"].evaluator_config_digest,
                staging_store=staging_a,
                clock=lambda: ts["now_iso"],
            )
            prop_res = s5_engine.create_proposal(**proposal_kwargs)
            self.assertEqual(prop_res.proposed_transition, "T10_VERIFIED_TO_PROPOSAL_READY")
            self.assertFalse(prop_res.authoritative_upkb_written)
            self.assertEqual(temp_upkb_db.read_bytes(), upkb_bytes_before_t10)

            # T11: Frozen W5-S5-B UPKBSQLBridge on temp 0001-0006 DB with signed PublicationAuthorization v1
            bridge_ctx = W5S5BridgeExecutorContext(
                bridge_executor_id="W5-BRIDGE-EXEC-1",
                bridge_executor_private_key_seed_hex=w5_keys["bridge_executor"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                publication_policy=pub_policy,
                proposal_policy=prop_policy,
                verification_gate_policy=p1["gate"].policy,
                expected_critic_policy_digest=p1["critic"].policy.digest(),
                expected_critic_code_revision=p1["critic"].critic_code_revision,
                expected_evaluator_config_digest=p1["critic"].evaluator_config_digest,
                staging_store=staging_a,
                clock=lambda: ts["now_iso"],
            )
            bridge = UPKBSQLBridge(
                temp_upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys={"W5-VERIFIER-1": w5_keys["verifier"]["pub"]},
            )
            pub_auth = sign_publication_authorization(
                authorization_id="PAUTH-W6D-H22-1",
                nonce="d1" * 16,
                proposal_envelope=prop_res.proposal_envelope,
                bridge_executor_id="W5-BRIDGE-EXEC-1",
                publication_policy=pub_policy,
                g5_proof_digest=G5_PROOF_SHA,
                g6_proof_digest=G6_PROOF_SHA,
                publication_authorizer_id="W5-PUB-AUTHORIZER-1",
                publication_authorizer_private_key_seed_hex=w5_keys["publication_authorizer"]["priv"],
                trust_bundle=trust["s5_tb"],
                issued_at=ts["now_iso"],
                expires_at=ts["auth_exp"],
            )
            pub_res = bridge.publish_authorized_proposal(
                executor_ctx=bridge_ctx,
                knowledge_write_proposal=prop_res.knowledge_write_proposal,
                proposal_envelope=prop_res.proposal_envelope,
                publication_authorization=pub_auth,
                decision_envelope=p1["gate_res"].decision_envelope,
                verification_attestation=p1["gate_res"].verification_attestation,
                research_task=p1["run"]["research_task"],
                hypothesis_set=p1["run"]["hypothesis_set"],
                evidence_bundle=p1["run"]["evidence_bundle"],
                experiment_spec=p1["run"]["experiment_spec"],
                manifest=p1["run"]["manifest"],
                execution_receipt=p1["run"]["execution_receipt"],
                raw_provenance_receipt=p1["run"]["raw_provenance_receipt"],
                telemetry_envelope=p1["run"]["telemetry_envelope"],
                source_actor_provenance=p1["run"]["source_actor_provenance"],
                recording_provenance=p1["run"]["recording_provenance"],
                critic_report=p1["critic_res"].critic_report,
                critic_review_envelope=p1["critic_res"].critic_review_envelope,
                expected_input_digest=p1["run"]["execution_receipt"]["input_digest"],
                expected_output_digest=p1["run"]["execution_receipt"]["output_digest"],
                input_artifacts=p1["run"]["input_artifacts"],
                output_artifacts=p1["run"]["output_artifacts"],
            )
            self.assertEqual(pub_res.published_version, 1)
            v_pub = PublicationReceiptVerifier(
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                clock=lambda: ts["now_iso"],
            ).verify(receipt=pub_res.publication_receipt)
            self.assertEqual(v_pub["proposal_id"], "W5PROP-W6D-H22-LIVE-1")

            integ_a = verify_upkb_world_integrity(
                temp_upkb_db,
                project_id="UNIVERSAL_AI_FACTORY",
                trust_bundle=trust["s5_tb"],
            )
            self.assertTrue(integ_a.ok)
            self.assertEqual(integ_a.verified_schema_objects, len(UPKB_DDL_MANIFEST_V0006))
            self.assertEqual(integ_a.world_assertions_count, 1)
            self.assertEqual(integ_a.world_events_count, 1)

            # Verify unauthorized shortcut (tampered publication_authorization signature) fails closed!
            bad_auth = dict(pub_auth)
            bad_auth["signature"] = "00" * 64
            with self.assertRaises((PermissionError, ValueError)):
                bridge.publish_authorized_proposal(
                    executor_ctx=bridge_ctx,
                    knowledge_write_proposal=prop_res.knowledge_write_proposal,
                    proposal_envelope=prop_res.proposal_envelope,
                    publication_authorization=bad_auth,
                    decision_envelope=p1["gate_res"].decision_envelope,
                    verification_attestation=p1["gate_res"].verification_attestation,
                    research_task=p1["run"]["research_task"],
                    hypothesis_set=p1["run"]["hypothesis_set"],
                    evidence_bundle=p1["run"]["evidence_bundle"],
                    experiment_spec=p1["run"]["experiment_spec"],
                    manifest=p1["run"]["manifest"],
                    execution_receipt=p1["run"]["execution_receipt"],
                    raw_provenance_receipt=p1["run"]["raw_provenance_receipt"],
                    telemetry_envelope=p1["run"]["telemetry_envelope"],
                    source_actor_provenance=p1["run"]["source_actor_provenance"],
                    recording_provenance=p1["run"]["recording_provenance"],
                    critic_report=p1["critic_res"].critic_report,
                    critic_review_envelope=p1["critic_res"].critic_review_envelope,
                    expected_input_digest=p1["run"]["execution_receipt"]["input_digest"],
                    expected_output_digest=p1["run"]["execution_receipt"]["output_digest"],
                    input_artifacts=p1["run"]["input_artifacts"],
                    output_artifacts=p1["run"]["output_artifacts"],
                )

            # ==========================================================
            # PATH B (Fail-Closed): Real OS Sandbox Handler v2 OOD -> Non-Verified W5-S4 -> 0 T10/T11 Writes!
            # ==========================================================
            ood_res = _run_live_os_sandbox_handler_v2_w6_episode(
                self,
                stack=stack,
                work_dir=td,
                episode_id="W6E-H22-OOD",
                prediction_id="W6P-H22-OOD",
                execution_id="EXEC-H22-OOD",
                node_id="W6N-H22-OOD",
                dataset_files=_clean_v2_dataset(domain="technological", holdout_domain="biological"),
                nonce_hex="b9" * 16,
                seed=409,
                domains=("technological",),
                predicted_probability=0.90,
            )
            self.assertTrue(ood_res["hv2_diag"].evidence_diagnostics["ood_diagnostics"]["out_of_distribution"])
            self.assertNotEqual(ood_res["gate_res"].decision_envelope["verdict"], "VERIFIED")
            if ood_res["gate_res"].verification_attestation is not None:
                self.assertNotEqual(ood_res["gate_res"].verification_attestation["verdict"], "VERIFIED")
            self.assertEqual(ood_res["episode"]["state"], "CLOSED_ABSTAINED")
            self.assertEqual(ood_res["episode"]["failure_category"], "OOD")

            # B1: LearningReviewGate MUST refuse OOD abstained episode as primary_verified_episode_id
            with self.assertRaises((PermissionError, ValueError)):
                stack["review_gate"].synthesize_draft(
                    project_id="UNIVERSAL_AI_FACTORY",
                    lesson_id="W6L-H22-OOD-FORBIDDEN",
                    target_subject="world_model:ood_forbidden",
                    target_predicate="holds",
                    target_layer="cognitive",
                    statement="OOD abstained episode must never enter CandidateLesson.",
                    domains=("technological",),
                    constraints=("budget_zero_usd",),
                    out_of_scope=("production_writes",),
                    supporting_episode_ids=("W6E-H22-OOD",),
                    primary_verified_episode_id="W6E-H22-OOD",
                    primary_calibration_kind="binary_event_probability",
                    binary_calibration_snapshot_digest=snap_a.calibration_snapshot_digest,
                    synthesizer_id="W6-SYNTH-1",
                    synthesizer_private_key_seed_hex=w6_keys["experience_synthesizer"]["priv"],
                )

            # B2: Handoff adapter MUST refuse substituting the real OOD W5 bundle into an approved lesson
            ood_bundle = W6PrimaryVerifiedW5Bundle(
                decision_envelope=ood_res["gate_res"].decision_envelope,
                verification_attestation=ood_res["gate_res"].verification_attestation,  # type: ignore[arg-type]
                research_task=ood_res["run"]["research_task"],
                hypothesis_set=ood_res["run"]["hypothesis_set"],
                evidence_bundle=ood_res["run"]["evidence_bundle"],
                experiment_spec=ood_res["run"]["experiment_spec"],
                manifest=ood_res["run"]["manifest"],
                execution_receipt=ood_res["run"]["execution_receipt"],
                raw_provenance_receipt=ood_res["run"]["raw_provenance_receipt"],
                telemetry_envelope=ood_res["run"]["telemetry_envelope"],
                source_actor_provenance=ood_res["run"]["source_actor_provenance"],
                recording_provenance=ood_res["run"]["recording_provenance"],
                critic_report=ood_res["critic_res"].critic_report,
                critic_review_envelope=ood_res["critic_res"].critic_review_envelope,
                input_artifacts=ood_res["run"]["input_artifacts"],
                output_artifacts=ood_res["run"]["output_artifacts"],
            )
            with self.assertRaises((PermissionError, ValueError)):
                build_w5_s5_proposal_inputs_from_candidate_lesson(
                    candidate_lesson=lesson_a,
                    primary_bundle=ood_bundle,
                    experience_store=stack["exp_store"],
                    w6_trust_bundle=live_env["w6_tb"],
                    now_iso=ts["now_iso"],
                    contradiction_engine=stack["contra"],
                    proposal_id="W5PROP-W6D-H22-OOD-BLOCKED",
                )

            # B3: Fresh staging store & temp 0001-0006 DB prove ZERO staging rows & ZERO bytes changed on OOD T10 attempt
            staging_b = W5S5PublicationStagingStore(td / "w5_s5_staging_h22_b.sqlite3")
            temp_upkb_b = td / "temp_migrated_0001_0006_upkb_b.sqlite3"
            _seed_upkb_project_and_verifier(
                temp_upkb_b,
                project_id="UNIVERSAL_AI_FACTORY",
                verifier_agent_id="W5-VERIFIER-1",
                verifier_pubkey_hex=w5_keys["verifier"]["pub"],
            )
            upkb_b_before = temp_upkb_b.read_bytes()
            s5_engine_b = KnowledgeProposalEngine(
                proposal_author_id="W5-PROPOSAL-AUTHOR-1",
                proposal_author_private_key_seed_hex=w5_keys["proposal_author"]["priv"],
                trust_bundle=trust["s5_tb"],
                pinned_trust_root_pubkeys=trust["s5_roots"],
                policy=prop_policy,
                verification_gate_policy=ood_res["gate"].policy,
                expected_critic_policy_digest=ood_res["critic"].policy.digest(),
                expected_critic_code_revision=ood_res["critic"].critic_code_revision,
                expected_evaluator_config_digest=ood_res["critic"].evaluator_config_digest,
                staging_store=staging_b,
                clock=lambda: ts["now_iso"],
            )
            ood_direct_kwargs = dict(proposal_kwargs)
            ood_direct_kwargs.update(
                {
                    "proposal_id": "W5PROP-W6D-H22-OOD-DIRECT",
                    "decision_envelope": ood_res["gate_res"].decision_envelope,
                    "verification_attestation": ood_res["gate_res"].verification_attestation,
                    "research_task": ood_res["run"]["research_task"],
                    "hypothesis_set": ood_res["run"]["hypothesis_set"],
                    "evidence_bundle": ood_res["run"]["evidence_bundle"],
                    "experiment_spec": ood_res["run"]["experiment_spec"],
                    "manifest": ood_res["run"]["manifest"],
                    "execution_receipt": ood_res["run"]["execution_receipt"],
                    "raw_provenance_receipt": ood_res["run"]["raw_provenance_receipt"],
                    "telemetry_envelope": ood_res["run"]["telemetry_envelope"],
                    "source_actor_provenance": ood_res["run"]["source_actor_provenance"],
                    "recording_provenance": ood_res["run"]["recording_provenance"],
                    "critic_report": ood_res["critic_res"].critic_report,
                    "critic_review_envelope": ood_res["critic_res"].critic_review_envelope,
                    "expected_input_digest": ood_res["run"]["execution_receipt"]["input_digest"],
                    "expected_output_digest": ood_res["run"]["execution_receipt"]["output_digest"],
                    "input_artifacts": ood_res["run"]["input_artifacts"],
                    "output_artifacts": ood_res["run"]["output_artifacts"],
                }
            )
            with self.assertRaises((PermissionError, ValueError, TypeError)):
                s5_engine_b.create_proposal(**ood_direct_kwargs)
            self.assertIsNone(staging_b.get_proposal("W5PROP-W6D-H22-OOD-DIRECT"))
            self.assertEqual(temp_upkb_b.read_bytes(), upkb_b_before)

    # ------------------------------------------------------------------
    # W6-23: Frozen Boundaries & Regression Invariants
    # ------------------------------------------------------------------
    def test_w6_23_frozen_boundaries_and_regression_invariants(self) -> None:
        """W6-23: Frozen UPKB 0001-0006 (57 DDL), evidence_mode='v1', Handler v2 pins, validate_upkb & UPKB guard."""
        # 1. Exact 57-object UPKB 0001-0006 DDL manifest + zero-byte W6 store rejection
        self.assertEqual(len(UPKB_DDL_MANIFEST_V0006), 57)
        self.assertEqual(len(UPKB_DDL_MANIFEST_V0006_JCS_SHA256), 64)
        with _clean_tempdir("w6_23_frozen_") as td:
            upkb_db = td / "frozen_0001_0006.sqlite3"
            _create_migrated_upkb_db(upkb_db)
            rep = verify_upkb_world_integrity(upkb_db, project_id="UNIVERSAL_AI_FACTORY")
            self.assertTrue(rep.ok)
            self.assertEqual(rep.verified_schema_objects, 57)
            self.assertEqual(rep.ddl_manifest_jcs_sha256, UPKB_DDL_MANIFEST_V0006_JCS_SHA256)

            sha_before = hashlib.sha256(upkb_db.read_bytes()).hexdigest()
            with self.assertRaises(PermissionError):
                W6ExperienceStore(upkb_db)
            with self.assertRaises(PermissionError):
                W6MemoryStore(upkb_db)
            self.assertEqual(hashlib.sha256(upkb_db.read_bytes()).hexdigest(), sha_before)

        # 2. Frozen PipelineConfig default evidence_mode == "v1"
        self.assertEqual(
            PipelineConfig(
                query="verify frozen evidence mode",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT / "tmp_out",
            ).evidence_mode,
            "v1",
        )

        # 3. All 3 independent literal Handler v2 source pins intact + frozen DEFAULT_TOOL_ALLOWLIST_REGISTRY untouched
        self.assertEqual(verify_handler_v2_source_pin(), PINNED_HANDLER_V2_SOURCE_SHA256)
        self.assertEqual(_verify_linux_worker_entrypoint_bytes(), PINNED_LINUX_WORKER_ENTRYPOINT_SHA256)
        self.assertEqual(_verify_windows_worker_entrypoint_bytes(), PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256)
        self.assertNotIn(HANDLER_V2_TOOL_ID, DEFAULT_TOOL_ALLOWLIST_REGISTRY.entries)
        hv2_entry = W5_S3_HANDLER_V2_TOOL_REGISTRY.resolve_active_tool(HANDLER_V2_TOOL_ID)
        self.assertEqual(hv2_entry.version, HANDLER_V2_VERSION)

        # 4. UPKB/tools/validate_upkb.py PASS (33/33 schemas)
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed:\n{proc.stdout}\n{proc.stderr}")

    # ------------------------------------------------------------------
    # W6-24: Conformance Matrix Governance & Anti-Tamper
    # ------------------------------------------------------------------
    def test_w6_24_conformance_matrix_governance_and_anti_tamper(self) -> None:
        """W6-24: 24-node 1-to-1 mapping, distinct evidence_sha256 vs git_revision, anti-redirection & clean worktree."""
        specs = build_default_w6_criterion_specs()
        self.assertEqual(len(specs), 24)
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_24_W6_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 24)
        stage_counts: dict[str, int] = {}
        for s in specs:
            stage_counts[s["stage"]] = stage_counts.get(s["stage"], 0) + 1
        self.assertEqual(stage_counts, {"W6-A": 6, "W6-B": 6, "W6-C": 6, "W6-D": 6})

        # Distinct 64-hex evidence_sha256 vs 40-hex git_revision validation on W6FullConformanceRecord
        valid_rec = W6FullConformanceRecord(
            criterion_id="W6-24",
            stage="W6-D",
            attack_scenario="check distinct sha lengths",
            expected_invariant="64-hex artifact vs 40-hex git HEAD",
            observed_outcome="ok",
            evidence_artifact=specs[-1]["evidence_artifact"],
            evidence_sha256="a" * 64,
            git_revision="b" * 40,
            platform="windows" if sys.platform == "win32" else sys.platform,
            passed=True,
        )
        self.assertEqual(len(valid_rec.evidence_sha256), 64)
        self.assertEqual(len(valid_rec.git_revision), 40)
        with self.assertRaisesRegex(ValueError, "evidence_sha256"):
            W6FullConformanceRecord(
                criterion_id="W6-24",
                stage="W6-D",
                attack_scenario="reject 40-hex commit sha in evidence_sha256",
                expected_invariant="must be 64-hex",
                observed_outcome="ok",
                evidence_artifact=specs[-1]["evidence_artifact"],
                evidence_sha256="b" * 40,
                git_revision="b" * 40,
                platform="linux",
                passed=True,
            )
        with self.assertRaisesRegex(ValueError, "git_revision"):
            W6FullConformanceRecord(
                criterion_id="W6-24",
                stage="W6-D",
                attack_scenario="reject 64-hex sha in git_revision",
                expected_invariant="must be 40-hex",
                observed_outcome="ok",
                evidence_artifact=specs[-1]["evidence_artifact"],
                evidence_sha256="a" * 64,
                git_revision="a" * 64,
                platform="linux",
                passed=True,
            )

        # Isolated temporary Git repository governance tests (safe inside git-archive sandboxes!)
        with _clean_tempdir("w6_24_git_gov_") as td:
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

            # Missing criterion, duplicate criterion, wrong stage & criterion redirection rejected
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=specs[:-1])
            dup_specs = list(specs[:-1]) + [dict(specs[0])]
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix.*duplicate"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=dup_specs)
            wrong_stage = [dict(s) for s in specs]
            wrong_stage[-1]["stage"] = "W6-A"
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=wrong_stage)
            redirected = [dict(s) for s in specs]
            redirected[-1]["evidence_artifact"] = redirected[0]["evidence_artifact"]
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix.*redirected"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=redirected)

            # Mismatched git_revision rejected
            with self.assertRaisesRegex(ValueError, "git_revision_mismatch"):
                execute_w6_full_conformance_matrix(repo_root=td, git_revision="0" * 40)

            # P1: Runtime platform anti-spoofing (Linux MUST reject platform='windows', Windows MUST reject platform='linux')
            wrong_plat = "linux" if sys.platform == "win32" else "windows"
            with self.assertRaisesRegex(ValueError, "platform_mismatch"):
                execute_w6_full_conformance_matrix(repo_root=td, platform=wrong_plat)
            with self.assertRaisesRegex(ValueError, "platform_mismatch"):
                execute_w6_full_conformance_matrix(repo_root=td, platform="   ")
            with mock.patch.object(sys, "platform", "linux"):
                with self.assertRaisesRegex(ValueError, "platform_mismatch"):
                    execute_w6_full_conformance_matrix(repo_root=td, platform="windows")
            with mock.patch.object(sys, "platform", "win32"):
                with self.assertRaisesRegex(ValueError, "platform_mismatch"):
                    execute_w6_full_conformance_matrix(repo_root=td, platform="linux")

            # Missing attack_scenario / expected_invariant or spoofed per-spec platform rejected fail-closed
            missing_scenario = [dict(s) for s in specs]
            missing_scenario[0].pop("attack_scenario")
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix.*attack_scenario"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=missing_scenario)
            missing_inv = [dict(s) for s in specs]
            missing_inv[0]["expected_invariant"] = "   "
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix.*expected_invariant"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=missing_inv)
            spoofed_item_plat = [dict(s) for s in specs]
            spoofed_item_plat[0]["platform"] = wrong_plat
            with self.assertRaisesRegex(ValueError, "platform_mismatch"):
                execute_w6_full_conformance_matrix(repo_root=td, criterion_specs=spoofed_item_plat)

            # Zero-exemption dirty worktree enforcement (.txt, .py, __pycache__/*.pyc, .gitignore-hidden, tracked edit)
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
                    execute_w6_full_conformance_matrix(repo_root=td)
                p.unlink()
                if p.parent != td:
                    p.parent.rmdir()

            (td / "hello.txt").write_text("modified\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                execute_w6_full_conformance_matrix(repo_root=td)


# ---------------------------------------------------------------------------
# Live Isolated 24-Unique-Node Matrix Execution From Committed Git HEAD
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for live 24-node W6 conformance matrix")
class TestW6LiveIsolatedConformanceMatrix(unittest.TestCase):
    """Live isolated Section 8.2 conformance matrix execution for ALL 24 W6 criteria (`W6-01`..`W6-24`)."""

    def test_w6_01_to_w6_24_live_isolated_git_head_conformance_matrix(self) -> None:
        """Execute all 24 canonical W6-01..W6-24 nodes in 24 unique isolated Git HEAD python -B subprocesses."""
        specs = build_default_w6_criterion_specs()
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_24_W6_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 24)

        report = execute_w6_full_conformance_matrix(repo_root=ROOT)
        self.assertEqual(report["contract"], "factory.w6.conformance-report")
        self.assertEqual(report["contract_version"], 1)
        self.assertEqual(len(report["git_revision"]), 40)
        self.assertEqual(report["total_criteria"], 24)
        self.assertEqual(report["unique_test_nodes"], 24)
        self.assertEqual(report["trust_tier"], "ci_same_host_supervisor")
        self.assertEqual(report["handler_v2_source_sha256"], PINNED_HANDLER_V2_SOURCE_SHA256)
        self.assertEqual(report["linux_worker_entrypoint_sha256"], PINNED_LINUX_WORKER_ENTRYPOINT_SHA256)
        self.assertEqual(report["windows_worker_entrypoint_sha256"], PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256)
        self.assertEqual(report["live_linux_isolation_verified"], sys.platform == "linux")
        self.assertEqual(report["live_windows_isolation_verified"], sys.platform == "win32")
        self.assertTrue(report["real_os_sandbox_e2e_verified"])
        self.assertTrue(report["strict_worktree_clean_verified"])
        self.assertFalse(report["full_store_rollback_protected"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertEqual(report["passed_criteria"], 24, f"Failed records: {report['records']}")
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["all_passed"], f"Matrix failed: {report['records']}")

        # Verify every single record binds distinct 64-hex evidence_sha256 & 40-hex git_revision matching report
        for rec in report["records"]:
            self.assertTrue(rec["passed"])
            self.assertEqual(len(rec["evidence_sha256"]), 64)
            self.assertEqual(len(rec["git_revision"]), 40)
            self.assertEqual(rec["git_revision"], report["git_revision"])
            self.assertNotEqual(rec["evidence_sha256"], rec["git_revision"])

        # Independently verify JCS report_digest
        body_without_digest = {k: v for k, v in report.items() if k != "report_digest"}
        self.assertEqual(report["report_digest"], jcs_sha256(body_without_digest))


if __name__ == "__main__":
    unittest.main()
