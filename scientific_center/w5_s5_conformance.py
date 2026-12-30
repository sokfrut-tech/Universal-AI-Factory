"""W5-S5-D Unified Live 32-Unique-Node Conformance Matrix (`S5-01`–`S5-32`).

Composes the canonical 1-to-1 Section 9.2 mapping across all four implementation slices:
- `W5-S5-A` (`S5-01`–`S5-10`, 10 unique nodes)
- `W5-S5-B` (`S5-11`–`S5-23`, 13 unique nodes)
- `W5-S5-C` (`S5-24`–`S5-30`, 7 unique nodes)
- `W5-S5-D` (`S5-31`–`S5-32`, 2 unique nodes)

Executes every criterion live from committed Git `HEAD` blobs via a single
`git -c core.autocrlf=false archive <HEAD>` snapshot in 32 isolated `python -B`
subprocesses with pre/post `.py`/`.pyc` mutation checks and clean worktree
verification, emitting a JCS-hashed conformance report with honest trust-tier
and durability metadata (`external_anti_rollback=False`).
"""
from __future__ import annotations

from collections.abc import Mapping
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
from .w5_knowledge_proposal import build_default_s5a_criterion_specs
from .w5_promotion_gate import build_default_s5c_criterion_specs
from .w5_publication_bridge import build_default_s5b_criterion_specs

ALL_32_S5_CRITERIA: frozenset[str] = frozenset(f"S5-{i:02d}" for i in range(1, 33))
_GIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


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
    file anywhere in the repository can pass clean-worktree verification. Callers/CI should
    run with `PYTHONDONTWRITEBYTECODE=1` / `python -B`.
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


@dataclass(frozen=True)
class W5S5FullConformanceRecord:
    """Single Section 9.2 criterion record for the unified W5-S5 32-node matrix."""

    criterion_id: str
    attack_scenario: str
    expected_invariant: str
    observed_outcome: str
    evidence_artifact: str
    evidence_sha256: str
    platform: str
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "attack_scenario": self.attack_scenario,
            "expected_invariant": self.expected_invariant,
            "observed_outcome": self.observed_outcome,
            "evidence_artifact": self.evidence_artifact,
            "evidence_sha256": self.evidence_sha256,
            "platform": self.platform,
            "passed": self.passed,
        }


