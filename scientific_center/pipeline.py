"""End-to-end 8-stage Scientific Center MVP pipeline (FRA-251 + FRA-252).

Stages:
1. Query normalization and access-boundary validation.
2. Federated read-only search over UPKB indexes (`sql_fts`, `vector_tfidf`, `graph_links`).
3. Structured hypothesis synthesis with SHA-256 source provenance.
4. Experiment planning bound to Event Intelligence E0.
5. Isolated synthetic E0 scenario execution + leakage/split verification.
6. Independent Critic Gate + Verification report schema checks + offline Task Evidence v1 or explicitly enabled GitHub-backed v2.
7. Machine-readable and Markdown report generation in `output_dir`.
8. Persistent append-only hash-chained `task_ledger` write + re-verification.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from factory_runner.task_ledger import (
    GENESIS_HASH,
    VerificationContext,
    append_event,
    audit_verification_status,
    read_ledger,
)
from factory_runner.task_evidence_v2_coordinator import (
    DEFAULT_MAX_CONTEXT_AGE_SECONDS,
    append_verified_task_evidence_v2,
    consume_trusted_task_evidence_v2_context,
)
from .federated_query import FederatedQueryEngine, QueryRequest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SHA40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_SAFE_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]*$")


@dataclass(frozen=True)
class PipelineConfig:
    query: str
    project_id: str
    upkb_root: Path
    output_dir: Path
    repository: str = "sokfrut-tech/Universal-AI-Factory"
    base_commit: str | None = None
    tested_commit: str | None = None
    profile_id: str = "scientific-center-mvp@v1"
    scenario_name: str = "delayed_direct_effect"
    seed: int = 42
    analyst_id: str = "SCIENTIFIC-ANALYST-1"
    critic_id: str = "SCIENTIFIC-CRITIC-1"
    verifier_id: str = "SCIENTIFIC-VERIFIER-1"
    task_id: str | None = None
    allowed_projects: frozenset[str] | None = None
    fail_adapters: frozenset[str] = frozenset()
    sql_reader_enabled: bool = False
    sql_database_path: Path | None = None
    evidence_mode: str = "v1"
    observer_run_id: int | None = None
    github_actions_api: Any | None = None
    v2_max_context_age_seconds: float = DEFAULT_MAX_CONTEXT_AGE_SECONDS
    v2_reference_time: str | None = None


@dataclass(frozen=True)
class PipelineResult:
    task_id: str
    project_id: str
    status: str
    verification_audit: str
    evidence_contract: str
    ledger_head_hash: str
    hits_count: int
    degraded: bool
    degraded_adapters: tuple[tuple[str, str], ...]
    scenario_name: str
    split_counts: tuple[int, int, int]
    evidence_uris: tuple[str, ...]
    report_json_path: Path
    report_md_path: Path
    ledger_path: Path
    critic_report_sha256: str
    verification_report_sha256: str
    holdout_f1: float
    brier_skill_score: float
    negative_control_false_discoveries: int
    causal_overclaim_count: int


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _canonical_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _resolve_commit_sha(candidate: str | None, repo_root: Path) -> str:
    if candidate is not None:
        if not _SHA40_RE.fullmatch(candidate):
            raise ValueError(f"commit SHA must be 40 hex chars, got: {candidate!r}")
        return candidate.lower()
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        head = proc.stdout.strip()
        if proc.returncode == 0 and _SHA40_RE.fullmatch(head):
            return head.lower()
    except OSError:
        pass
    return "a" * 40


def _load_event_intelligence():
    src_dir = _REPO_ROOT / "research" / "EVENT_INTELLIGENCE" / "e0_prototype" / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    import event_intelligence

    return event_intelligence


def _load_validate_task_evidence():
    tool_path = _REPO_ROOT / "UPKB" / "tools" / "validate_task_evidence.py"
    spec = importlib.util.spec_from_file_location("upkb_validate_task_evidence_sc", tool_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("UPKB validate_task_evidence tool is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate_task_evidence


def _load_validate_task_evidence_v2():
    tool_path = _REPO_ROOT / "UPKB" / "tools" / "validate_task_evidence_v2.py"
    spec = importlib.util.spec_from_file_location("upkb_validate_task_evidence_v2_sc", tool_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("UPKB Task Evidence v2 validator is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate_task_evidence_v2


def _load_github_actions_api(repository: str):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise ValueError("Task Evidence v2 mode requires GH_TOKEN or GITHUB_TOKEN")
    tool_path = _REPO_ROOT / "UPKB" / "tools" / "collect_github_actions_evidence.py"
    spec = importlib.util.spec_from_file_location("upkb_github_actions_api_sc", tool_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("read-only GitHub Actions API client is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.GitHubActionsAPI(repository, token)


def _validate_against_schema(schema_path: Path, payload: dict[str, Any], label: str) -> None:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(payload), key=lambda err: list(map(str, err.absolute_path)))
    if errors:
        raise ValueError(f"{label} failed schema validation: {errors[0].message}")


def run_scientific_center_mvp(config: PipelineConfig) -> PipelineResult:
    """Execute the consolidated 8-stage Scientific Center workflow in `output_dir`."""
    query = config.query.strip()
    if not query:
        raise ValueError("query must be non-empty")
    if not config.project_id.strip():
        raise ValueError("project_id must be non-empty")
    roles = (config.analyst_id.strip(), config.critic_id.strip(), config.verifier_id.strip())
    if any(not role for role in roles) or len(set(roles)) != 3:
        raise ValueError("analyst_id, critic_id, and verifier_id must be non-empty and pairwise distinct")
    if config.evidence_mode not in {"v1", "v2"}:
        raise ValueError("evidence_mode must be 'v1' or 'v2'")
    evidence_api = None
    if config.evidence_mode == "v2":
        if not isinstance(config.observer_run_id, int) or isinstance(config.observer_run_id, bool) or config.observer_run_id <= 0:
            raise ValueError("Task Evidence v2 mode requires a positive observer_run_id")
        if config.base_commit is None or config.tested_commit is None:
            raise ValueError("Task Evidence v2 mode requires explicit base_commit and tested_commit SHAs")
        if (
            isinstance(config.v2_max_context_age_seconds, bool)
            or not isinstance(config.v2_max_context_age_seconds, (int, float))
            or not math.isfinite(config.v2_max_context_age_seconds)
            or config.v2_max_context_age_seconds <= 0
        ):
            raise ValueError("Task Evidence v2 mode requires a positive finite v2_max_context_age_seconds")
        evidence_api = (
            config.github_actions_api
            if config.github_actions_api is not None
            else _load_github_actions_api(config.repository)
        )

    allowed_projects = config.allowed_projects if config.allowed_projects is not None else frozenset({config.project_id})
    if not allowed_projects or config.project_id not in allowed_projects:
        raise PermissionError("access_denied: target project_id is outside allowed_projects")

    upkb_root = Path(config.upkb_root).resolve()
    out_dir = Path(config.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir = out_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    base_commit = _resolve_commit_sha(config.base_commit, upkb_root.parent)
    tested_commit = _resolve_commit_sha(config.tested_commit, upkb_root.parent)
    raw_task_id = config.task_id or f"SCI-MVP-{config.project_id}-{tested_commit[:8]}"
    safe_task_id = re.sub(r"[^A-Z0-9._:-]+", "-", raw_task_id.upper())[:120].strip("-._:")
    if not safe_task_id or not _SAFE_ID_RE.fullmatch(safe_task_id):
        raise ValueError(f"invalid generated task_id: {safe_task_id!r}")
    v_ctx = VerificationContext(
        project_id=config.project_id,
        repository=config.repository,
        base_commit=base_commit,
        tested_commit=tested_commit,
        profile_id=config.profile_id,
        required_check_ids=frozenset({"federated-query", "e0-experiment", "critic-and-verifier-gates"}),
        allowed_evidence_hosts=frozenset({"github.com"}),
    )

    # Stages 1 & 2: Query & Federated Search
    if config.sql_reader_enabled and config.sql_database_path is None:
        raise ValueError("sql_database_path is required when sql_reader_enabled is true")
    engine = FederatedQueryEngine(
        upkb_root,
        sql_database_path=config.sql_database_path if config.sql_reader_enabled else None,
    )
    search_resp = engine.search(
        QueryRequest(
            query=query,
            allowed_projects=allowed_projects,
            top_k=5,
            fail_adapters=config.fail_adapters,
        )
    )
    if search_resp.policy_notice and search_resp.policy_notice.startswith("access_denied"):
        raise PermissionError(search_resp.policy_notice)
    search_summary_bytes = _canonical_json_bytes(
        {
            "query": search_resp.query,
            "adapters_used": list(search_resp.adapters_used),
            "degraded": search_resp.degraded,
            "degraded_adapters": list(search_resp.degraded_adapters),
            "hits": [
                {
                    "record_id": hit.record_id,
                    "record_kind": hit.record_kind,
                    "source_path": hit.source_path,
                    "source_sha256": hit.source_sha256,
                    "rrf_score": hit.rrf_score,
                }
                for hit in search_resp.hits
            ],
        }
    )
    (artifacts_dir / "federated_search.json").write_bytes(search_summary_bytes)
    search_sha256 = _sha256_bytes(search_summary_bytes)

    # Stage 3: Hypothesis synthesis
    reviewed_source_ids = ["E0-SYNTHETIC-SCENARIO"] + [
        re.sub(r"[^A-Z0-9._:-]+", "-", hit.record_id.upper()) for hit in search_resp.hits
    ]
    reviewed_source_ids = list(dict.fromkeys(reviewed_source_ids))
    hypothesis = {
        "hypothesis_id": f"HYP-{safe_task_id}",
        "project_id": config.project_id,
        "query": query,
        "statement": (
            f"For scenario {config.scenario_name!r}, chronological splitting keeps "
            "evaluator ground_truth isolated from input metadata and prevents timestamp leakage."
        ),
        "retrieved_sources": [
            {
                "record_id": hit.record_id,
                "record_kind": hit.record_kind,
                "source_path": hit.source_path,
                "source_sha256": hit.source_sha256,
                "matched_adapters": list(hit.matched_adapters),
                "rrf_score": hit.rrf_score,
            }
            for hit in search_resp.hits
        ],
    }

    # Stage 4: Experiment plan
    experiment_plan = {
        "engine": "event_intelligence_e0",
        "scenario_name": config.scenario_name,
        "seed": config.seed,
        "split_ratios": {"train": 0.6, "validation": 0.2, "test": 0.2},
        "checks": [
            "split_disjointness_and_monotonic_order",
            "tied_timestamp_non_splitting",
            "evaluator_only_ground_truth_isolation",
            "heldout_predictive_metrics_and_calibration",
            "paired_negative_control_and_causal_overclaim_gates",
            "artifact_sha256_reproducibility",
        ],
    }

    # Stage 5: Execute E0 experiment and held-out evaluation
    ei = _load_event_intelligence()
    exp_dir = out_dir / "e0_experiment"
    bundle = ei.generate_scenario(config.scenario_name, seed=config.seed)
    written_paths = ei.write_scenario(bundle, exp_dir)
    train, validation, test = ei.temporal_split(bundle.events)

    split_total = len(train) + len(validation) + len(test)
    if split_total != len(bundle.events) or not (train and validation and test):
        raise AssertionError("temporal_split produced empty or incomplete partition")
    def _ts(ev: Any) -> datetime:
        return datetime.fromisoformat(ev.event_time.replace("Z", "+00:00"))

    if max(_ts(e) for e in train) >= min(_ts(e) for e in validation):
        raise AssertionError("temporal leakage between train and validation splits")
    if max(_ts(e) for e in validation) >= min(_ts(e) for e in test):
        raise AssertionError("temporal leakage between validation and test splits")

    events_text = Path(written_paths["events"]).read_text(encoding="utf-8")
    meta_text = Path(written_paths["metadata"]).read_text(encoding="utf-8")
    if "hidden_common_driver" in events_text or "edges" in meta_text or bundle.metadata.get("ground_truth_separated") is not True:
        raise AssertionError("ground truth leaked into model input files")

    holdout_metrics = ei.evaluate_scenario_holdout(bundle)
    neg_control_bundle = ei.generate_scenario("negative_control", seed=config.seed)
    neg_control_metrics = ei.evaluate_scenario_holdout(neg_control_bundle)
    holdout_payload = {
        **holdout_metrics.to_dict(),
        "negative_control_false_discoveries": neg_control_metrics.false_discoveries,
    }

    artifact_digests = {
        key: _sha256_file(Path(path_str)) for key, path_str in written_paths.items()
    }
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    # Stage 6: Critic/Verifier reports + fail-closed Task Evidence v1 or opt-in v2
    if holdout_metrics.causal_overclaim_count != 0:
        raise AssertionError(
            f"critic gate failed: causal_overclaim_count={holdout_metrics.causal_overclaim_count} (must be 0)"
        )
    if neg_control_metrics.false_discoveries != 0:
        raise AssertionError(
            "critic gate failed: paired negative_control false discoveries="
            f"{neg_control_metrics.false_discoveries} (must be 0)"
        )

    critic_report = {
        "critic_report_id": f"CRIT-{safe_task_id}",
        "research_id": f"RES-{safe_task_id}",
        "claim_id": f"CLM-{safe_task_id}",
        "project_id": config.project_id,
        "analyst_id": roles[0],
        "critic_id": roles[1],
        "upkb_commit": tested_commit,
        "generated_at": now_iso,
        "method": "reproducibility_review",
        "outcome": "NO_ISSUE_FOUND",
        "reviewed_source_ids": reviewed_source_ids,
        "findings": [
            f"Checked {len(bundle.events)} E0 events across temporal splits ({len(train)}, {len(validation)}, {len(test)}).",
            "Confirmed evaluator_only/ground_truth.json isolation and zero tied-timestamp boundary crossing.",
            (
                f"Held-out E0 evaluation: F1={holdout_metrics.f1:.3f}, "
                f"BrierSkill={holdout_metrics.brier_skill_score:.3f}, "
                f"negative_control false discoveries={neg_control_metrics.false_discoveries}, "
                f"causal overclaims={holdout_metrics.causal_overclaim_count}."
            ),
        ],
        "alternatives": [
            (
                f"Evaluated paired negative_control (seed={config.seed}) with "
                f"{neg_control_metrics.false_discoveries} false discoveries."
            )
        ],
        "missing_assumptions": [],
        "counterexamples": [],
        "risks": (
            [f"Federated search operated in degraded mode for: {search_resp.degraded_adapters}"]
            if search_resp.degraded
            else []
        ),
        "unresolved": [],
        "abstentions": [],
    }
    _validate_against_schema(
        upkb_root / "SCHEMA" / "critic_report.schema.json",
        critic_report,
        "critic_report",
    )
    critic_bytes = _canonical_json_bytes(critic_report)
    critic_path = artifacts_dir / "critic_report.json"
    critic_path.write_bytes(critic_bytes)
    critic_sha256 = _sha256_bytes(critic_bytes)

    verification_report = {
        "report_id": f"VRPT-{safe_task_id}",
        "research_id": f"RES-{safe_task_id}",
        "claim_id": f"CLM-{safe_task_id}",
        "project_id": config.project_id,
        "analyst_id": roles[0],
        "verifier_id": roles[2],
        "upkb_commit": tested_commit,
        "generated_at": now_iso,
        "method": "reproducible_test",
        "outcome": "PASS",
        "execution_status": "completed",
        "reviewed_source_ids": reviewed_source_ids,
        "evidence": [
            f"E0 events.jsonl SHA-256={artifact_digests['events']}",
            f"E0 metadata.json SHA-256={artifact_digests['metadata']}",
            (
                f"E0 holdout F1={holdout_metrics.f1:.3f} BrierSkill={holdout_metrics.brier_skill_score:.3f} "
                f"NegCtrlFD={neg_control_metrics.false_discoveries} CausalOverclaims={holdout_metrics.causal_overclaim_count}"
            ),
            f"Critic report SHA-256={critic_sha256}",
        ],
        "unverified": [],
    }
    _validate_against_schema(
        upkb_root / "SCHEMA" / "verification_report.schema.json",
        verification_report,
        "verification_report",
    )
    verif_bytes = _canonical_json_bytes(verification_report)
    verif_path = artifacts_dir / "verification_report.json"
    verif_path.write_bytes(verif_bytes)
    verif_sha256 = _sha256_bytes(verif_bytes)

    commit_uri = f"https://github.com/{config.repository}/commit/{tested_commit}"
    v1_evidence_payload = {
        "contract": "factory.task-verification",
        "contract_version": 1,
        "task_id": safe_task_id,
        "project_id": config.project_id,
        "repository": config.repository,
        "base_commit": base_commit,
        "tested_commit": tested_commit,
        "profile_id": config.profile_id,
        "checks": [
            {
                "check_id": "federated-query",
                "result": "passed",
                "exit_code": 0,
                "evidence": {
                    "kind": "test_report",
                    "uri": commit_uri,
                    "sha256": search_sha256,
                },
            },
            {
                "check_id": "e0-experiment",
                "result": "passed",
                "exit_code": 0,
                "evidence": {
                    "kind": "artifact",
                    "uri": commit_uri,
                    "sha256": artifact_digests["metadata"],
                },
            },
            {
                "check_id": "critic-and-verifier-gates",
                "result": "passed",
                "exit_code": 0,
                "evidence": {
                    "kind": "test_report",
                    "uri": commit_uri,
                    "sha256": verif_sha256,
                },
            },
        ],
        "verified_by": roles[2],
        "verified_at": now_iso,
    }
    validate_task_evidence = _load_validate_task_evidence()
    v1_errors = validate_task_evidence(
        v1_evidence_payload,
        expected_task_id=safe_task_id,
        expected_project_id=config.project_id,
        expected_repository=config.repository,
        expected_base_commit=base_commit,
        expected_tested_commit=tested_commit,
        expected_profile_id=config.profile_id,
        required_check_ids={"federated-query", "e0-experiment", "critic-and-verifier-gates"},
        allowed_evidence_hosts={"github.com"},
    )
    if v1_errors:
        raise ValueError("Task Evidence Contract v1 validation failed: " + "; ".join(v1_errors))

    evidence_contract = "factory.task-verification@1"
    v2_evidence_payload: dict[str, Any] | None = None
    trusted_v2_context = None
    if config.evidence_mode == "v2":
        assert evidence_api is not None
        assert config.observer_run_id is not None
        trusted_v2_context = consume_trusted_task_evidence_v2_context(
            evidence_api,
            repository=config.repository,
            observer_run_id=config.observer_run_id,
            task_context=v_ctx,
            required_source_job="core-tests",
            max_context_age_seconds=config.v2_max_context_age_seconds,
            reference_time=config.v2_reference_time,
        )
        v2_evidence_payload = dict(v1_evidence_payload)
        v2_evidence_payload["contract_version"] = 2
        v2_evidence_payload["independent_verification"] = trusted_v2_context.independent_verification
        validate_task_evidence_v2 = _load_validate_task_evidence_v2()
        v2_errors = validate_task_evidence_v2(
            v2_evidence_payload,
            expected_task_id=safe_task_id,
            expected_project_id=config.project_id,
            expected_repository=config.repository,
            expected_base_commit=base_commit,
            expected_tested_commit=tested_commit,
            expected_profile_id=config.profile_id,
            required_check_ids={"federated-query", "e0-experiment", "critic-and-verifier-gates"},
            allowed_evidence_hosts={"github.com"},
            expected_independent_verification=dict(
                trusted_v2_context.verification_context.expected_independent_verification
            ),
        )
        if v2_errors:
            raise ValueError(
                "Task Evidence Contract v2 validation failed: " + "; ".join(v2_errors)
            )
        evidence_contract = "factory.task-verification@2"

    # Stage 7: Write final reports
    report_obj = {
        "schema_version": "1.0.0",
        "task_id": safe_task_id,
        "project_id": config.project_id,
        "generated_at": now_iso,
        "base_commit": base_commit,
        "tested_commit": tested_commit,
        "search": {
            "query": search_resp.query,
            "adapters_used": list(search_resp.adapters_used),
            "degraded": search_resp.degraded,
            "degraded_adapters": list(search_resp.degraded_adapters),
            "hits_count": len(search_resp.hits),
            "top_hit_ids": [hit.record_id for hit in search_resp.hits],
            "search_summary_sha256": search_sha256,
        },
        "hypothesis": hypothesis,
        "experiment_plan": experiment_plan,
        "experiment_result": {
            "event_count": len(bundle.events),
            "split_counts": [len(train), len(validation), len(test)],
            "artifact_digests": artifact_digests,
            "holdout_metrics": holdout_payload,
        },
        "verification": {
            "critic_outcome": critic_report["outcome"],
            "critic_report_sha256": critic_sha256,
            "verifier_outcome": verification_report["outcome"],
            "verification_report_sha256": verif_sha256,
            "evidence_contract": evidence_contract,
        },
    }
    report_json_path = out_dir / "scientific_report.json"
    report_json_bytes = _canonical_json_bytes(report_obj)
    report_json_path.write_bytes(report_json_bytes)
    report_json_sha256 = _sha256_bytes(report_json_bytes)

    hit_lines = "\n".join(
        f"- `{h.record_id}` ({h.record_kind}, adapters={','.join(h.matched_adapters)}, rrf={h.rrf_score})"
        for h in search_resp.hits
    ) or "- *(no UPKB hits matched)*"
    lead_text = (
        f"{holdout_metrics.mean_lead_time_seconds:.2f}s"
        if holdout_metrics.mean_lead_time_seconds is not None
        else "n/a"
    )
    report_md = (
        f"# Scientific Center MVP Report — `{safe_task_id}`\n\n"
        f"- **Project**: `{config.project_id}`\n"
        f"- **Query**: `{query}`\n"
        f"- **Tested Commit**: `{tested_commit}`\n"
        f"- **Adapters Used**: `{', '.join(search_resp.adapters_used)}` "
        f"(degraded=`{search_resp.degraded}`)\n\n"
        f"## Retrieved UPKB Provenance\n{hit_lines}\n\n"
        f"## E0 Synthetic Experiment (`{config.scenario_name}`, seed={config.seed})\n"
        f"- Total events: `{len(bundle.events)}` (train=`{len(train)}`, validation=`{len(validation)}`, test=`{len(test)}`)\n"
        f"- Ground truth isolated: `{bundle.metadata['ground_truth_separated']}`\n"
        f"- `events.jsonl` SHA-256: `{artifact_digests['events']}`\n\n"
        f"## Held-Out E0 Metrics\n"
        f"- Precision / Recall / F1: `{holdout_metrics.precision:.3f}` / `{holdout_metrics.recall:.3f}` / `{holdout_metrics.f1:.3f}`\n"
        f"- Brier Skill Score: `{holdout_metrics.brier_skill_score:.4f}`\n"
        f"- Mean Lead Time: `{lead_text}`\n"
        f"- False Alerts / 1k Events: `{holdout_metrics.false_alerts_per_1k_events:.2f}`\n"
        f"- Paired `negative_control` False Discoveries: `{neg_control_metrics.false_discoveries}`\n"
        f"- Causal Overclaim Count: `{holdout_metrics.causal_overclaim_count}`\n\n"
        f"## Independent Gates\n"
        f"- Critic (`{roles[1]}`): `{critic_report['outcome']}` (`{critic_sha256}`)\n"
        f"- Verifier (`{roles[2]}`): `{verification_report['outcome']}` (`{verif_sha256}`)\n"
    )
    report_md_path = out_dir / "scientific_report.md"
    report_md_path.write_text(report_md, encoding="utf-8", newline="\n")

    # Stage 8: Persist & verify hash-chained task_ledger
    ledger_path = out_dir / "task_ledger.jsonl"
    snap = append_event(
        ledger_path,
        task_id=safe_task_id,
        actor=roles[0],
        event_type="task.created",
        payload={"query": query, "project_id": config.project_id},
        expected_head=GENESIS_HASH,
        event_id="evt-01-created",
        timestamp=now_iso,
    )
    snap = append_event(
        ledger_path,
        task_id=safe_task_id,
        actor=roles[0],
        event_type="task.claimed",
        payload={"owner": roles[0]},
        expected_head=snap.head_hash,
        event_id="evt-02-claimed",
        timestamp=now_iso,
    )
    snap = append_event(
        ledger_path,
        task_id=safe_task_id,
        actor=roles[0],
        event_type="task.started",
        payload={"scenario": config.scenario_name, "seed": config.seed},
        expected_head=snap.head_hash,
        event_id="evt-03-started",
        timestamp=now_iso,
    )
    completion_payload = {
        "report_json": report_json_path.name,
        "report_sha256": report_json_sha256,
        "critic_sha256": critic_sha256,
        "verification_sha256": verif_sha256,
        "evidence_contract": evidence_contract,
    }
    if config.evidence_mode == "v2":
        if evidence_api is None or config.observer_run_id is None or v2_evidence_payload is None or trusted_v2_context is None:
            raise AssertionError("Task Evidence v2 coordinator context was not prepared")
        snap = append_verified_task_evidence_v2(
            evidence_api,
            repository=config.repository,
            observer_run_id=config.observer_run_id,
            task_context=v_ctx,
            ledger_path=ledger_path,
            required_source_job="core-tests",
            task_id=safe_task_id,
            actor=roles[2],
            event_type="task.verification_passed",
            payload=v2_evidence_payload,
            expected_head=snap.head_hash,
            event_id="evt-04-verified",
            timestamp=now_iso,
            max_context_age_seconds=config.v2_max_context_age_seconds,
            reference_time=config.v2_reference_time,
        )
        snap = append_verified_task_evidence_v2(
            evidence_api,
            repository=config.repository,
            observer_run_id=config.observer_run_id,
            task_context=v_ctx,
            ledger_path=ledger_path,
            required_source_job="core-tests",
            task_id=safe_task_id,
            actor=roles[2],
            event_type="task.completed",
            payload=completion_payload,
            expected_head=snap.head_hash,
            event_id="evt-05-completed",
            timestamp=now_iso,
            max_context_age_seconds=config.v2_max_context_age_seconds,
            reference_time=config.v2_reference_time,
        )
    else:
        snap = append_event(
            ledger_path,
            task_id=safe_task_id,
            actor=roles[2],
            event_type="task.verification_passed",
            payload=v1_evidence_payload,
            expected_head=snap.head_hash,
            event_id="evt-04-verified",
            timestamp=now_iso,
            verification_context=v_ctx,
        )
        snap = append_event(
            ledger_path,
            task_id=safe_task_id,
            actor=roles[2],
            event_type="task.completed",
            payload=completion_payload,
            expected_head=snap.head_hash,
            event_id="evt-05-completed",
            timestamp=now_iso,
            verification_context=v_ctx,
            require_v1_evidence=True,
        )
    verified_snap = read_ledger(ledger_path, safe_task_id)
    audit_state = (
        audit_verification_status(verified_snap, trusted_v2_context.verification_context)
        if config.evidence_mode == "v2" and trusted_v2_context is not None
        else audit_verification_status(verified_snap)
    )
    expected_audit = "v2_verified" if config.evidence_mode == "v2" else "v1_verified"
    if verified_snap.status != "completed" or audit_state != expected_audit:
        raise AssertionError("persisted ledger verification check failed")

    return PipelineResult(
        task_id=safe_task_id,
        project_id=config.project_id,
        status=verified_snap.status,
        verification_audit=audit_state,
        evidence_contract=evidence_contract,
        ledger_head_hash=verified_snap.head_hash,
        hits_count=len(search_resp.hits),
        degraded=search_resp.degraded,
        degraded_adapters=search_resp.degraded_adapters,
        scenario_name=config.scenario_name,
        split_counts=(len(train), len(validation), len(test)),
        evidence_uris=(commit_uri,),
        report_json_path=report_json_path,
        report_md_path=report_md_path,
        ledger_path=ledger_path,
        critic_report_sha256=critic_sha256,
        verification_report_sha256=verif_sha256,
        holdout_f1=holdout_metrics.f1,
        brier_skill_score=holdout_metrics.brier_skill_score,
        negative_control_false_discoveries=neg_control_metrics.false_discoveries,
        causal_overclaim_count=holdout_metrics.causal_overclaim_count,
    )
