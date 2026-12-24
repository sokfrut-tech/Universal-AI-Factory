"""W5-S0 Contract Freeze schema and state-transition conformance tests (design/schema only).

No W5 runtime code is imported or executed here. This suite verifies:
1. All 9 W5 Draft 2020-12 JSON Schemas are valid schemas and enforce additionalProperties=false.
2. Positive fixtures validate cleanly against every W5 contract schema.
3. Fail-closed negative fixtures (unknown fields, missing required fields, illegal status/category
   combinations, missing controls/falsifiers/null hypotheses, unverified pins, revoked keys,
   non-proposal writes, missing auto-rollback) are rejected by the schemas.
4. UPKB/SCHEMA/w5/state_transitions.json is internally consistent, orchestrator-owned, covers
   all 12 states and W5-C01..W5-C20, and forbids illegal shortcuts (RUNNING->VERIFIED/PUBLISHED/PROMOTED).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from validate_w5_contracts import (  # noqa: E402
    W5ContractValidationError,
    canonical_contract_digest,
    require_valid_w5_contract,
    validate_w5_contract,
)

W5_SCHEMA_DIR = ROOT / "UPKB" / "SCHEMA" / "w5"

W5_SCHEMA_FILES = (
    "research_task.schema.json",
    "hypothesis_set.schema.json",
    "evidence_bundle.schema.json",
    "experiment_spec.schema.json",
    "execution_receipt.schema.json",
    "critic_report.schema.json",
    "verification_attestation.schema.json",
    "knowledge_write_proposal.schema.json",
    "promotion_request.schema.json",
)

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
SHA40 = "d" * 40
SIG_128 = "e" * 128
TS_1 = "2026-12-24T08:00:00Z"
TS_2 = "2026-12-24T08:05:00Z"


def _load_schema(filename: str) -> dict:
    return json.loads((W5_SCHEMA_DIR / filename).read_text(encoding="utf-8"))


def _validate(schema_file: str, instance: dict) -> list[str]:
    schema = _load_schema(schema_file)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    return [
        f"{'.'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}"
        for err in sorted(validator.iter_errors(instance), key=lambda e: list(map(str, e.absolute_path)))
    ]


def _valid_fixtures() -> dict[str, dict]:
    return {
        "research_task.schema.json": {
            "contract": "factory.w5.research-task",
            "contract_version": 1,
            "task_id": "W5-TASK-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "research_id": "RES-W5-001",
            "question": "Does strict chronological splitting eliminate timestamp leakage on E0?",
            "scope": {
                "allowed_projects": ["UNIVERSAL_AI_FACTORY"],
                "domains": ["technological"],
                "out_of_scope": ["production_deployment"],
            },
            "constraints": ["no_authoritative_upkb_writes", "budget_zero_usd"],
            "success_criteria": [
                {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"}
            ],
            "budget": {"max_wall_seconds": 120.0, "max_experiments": 3, "max_cost_usd": 0.0},
            "created_by": "PLANNER-1",
            "created_at": TS_1,
            "idempotency_key": SHA_A,
        },
        "hypothesis_set.schema.json": {
            "contract": "factory.w5.hypothesis-set",
            "contract_version": 1,
            "hypothesis_set_id": "HYPSET-001",
            "research_task_id": "W5-TASK-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "hypotheses": [
                {
                    "hypothesis_id": "HYP-001",
                    "statement": "Chronological split keeps negative control false discoveries at zero.",
                    "epistemic_status": "inferred",
                    "knowledge_category": "hypothesis",
                    "prior_confidence": 0.6,
                },
                {
                    "hypothesis_id": "HYP-002",
                    "statement": "Feature-window regularization accounts for zero false discoveries independently of split order.",
                    "epistemic_status": "predicted",
                    "knowledge_category": "prediction",
                    "prior_confidence": 0.4,
                },
            ],
            "null_hypotheses": [
                {
                    "null_hypothesis_id": "NULL-001",
                    "statement": "Chronological split has no effect on false discovery rate.",
                }
            ],
            "assumptions": ["Synthetic generator timestamps are strictly monotonic."],
            "falsifiers": [
                {
                    "falsifier_id": "FALS-001",
                    "target_hypothesis_id": "HYP-001",
                    "condition": "Negative control false discovery count exceeds 0 on held-out split.",
                }
            ],
            "version": 1,
            "supersedes_hypothesis_set_id": None,
            "author_id": "AUTHOR-1",
            "created_at": TS_1,
        },
        "evidence_bundle.schema.json": {
            "contract": "factory.w5.evidence-bundle",
            "contract_version": 1,
            "bundle_id": "BUNDLE-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "hypothesis_id": "HYP-001",
            "sources": [
                {
                    "source_id": "SRC-001",
                    "source_type": "repository",
                    "canonical_uri": "https://github.com/sokfrut-tech/Universal-AI-Factory",
                    "observed_at": TS_1,
                    "content_sha256": SHA_A,
                    "independence_group_id": "GRP-001",
                    "license_id": "MIT",
                    "freshness_max_age_seconds": 86400.0,
                }
            ],
            "evidence_items": [
                {
                    "evidence_id": "EV-001",
                    "source_id": "SRC-001",
                    "evidence_role": "supports",
                    "excerpt": "Holdout split preserves chronological separation.",
                    "locator": "research/EVENT_INTELLIGENCE/e0_prototype/src/event_intelligence.py#L1-L40",
                    "artifact_sha256": SHA_B,
                }
            ],
            "independence_groups": [
                {
                    "group_id": "GRP-001",
                    "origin_fingerprint": "github:sokfrut-tech/Universal-AI-Factory",
                    "source_ids": ["SRC-001"],
                }
            ],
            "provenance_digest": SHA_C,
            "assembled_at": TS_1,
        },
        "experiment_spec.schema.json": {
            "contract": "factory.w5.experiment-spec",
            "contract_version": 1,
            "experiment_id": "EXP-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "hypothesis_id": "HYP-001",
            "protocol": {
                "protocol_id": "PROTO-E0-1",
                "design_type": "interventional",
                "steps": ["Generate E0 synthetic events", "Evaluate on held-out test split"],
                "protocol_digest": SHA_A,
            },
            "controls": [
                {
                    "control_id": "CTRL-NEG-1",
                    "control_kind": "negative_control",
                    "description": "Paired negative_control scenario with zero true causal effect",
                }
            ],
            "metrics": [
                {"metric_id": "M-1", "name": "holdout_f1", "unit": "ratio", "primary": True}
            ],
            "dataset_fingerprint": SHA_B,
            "budget": {"max_wall_seconds": 60.0, "max_memory_mb": 512, "max_cost_usd": 0.0},
            "stop_conditions": ["wall_clock_exceeded", "negative_control_false_discovery"],
            "seed": 42,
            "allowlisted_tool_id": "event_intelligence_e0_runner",
        },
        "execution_receipt.schema.json": {
            "contract": "factory.w5.execution-receipt",
            "contract_version": 1,
            "execution_id": "EXEC-001",
            "experiment_id": "EXP-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "executor_id": "EXECUTOR-1",
            "tool_identity": {
                "tool_id": "event_intelligence_e0_runner",
                "version": "1.0.0",
                "code_revision": SHA40,
            },
            "input_digest": SHA_A,
            "output_digest": SHA_B,
            "environment_manifest": {
                "os": "linux",
                "runtime": "python-3.12",
                "seed": 42,
                "sandbox_mode": "isolated_tempdir",
            },
            "started_at": TS_1,
            "finished_at": TS_2,
            "exit_status": 0,
            "evidence_provenance_receipt_sha256": SHA_C,
        },
        "critic_report.schema.json": {
            "contract": "factory.w5.critic-report",
            "contract_version": 1,
            "critic_report_id": "CRIT-001",
            "execution_id": "EXEC-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "reviewer_identity": "CRITIC-1",
            "protocol_findings": [],
            "confounders": [],
            "overclaim_findings": [],
            "recommendation": "APPROVE_FOR_VERIFICATION",
            "reviewed_at": TS_2,
        },
        "verification_attestation.schema.json": {
            "contract": "factory.w5.verification-attestation",
            "contract_version": 1,
            "attestation_id": "ATT-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "subject_digest": SHA_A,
            "evidence_digest": SHA_B,
            "provenance_receipt_sha256": SHA_C,
            "verifier_agent_id": "VERIFIER-1",
            "verifier_key_id": SHA_A,
            "verdict": "VERIFIED",
            "signature_algorithm": "Ed25519",
            "signature": SIG_128,
            "verified_at": TS_2,
            "max_age_seconds": 86400.0,
            "revocation_check": {
                "checked_at": TS_2,
                "external_pin_verified": True,
                "key_revoked": False,
            },
        },
        "knowledge_write_proposal.schema.json": {
            "contract": "factory.w5.knowledge-write-proposal",
            "contract_version": 1,
            "proposal_id": "PROP-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "proposal_only": True,
            "assertion_candidate": {
                "subject": "event_intelligence_e0",
                "predicate": "negative_control_false_discoveries",
                "object_value": "0",
                "layer": "technological",
                "version": 1,
                "confidence": 0.92,
                "uncertainty": 0.08,
                "valid_time": TS_2,
                "observed_time": TS_2,
                "supersedes_assertion_id": None,
            },
            "target_status": "observed",
            "target_category": "fact",
            "source_lineage": ["SRC-001", "EXEC-001"],
            "evidence_digest": SHA_B,
            "critic_report_id": "CRIT-001",
            "attestation_id": "ATT-001",
            "created_at": TS_2,
        },
        "promotion_request.schema.json": {
            "contract": "factory.w5.promotion-request",
            "contract_version": 1,
            "promotion_id": "PROMO-001",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "candidate_digest": SHA_A,
            "champion_digest": SHA_B,
            "evaluation_manifest": {
                "manifest_sha256": SHA_C,
                "dataset_fingerprint": SHA_A,
                "seed": 42,
                "candidate_brier": 0.09,
                "champion_brier": 0.14,
            },
            "domain_metrics": {
                "physical": {"champion_score": 0.90, "candidate_score": 0.92, "protected": True},
                "technological": {"champion_score": 0.85, "candidate_score": 0.91, "protected": True},
            },
            "independent_approval": {
                "approved": True,
                "approver_agent_id": "VERIFIER-1",
                "attestation_id": "ATT-001",
                "approved_at": TS_2,
            },
            "rollback_plan": {
                "champion_backup_sha256": SHA_B,
                "post_switch_verifier_id": "POST-SWITCH-VERIFIER-1",
                "auto_rollback_on_failure": True,
            },
            "requested_at": TS_2,
        },
    }


class TestW5S0ContractSchemas(unittest.TestCase):
    """Meta-validation, positive fixtures, and fail-closed negative tests for all 9 W5 schemas."""

    def test_all_nine_schemas_are_valid_draft_2020_12_and_fail_closed_on_unknown_fields(self) -> None:
        fixtures = _valid_fixtures()
        for filename in W5_SCHEMA_FILES:
            with self.subTest(schema=filename):
                schema = _load_schema(filename)
                self.assertEqual(schema.get("$schema"), "https://json-schema.org/draft/2020-12/schema")
                self.assertFalse(schema.get("additionalProperties", True))
                Draft202012Validator.check_schema(schema)

                # Positive fixture passes both JSON Schema AND pure semantic contract validator
                self.assertEqual(_validate(filename, fixtures[filename]), [])
                self.assertEqual(validate_w5_contract(fixtures[filename]), [])
                digest = require_valid_w5_contract(fixtures[filename])
                self.assertEqual(digest, canonical_contract_digest(fixtures[filename]))
                self.assertEqual(len(digest), 64)

                # Unknown extra top-level field MUST fail closed
                with_unknown = copy.deepcopy(fixtures[filename])
                with_unknown["unexpected_extension_field"] = "forbidden"
                self.assertTrue(_validate(filename, with_unknown))
                with self.assertRaises(W5ContractValidationError):
                    require_valid_w5_contract(with_unknown)

    def test_p1_p2_cross_field_semantic_invariants_fail_closed(self) -> None:
        fixtures = _valid_fixtures()

        # P2: ResearchTask project_id MUST be in scope.allowed_projects and criterion_id MUST be unique
        rt_oob = copy.deepcopy(fixtures["research_task.schema.json"])
        rt_oob["scope"]["allowed_projects"] = ["OTHER_PROJECT"]
        errs = validate_w5_contract(rt_oob)
        self.assertTrue(any("allowed_projects" in e for e in errs), errs)

        rt_dup_crit = copy.deepcopy(fixtures["research_task.schema.json"])
        rt_dup_crit["success_criteria"].append(
            {"criterion_id": "SC-1", "metric": "brier_score", "threshold": 0.15, "direction": "lte"}
        )
        errs_crit = validate_w5_contract(rt_dup_crit)
        self.assertTrue(any("criterion_id" in e and "duplicate" in e for e in errs_crit), errs_crit)

        # P1: HypothesisSet with only 1 hypothesis fails (requires >= 2 competing hypotheses)
        hs_one = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_one["hypotheses"] = [hs_one["hypotheses"][0]]
        self.assertTrue(_validate("hypothesis_set.schema.json", hs_one))
        self.assertTrue(validate_w5_contract(hs_one))

        # P1: HypothesisSet duplicate hypothesis_id, duplicate null_hypothesis_id, duplicate falsifier_id,
        #     hypothesis/null ID collision, dangling falsifier target, and status/category mismatch fail
        hs_dup = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_dup["hypotheses"][1]["hypothesis_id"] = "HYP-001"
        self.assertTrue(any("duplicate" in e for e in validate_w5_contract(hs_dup)))

        hs_dup_null = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_dup_null["null_hypotheses"].append(
            {"null_hypothesis_id": "NULL-001", "statement": "Duplicate null hypothesis entry."}
        )
        errs_null = validate_w5_contract(hs_dup_null)
        self.assertTrue(any("null_hypothesis_id" in e and "duplicate" in e for e in errs_null), errs_null)

        hs_dup_fals = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_dup_fals["falsifiers"].append(
            {
                "falsifier_id": "FALS-001",
                "target_hypothesis_id": "HYP-002",
                "condition": "Duplicate falsifier identifier on second hypothesis.",
            }
        )
        errs_fals = validate_w5_contract(hs_dup_fals)
        self.assertTrue(any("falsifier_id" in e and "duplicate" in e for e in errs_fals), errs_fals)

        hs_collide_null = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_collide_null["null_hypotheses"][0]["null_hypothesis_id"] = "HYP-001"
        errs_collide = validate_w5_contract(hs_collide_null)
        self.assertTrue(any("collide" in e for e in errs_collide), errs_collide)

        hs_dangling = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_dangling["falsifiers"][0]["target_hypothesis_id"] = "HYP-MISSING"
        self.assertTrue(any("dangling" in e for e in validate_w5_contract(hs_dangling)))

        hs_mismatch = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs_mismatch["hypotheses"][0]["epistemic_status"] = "inferred"
        hs_mismatch["hypotheses"][0]["knowledge_category"] = "prediction"
        self.assertTrue(_validate("hypothesis_set.schema.json", hs_mismatch))

        # P1: EvidenceBundle duplicate source_id/evidence_id/group_id, dangling refs,
        #     contradictory multi-group membership, group A vs group B mismatch, and ungrouped source fail
        eb_dup_src = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_dup_src["sources"].append(copy.deepcopy(eb_dup_src["sources"][0]))
        errs_dsrc = validate_w5_contract(eb_dup_src)
        self.assertTrue(any("source_id" in e and "duplicate" in e for e in errs_dsrc), errs_dsrc)

        eb_dup_ev = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_dup_ev["evidence_items"].append(copy.deepcopy(eb_dup_ev["evidence_items"][0]))
        errs_dev = validate_w5_contract(eb_dup_ev)
        self.assertTrue(any("evidence_id" in e and "duplicate" in e for e in errs_dev), errs_dev)

        eb_dup_grp = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_dup_grp["independence_groups"].append(copy.deepcopy(eb_dup_grp["independence_groups"][0]))
        errs_dgrp = validate_w5_contract(eb_dup_grp)
        self.assertTrue(any("group_id" in e and "duplicate" in e for e in errs_dgrp), errs_dgrp)

        eb_bad_ev_src = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_bad_ev_src["evidence_items"][0]["source_id"] = "SRC-MISSING"
        self.assertTrue(any("dangling source" in e for e in validate_w5_contract(eb_bad_ev_src)))

        eb_bad_src_grp = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_bad_src_grp["sources"][0]["independence_group_id"] = "GRP-MISSING"
        self.assertTrue(any("dangling group" in e for e in validate_w5_contract(eb_bad_src_grp)))

        eb_bad_grp_member = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_bad_grp_member["independence_groups"][0]["source_ids"] = ["SRC-001", "SRC-GHOST"]
        self.assertTrue(any("dangling source" in e for e in validate_w5_contract(eb_bad_grp_member)))

        eb_multi_grp = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_multi_grp["independence_groups"].append(
            {
                "group_id": "GRP-002",
                "origin_fingerprint": "mirror:duplicate",
                "source_ids": ["SRC-001"],
            }
        )
        self.assertTrue(any("exactly one group" in e for e in validate_w5_contract(eb_multi_grp)))

        # Source declares existing group GRP-001, but is actually listed in existing group GRP-002
        eb_grp_mismatch = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_grp_mismatch["sources"].append(
            {
                "source_id": "SRC-002",
                "source_type": "paper",
                "canonical_uri": "https://example.org/paper-2",
                "observed_at": TS_1,
                "content_sha256": SHA_B,
                "independence_group_id": "GRP-002",
            }
        )
        eb_grp_mismatch["independence_groups"] = [
            {
                "group_id": "GRP-001",
                "origin_fingerprint": "origin:1",
                "source_ids": ["SRC-002"],
            },
            {
                "group_id": "GRP-002",
                "origin_fingerprint": "origin:2",
                "source_ids": ["SRC-001"],
            },
        ]
        errs_gm = validate_w5_contract(eb_grp_mismatch)
        self.assertTrue(any("declares group" in e and "listed in group" in e for e in errs_gm), errs_gm)

        # Source declares existing group GRP-001, but is NOT included in any independence_groups[].source_ids
        eb_ungrouped = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb_ungrouped["sources"].append(
            {
                "source_id": "SRC-002",
                "source_type": "paper",
                "canonical_uri": "https://example.org/paper-2",
                "observed_at": TS_1,
                "content_sha256": SHA_B,
                "independence_group_id": "GRP-001",
            }
        )
        errs_ug = validate_w5_contract(eb_ungrouped)
        self.assertTrue(any("SRC-002" in e and "exactly one group" in e for e in errs_ug), errs_ug)

        # P1: PromotionRequest rejects approved=False, protected-domain regression, Brier regression,
        #     no-op digest, and mismatched champion backup SHA-256
        pr_unapproved = copy.deepcopy(fixtures["promotion_request.schema.json"])
        pr_unapproved["independent_approval"]["approved"] = False
        self.assertTrue(_validate("promotion_request.schema.json", pr_unapproved))

        pr_reg_domain = copy.deepcopy(fixtures["promotion_request.schema.json"])
        pr_reg_domain["domain_metrics"]["physical"]["candidate_score"] = 0.80
        self.assertTrue(any("protected domain regression" in e for e in validate_w5_contract(pr_reg_domain)))

        pr_reg_brier = copy.deepcopy(fixtures["promotion_request.schema.json"])
        pr_reg_brier["evaluation_manifest"]["candidate_brier"] = 0.25
        self.assertTrue(any("candidate_brier" in e for e in validate_w5_contract(pr_reg_brier)))

        pr_noop = copy.deepcopy(fixtures["promotion_request.schema.json"])
        pr_noop["candidate_digest"] = pr_noop["champion_digest"]
        self.assertTrue(any("no-op promotion" in e for e in validate_w5_contract(pr_noop)))

        pr_bad_backup = copy.deepcopy(fixtures["promotion_request.schema.json"])
        pr_bad_backup["rollback_plan"]["champion_backup_sha256"] = SHA_C
        self.assertTrue(any("champion_backup_sha256" in e for e in validate_w5_contract(pr_bad_backup)))

    def test_fail_closed_contract_invariants_across_all_nine_schemas(self) -> None:
        fixtures = _valid_fixtures()

        # W5-C01: ResearchTask missing success_criteria fails
        rt = copy.deepcopy(fixtures["research_task.schema.json"])
        rt["success_criteria"] = []
        self.assertTrue(_validate("research_task.schema.json", rt))

        # W5-C02: HypothesisSet missing null_hypotheses or falsifiers fails; hypothesis cannot be "observed"/"fact"
        hs1 = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs1["null_hypotheses"] = []
        self.assertTrue(_validate("hypothesis_set.schema.json", hs1))
        hs2 = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs2["falsifiers"] = []
        self.assertTrue(_validate("hypothesis_set.schema.json", hs2))
        hs3 = copy.deepcopy(fixtures["hypothesis_set.schema.json"])
        hs3["hypotheses"][0]["knowledge_category"] = "fact"
        self.assertTrue(_validate("hypothesis_set.schema.json", hs3))

        # W5-C03/C04: EvidenceBundle invalid SHA-256 or empty independence_groups fails
        eb = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb["sources"][0]["content_sha256"] = "not-sha256"
        self.assertTrue(_validate("evidence_bundle.schema.json", eb))
        eb2 = copy.deepcopy(fixtures["evidence_bundle.schema.json"])
        eb2["independence_groups"] = []
        self.assertTrue(_validate("evidence_bundle.schema.json", eb2))

        # W5-C05: ExperimentSpec without controls or metrics fails
        es1 = copy.deepcopy(fixtures["experiment_spec.schema.json"])
        es1["controls"] = []
        self.assertTrue(_validate("experiment_spec.schema.json", es1))
        es2 = copy.deepcopy(fixtures["experiment_spec.schema.json"])
        es2["metrics"] = []
        self.assertTrue(_validate("experiment_spec.schema.json", es2))

        # W5-C06: ExecutionReceipt missing output_digest or environment_manifest fails
        er = copy.deepcopy(fixtures["execution_receipt.schema.json"])
        del er["environment_manifest"]
        self.assertTrue(_validate("execution_receipt.schema.json", er))

        # CriticReport cannot APPROVE_FOR_VERIFICATION while unresolved findings/confounders exist
        cr = copy.deepcopy(fixtures["critic_report.schema.json"])
        cr["confounders"] = ["unmeasured_confounder"]
        self.assertTrue(_validate("critic_report.schema.json", cr))
        cr["recommendation"] = "CHALLENGE"
        self.assertEqual(_validate("critic_report.schema.json", cr), [])

        # W5-C09/C10: VERIFIED attestation requires provenance_receipt_sha256, external_pin_verified=True, key_revoked=False
        va1 = copy.deepcopy(fixtures["verification_attestation.schema.json"])
        del va1["provenance_receipt_sha256"]
        self.assertTrue(_validate("verification_attestation.schema.json", va1))
        va2 = copy.deepcopy(fixtures["verification_attestation.schema.json"])
        va2["revocation_check"]["key_revoked"] = True
        self.assertTrue(_validate("verification_attestation.schema.json", va2))
        va3 = copy.deepcopy(fixtures["verification_attestation.schema.json"])
        va3["revocation_check"]["external_pin_verified"] = False
        self.assertTrue(_validate("verification_attestation.schema.json", va3))

        # W5-C15: KnowledgeWriteProposal forbids direct write (proposal_only=False) and status/category mismatch
        kp1 = copy.deepcopy(fixtures["knowledge_write_proposal.schema.json"])
        kp1["proposal_only"] = False
        self.assertTrue(_validate("knowledge_write_proposal.schema.json", kp1))
        kp2 = copy.deepcopy(fixtures["knowledge_write_proposal.schema.json"])
        kp2["target_status"] = "inferred"
        kp2["target_category"] = "fact"
        self.assertTrue(_validate("knowledge_write_proposal.schema.json", kp2))

        # W5-C17: PromotionRequest requires auto_rollback_on_failure=True
        pr = copy.deepcopy(fixtures["promotion_request.schema.json"])
        pr["rollback_plan"]["auto_rollback_on_failure"] = False
        self.assertTrue(_validate("promotion_request.schema.json", pr))


class TestW5S0StateTransitionTable(unittest.TestCase):
    """Validates structural integrity and security invariants of UPKB/SCHEMA/w5/state_transitions.json."""

    def test_state_transition_table_completeness_ownership_and_forbidden_shortcuts(self) -> None:
        table = json.loads((W5_SCHEMA_DIR / "state_transitions.json").read_text(encoding="utf-8"))
        self.assertEqual(table["contract"], "factory.w5.state-transition-table")
        self.assertEqual(table["status"], "CONTRACT_FROZEN_NO_RUNTIME")
        self.assertEqual(table["owner_authority"], "orchestrator")

        states = set(table["states"])
        self.assertEqual(len(states), 12)
        self.assertIn(table["initial_state"], states)
        for term in table["terminal_states"]:
            self.assertIn(term, states)

        allowed_pairs: set[tuple[str, str]] = set()
        adjacency: dict[str, set[str]] = {s: set() for s in states}
        for tr in table["allowed_transitions"]:
            self.assertEqual(tr["owner"], "orchestrator")
            self.assertIn(tr["from"], states)
            self.assertIn(tr["to"], states)
            self.assertTrue(tr["required_guards"])
            self.assertTrue(tr["fail_closed_on"])
            self.assertTrue(tr["idempotency_key"])
            pair = (tr["from"], tr["to"])
            self.assertNotIn(pair, allowed_pairs)
            allowed_pairs.add(pair)
            adjacency[tr["from"]].add(tr["to"])

        # Every declared state must be reachable from initial_state (DRAFT)
        visited = {table["initial_state"]}
        frontier = [table["initial_state"]]
        while frontier:
            cur = frontier.pop()
            for nxt in adjacency[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    frontier.append(nxt)
        self.assertEqual(visited, states)

        # Zero overlap between allowed and forbidden transitions
        forbidden_pairs = {(tr["from"], tr["to"]) for tr in table["forbidden_transitions"]}
        self.assertEqual(allowed_pairs & forbidden_pairs, set())

        # Mandatory forbidden shortcuts from W5 specification
        for required_forbidden in (
            ("RUNNING", "VERIFIED"),
            ("RUNNING", "PUBLISHED"),
            ("RUNNING", "PROMOTED"),
            ("DRAFT", "VERIFIED"),
            ("EXECUTED", "VERIFIED"),
            ("VERIFIED", "PUBLISHED"),
            ("REJECTED", "VERIFIED"),
        ):
            self.assertIn(required_forbidden, forbidden_pairs)

        # All 20 conformance criteria W5-C01..W5-C20 are explicitly mapped
        expected_ids = {f"W5-C{idx:02d}" for idx in range(1, 21)}
        self.assertEqual(set(table["conformance_mapping"].keys()), expected_ids)


if __name__ == "__main__":
    unittest.main()