def build_default_s5_full_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return canonical 1-to-1 Section 9.2 mapping for ALL 32 W5-S5 criteria (`S5-01`–`S5-32`)."""
    s5a = build_default_s5a_criterion_specs(platform_name)
    s5b = build_default_s5b_criterion_specs(platform_name)
    s5c = build_default_s5c_criterion_specs(platform_name)
    base_d = "tests/test_w5_s5d_e2e_and_conformance.py::TestW5S5DEndToEndAndConformance."
    s5d = (
        {
            "criterion_id": "S5-31",
            "attack_scenario": (
                "Two-part lifecycle under frozen W5-S0..S4 boundaries: Part 1 real OS sandbox "
                "(Linux bubblewrap / Windows AppContainer) -> S4-A/S4-B honest ABSTAIN -> S5-A T10 fail-closed "
                "zero staging/UPKB writes; Part 2 separate synthetic signed S3 contract fixture (not a live "
                "sandbox execution; holdout_f1 + brier_score, platform-accurate OS/backend) -> S4-A -> S4-B "
                "-> S5-A (T10) -> S5-B (T11 UPKBSQLBridge on real 0001-0006 DB, verify_upkb_world_integrity PASS) "
                "-> S5-C (Promotion + Rollback), with evidence_mode='v1' untouched"
            ),
            "expected_invariant": "S5-SEC-01..12",
            "evidence_artifact": base_d + "test_s5_31_live_os_sandbox_full_lifecycle_e2e_s1_to_s5c",
        },
        {
            "criterion_id": "S5-32",
            "attack_scenario": (
                "Unified 32-unique-node S5-01..S5-32 conformance matrix governance (rejecting redirection, "
                "missing/extra criteria, dirty git worktree including ANY untracked file or .pyc bytecode "
                "with zero exemptions, mismatched HEAD) and frozen boundary invariants"
            ),
            "expected_invariant": "S5-SEC-12",
            "evidence_artifact": base_d + "test_s5_32_conformance_matrix_governance_and_frozen_boundaries",
        },
    )
    combined = tuple(dict(s) for s in (*s5a, *s5b, *s5c, *s5d))
    ids = {s["criterion_id"] for s in combined}
    arts = {s["evidence_artifact"] for s in combined}
    if len(combined) != 32 or ids != ALL_32_S5_CRITERIA or len(arts) != 32:
        raise RuntimeError(
            f"canonical_s5_matrix_invariant_broken: count={len(combined)}, unique_ids={len(ids)}, unique_nodes={len(arts)}"
        )
    return combined


def execute_w5_s5_full_conformance_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute ALL 32 Section 9.2 criteria (`S5-01`–`S5-32`) live from committed Git `HEAD` blobs.

    Every criterion runs in its own isolated `python -B` subprocess unpacked from a single
    `git -c core.autocrlf=false archive <HEAD>` snapshot with pre/post `.py`/`.pyc` mutation checks.
    """
    root = Path(repo_root).resolve()
    plat = (platform or ("windows" if sys.platform == "win32" else sys.platform)).strip()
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

    canonical_specs = build_default_s5_full_criterion_specs(plat)
    canonical_map = {str(s["criterion_id"]): str(s["evidence_artifact"]) for s in canonical_specs}
    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for item in criterion_specs:
            cid = str(item.get("criterion_id", "")).strip()
            art = str(item.get("evidence_artifact", "")).strip()
            if cid in supplied_map:
                raise ValueError(f"non_canonical_conformance_matrix: duplicate criterion_id {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != ALL_32_S5_CRITERIA:
            missing = sorted(ALL_32_S5_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_32_S5_CRITERIA)
            raise ValueError(f"non_canonical_conformance_matrix: missing={missing!r}, extra={extra!r}")
        for cid, expected_art in canonical_map.items():
            if supplied_map[cid] != expected_art:
                raise ValueError(
                    f"non_canonical_conformance_matrix: criterion {cid!r} redirected to {supplied_map[cid]!r}, "
                    f"expected canonical {expected_art!r}"
                )
        specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] = criterion_specs
    else:
        specs = canonical_specs

    head_tar_bytes = _export_git_head_tar_bytes(root, rev)
    node_cache: dict[str, tuple[bool, str, str]] = {}
    records: list[W5S5FullConformanceRecord] = []
    for spec in specs:
        art = str(spec["evidence_artifact"])
        if art not in node_cache:
            file_sha = verify_evidence_artifact(art, repo_root=root, verify_git_blob=True)
            ok, outcome = _run_unittest_node_live(
                art,
                repo_root=root,
                head_sha=rev,
                git_archive_tar_bytes=head_tar_bytes,
            )
            node_cache[art] = (ok, outcome, file_sha)
        ok, outcome, file_sha = node_cache[art]
        records.append(
            W5S5FullConformanceRecord(
                criterion_id=str(spec["criterion_id"]),
                attack_scenario=str(spec["attack_scenario"]),
                expected_invariant=str(spec["expected_invariant"]),
                observed_outcome=outcome,
                evidence_artifact=art,
                evidence_sha256=file_sha,
                platform=plat,
                passed=ok,
            )
        )

    post_head = _verify_strict_git_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    passed_count = sum(1 for r in serialized if r["passed"])
    durability_scope = (
        "windows_movefile_write_through_and_file_fsync_only_not_power_loss_certified"
        if plat == "windows"
        else "posix_file_and_dir_fsync_ci_same_host_not_hardware_power_loss_certified"
    )
    body: dict[str, Any] = {
        "contract": "factory.w5.s5-conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "trust_tier": "ci_same_host_supervisor",
        "durability_scope": durability_scope,
        "e2e_scope": "two_part_real_os_sandbox_abstain_plus_synthetic_signed_s3_fixture_s4_s5_chain_frozen_s3_boundary",
        "strict_worktree_clean_verified": True,
        "total_criteria": len(serialized),
        "unique_test_nodes": len(node_cache),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 32 and len(serialized) == 32 and len(node_cache) == 32,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report


__all__ = [
    "ALL_32_S5_CRITERIA",
    "W5S5FullConformanceRecord",
    "build_default_s5_full_criterion_specs",
    "execute_w5_s5_full_conformance_matrix",
]
