"""W6-D Unified Live 24-Unique-Node Cognitive Conformance Matrix (`W6-01`–`W6-24`).

Composes the canonical 1-to-1 Section 8.2 mapping across all four W6 implementation slices:
- `W6-A` (`W6-01`–`W6-06`, 6 unique nodes in `tests/test_w6_a_episode_graph.py`)
- `W6-B` (`W6-07`–`W6-12`, 6 unique nodes in `tests/test_w6_b_memory_contradictions.py`)
- `W6-C` (`W6-13`–`W6-18`, 6 unique nodes in `tests/test_w6_c_calibration_prioritizer.py`)
- `W6-D` (`W6-19`–`W6-24`, 6 unique nodes in `tests/test_w6_d_cognitive_conformance.py`)

Executes every criterion live from committed Git `HEAD` blobs via a single
`git -c core.autocrlf=false archive <HEAD>` snapshot in 24 isolated `python -B`
subprocesses with pre/post `.py`/`.pyc` mutation checks and zero-exemption
clean-worktree verification (`--untracked-files=all --ignored`).

Every `W6FullConformanceRecord` explicitly binds BOTH:
- `evidence_sha256`: 64-hex SHA-256 of the actual evidence test file verified
  against the committed Git `HEAD` blob via `verify_evidence_artifact(..., verify_git_blob=True)`.
- `git_revision`: 40-hex SHA of `git rev-parse HEAD` verified pre- and post-execution.

The JCS-hashed summary report (`report_digest = jcs_sha256(body)`) records honest
trust-tier and durability boundaries (`trust_tier="ci_same_host_supervisor"`,
`full_store_rollback_protected=False`, `external_anti_rollback=False`).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from .w5_execution_auth import jcs_sha256
from .w5_execution_supervisor import (
    _export_git_head_tar_bytes,
    _run_unittest_node_live,
    verify_evidence_artifact,
    verify_git_worktree_clean,
)
from .w5_handler_v2 import (
    PINNED_HANDLER_V2_SOURCE_SHA256,
    verify_handler_v2_source_pin,
)
from .w5_linux_sandbox import (
    PINNED_LINUX_WORKER_ENTRYPOINT_SHA256,
    _verify_linux_worker_entrypoint_bytes,
)
from .w5_windows_sandbox import (
    PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256,
    _verify_windows_worker_entrypoint_bytes,
)

ALL_24_W6_CRITERIA: frozenset[str] = frozenset(f"W6-{i:02d}" for i in range(1, 25))
VALID_W6_STAGES: frozenset[str] = frozenset({"W6-A", "W6-B", "W6-C", "W6-D"})
_GIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str, field_name: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field_name} must be a non-empty ISO-8601 UTC timestamp")
    s = raw.strip()
    if not s.endswith("Z"):
        raise ValueError(f"{field_name} must end with 'Z' UTC suffix, got {raw!r}")
    dt = datetime.fromisoformat(s[:-1] + "+00:00")
    if dt.tzinfo is None:
        raise ValueError(f"{field_name} must include UTC timezone")
    return dt


def _verify_strict_git_worktree_clean(repo_root: Path) -> str:
    """Strictly verify clean Git worktree across ALL tracked, untracked, AND ignored files with ZERO exemptions.

    Composes frozen `verify_git_worktree_clean(repo_root)` with an explicit
    `git status --porcelain=v1 --untracked-files=all --ignored` check so NO tracked edit,
    NO untracked file (including `.pyc`/`.pyo` bytecode), and NO `.gitignore`/exclude-ignored
    file anywhere in the repository can pass clean-worktree verification.
    """
    head_sha = verify_git_worktree_clean(repo_root)
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain=v1", "--untracked-files=all", "--ignored"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"git_worktree_status_failed: {proc.stderr.strip() or proc.stdout.strip()}")
    dirty_lines = [raw_line for raw_line in proc.stdout.splitlines() if raw_line.strip()]
    if dirty_lines:
        raise ValueError(f"git_worktree_dirty: uncommitted or untracked paths present: {dirty_lines[:10]!r}")
    return head_sha


def _verify_all_handler_v2_source_pins() -> dict[str, str]:
    """Independently verify all three frozen Handler v2 + OS worker entrypoint literal SHA-256 pins."""
    handler_sha = verify_handler_v2_source_pin()
    if handler_sha != PINNED_HANDLER_V2_SOURCE_SHA256:
        raise PermissionError(
            f"handler_v2_source_pin_mismatch: computed {handler_sha!r} != pinned {PINNED_HANDLER_V2_SOURCE_SHA256!r}"
        )
    linux_sha = _verify_linux_worker_entrypoint_bytes()
    if linux_sha != PINNED_LINUX_WORKER_ENTRYPOINT_SHA256:
        raise PermissionError(
            f"linux_worker_entrypoint_pin_mismatch: computed {linux_sha!r} != pinned {PINNED_LINUX_WORKER_ENTRYPOINT_SHA256!r}"
        )
    windows_sha = _verify_windows_worker_entrypoint_bytes()
    if windows_sha != PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256:
        raise PermissionError(
            f"windows_worker_entrypoint_pin_mismatch: computed {windows_sha!r} != pinned {PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256!r}"
        )
    return {
        "handler_v2_source_sha256": handler_sha,
        "linux_worker_entrypoint_sha256": linux_sha,
        "windows_worker_entrypoint_sha256": windows_sha,
    }


@dataclass(frozen=True)
class W6FullConformanceRecord:
    """Single Section 8.2 criterion record for the unified W6 24-node conformance matrix."""

    criterion_id: str
    stage: str
    attack_scenario: str
    expected_invariant: str
    observed_outcome: str
    evidence_artifact: str
    evidence_sha256: str
    git_revision: str
    platform: str
    passed: bool

    def __post_init__(self) -> None:
        if self.criterion_id not in ALL_24_W6_CRITERIA:
            raise ValueError(f"Invalid W6 criterion_id: {self.criterion_id!r}")
        if self.stage not in VALID_W6_STAGES:
            raise ValueError(f"Invalid W6 stage: {self.stage!r}")
        if not isinstance(self.evidence_sha256, str) or not _SHA256_HEX_RE.fullmatch(self.evidence_sha256):
            raise ValueError(
                f"evidence_sha256 must be a 64-char lowercase hex SHA-256 of the evidence artifact, got {self.evidence_sha256!r}"
            )
        if not isinstance(self.git_revision, str) or not _GIT_SHA40_RE.fullmatch(self.git_revision):
            raise ValueError(
                f"git_revision must be a 40-char lowercase hex Git HEAD SHA, got {self.git_revision!r}"
            )
        if type(self.passed) is not bool:
            raise ValueError(f"passed must be strictly bool, got {type(self.passed).__name__}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "stage": self.stage,
            "attack_scenario": self.attack_scenario,
            "expected_invariant": self.expected_invariant,
            "observed_outcome": self.observed_outcome,
            "evidence_artifact": self.evidence_artifact,
            "evidence_sha256": self.evidence_sha256,
            "git_revision": self.git_revision,
            "platform": self.platform,
            "passed": self.passed,
        }


def build_default_w6_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return canonical 1-to-1 Section 8.2 mapping for ALL 24 W6 criteria (`W6-01`–`W6-24`)."""
    plat = (platform_name or ("windows" if sys.platform == "win32" else sys.platform)).strip()
    base_a = "tests/test_w6_a_episode_graph.py::TestW6AConformance."
    base_b = "tests/test_w6_b_memory_contradictions.py::TestW6BConformance."
    base_c = "tests/test_w6_c_calibration_prioritizer.py::TestW6CCalibrationPrioritizerReviewGate."
    base_d = "tests/test_w6_d_cognitive_conformance.py::TestW6DCognitiveConformance."
    return (
        # W6-A (W6-01..W6-06)
        {
            "criterion_id": "W6-01",
            "stage": "W6-A",
            "attack_scenario": "Draft 2020-12 W6 schema validation, closed additionalProperties, unified nullable slots & validate_upkb.py PASS",
            "expected_invariant": "All W6 schemas validate strictly with zero edits to frozen w5/* schemas",
            "evidence_artifact": f"{base_a}test_w6_01_schemas_closed_nullable_fields_and_validate_upkb_pass",
            "platform": plat,
        },
        {
            "criterion_id": "W6-02",
            "stage": "W6-A",
            "attack_scenario": "W6ExperienceStore WAL isolation, symlink/junction rejection & authoritative 0001-0006 UPKB DB zero-byte guard",
            "expected_invariant": "Authoritative UPKB DBs rejected fail-closed with zero bytes modified",
            "evidence_artifact": f"{base_a}test_w6_02_isolated_store_wal_symlink_and_authoritative_upkb_rejection",
            "platform": plat,
        },
        {
            "criterion_id": "W6-03",
            "stage": "W6-A",
            "attack_scenario": "CognitiveEpisodeManager full FSM enforcement, segregated terminal outcomes & W5 verifier attestation checks",
            "expected_invariant": "Forbidden transitions and forged/foreign attestations rejected fail-closed",
            "evidence_artifact": f"{base_a}test_w6_03_episode_fsm_forbidden_transitions_and_segregated_outcomes",
            "platform": plat,
        },
        {
            "criterion_id": "W6-04",
            "stage": "W6-A",
            "attack_scenario": "Cryptographic pre-registration binding signed prediction digest into ExperimentSpec -> protocol_digest -> auth/telemetry",
            "expected_invariant": "Backdated, unsigned, or post-hoc predictions rejected fail-closed (W6-I04)",
            "evidence_artifact": f"{base_a}test_w6_04_cryptographic_preregistration_blocks_backdating_and_post_auth_signing",
            "platform": plat,
        },
        {
            "criterion_id": "W6-05",
            "stage": "W6-A",
            "attack_scenario": "HypothesisGraphEngine DAG acyclicity, project isolation, anti-echo-chamber & operational-failure non-refutation",
            "expected_invariant": "Zero repetition confidence gain and operational failures blocked from creating REFUTES edges",
            "evidence_artifact": f"{base_a}test_w6_05_hypothesis_graph_dag_isolation_echo_chamber_and_trust_roles",
            "platform": plat,
        },
        {
            "criterion_id": "W6-06",
            "stage": "W6-A",
            "attack_scenario": "W6ExperienceStore crash recovery, direct SQLite tamper detection across all 6 tables & checkpoint export",
            "expected_invariant": "Tamper detected deterministically and honest full_store_rollback_protected=False reported",
            "evidence_artifact": f"{base_a}test_w6_06_crash_recovery_sqlite_tamper_detection_and_checkpoint_export",
            "platform": plat,
        },
        # W6-B (W6-07..W6-12)
        {
            "criterion_id": "W6-07",
            "stage": "W6-B",
            "attack_scenario": "EvidenceMemoryIndex W5 receipt/telemetry/attestation verification, authoritative UPKB guard & hash-chain rewrite defense",
            "expected_invariant": "Indexed memory binds verified W5 provenance and detects unkeyed rewrite via Ed25519 re-verification",
            "evidence_artifact": f"{base_b}test_w6_07_evidence_memory_index_w5_verification_tamper_and_rewrite_defense",
            "platform": plat,
        },
        {
            "criterion_id": "W6-08",
            "stage": "W6-B",
            "attack_scenario": "Segregated indexing of positive verified runs, CLOSED_REFUTED, CLOSED_ABSTAINED & CLOSED_OPERATIONAL_FAILURE",
            "expected_invariant": "Negative scientific outcomes, abstentions, and operational failures remain strictly segregated (W6-I05)",
            "evidence_artifact": f"{base_b}test_w6_08_segregated_negative_experience_and_operational_failure_indexing",
            "platform": plat,
        },
        {
            "criterion_id": "W6-09",
            "stage": "W6-B",
            "attack_scenario": "ExperienceRetriever EXACT_CONTEXT_MATCH vs PARTIAL_CONTEXT_ANALOGY vs excluded incompatible contexts",
            "expected_invariant": "Analogies carry explicit context_deltas, applicability_warnings, and equivalence_claim=False (W6-I06)",
            "evidence_artifact": f"{base_b}test_w6_09_experience_retriever_exact_vs_analogy_and_31_schemas_validate_upkb",
            "platform": plat,
        },
        {
            "criterion_id": "W6-10",
            "stage": "W6-B",
            "attack_scenario": "Cross-project memory retrieval and contradiction isolation across distinct project_id namespaces",
            "expected_invariant": "Zero cross-project leakage across EvidenceMemoryIndex, ExperienceRetriever, and ContradictionEngine (W6-I01)",
            "evidence_artifact": f"{base_b}test_w6_10_cross_project_memory_retrieval_and_contradiction_isolation",
            "platform": plat,
        },
        {
            "criterion_id": "W6-11",
            "stage": "W6-B",
            "attack_scenario": "ContradictionEngine detection across all 4 conflict kinds, non-destructive resolution & concurrent deduplication",
            "expected_invariant": "All 4 conflict kinds detected, history preserved non-destructively, resolution requires verified proof (W6-I07)",
            "evidence_artifact": f"{base_b}test_w6_11_contradiction_engine_all_4_kinds_nondestructive_resolution_and_concurrency",
            "platform": plat,
        },
        {
            "criterion_id": "W6-12",
            "stage": "W6-B",
            "attack_scenario": "CONTESTED hypothesis lifecycle, outbox crash reconciliation, CAS concurrency & operational failure exclusion",
            "expected_invariant": "Unresolved HIGH contradictions mark CONTESTED and recover cleanly; operational failures never trigger conflicts",
            "evidence_artifact": f"{base_b}test_w6_12_contested_lifecycle_outbox_crash_recovery_atomic_cas_and_all_table_tampers",
            "platform": plat,
        },
        # W6-C (W6-13..W6-18)
        {
            "criterion_id": "W6-13",
            "stage": "W6-C",
            "attack_scenario": "UncertaintyCalibrator strictly segregated Mode A binary & Mode B stratified continuous scoring + tamper defense",
            "expected_invariant": "Mixed-kind scoring fails closed, operational failures excluded, Ed25519 detects unkeyed chain rewrite (W6-I10)",
            "evidence_artifact": f"{base_c}test_w6_13_segregated_binary_and_continuous_calibration_and_tamper_defense",
            "platform": plat,
        },
        {
            "criterion_id": "W6-14",
            "stage": "W6-C",
            "attack_scenario": "Honest INSUFFICIENT_EVIDENCE abstention across all 5 triggers + 33/33 UPKB JSON Schema validation",
            "expected_invariant": "Under-sampled, single-group, OOD, under-sampled stratum, or unresolved HIGH contradiction abstains honestly (W6-I08)",
            "evidence_artifact": f"{base_c}test_w6_14_insufficient_evidence_abstention_and_33_schema_validation",
            "platform": plat,
        },
        {
            "criterion_id": "W6-15",
            "stage": "W6-C",
            "attack_scenario": "ExperimentPrioritizer deterministic VoI ranking, verified HIGH contradiction bonus, budget bounds & snapshot binding",
            "expected_invariant": "Fake contradiction IDs earn 0 bonus, over-budget excluded, zero-budget safe, snapshot digest verified",
            "evidence_artifact": f"{base_c}test_w6_15_experiment_prioritizer_voi_contradiction_bonus_budget_and_binding",
            "platform": plat,
        },
        {
            "criterion_id": "W6-16",
            "stage": "W6-C",
            "attack_scenario": "Anti-repeat guard blocking CLOSED_REFUTED without persisted signed W6ProtocolRevision & exempting operational failure",
            "expected_invariant": "Unpersisted/irrelevant refs fail closed; grounded persisted revision allowed; operational failure stays CLEAR (W6-I05)",
            "evidence_artifact": f"{base_c}test_w6_16_anti_repeat_guard_blocks_refuted_allows_grounded_and_exempts_operational_failure",
            "platform": plat,
        },
        {
            "criterion_id": "W6-17",
            "stage": "W6-C",
            "attack_scenario": "LearningReviewGate 4-role Ed25519 separation, 3-stage append-only replay, 5-row verdict table & tamper defense",
            "expected_invariant": "Self-review, shared keys, revoked keys, and tampered snapshots/replays fail closed (W6-I09)",
            "evidence_artifact": f"{base_c}test_w6_17_learning_review_gate_4_roles_5_row_verdict_table_crash_recovery_and_tamper",
            "platform": plat,
        },
        {
            "criterion_id": "W6-18",
            "stage": "W6-C",
            "attack_scenario": "Zero direct authority & read-only CandidateLesson -> W5-S5 handoff adapter into frozen KnowledgeProposalEngine (T10)",
            "expected_invariant": "PROPOSAL_READY staged with authoritative_upkb_committed=False and 0 bytes modified in 0001-0006 UPKB DB (W6-I02)",
            "evidence_artifact": f"{base_c}test_w6_18_w5_s5_handoff_adapter_preconditions_and_live_frozen_proposal_engine",
            "platform": plat,
        },
        # W6-D (W6-19..W6-24)
        {
            "criterion_id": "W6-19",
            "stage": "W6-D",
            "attack_scenario": (
                "End-to-end cognitive benchmark driven strictly by live real OS sandbox W5-S3 Handler v2 receipts "
                "(Linux bubblewrap / Windows AppContainer, zero synthetic receipts): capability probes, source pins, "
                "receipt DAG verification, retrieval exact-vs-analogy, contradiction resolution & segregated calibration"
            ),
            "expected_invariant": "Full cognitive pipeline executes on live OS sandbox Handler v2 receipts with verified calibration",
            "evidence_artifact": f"{base_d}test_w6_19_live_os_sandbox_handler_v2_cognitive_benchmark",
            "platform": plat,
        },
        {
            "criterion_id": "W6-20",
            "stage": "W6-D",
            "attack_scenario": (
                "End-to-end adversarial benchmark: 10x anti-echo-chamber, backdated/post-hoc prediction rejection, "
                "operational-failure non-refutation & refuted-approach anti-repeat enforcement"
            ),
            "expected_invariant": "All four adversarial attacks fail closed with zero confidence inflation or epistemic corruption",
            "evidence_artifact": f"{base_d}test_w6_20_adversarial_echo_chamber_harking_opfail_and_antirepeat",
            "platform": plat,
        },
        {
            "criterion_id": "W6-21",
            "stage": "W6-D",
            "attack_scenario": (
                "End-to-end crash-recovery continuity benchmark across freshly reopened W6ExperienceStore & W6MemoryStore "
                "restoring graph, outbox sync, contradictions, calibration snapshots, protocol revisions & pending reviews"
            ),
            "expected_invariant": "Exact state restored deterministically with honest full_store_rollback_protected=False",
            "evidence_artifact": f"{base_d}test_w6_21_crash_recovery_continuity_across_reopened_stores",
            "platform": plat,
        },
        {
            "criterion_id": "W6-22",
            "stage": "W6-D",
            "attack_scenario": (
                "Dual-path live OS sandbox governance handoff: Path A positive real Handler v2 -> W5-S4 (VERIFIED) -> "
                "W6 CandidateLesson -> T10 -> T11 on fresh temporary migrated 0001-0006 DB; Path B real Handler v2 "
                "OOD/leakage fail-closed -> zero T10/T11 writes"
            ),
            "expected_invariant": "Positive path publishes with verified UPKB integrity; negative path writes 0 rows & 0 bytes",
            "evidence_artifact": f"{base_d}test_w6_22_dual_path_live_os_sandbox_governance_handoff_t10_t11",
            "platform": plat,
        },
        {
            "criterion_id": "W6-23",
            "stage": "W6-D",
            "attack_scenario": (
                "Frozen boundaries & regression verification: UPKB_DDL_MANIFEST_V0006=57 objects, PipelineConfig.evidence_mode='v1', "
                "Handler v2 literal pins, DEFAULT_TOOL_ALLOWLIST_REGISTRY exclusion, validate_upkb.py 33/33 PASS & UPKB zero-byte guard"
            ),
            "expected_invariant": "All frozen W5/UPKB/Handler-v2 invariants remain completely intact",
            "evidence_artifact": f"{base_d}test_w6_23_frozen_boundaries_and_regression_invariants",
            "platform": plat,
        },
        {
            "criterion_id": "W6-24",
            "stage": "W6-D",
            "attack_scenario": (
                "Unified 24-node matrix governance: strict 1-to-1 mapping, anti-redirection, git_revision mismatch guard, "
                "distinct 64-hex evidence_sha256 vs 40-hex git_revision validation & zero-exemption clean-worktree enforcement"
            ),
            "expected_invariant": "Dirty/untracked/ignored worktrees, criterion redirection, and SHA mismatches fail closed",
            "evidence_artifact": f"{base_d}test_w6_24_conformance_matrix_governance_and_anti_tamper",
            "platform": plat,
        },
    )


