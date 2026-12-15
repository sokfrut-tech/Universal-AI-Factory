"""Command-line entry point for the offline v1 and opt-in GitHub-backed v2 Scientific Center MVP."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .pipeline import PipelineConfig, run_scientific_center_mvp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True, help="Research query string")
    parser.add_argument("--project", default="UNIVERSAL_AI_FACTORY", help="Target project_id")
    parser.add_argument(
        "--upkb-root",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "UPKB",
        help="Path to UPKB directory",
    )
    parser.add_argument("--output-dir", type=Path, required=True, help="Output directory")
    parser.add_argument("--scenario", default="delayed_direct_effect", help="E0 synthetic scenario")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument(
        "--base-commit",
        help="Explicit 40-character base SHA (required for v2)",
    )
    parser.add_argument(
        "--tested-commit",
        help="Explicit 40-character tested checkout SHA (required for v2)",
    )
    parser.add_argument(
        "--evidence-mode",
        choices=("v1", "v2"),
        default="v1",
        help="v1 is offline by default; v2 requires a completed trusted GitHub observer run",
    )
    parser.add_argument(
        "--observer-run-id",
        type=int,
        help="Completed trusted-evidence-collector workflow run ID (required for v2)",
    )
    args = parser.parse_args(argv)

    result = run_scientific_center_mvp(
        PipelineConfig(
            query=args.query,
            project_id=args.project,
            upkb_root=args.upkb_root,
            output_dir=args.output_dir,
            scenario_name=args.scenario,
            seed=args.seed,
            base_commit=args.base_commit,
            tested_commit=args.tested_commit,
            evidence_mode=args.evidence_mode,
            observer_run_id=args.observer_run_id,
        )
    )
    print(
        json.dumps(
            {
                "task_id": result.task_id,
                "project_id": result.project_id,
                "status": result.status,
                "verification_audit": result.verification_audit,
                "evidence_contract": result.evidence_contract,
                "ledger_head_hash": result.ledger_head_hash,
                "hits_count": result.hits_count,
                "degraded": result.degraded,
                "scenario_name": result.scenario_name,
                "split_counts": list(result.split_counts),
                "holdout_f1": result.holdout_f1,
                "brier_skill_score": result.brier_skill_score,
                "negative_control_false_discoveries": result.negative_control_false_discoveries,
                "causal_overclaim_count": result.causal_overclaim_count,
                "report_json_path": str(result.report_json_path),
                "ledger_path": str(result.ledger_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