def execute_w6_full_conformance_matrix(
    repo_root: str | Path,
    *,
    criterion_specs: Sequence[Mapping[str, str]] | None = None,
    platform: str | None = None,
    git_revision: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Execute all 24 canonical W6 criteria live in 24 isolated Git HEAD subprocesses.

    Guarantees:
    - Zero-exemption clean worktree verification before and after execution.
    - Single `git -c core.autocrlf=false archive <HEAD>` snapshot shared across all 24 nodes.
    - Every `W6FullConformanceRecord` binds distinct `evidence_sha256` (64-hex artifact SHA-256
      verified against Git `HEAD` blob) and `git_revision` (40-hex `git rev-parse HEAD`).
    - All 3 frozen Handler v2 source pins verified before launching isolated nodes.
    """
    root = Path(repo_root).resolve()
    actual_plat = "windows" if sys.platform == "win32" else sys.platform
    if platform is not None:
        if not isinstance(platform, str) or not platform.strip():
            raise ValueError(f"platform_mismatch: invalid platform {platform!r}, expected runtime platform {actual_plat!r}")
        supplied_plat = platform.strip()
        if supplied_plat != actual_plat:
            raise ValueError(
                f"platform_mismatch: supplied platform {supplied_plat!r} != runtime platform {actual_plat!r}"
            )
    plat = actual_plat
    ts = generated_at.strip() if isinstance(generated_at, str) and generated_at.strip() else _utc_now_iso()
    _parse_iso_utc(ts, "generated_at")

    actual_head = _verify_strict_git_worktree_clean(root)
    if git_revision is not None:
        if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
            raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
        if git_revision.strip() != actual_head:
            raise ValueError(
                f"git_revision_mismatch: supplied git_revision {git_revision.strip()!r} != actual HEAD {actual_head!r}"
            )
    rev = actual_head

    canonical_specs = build_default_w6_criterion_specs(plat)
    canonical_map = {str(s["criterion_id"]): (str(s["stage"]), str(s["evidence_artifact"])) for s in canonical_specs}
    if criterion_specs is not None:
        supplied_map: dict[str, tuple[str, str]] = {}
        for item in criterion_specs:
            if not isinstance(item, Mapping):
                raise ValueError("non_canonical_conformance_matrix: each criterion spec must be a mapping")
            cid = str(item.get("criterion_id", "")).strip()
            stg = str(item.get("stage", "")).strip()
            art = str(item.get("evidence_artifact", "")).strip()
            atk = item.get("attack_scenario")
            inv = item.get("expected_invariant")
            if not isinstance(atk, str) or not atk.strip():
                raise ValueError(f"non_canonical_conformance_matrix: missing/empty attack_scenario for {cid!r}")
            if not isinstance(inv, str) or not inv.strip():
                raise ValueError(f"non_canonical_conformance_matrix: missing/empty expected_invariant for {cid!r}")
            item_plat = item.get("platform")
            if item_plat is not None and str(item_plat).strip() != plat:
                raise ValueError(
                    f"platform_mismatch: criterion {cid!r} platform {item_plat!r} != runtime platform {plat!r}"
                )
            if cid in supplied_map:
                raise ValueError(f"non_canonical_conformance_matrix: duplicate criterion_id {cid!r}")
            supplied_map[cid] = (stg, art)
        if set(supplied_map.keys()) != ALL_24_W6_CRITERIA:
            missing = sorted(ALL_24_W6_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_24_W6_CRITERIA)
            raise ValueError(f"non_canonical_conformance_matrix: missing={missing!r}, extra={extra!r}")
        for cid, (expected_stage, expected_art) in canonical_map.items():
            got_stage, got_art = supplied_map[cid]
            if got_stage != expected_stage:
                raise ValueError(
                    f"non_canonical_conformance_matrix: criterion {cid!r} stage {got_stage!r} != canonical {expected_stage!r}"
                )
            if got_art != expected_art:
                raise ValueError(
                    f"non_canonical_conformance_matrix: criterion {cid!r} redirected to {got_art!r}, "
                    f"expected canonical {expected_art!r}"
                )
        specs: Sequence[Mapping[str, str]] = criterion_specs
    else:
        specs = canonical_specs

    pins = _verify_all_handler_v2_source_pins()
    head_tar_bytes = _export_git_head_tar_bytes(root, rev)

    node_cache: dict[str, tuple[bool, str, str]] = {}
    records: list[W6FullConformanceRecord] = []
    for spec in specs:
        art = str(spec["evidence_artifact"])
        if art not in node_cache:
            file_sha = verify_evidence_artifact(art, repo_root=root, verify_git_blob=True)
            if not _SHA256_HEX_RE.fullmatch(file_sha):
                raise ValueError(f"invalid_evidence_sha256: {file_sha!r}")
            ok, outcome = _run_unittest_node_live(
                art,
                repo_root=root,
                head_sha=rev,
                git_archive_tar_bytes=head_tar_bytes,
            )
            node_cache[art] = (ok, outcome, file_sha)
        ok, outcome, file_sha = node_cache[art]
        records.append(
            W6FullConformanceRecord(
                criterion_id=str(spec["criterion_id"]),
                stage=str(spec["stage"]),
                attack_scenario=str(spec["attack_scenario"]),
                expected_invariant=str(spec["expected_invariant"]),
                observed_outcome=outcome,
                evidence_artifact=art,
                evidence_sha256=file_sha,
                git_revision=rev,
                platform=plat,
                passed=ok,
            )
        )

    post_head = _verify_strict_git_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    passed_by_id = {r["criterion_id"]: bool(r["passed"]) for r in serialized}
    passed_count = sum(1 for r in serialized if r["passed"])
    durability_scope = (
        "windows_movefile_write_through_and_file_fsync_only_not_power_loss_certified"
        if plat == "windows"
        else "posix_file_and_dir_fsync_ci_same_host_not_hardware_power_loss_certified"
    )
    body: dict[str, Any] = {
        "contract": "factory.w6.conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "trust_tier": "ci_same_host_supervisor",
        "durability_scope": durability_scope,
        "handler_v2_source_sha256": pins["handler_v2_source_sha256"],
        "linux_worker_entrypoint_sha256": pins["linux_worker_entrypoint_sha256"],
        "windows_worker_entrypoint_sha256": pins["windows_worker_entrypoint_sha256"],
        "live_linux_isolation_verified": plat == "linux" and passed_by_id.get("W6-19", False) and passed_by_id.get("W6-22", False),
        "live_windows_isolation_verified": plat == "windows" and passed_by_id.get("W6-19", False) and passed_by_id.get("W6-22", False),
        "real_os_sandbox_e2e_verified": passed_by_id.get("W6-19", False) and passed_by_id.get("W6-22", False),
        "strict_worktree_clean_verified": True,
        "total_criteria": len(serialized),
        "unique_test_nodes": len(node_cache),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 24 and len(serialized) == 24 and len(node_cache) == 24,
        "full_store_rollback_protected": False,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report


__all__ = [
    "ALL_24_W6_CRITERIA",
    "VALID_W6_STAGES",
    "W6FullConformanceRecord",
    "build_default_w6_criterion_specs",
    "execute_w6_full_conformance_matrix",
]
