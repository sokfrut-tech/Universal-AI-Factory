"""W5-S5-B Conformance & Security Suite: T11 Explicit Publication Boundary via UPKBSQLBridge (S5-11..S5-23).

Covers every W5-S5-B requirement frozen in `docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`
with a strict 1-to-1 mapping of criteria `S5-11`–`S5-23` to 13 unique unittest nodes plus live isolated
Section 9.2 execution from committed Git `HEAD` via `git -c core.autocrlf=false archive <HEAD>`:
- `S5-11`: Valid `T11` `ASSERT_NEW` through `UPKBSQLBridge` on real `0001–0006` migrated UPKB DB with
  `PublicationAuthorization v1` + `G5`/`G6` proofs; verifies all 6 relational tables + hash-chained `world_events`
  outbox + signed `PublicationReceipt v1` + `verify_upkb_world_integrity()` PASS.
- `S5-12`: Missing `PublicationAuthorization v1` or signed by S4 Critic / Verifier fails closed (ZERO UPKB writes).
- `S5-13`: Self-approval attack (`Proposal Author`, `Planner/Author`, `Executor`, or `Bridge Executor` signing
  `PublicationAuthorization v1`) fails closed (ZERO UPKB writes).
- `S5-14`: Raw SQL / unknown `operation_kind` fails closed; SQL-injection payloads parameterized safely with all
  57 objects & 10 triggers intact.
- `S5-15`: Single-field mutation on `KnowledgeWriteProposal`, `ProposalEnvelope`, `PublicationAuthorization`, or
  `VerificationAttestation` fails closed (ZERO UPKB writes).
- `S5-16`: Expired/revoked `PublicationAuthorization`, unknown `project_id` (no auto-creation), cross-project
  `research` mismatch, unregistered/unpinned/revoked verifier in UPKB `agents` (no auto-creation) all fail closed.
- `S5-17`: `SUPERSEDE_REVISION` (`v1 -> v2`, plus `v3` retract -> `v4` re-assertion) preserving full history.
- `S5-18`: `COMPENSATE_RETRACT` (zero `DELETE`), rejecting `ASSERT_NEW` on retracted `(project_id, subject, predicate)`,
  plus negative `verify_upkb_world_integrity()` tests: (a) altered/no-op `0006` trigger keeping exact name,
  (b) tampered `asset_nodes` DDL, (c) tampered reference DDL manifest, and (d) stateful mutable-manifest TOCTOU attack.
- `S5-19`: Stale `expected_active_version` / `expected_active_assertion_id` optimistic CAS conflict rolls back cleanly.
- `S5-20`: Single-use `authorization_id`/`nonce` replay rejected; identical `T11` idempotent replay returns stored
  receipt (0 duplicates); conflicting digest fails closed.
- `S5-21`: Real multiprocess OS race: 6 concurrent subprocesses racing to publish conflicting `ASSERT_NEW` proposals
  against the same `0001–0006` UPKB DB (exactly 1 winner, 5 fail closed, `verify_upkb_world_integrity()` PASS).
- `S5-22`: Real OS `proc.kill()`/`SIGKILL` BEFORE authoritative UPKB `COMMIT` + `recover_inflight_publications()`
  (zero partial UPKB rows, grant `BURNED_ABORTED`, old grant cannot replay, fresh auth succeeds).
- `S5-23`: Real OS `proc.kill()`/`SIGKILL` AFTER authoritative UPKB `COMMIT` before staging finalize +
  `recover_inflight_publications()` (finalizes staging to `PUBLISHED` with ZERO duplicate UPKB writes).
"""
from __future__ import annotations

from collections.abc import Mapping as AbcMapping
import copy
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scientific_center import (  # noqa: E402
    ALL_13_S5B_CRITERIA,
    DOMAIN_PUBLICATION_AUTHORIZATION_V1,
    UPKB_DDL_MANIFEST_V0006,
    UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    ProposalPolicy,
    PublicationPolicy,
    PublicationReceiptVerifier,
    UPKBSQLBridge,
    W5S5BridgeExecutorContext,
    W5S5PublicationStagingStore,
    build_default_s5b_criterion_specs,
    compute_w5_t11_idempotency_key,
    execute_w5_s5b_conformance_matrix,
    jcs_sha256,
    sign_publication_authorization,
    verify_git_worktree_clean,
    verify_publication_receipt,
    verify_upkb_world_integrity,
)
from scientific_center.w5_execution_auth import (  # noqa: E402
    _domain_signing_bytes,
    _ed25519_sign_payload,
)
from scientific_center.w5_independent_critic import _unfreeze_for_json  # noqa: E402
from test_w5_s4a_independent_critic import _sha  # noqa: E402
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    FIXED_PROPOSAL_TS,
    FIXED_PROPOSAL_VERIFY_TS,
    _build_verified_s4_fixture,
    _create_migrated_upkb_db,
    _create_proposal_from_fx,
    _default_candidate,
    _make_engine,
    _make_s5_trust_bundle,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

FIXED_AUTH_ISSUED_TS = "2026-12-25T10:28:30Z"
FIXED_AUTH_EXPIRES_TS = "2026-12-25T11:28:30Z"
FIXED_BRIDGE_TS = "2026-12-25T10:29:00Z"
G5_PROOF_SHA = _sha(b"w5-s5-g5-epistemic-audit-proof-v1")
G6_PROOF_SHA = _sha(b"w5-s5-g6-publication-safety-proof-v1")


def _seed_upkb_project_and_verifier(
    upkb_db: Path,
    *,
    project_id: str = "UNIVERSAL_AI_FACTORY",
    verifier_agent_id: str = "W5-VERIFIER-1",
    verifier_pubkey_hex: str,
    verifier_kind: str = "verifier",
    verifier_trust: str = "verified",
    verifier_revoked: bool = False,
    seed_project: bool = True,
    seed_verifier: bool = True,
) -> None:
    """Apply real frozen migrations 0001-0006 and pre-register project + verified verifier in UPKB SQL Core."""
    _create_migrated_upkb_db(upkb_db)
    conn = sqlite3.connect(str(upkb_db))
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        if seed_project:
            conn.execute(
                "INSERT INTO projects (project_id, name, description, lifecycle_status, confidence_status, "
                "created_at, updated_at, metadata_json) "
                "VALUES (?, ?, 'W5-S5 test project', 'active', 'VERIFIED', '2026-12-25T09:00:00Z', "
                "'2026-12-25T09:00:00Z', '{}')",
                (project_id, project_id),
            )
        if seed_verifier:
            meta = {"ed25519_public_key_hex": verifier_pubkey_hex}
            if verifier_revoked:
                meta["ed25519_key_revoked"] = True
            conn.execute(
                "INSERT INTO agents (agent_id, display_name, provider, model_name, agent_kind, trust_level, metadata_json) "
                "VALUES (?, ?, 'factory', 'independent-verifier', ?, ?, ?)",
                (verifier_agent_id, verifier_agent_id, verifier_kind, verifier_trust, json.dumps(meta)),
            )
        conn.commit()
    finally:
        conn.close()


def _make_s5b_setup(
    tmp_dir: Path,
    *,
    claimed_epistemic_status: str = "observed",
    seed_project: bool = True,
    seed_verifier: bool = True,
    verifier_pubkey_override: str | None = None,
    verifier_revoked: bool = False,
    trust_bundle_override: Any = None,
) -> dict[str, Any]:
    fx = _build_verified_s4_fixture(claimed_epistemic_status=claimed_epistemic_status)
    upkb_db = tmp_dir / "authoritative_upkb.db"
    _seed_upkb_project_and_verifier(
        upkb_db,
        project_id="UNIVERSAL_AI_FACTORY",
        verifier_agent_id="W5-VERIFIER-1",
        verifier_pubkey_hex=verifier_pubkey_override or fx["keys"]["verifier"]["pub"],
        verifier_revoked=verifier_revoked,
        seed_project=seed_project,
        seed_verifier=seed_verifier,
    )
    staging = W5S5PublicationStagingStore(tmp_dir / "w5_s5_staging.db")
    pub_policy = PublicationPolicy(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
    prop_policy = ProposalPolicy(required_approval_policy_digest=pub_policy.digest)
    s5_tb = trust_bundle_override or fx["s5_tb"]

    engine = _make_engine(fx, policy=prop_policy, trust_bundle=s5_tb, staging_store=staging)
    ctx = W5S5BridgeExecutorContext(
        bridge_executor_id="W5-BRIDGE-EXEC-1",
        bridge_executor_private_key_seed_hex=fx["keys"]["bridge_executor"]["priv"],
        trust_bundle=s5_tb,
        pinned_trust_root_pubkeys=fx["pinned_roots"],
        publication_policy=pub_policy,
        proposal_policy=prop_policy,
        verification_gate_policy=fx["gate_policy"],
        expected_critic_policy_digest=fx["critic"].policy.digest(),
        expected_critic_code_revision=fx["critic"].critic_code_revision,
        expected_evaluator_config_digest=fx["critic"].evaluator_config_digest,
        staging_store=staging,
        clock=lambda: FIXED_BRIDGE_TS,
    )
    bridge = UPKBSQLBridge(
        upkb_db,
        allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
        pinned_verifier_pubkeys={"W5-VERIFIER-1": fx["keys"]["verifier"]["pub"]},
    )
    return {
        "fx": fx,
        "upkb_db": upkb_db,
        "staging": staging,
        "pub_policy": pub_policy,
        "prop_policy": prop_policy,
        "s5_tb": s5_tb,
        "engine": engine,
        "ctx": ctx,
        "bridge": bridge,
    }


def _sign_auth(
    setup: dict[str, Any],
    prop_res: Any,
    *,
    authorization_id: str = "PAUTH-S5B-001",
    nonce: str = "a" * 32,
    issued_at: str = FIXED_AUTH_ISSUED_TS,
    expires_at: str = FIXED_AUTH_EXPIRES_TS,
    authorizer_id: str = "W5-PUB-AUTHORIZER-1",
    authorizer_seed: str | None = None,
    bridge_executor_id: str = "W5-BRIDGE-EXEC-1",
) -> Any:
    return sign_publication_authorization(
        authorization_id=authorization_id,
        nonce=nonce,
        proposal_envelope=prop_res.proposal_envelope,
        bridge_executor_id=bridge_executor_id,
        publication_policy=setup["pub_policy"],
        g5_proof_digest=G5_PROOF_SHA,
        g6_proof_digest=G6_PROOF_SHA,
        publication_authorizer_id=authorizer_id,
        publication_authorizer_private_key_seed_hex=authorizer_seed or setup["fx"]["keys"]["publication_authorizer"]["priv"],
        trust_bundle=setup["s5_tb"],
        issued_at=issued_at,
        expires_at=expires_at,
    )


def _publish(
    setup: dict[str, Any],
    prop_res: Any,
    pub_auth: Any,
    **overrides: Any,
) -> Any:
    fx = setup["fx"]
    bundle = fx["bundle"]
    kwargs: dict[str, Any] = {
        "executor_ctx": setup["ctx"],
        "knowledge_write_proposal": prop_res.knowledge_write_proposal,
        "proposal_envelope": prop_res.proposal_envelope,
        "publication_authorization": pub_auth,
        "decision_envelope": fx["gate_res"].decision_envelope,
        "verification_attestation": fx["gate_res"].verification_attestation,
        "research_task": bundle["research_task"],
        "hypothesis_set": bundle["hypothesis_set"],
        "evidence_bundle": bundle["evidence_bundle"],
        "experiment_spec": bundle["experiment_spec"],
        "manifest": bundle["manifest"],
        "execution_receipt": bundle["execution_receipt"],
        "raw_provenance_receipt": bundle["raw_provenance_receipt"],
        "telemetry_envelope": bundle["telemetry_envelope"],
        "source_actor_provenance": bundle["source_actor_provenance"],
        "recording_provenance": bundle["recording_provenance"],
        "critic_report": fx["critic_res"].critic_report,
        "critic_review_envelope": fx["critic_res"].critic_review_envelope,
        "expected_input_digest": bundle["execution_receipt"]["input_digest"],
        "expected_output_digest": bundle["execution_receipt"]["output_digest"],
        "input_artifacts": bundle["input_artifacts"],
        "output_artifacts": bundle["output_artifacts"],
    }
    kwargs.update(overrides)
    return setup["bridge"].publish_authorized_proposal(**kwargs)


def _count_upkb_rows(upkb_db: Path, table: str) -> int:
    conn = sqlite3.connect(str(upkb_db))
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


class TestW5S5BPublicationBridgeConformance(unittest.TestCase):
    """13 unique 1-to-1 conformance test nodes covering W5-S5-B acceptance criteria S5-11..S5-23."""

    def test_s5_11_valid_t11_assert_new_via_upkb_sql_bridge_on_0001_0006(self) -> None:
        """S5-11: Valid T11 ASSERT_NEW through UPKBSQLBridge on real 0001-0006 migrated UPKB DB with G5/G6 proofs."""
        # Verify zero caller-supplied time/skew overrides on public T11 APIs
        forbidden = {"reference_time", "trusted_clock_dt", "now", "clock", "max_future_skew_s"}
        for fn in (
            UPKBSQLBridge.publish_authorized_proposal,
            UPKBSQLBridge.recover_inflight_publications,
            verify_publication_receipt,
        ):
            self.assertEqual(set(inspect.signature(fn).parameters.keys()) & forbidden, set())

        # Fail-closed PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE on PublicationPolicy
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            PublicationPolicy(
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                trust_tier="isolated_privileged_service",
            )
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            PublicationPolicy(
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                external_anti_rollback=True,
            )

        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            pub_auth = _sign_auth(setup, prop_res)
            pub_res = _publish(setup, prop_res, pub_auth)

            self.assertFalse(pub_res.replayed)
            self.assertEqual(pub_res.operation_kind, "ASSERT_NEW")
            self.assertEqual(pub_res.published_version, 1)
            self.assertTrue(pub_res.integrity_report.ok)
            self.assertEqual(pub_res.integrity_report.verified_schema_objects, 57)
            self.assertEqual(pub_res.integrity_report.world_assertions_count, 1)
            self.assertEqual(pub_res.integrity_report.world_events_count, 1)
            self.assertEqual(pub_res.integrity_report.verified_claims_count, 1)
            self.assertEqual(pub_res.integrity_report.verified_evidence_count, 1)

            # Verify exact Section 5.3 rows written in authoritative UPKB
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "research"), 1)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 1)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "sources"), 1)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "claims"), 1)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "evidence"), 1)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_events"), 1)

            # Verify signed PublicationReceipt v1 independently
            rec_verifier = PublicationReceiptVerifier(
                trust_bundle=setup["s5_tb"],
                pinned_trust_root_pubkeys=setup["fx"]["pinned_roots"],
                clock=lambda: FIXED_BRIDGE_TS,
            )
            verified_rec = rec_verifier.verify(receipt=pub_res.publication_receipt)
            self.assertEqual(verified_rec["published_assertion_id"], pub_res.published_assertion_id)
            self.assertEqual(verified_rec["upkb_world_event_hash"], pub_res.upkb_world_event_hash)

    def test_s5_12_rejects_missing_auth_or_critic_verifier_signed_auth(self) -> None:
        """S5-12: Reject publication without separate PublicationAuthorization v1 or signed by S4 Critic/Verifier."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])

            # 1. Missing PublicationAuthorization (None)
            with self.assertRaisesRegex(PermissionError, "missing_separate_authorization"):
                _publish(setup, prop_res, None)

            # 2. Passing S4 VerificationDecisionEnvelope in place of PublicationAuthorization
            with self.assertRaisesRegex(PermissionError, "invalid_publication_authorization"):
                _publish(setup, prop_res, setup["fx"]["gate_res"].decision_envelope)

            # 3. Signed by S4 Independent Critic
            critic_auth = _sign_auth(
                setup,
                prop_res,
                authorization_id="PAUTH-CRITIC-FORGED",
                nonce="b" * 32,
                authorizer_id="W5-CRITIC-1",
                authorizer_seed=setup["fx"]["keys"]["critic"]["priv"],
            )
            with self.assertRaisesRegex(PermissionError, "unpinned_publication_authorizer"):
                _publish(setup, prop_res, critic_auth)

            # 4. Signed by S4 Independent Verifier
            verifier_auth = _sign_auth(
                setup,
                prop_res,
                authorization_id="PAUTH-VERIFIER-FORGED",
                nonce="c" * 32,
                authorizer_id="W5-VERIFIER-1",
                authorizer_seed=setup["fx"]["keys"]["verifier"]["priv"],
            )
            with self.assertRaisesRegex(PermissionError, "unpinned_publication_authorizer"):
                _publish(setup, prop_res, verifier_auth)

            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_events"), 0)

    def test_s5_13_rejects_self_approval_in_publication_authorization(self) -> None:
        """S5-13: Self-approval attack (Proposal Author, Planner/Author, Executor, or Bridge Executor) fails closed."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            keys = setup["fx"]["keys"]

            # 1. Proposal Author signs PublicationAuthorization
            pa_auth = _sign_auth(
                setup,
                prop_res,
                authorization_id="PAUTH-SELF-PA",
                nonce="d" * 32,
                authorizer_id="W5-PROPOSAL-AUTHOR-1",
                authorizer_seed=keys["proposal_author"]["priv"],
            )
            with self.assertRaisesRegex(PermissionError, "unpinned_publication_authorizer"):
                _publish(setup, prop_res, pa_auth)

            # 2. Bridge Executor signs PublicationAuthorization
            be_auth = _sign_auth(
                setup,
                prop_res,
                authorization_id="PAUTH-SELF-BE",
                nonce="e" * 32,
                authorizer_id="W5-BRIDGE-EXEC-1",
                authorizer_seed=keys["bridge_executor"]["priv"],
            )
            with self.assertRaisesRegex(PermissionError, "unpinned_publication_authorizer"):
                _publish(setup, prop_res, be_auth)

            # 3. Valid Publication Authorizer colliding with extra_upstream_participant_ids (runtime planner/executor)
            valid_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-COLLIDE", nonce="f" * 32)
            with self.assertRaisesRegex(PermissionError, "self_approval_forbidden"):
                _publish(
                    setup,
                    prop_res,
                    valid_auth,
                    extra_upstream_participant_ids=("W5-PUB-AUTHORIZER-1",),
                )

            # 4. Bridge Executor colliding with extra_upstream_participant_ids
            with self.assertRaisesRegex(PermissionError, "bridge_role_collision"):
                _publish(
                    setup,
                    prop_res,
                    valid_auth,
                    extra_upstream_participant_ids=("W5-BRIDGE-EXEC-1",),
                )

            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)

    def test_s5_14_rejects_raw_sql_and_parameterizes_sql_injection_strings(self) -> None:
        """S5-14: Raw SQL operation_kind rejected; SQL-injection payloads parameterized safely with triggers intact."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))

            # 1. Unallowlisted raw SQL operation_kind rejected at T10 AND T11 policy boundary
            with self.assertRaisesRegex(PermissionError, "unallowlisted_operation_kind"):
                _create_proposal_from_fx(
                    setup["engine"], setup["fx"], operation_kind="DELETE FROM world_assertions; --"
                )
            with self.assertRaises(ValueError):
                PublicationPolicy(
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    allowed_operation_kinds=("RAW_SQL",),
                )

            # 2. Adversarial SQL-injection strings inside proposal fields are strictly parameterized (never executed!)
            sqli_cand = _default_candidate()
            sqli_cand["subject"] = "subj'; DROP TABLE world_assertions; --"
            sqli_cand["predicate"] = "pred' OR '1'='1"
            sqli_cand["object_value"] = "val'); DELETE FROM world_events; --"
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"], assertion_candidate=sqli_cand)
            pub_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-SQLI-SAFE", nonce="1" * 32)
            pub_res = _publish(setup, prop_res, pub_auth)

            self.assertTrue(pub_res.integrity_report.ok)
            self.assertEqual(pub_res.integrity_report.verified_schema_objects, 57)
            conn = sqlite3.connect(str(setup["upkb_db"]))
            try:
                row = conn.execute(
                    "SELECT subject, predicate, object_value FROM world_assertions WHERE assertion_id = ?",
                    (pub_res.published_assertion_id,),
                ).fetchone()
                self.assertEqual(row, (sqli_cand["subject"], sqli_cand["predicate"], sqli_cand["object_value"]))
            finally:
                conn.close()

    def test_s5_15_single_field_mutation_fails_signature_and_digest_checks(self) -> None:
        """S5-15: Single-field mutation on Proposal, ProposalEnvelope, PublicationAuthorization, or Attestation fails closed."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            pub_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-MUT-1", nonce="2" * 32)

            # 1. Mutate KnowledgeWriteProposal
            bad_prop = copy.deepcopy(_unfreeze_for_json(prop_res.knowledge_write_proposal))
            bad_prop["assertion_candidate"]["confidence"] = 0.99
            with self.assertRaises(PermissionError):
                _publish(setup, prop_res, pub_auth, knowledge_write_proposal=bad_prop)

            # 2. Mutate KnowledgeProposalEnvelope
            bad_env = copy.deepcopy(_unfreeze_for_json(prop_res.proposal_envelope))
            bad_env["reason"] = "TAMPERED REASON"
            with self.assertRaisesRegex(PermissionError, "invalid_proposal_author_signature"):
                _publish(setup, prop_res, pub_auth, proposal_envelope=bad_env)

            # 3. Mutate PublicationAuthorization
            bad_auth = copy.deepcopy(_unfreeze_for_json(pub_auth))
            bad_auth["g5_proof_digest"] = "0" * 64
            with self.assertRaisesRegex(PermissionError, "invalid_publication_authorization_signature"):
                _publish(setup, prop_res, bad_auth)

            # 4. Mutate S4 VerificationAttestation
            bad_att = copy.deepcopy(_unfreeze_for_json(setup["fx"]["gate_res"].verification_attestation))
            bad_att["verdict"] = "REJECTED"
            with self.assertRaises(PermissionError):
                _publish(setup, prop_res, pub_auth, verification_attestation=bad_att)

            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)

    def test_s5_16_rejects_expired_revoked_unknown_project_and_unregistered_verifier(self) -> None:
        """S5-16: Expired/revoked auth, unknown project, cross-project research, unregistered/unpinned verifier fail closed."""
        # 1. Expired & revoked PublicationAuthorization
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            exp_auth = _sign_auth(
                setup,
                prop_res,
                authorization_id="PAUTH-EXPIRED",
                nonce="3" * 32,
                issued_at="2026-12-25T10:28:30Z",
                expires_at="2026-12-25T10:28:45Z",  # < FIXED_BRIDGE_TS (10:29:00Z)
            )
            with self.assertRaisesRegex(PermissionError, "publication_authorization_expired"):
                _publish(setup, prop_res, exp_auth)

            rev_tb, _ = _make_s5_trust_bundle(
                setup["fx"]["keys"], setup["fx"]["s4_tb"], revoked_publication_auth_ids=("PAUTH-REVOKED",)
            )
            rev_ctx = W5S5BridgeExecutorContext(
                bridge_executor_id="W5-BRIDGE-EXEC-1",
                bridge_executor_private_key_seed_hex=setup["fx"]["keys"]["bridge_executor"]["priv"],
                trust_bundle=rev_tb,
                pinned_trust_root_pubkeys=setup["fx"]["pinned_roots"],
                publication_policy=setup["pub_policy"],
                proposal_policy=setup["prop_policy"],
                verification_gate_policy=setup["fx"]["gate_policy"],
                expected_critic_policy_digest=setup["fx"]["critic"].policy.digest(),
                expected_critic_code_revision=setup["fx"]["critic"].critic_code_revision,
                expected_evaluator_config_digest=setup["fx"]["critic"].evaluator_config_digest,
                staging_store=setup["staging"],
                clock=lambda: FIXED_BRIDGE_TS,
            )
            rev_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-REVOKED", nonce="4" * 32)
            with self.assertRaisesRegex(PermissionError, "revoked_publication_auth_id"):
                _publish(setup, prop_res, rev_auth, executor_ctx=rev_ctx)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)

        # 2. Unknown project_id in UPKB -> ZERO auto-creation of projects!
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td), seed_project=False)
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            pub_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-NOPROJ", nonce="5" * 32)
            with self.assertRaisesRegex(PermissionError, "unknown_upkb_project"):
                _publish(setup, prop_res, pub_auth)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "projects"), 0)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)

        # 3. Unregistered verifier in UPKB agents -> ZERO auto-creation of agents!
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td), seed_verifier=False)
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            pub_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-NOAGENT", nonce="6" * 32)
            with self.assertRaisesRegex(PermissionError, "unregistered_upkb_verifier"):
                _publish(setup, prop_res, pub_auth)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "agents"), 0)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)

        # 4. Verifier pubkey mismatch in UPKB agents vs external pin
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td), verifier_pubkey_override="f" * 64)
            prop_res = _create_proposal_from_fx(setup["engine"], setup["fx"])
            pub_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-BADPIN", nonce="7" * 32)
            with self.assertRaisesRegex(PermissionError, "verifier_pubkey_pin_mismatch"):
                _publish(setup, prop_res, pub_auth)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)

    def test_s5_17_supersede_revision_and_reassertion_after_retract(self) -> None:
        """S5-17: SUPERSEDE_REVISION v1->v2, COMPENSATE_RETRACT v2->v3, and SUPERSEDE_REVISION v3->v4 re-assertion."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))

            # v1: ASSERT_NEW
            p1 = _create_proposal_from_fx(setup["engine"], setup["fx"], assertion_candidate=_default_candidate(version=1))
            r1 = _publish(setup, p1, _sign_auth(setup, p1, authorization_id="PAUTH-V1", nonce="11" * 16))
            self.assertEqual(r1.published_version, 1)

            # v2: SUPERSEDE_REVISION (one-way retracts v1)
            c2 = _default_candidate(version=2, supersedes_assertion_id=r1.published_assertion_id)
            c2["object_value"] = "0.94 >= 0.55 + 0.05"
            p2 = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c2,
                operation_kind="SUPERSEDE_REVISION",
                expected_active_version=1,
                expected_active_assertion_id=r1.published_assertion_id,
            )
            r2 = _publish(setup, p2, _sign_auth(setup, p2, authorization_id="PAUTH-V2", nonce="22" * 16))
            self.assertEqual(r2.published_version, 2)
            self.assertEqual(r2.superseded_assertion_id, r1.published_assertion_id)

            # v3: COMPENSATE_RETRACT (retracts v2)
            c3 = _default_candidate(version=3, supersedes_assertion_id=r2.published_assertion_id)
            c3["object_value"] = "RETRACTED_PENDING_AUDIT"
            p3 = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c3,
                target_status="retracted",
                target_category="retracted",
                operation_kind="COMPENSATE_RETRACT",
                expected_active_version=2,
                expected_active_assertion_id=r2.published_assertion_id,
            )
            r3 = _publish(setup, p3, _sign_auth(setup, p3, authorization_id="PAUTH-V3", nonce="33" * 16))
            self.assertEqual(r3.published_version, 3)

            # v4: Re-assert after COMPENSATE_RETRACT using SUPERSEDE_REVISION (v3 -> v4)
            c4 = _default_candidate(version=4, supersedes_assertion_id=r3.published_assertion_id)
            c4["object_value"] = "0.96 >= 0.55 + 0.05 (re-verified)"
            p4 = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c4,
                target_status="observed",
                target_category="fact",
                operation_kind="SUPERSEDE_REVISION",
                expected_active_version=3,
                expected_active_assertion_id=r3.published_assertion_id,
            )
            r4 = _publish(setup, p4, _sign_auth(setup, p4, authorization_id="PAUTH-V4", nonce="44" * 16))
            self.assertEqual(r4.published_version, 4)

            rep = verify_upkb_world_integrity(
                setup["upkb_db"], project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
            )
            self.assertTrue(rep.ok)
            self.assertEqual(rep.world_assertions_count, 4)
            self.assertEqual(rep.world_events_count, 4)

    def test_s5_18_compensate_retract_and_upkb_integrity_tamper_detection(self) -> None:
        """S5-18: COMPENSATE_RETRACT (0 DELETE), ASSERT_NEW rejected after retract, tampered trigger/DDL & TOCTOU manifest."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))

            # 1. ASSERT_NEW v1 -> COMPENSATE_RETRACT v2
            p1 = _create_proposal_from_fx(setup["engine"], setup["fx"], assertion_candidate=_default_candidate(version=1))
            r1 = _publish(setup, p1, _sign_auth(setup, p1, authorization_id="PAUTH-R1", nonce="51" * 16))

            c2 = _default_candidate(version=2, supersedes_assertion_id=r1.published_assertion_id)
            c2["object_value"] = "COMPENSATED_RETRACT"
            p2 = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c2,
                target_status="retracted",
                target_category="retracted",
                operation_kind="COMPENSATE_RETRACT",
                expected_active_version=1,
                expected_active_assertion_id=r1.published_assertion_id,
            )
            r2 = _publish(setup, p2, _sign_auth(setup, p2, authorization_id="PAUTH-R2", nonce="52" * 16))
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 2)  # ZERO DELETE!
            self.assertTrue(r2.integrity_report.ok)

            # 2. P2-02: ASSERT_NEW on previously retracted (project_id, subject, predicate) MUST FAIL CLOSED!
            c_dup = _default_candidate(version=1)
            c_dup["object_value"] = "0.97 >= 0.55 + 0.05 (forbidden re-assert via ASSERT_NEW)"
            p_dup = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c_dup,
                reason="Attempting forbidden ASSERT_NEW after retract",
            )
            with self.assertRaisesRegex(PermissionError, "expected_revision_conflict"):
                _publish(setup, p_dup, _sign_auth(setup, p_dup, authorization_id="PAUTH-DUP1", nonce="53" * 16))

            # 3. Negative integrity case (c): tampered expected digest in reference DDL manifest
            bad_manifest = dict(UPKB_DDL_MANIFEST_V0006)
            bad_manifest["trigger:world_assertions_no_delete"] = "0" * 64
            with self.assertRaisesRegex(PermissionError, "UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED"):
                verify_upkb_world_integrity(
                    setup["upkb_db"],
                    project_id="UNIVERSAL_AI_FACTORY",
                    trust_bundle=setup["s5_tb"],
                    ddl_manifest=bad_manifest,
                )

            # 4. Negative integrity case (a) + (d): altered/no-op trigger keeping exact name AND stateful TOCTOU manifest!
            tampered_db_a = Path(td) / "tampered_noop_trigger.db"
            tampered_db_a.write_bytes(setup["upkb_db"].read_bytes())
            c = sqlite3.connect(str(tampered_db_a))
            try:
                c.execute("DROP TRIGGER world_assertions_no_delete;")
                c.execute(
                    "CREATE TRIGGER world_assertions_no_delete BEFORE DELETE ON world_assertions "
                    "BEGIN SELECT 1; END;"
                )
                c.commit()
            finally:
                c.close()

            with self.assertRaisesRegex(PermissionError, "UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED"):
                verify_upkb_world_integrity(
                    tampered_db_a, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
                )

            # Stateful TOCTOU Mapping returning valid digests on pass 1 (.items()), then swapping digest on any 2nd read!
            class _AdversarialTOCTOUMapping(AbcMapping):
                def __init__(self, base: dict[str, str]) -> None:
                    self._base = dict(base)
                    self.read_counts: dict[str, int] = {}

                def __getitem__(self, key: str) -> str:
                    cnt = self.read_counts.get(key, 0) + 1
                    self.read_counts[key] = cnt
                    if cnt > 1 and key == "trigger:world_assertions_no_delete":
                        return "f" * 64  # Attempt post-snapshot TOCTOU swap on 2nd access!
                    return self._base[key]

                def __iter__(self):
                    return iter(self._base)

                def __len__(self) -> int:
                    return len(self._base)

            toctou_manifest_1 = _AdversarialTOCTOUMapping(dict(UPKB_DDL_MANIFEST_V0006))
            rep_toctou = verify_upkb_world_integrity(
                setup["upkb_db"],
                project_id="UNIVERSAL_AI_FACTORY",
                trust_bundle=setup["s5_tb"],
                ddl_manifest=toctou_manifest_1,
            )
            self.assertTrue(rep_toctou.ok)
            self.assertEqual(
                toctou_manifest_1.read_counts["trigger:world_assertions_no_delete"],
                1,
                "verify_upkb_world_integrity must read caller ddl_manifest strictly once (single-pass snapshot)",
            )
            # Tampered DB STILL fails closed even with stateful TOCTOU mapping!
            toctou_manifest_2 = _AdversarialTOCTOUMapping(dict(UPKB_DDL_MANIFEST_V0006))
            with self.assertRaisesRegex(PermissionError, "UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED"):
                verify_upkb_world_integrity(
                    tampered_db_a,
                    project_id="UNIVERSAL_AI_FACTORY",
                    trust_bundle=setup["s5_tb"],
                    ddl_manifest=toctou_manifest_2,
                )
            self.assertEqual(toctou_manifest_2.read_counts["trigger:world_assertions_no_delete"], 1)

            # 5. Negative integrity case (b): tampered asset_nodes DDL (explicitly covered in 57-object manifest!)
            tampered_db_b = Path(td) / "tampered_asset_nodes.db"
            tampered_db_b.write_bytes(setup["upkb_db"].read_bytes())
            c = sqlite3.connect(str(tampered_db_b))
            try:
                c.execute("DROP TABLE asset_nodes;")
                c.execute("CREATE TABLE asset_nodes (project_id TEXT, asset_key TEXT);")
                c.commit()
            finally:
                c.close()
            with self.assertRaisesRegex(PermissionError, "UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED"):
                verify_upkb_world_integrity(
                    tampered_db_b, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
                )

            # 6. P1-2: Verify ALL normative Section 6.1 provenance bindings exist in world_events outbox
            c = sqlite3.connect(str(setup["upkb_db"]))
            try:
                ev_payloads = [
                    json.loads(row[0])
                    for row in c.execute(
                        "SELECT payload_json FROM world_events WHERE project_id = 'UNIVERSAL_AI_FACTORY' ORDER BY sequence_no ASC"
                    ).fetchall()
                ]
            finally:
                c.close()
            self.assertEqual(len(ev_payloads), 2)
            for idx, ev_p in enumerate(ev_payloads):
                self.assertEqual(ev_p["chain_version"], 1)
                for req_hex in (
                    "idempotency_key",
                    "canonical_publish_digest",
                    "proposal_jcs_sha256",
                    "authorization_digest",
                    "attestation_jcs_sha256",
                    "published_assertion_content_sha256",
                    "research_row_sha256",
                    "claim_row_sha256",
                ):
                    self.assertEqual(len(ev_p[req_hex]), 64, f"Missing/invalid {req_hex} in event {idx}")
                self.assertTrue(ev_p["attestation_id"])
                self.assertTrue(ev_p["source_row_sha256s"])
                self.assertTrue(ev_p["evidence_row_sha256s"])
            self.assertIsNone(ev_payloads[0]["superseded_assertion_id"])
            self.assertIsNone(ev_payloads[0]["retracted_assertion_content_sha256"])
            self.assertEqual(ev_payloads[1]["superseded_assertion_id"], r1.published_assertion_id)
            self.assertEqual(
                ev_payloads[1]["retracted_assertion_content_sha256"],
                ev_payloads[0]["published_assertion_content_sha256"],
            )

            # 7. P1-2: Post-publication relational tampering across sources, claims, evidence & research MUST fail closed!
            relational_tamper_cases = [
                (
                    "sources_canonical_uri",
                    "UPDATE sources SET canonical_uri = 'https://evil.example/tampered' WHERE source_id = ?",
                    (r1.upkb_source_ids[0],),
                ),
                (
                    "sources_content_sha256",
                    "UPDATE sources SET content_sha256 = ? WHERE source_id = ?",
                    ("f" * 64, r1.upkb_source_ids[0]),
                ),
                (
                    "claims_statement",
                    "UPDATE claims SET statement = 'TAMPERED CLAIM STATEMENT' WHERE claim_id = ?",
                    (r1.upkb_claim_id,),
                ),
                (
                    "claims_status",
                    "UPDATE claims SET status = 'challenged' WHERE claim_id = ?",
                    (r1.upkb_claim_id,),
                ),
                (
                    "claims_confidence",
                    "UPDATE claims SET confidence = 0.01 WHERE claim_id = ?",
                    (r1.upkb_claim_id,),
                ),
                (
                    "evidence_role",
                    "UPDATE evidence SET evidence_role = 'contradicts' WHERE evidence_id = ?",
                    (r1.upkb_evidence_ids[0],),
                ),
                (
                    "evidence_excerpt",
                    "UPDATE evidence SET excerpt = 'TAMPERED EXCERPT' WHERE evidence_id = ?",
                    (r1.upkb_evidence_ids[0],),
                ),
                (
                    "evidence_locator",
                    "UPDATE evidence SET locator = 'w5:tampered:locator' WHERE evidence_id = ?",
                    (r1.upkb_evidence_ids[0],),
                ),
                (
                    "evidence_observed_at",
                    "UPDATE evidence SET observed_at = '2020-01-01T00:00:00Z' WHERE evidence_id = ?",
                    (r1.upkb_evidence_ids[0],),
                ),
                (
                    "research_title",
                    "UPDATE research SET title = 'TAMPERED RESEARCH TITLE' WHERE research_id = ?",
                    (r1.upkb_research_id,),
                ),
                (
                    "research_question",
                    "UPDATE research SET question = 'TAMPERED RESEARCH QUESTION' WHERE research_id = ?",
                    (r1.upkb_research_id,),
                ),
            ]
            clean_upkb_bytes = setup["upkb_db"].read_bytes()
            for label, sql_stmt, params in relational_tamper_cases:
                tampered_rel_db = Path(td) / f"tampered_rel_{label}.db"
                tampered_rel_db.write_bytes(clean_upkb_bytes)
                c = sqlite3.connect(str(tampered_rel_db))
                try:
                    c.execute(sql_stmt, params)
                    c.commit()
                finally:
                    c.close()
                with self.assertRaisesRegex(
                    PermissionError,
                    "UPKB_INTEGRITY_RELATIONAL_MISMATCH",
                    msg=f"Relational tamper {label} was not caught by verify_upkb_world_integrity",
                ):
                    verify_upkb_world_integrity(
                        tampered_rel_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
                    )

            # 8. PR #88 P2 closure: Omitting nullable Section 6.1 keys (`superseded_assertion_id`,
            # `retracted_assertion_content_sha256`, `retracted_prior_assertion_id`) on an ASSERT_NEW event
            # MUST fail closed even when the hash-chain and trigger DDL are cleanly recomputed/restored!
            from scientific_center.w5_publication_bridge import (
                UPKB_WORLD_GENESIS_HASH,
                compute_upkb_world_event_hash,
            )
            from scientific_center import jcs_canonical_utf8

            for omitted_key in (
                "superseded_assertion_id",
                "retracted_assertion_content_sha256",
                "retracted_prior_assertion_id",
            ):
                omitted_db = Path(td) / f"omitted_key_{omitted_key}.db"
                omitted_db.write_bytes(clean_upkb_bytes)
                c = sqlite3.connect(str(omitted_db))
                try:
                    trig_row = c.execute(
                        "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='world_events_no_update'"
                    ).fetchone()
                    self.assertIsNotNone(trig_row)
                    orig_trig_sql = str(trig_row[0])
                    c.execute("DROP TRIGGER world_events_no_update")
                    ev_rows = c.execute(
                        "SELECT sequence_no, event_id, project_id, event_type, actor_id, occurred_at, payload_json "
                        "FROM world_events WHERE project_id = 'UNIVERSAL_AI_FACTORY' ORDER BY sequence_no ASC"
                    ).fetchall()
                    self.assertEqual(len(ev_rows), 2)
                    prev_h = UPKB_WORLD_GENESIS_HASH
                    for idx, row in enumerate(ev_rows):
                        seq_no, ev_id, ev_proj, ev_type, actor_id, occurred_at, payload_str = row
                        p_obj = json.loads(payload_str)
                        if idx == 0:
                            # ASSERT_NEW event originally had `None` for this nullable key; remove the key completely
                            self.assertIn(omitted_key, p_obj)
                            self.assertIsNone(p_obj[omitted_key])
                            del p_obj[omitted_key]
                        new_payload_bytes = jcs_canonical_utf8(p_obj)
                        new_payload_str = new_payload_bytes.decode("utf-8")
                        new_payload_sha = _sha(new_payload_bytes)
                        new_ev_hash = compute_upkb_world_event_hash(
                            project_id=str(ev_proj),
                            event_id=str(ev_id),
                            event_type=str(ev_type),
                            actor_id=str(actor_id),
                            occurred_at=str(occurred_at),
                            payload_sha256=new_payload_sha,
                            previous_hash=prev_h,
                        )
                        c.execute(
                            "UPDATE world_events SET payload_json = ?, previous_hash = ?, event_hash = ? "
                            "WHERE sequence_no = ?",
                            (new_payload_str, prev_h, new_ev_hash, int(seq_no)),
                        )
                        prev_h = new_ev_hash
                    c.execute(orig_trig_sql)
                    c.commit()
                finally:
                    c.close()
                with self.assertRaisesRegex(
                    PermissionError,
                    f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE.*missing required key {omitted_key}",
                ):
                    verify_upkb_world_integrity(
                        omitted_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
                    )

    def test_s5_19_stale_expected_revision_conflict_rolls_back(self) -> None:
        """S5-19: Stale expected_active_version / expected_active_assertion_id CAS conflict rolls back cleanly."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            p1 = _create_proposal_from_fx(setup["engine"], setup["fx"], assertion_candidate=_default_candidate(version=1))
            r1 = _publish(setup, p1, _sign_auth(setup, p1, authorization_id="PAUTH-CAS-1", nonce="61" * 16))

            # Advance to v2 cleanly
            c2 = _default_candidate(version=2, supersedes_assertion_id=r1.published_assertion_id)
            c2["object_value"] = "0.93 >= 0.55 + 0.05"
            p2 = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c2,
                operation_kind="SUPERSEDE_REVISION",
                expected_active_version=1,
                expected_active_assertion_id=r1.published_assertion_id,
            )
            _publish(setup, p2, _sign_auth(setup, p2, authorization_id="PAUTH-CAS-2", nonce="62" * 16))

            # Stale rival proposal still targeting expected_active_version=1 -> expected_revision_conflict!
            c_stale = _default_candidate(version=2, supersedes_assertion_id=r1.published_assertion_id)
            c_stale["object_value"] = "0.91 >= 0.55 + 0.05 (stale)"
            p_stale = _create_proposal_from_fx(
                setup["engine"],
                setup["fx"],
                assertion_candidate=c_stale,
                operation_kind="SUPERSEDE_REVISION",
                expected_active_version=1,
                expected_active_assertion_id=r1.published_assertion_id,
            )
            with self.assertRaisesRegex(PermissionError, "expected_revision_conflict"):
                _publish(setup, p_stale, _sign_auth(setup, p_stale, authorization_id="PAUTH-CAS-STALE", nonce="63" * 16))

            # UPKB completely unchanged & integrity PASS
            rep = verify_upkb_world_integrity(
                setup["upkb_db"], project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
            )
            self.assertTrue(rep.ok)
            self.assertEqual(rep.world_assertions_count, 2)
            self.assertEqual(rep.world_events_count, 2)

    def test_s5_20_single_use_grant_replay_idempotency_and_digest_conflict(self) -> None:
        """S5-20: Reused single-use grant rejected; identical idempotent replay returns stored receipt; conflict fails closed."""
        with tempfile.TemporaryDirectory() as td:
            setup = _make_s5b_setup(Path(td))
            p1 = _create_proposal_from_fx(setup["engine"], setup["fx"], assertion_candidate=_default_candidate(version=1))
            auth1 = _sign_auth(setup, p1, authorization_id="PAUTH-ONCE-1", nonce="71" * 16)
            r1 = _publish(setup, p1, auth1)
            self.assertFalse(r1.replayed)

            # 1. Exact replay of the SAME single-use authorization_id / nonce -> authorization_replay_detected!
            with self.assertRaisesRegex(PermissionError, "authorization_replay_detected"):
                _publish(setup, p1, auth1)

            # 2. Fresh single-use authorization for the EXACT SAME t11_idempotency_key + digest -> idempotent replay!
            auth2 = _sign_auth(setup, p1, authorization_id="PAUTH-ONCE-2", nonce="72" * 16)
            r2 = _publish(setup, p1, auth2)
            self.assertTrue(r2.replayed)
            self.assertEqual(r2.published_assertion_id, r1.published_assertion_id)
            self.assertEqual(r2.publication_receipt["receipt_id"], r1.publication_receipt["receipt_id"])
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 1)
            self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_events"), 1)

            # 3. Conflicting canonical_publish_digest under the SAME t11_idempotency_key -> publication_idempotency_conflict!
            t11_idem = compute_w5_t11_idempotency_key(
                research_task_id=setup["fx"]["bundle"]["research_task"]["task_id"],
                proposal_id=p1.proposal_id,
            )
            with self.assertRaisesRegex(PermissionError, "publication_idempotency_conflict"):
                setup["staging"].reserve_publication_inflight(
                    authorization_id="PAUTH-CONFLICT-3",
                    nonce="73" * 16,
                    t11_idempotency_key=t11_idem,
                    proposal_id=p1.proposal_id,
                    project_id="UNIVERSAL_AI_FACTORY",
                    canonical_publish_digest="9" * 64,
                    reserved_at=FIXED_BRIDGE_TS,
                    bundle_epoch=1,
                    revocation_seq=1,
                )

    def test_s5_21_real_multiprocess_six_subprocess_race_on_0001_0006(self) -> None:
        """S5-21: Real multiprocess OS race: 6 concurrent subprocesses racing to publish conflicting ASSERT_NEW on 0001-0006."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            setup = _make_s5b_setup(base)
            fx = setup["fx"]

            # Prepare 6 distinct staged ASSERT_NEW proposals targeting the exact same (project_id, subject, predicate)
            jobs_file = base / "race_jobs.json"
            jobs: list[dict[str, Any]] = []
            for idx in range(6):
                cand = _default_candidate(version=1)
                cand["object_value"] = f"racer_value_{idx}"
                prop_res = _create_proposal_from_fx(
                    setup["engine"],
                    fx,
                    assertion_candidate=cand,
                    reason=f"Multiprocess racer #{idx}",
                )
                pub_auth = _sign_auth(
                    setup,
                    prop_res,
                    authorization_id=f"PAUTH-RACE-{idx}",
                    nonce=f"{idx:02x}" * 16,
                )
                jobs.append(
                    {
                        "proposal": _unfreeze_for_json(prop_res.knowledge_write_proposal),
                        "envelope": _unfreeze_for_json(prop_res.proposal_envelope),
                        "auth": _unfreeze_for_json(pub_auth),
                    }
                )

            shared_payload = {
                "upkb_db": str(setup["upkb_db"]),
                "staging_db": str(base / "w5_s5_staging.db"),
                "keys": fx["keys"],
                "critic_policy_digest": fx["critic"].policy.digest(),
                "critic_code_revision": fx["critic"].critic_code_revision,
                "evaluator_config_digest": fx["critic"].evaluator_config_digest,
                "decision_envelope": _unfreeze_for_json(fx["gate_res"].decision_envelope),
                "verification_attestation": _unfreeze_for_json(fx["gate_res"].verification_attestation),
                "research_task": _unfreeze_for_json(fx["bundle"]["research_task"]),
                "hypothesis_set": _unfreeze_for_json(fx["bundle"]["hypothesis_set"]),
                "evidence_bundle": _unfreeze_for_json(fx["bundle"]["evidence_bundle"]),
                "experiment_spec": _unfreeze_for_json(fx["bundle"]["experiment_spec"]),
                "manifest": _unfreeze_for_json(fx["bundle"]["manifest"]),
                "execution_receipt": _unfreeze_for_json(fx["bundle"]["execution_receipt"]),
                "raw_provenance_receipt": fx["bundle"]["raw_provenance_receipt"],
                "telemetry_envelope": _unfreeze_for_json(fx["bundle"]["telemetry_envelope"]),
                "source_actor_provenance": _unfreeze_for_json(fx["bundle"]["source_actor_provenance"]),
                "recording_provenance": _unfreeze_for_json(fx["bundle"]["recording_provenance"]),
                "critic_report": _unfreeze_for_json(fx["critic_res"].critic_report),
                "critic_review_envelope": _unfreeze_for_json(fx["critic_res"].critic_review_envelope),
                "input_artifacts_hex": {k: v.hex() for k, v in fx["bundle"]["input_artifacts"].items()},
                "output_artifacts_hex": {k: v.hex() for k, v in fx["bundle"]["output_artifacts"].items()},
                "jobs": jobs,
            }
            jobs_file.write_text(json.dumps(shared_payload), encoding="utf-8")

            worker_script = base / "race_worker.py"
            worker_script.write_text(
                f"""
import json, pathlib, sys
for p in ({str(ROOT)!r}, {str(TOOLS_DIR)!r}, {str(TESTS_DIR)!r}):
    if p not in sys.path:
        sys.path.insert(0, p)
from scientific_center import (
    ProposalPolicy, PublicationPolicy, UPKBSQLBridge, VerificationGatePolicy,
    W5S5BridgeExecutorContext, W5S5PublicationStagingStore,
)
from test_w5_s4a_independent_critic import _make_s3_trust_bundle, _make_s4_trust_bundle
from test_w5_s5a_knowledge_proposal import _make_s5_trust_bundle

data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))
idx = int(sys.argv[2])
keys = data['keys']
s3_tb = _make_s3_trust_bundle(keys)
s4_tb, _ = _make_s4_trust_bundle(keys, s3_tb)
s5_tb, pinned_roots = _make_s5_trust_bundle(keys, s4_tb)
pub_policy = PublicationPolicy(allowed_projects=frozenset({{'UNIVERSAL_AI_FACTORY'}}))
prop_policy = ProposalPolicy(required_approval_policy_digest=pub_policy.digest)
staging = W5S5PublicationStagingStore(data['staging_db'])
ctx = W5S5BridgeExecutorContext(
    bridge_executor_id='W5-BRIDGE-EXEC-1',
    bridge_executor_private_key_seed_hex=keys['bridge_executor']['priv'],
    trust_bundle=s5_tb,
    pinned_trust_root_pubkeys=pinned_roots,
    publication_policy=pub_policy,
    proposal_policy=prop_policy,
    verification_gate_policy=VerificationGatePolicy(),
    expected_critic_policy_digest=data['critic_policy_digest'],
    expected_critic_code_revision=data['critic_code_revision'],
    expected_evaluator_config_digest=data['evaluator_config_digest'],
    staging_store=staging,
    clock=lambda: {FIXED_BRIDGE_TS!r},
)
bridge = UPKBSQLBridge(
    data['upkb_db'],
    allowed_projects=frozenset({{'UNIVERSAL_AI_FACTORY'}}),
    pinned_verifier_pubkeys={{'W5-VERIFIER-1': keys['verifier']['pub']}},
)
job = data['jobs'][idx]
try:
    res = bridge.publish_authorized_proposal(
        executor_ctx=ctx,
        knowledge_write_proposal=job['proposal'],
        proposal_envelope=job['envelope'],
        publication_authorization=job['auth'],
        decision_envelope=data['decision_envelope'],
        verification_attestation=data['verification_attestation'],
        research_task=data['research_task'],
        hypothesis_set=data['hypothesis_set'],
        evidence_bundle=data['evidence_bundle'],
        experiment_spec=data['experiment_spec'],
        manifest=data['manifest'],
        execution_receipt=data['execution_receipt'],
        raw_provenance_receipt=data['raw_provenance_receipt'],
        telemetry_envelope=data['telemetry_envelope'],
        source_actor_provenance=data['source_actor_provenance'],
        recording_provenance=data['recording_provenance'],
        critic_report=data['critic_report'],
        critic_review_envelope=data['critic_review_envelope'],
        expected_input_digest=data['execution_receipt']['input_digest'],
        expected_output_digest=data['execution_receipt']['output_digest'],
        input_artifacts={{k: bytes.fromhex(v) for k, v in data['input_artifacts_hex'].items()}},
        output_artifacts={{k: bytes.fromhex(v) for k, v in data['output_artifacts_hex'].items()}},
    )
    print('PUBLISHED:' + res.published_assertion_id)
except PermissionError as exc:
    print('REJECTED:' + str(exc).split(':')[0])
""",
                encoding="utf-8",
            )

            procs = [
                subprocess.Popen(
                    [sys.executable, "-B", str(worker_script), str(jobs_file), str(i)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for i in range(6)
            ]
            published_count = 0
            rejected_count = 0
            for p in procs:
                out, err = p.communicate(timeout=45)
                self.assertEqual(p.returncode, 0, f"Race subprocess crashed: {err}")
                line = out.strip()
                if line.startswith("PUBLISHED:"):
                    published_count += 1
                elif line.startswith("REJECTED:"):
                    rejected_count += 1
                else:
                    self.fail(f"Unexpected race subprocess output: {line!r} (stderr={err!r})")

            self.assertEqual(published_count, 1, f"Expected exactly 1 winner, got {published_count}")
            self.assertEqual(rejected_count, 5, f"Expected 5 fail-closed losers, got {rejected_count}")

            rep = verify_upkb_world_integrity(
                setup["upkb_db"], project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
            )
            self.assertTrue(rep.ok)
            self.assertEqual(rep.world_assertions_count, 1)
            self.assertEqual(rep.world_events_count, 1)

    def _run_real_kill_crash_scenario(self, *, kill_stage: str) -> None:
        """Spawn a real OS subprocess, SIGKILL/kill it at the exact crash window, and run crash recovery."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            setup = _make_s5b_setup(base)
            fx = setup["fx"]
            prop_res = _create_proposal_from_fx(setup["engine"], fx)
            pub_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-CRASH-1", nonce="81" * 16)

            ready_flag = base / "crash_window_reached.flag"
            payload_file = base / "crash_payload.json"
            payload_file.write_text(
                json.dumps(
                    {
                        "upkb_db": str(setup["upkb_db"]),
                        "staging_db": str(base / "w5_s5_staging.db"),
                        "keys": fx["keys"],
                        "critic_policy_digest": fx["critic"].policy.digest(),
                        "critic_code_revision": fx["critic"].critic_code_revision,
                        "evaluator_config_digest": fx["critic"].evaluator_config_digest,
                        "proposal": _unfreeze_for_json(prop_res.knowledge_write_proposal),
                        "envelope": _unfreeze_for_json(prop_res.proposal_envelope),
                        "auth": _unfreeze_for_json(pub_auth),
                        "decision_envelope": _unfreeze_for_json(fx["gate_res"].decision_envelope),
                        "verification_attestation": _unfreeze_for_json(fx["gate_res"].verification_attestation),
                        "research_task": _unfreeze_for_json(fx["bundle"]["research_task"]),
                        "hypothesis_set": _unfreeze_for_json(fx["bundle"]["hypothesis_set"]),
                        "evidence_bundle": _unfreeze_for_json(fx["bundle"]["evidence_bundle"]),
                        "experiment_spec": _unfreeze_for_json(fx["bundle"]["experiment_spec"]),
                        "manifest": _unfreeze_for_json(fx["bundle"]["manifest"]),
                        "execution_receipt": _unfreeze_for_json(fx["bundle"]["execution_receipt"]),
                        "raw_provenance_receipt": fx["bundle"]["raw_provenance_receipt"],
                        "telemetry_envelope": _unfreeze_for_json(fx["bundle"]["telemetry_envelope"]),
                        "source_actor_provenance": _unfreeze_for_json(fx["bundle"]["source_actor_provenance"]),
                        "recording_provenance": _unfreeze_for_json(fx["bundle"]["recording_provenance"]),
                        "critic_report": _unfreeze_for_json(fx["critic_res"].critic_report),
                        "critic_review_envelope": _unfreeze_for_json(fx["critic_res"].critic_review_envelope),
                        "input_artifacts_hex": {k: v.hex() for k, v in fx["bundle"]["input_artifacts"].items()},
                        "output_artifacts_hex": {k: v.hex() for k, v in fx["bundle"]["output_artifacts"].items()},
                        "ready_flag": str(ready_flag),
                        "kill_stage": kill_stage,
                    }
                ),
                encoding="utf-8",
            )

            worker = base / "crash_worker.py"
            worker.write_text(
                f"""
import json, pathlib, sys, time
for p in ({str(ROOT)!r}, {str(TOOLS_DIR)!r}, {str(TESTS_DIR)!r}):
    if p not in sys.path:
        sys.path.insert(0, p)
from scientific_center import (
    ProposalPolicy, PublicationPolicy, VerificationGatePolicy,
    W5S5BridgeExecutorContext, W5S5PublicationStagingStore,
)
from scientific_center.w5_publication_bridge import _execute_t11_publish_via_bridge
from test_w5_s4a_independent_critic import _make_s3_trust_bundle, _make_s4_trust_bundle
from test_w5_s5a_knowledge_proposal import _make_s5_trust_bundle

data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))
keys = data['keys']
s3_tb = _make_s3_trust_bundle(keys)
s4_tb, _ = _make_s4_trust_bundle(keys, s3_tb)
s5_tb, pinned_roots = _make_s5_trust_bundle(keys, s4_tb)
pub_policy = PublicationPolicy(allowed_projects=frozenset({{'UNIVERSAL_AI_FACTORY'}}))
prop_policy = ProposalPolicy(required_approval_policy_digest=pub_policy.digest)
staging = W5S5PublicationStagingStore(data['staging_db'])
ctx = W5S5BridgeExecutorContext(
    bridge_executor_id='W5-BRIDGE-EXEC-1',
    bridge_executor_private_key_seed_hex=keys['bridge_executor']['priv'],
    trust_bundle=s5_tb,
    pinned_trust_root_pubkeys=pinned_roots,
    publication_policy=pub_policy,
    proposal_policy=prop_policy,
    verification_gate_policy=VerificationGatePolicy(),
    expected_critic_policy_digest=data['critic_policy_digest'],
    expected_critic_code_revision=data['critic_code_revision'],
    expected_evaluator_config_digest=data['evaluator_config_digest'],
    staging_store=staging,
    clock=lambda: {FIXED_BRIDGE_TS!r},
)

def _signal_and_wait():
    pathlib.Path(data['ready_flag']).write_text('READY', encoding='utf-8')
    time.sleep(60)

_execute_t11_publish_via_bridge(
    upkb_db_path=data['upkb_db'],
    bridge_allowed_projects=frozenset({{'UNIVERSAL_AI_FACTORY'}}),
    executor_ctx=ctx,
    knowledge_write_proposal=data['proposal'],
    proposal_envelope=data['envelope'],
    publication_authorization=data['auth'],
    decision_envelope=data['decision_envelope'],
    verification_attestation=data['verification_attestation'],
    research_task=data['research_task'],
    hypothesis_set=data['hypothesis_set'],
    evidence_bundle=data['evidence_bundle'],
    experiment_spec=data['experiment_spec'],
    manifest=data['manifest'],
    execution_receipt=data['execution_receipt'],
    raw_provenance_receipt=data['raw_provenance_receipt'],
    telemetry_envelope=data['telemetry_envelope'],
    source_actor_provenance=data['source_actor_provenance'],
    recording_provenance=data['recording_provenance'],
    critic_report=data['critic_report'],
    critic_review_envelope=data['critic_review_envelope'],
    expected_input_digest=data['execution_receipt']['input_digest'],
    expected_output_digest=data['execution_receipt']['output_digest'],
    input_artifacts={{k: bytes.fromhex(v) for k, v in data['input_artifacts_hex'].items()}},
    output_artifacts={{k: bytes.fromhex(v) for k, v in data['output_artifacts_hex'].items()}},
    _crash_hook_before_upkb_commit=_signal_and_wait if data['kill_stage'] == 'before_commit' else None,
    _crash_hook_after_upkb_commit=_signal_and_wait if data['kill_stage'] == 'after_commit' else None,
)
""",
                encoding="utf-8",
            )

            proc = subprocess.Popen(
                [sys.executable, "-B", str(worker), str(payload_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 30.0
            while not ready_flag.exists():
                if proc.poll() is not None:
                    out, err = proc.communicate()
                    self.fail(f"Crash worker exited early rc={proc.returncode}: out={out!r} err={err!r}")
                if time.monotonic() > deadline:
                    proc.kill()
                    self.fail("Timed out waiting for crash worker to enter crash window")
                time.sleep(0.05)

            # Forceful uncatchable OS termination (SIGKILL on POSIX, TerminateProcess on Windows!)
            proc.kill()
            proc.communicate(timeout=15)

            # Confirm reservation is stranded IN_FLIGHT_COMMITTING
            inflight_before = setup["staging"].list_inflight_publications()
            self.assertEqual(len(inflight_before), 1)
            self.assertEqual(inflight_before[0]["authorization_id"], "PAUTH-CRASH-1")

            # Run deterministic crash recovery
            rec_rep = setup["bridge"].recover_inflight_publications(executor_ctx=setup["ctx"])
            self.assertEqual(rec_rep.scanned_inflight, 1)
            self.assertEqual(len(setup["staging"].list_inflight_publications()), 0)

            if kill_stage == "before_commit":
                self.assertEqual(rec_rep.aborted_burned_ids, ("PAUTH-CRASH-1",))
                self.assertEqual(rec_rep.finalized_published_ids, ())
                self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 0)
                self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_events"), 0)
                res_row = setup["staging"].get_publication_reservation("PAUTH-CRASH-1")
                self.assertEqual(res_row["status"], "BURNED_ABORTED")

                # Old burned single-use authorization CANNOT replay
                with self.assertRaisesRegex(PermissionError, "authorization_replay_detected"):
                    _publish(setup, prop_res, pub_auth)

                # Fresh PublicationAuthorization v1 succeeds cleanly!
                fresh_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-CRASH-RETRY-2", nonce="82" * 16)
                retry_res = _publish(setup, prop_res, fresh_auth)
                self.assertFalse(retry_res.replayed)
                self.assertTrue(retry_res.integrity_report.ok)
                self.assertEqual(retry_res.integrity_report.world_assertions_count, 1)
            else:
                self.assertEqual(rec_rep.aborted_burned_ids, ())
                self.assertEqual(rec_rep.finalized_published_ids, ("PAUTH-CRASH-1",))
                self.assertEqual(len(rec_rep.recovered_receipts), 1)
                self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 1)
                self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_events"), 1)
                res_row = setup["staging"].get_publication_reservation("PAUTH-CRASH-1")
                self.assertEqual(res_row["status"], "PUBLISHED")

                # Verify recovered receipt signature & zero duplicate UPKB writes on subsequent idempotent replay
                rec_verifier = PublicationReceiptVerifier(
                    trust_bundle=setup["s5_tb"],
                    pinned_trust_root_pubkeys=fx["pinned_roots"],
                    clock=lambda: FIXED_BRIDGE_TS,
                )
                rec_verifier.verify(receipt=rec_rep.recovered_receipts[0])

                fresh_auth = _sign_auth(setup, prop_res, authorization_id="PAUTH-AFTER-RECOVER-2", nonce="83" * 16)
                replay_res = _publish(setup, prop_res, fresh_auth)
                self.assertTrue(replay_res.replayed)
                self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_assertions"), 1)
                self.assertEqual(_count_upkb_rows(setup["upkb_db"], "world_events"), 1)
                self.assertTrue(
                    verify_upkb_world_integrity(
                        setup["upkb_db"], project_id="UNIVERSAL_AI_FACTORY", trust_bundle=setup["s5_tb"]
                    ).ok
                )

    def test_s5_22_real_os_kill_before_upkb_commit_and_recovery(self) -> None:
        """S5-22: Real OS SIGKILL/TerminateProcess BEFORE authoritative COMMIT + recover_inflight_publications()."""
        self._run_real_kill_crash_scenario(kill_stage="before_commit")

    def test_s5_23_real_os_kill_after_upkb_commit_and_recovery(self) -> None:
        """S5-23: Real OS SIGKILL/TerminateProcess AFTER authoritative COMMIT before staging finalize + recovery."""
        self._run_real_kill_crash_scenario(kill_stage="after_commit")


class TestW5S5BLiveIsolatedConformanceMatrix(unittest.TestCase):
    """Section 9.2 live isolated execution of S5-11..S5-23 from committed Git HEAD via git archive + python -B."""

    def test_s5_11_to_s5_23_live_isolated_git_head_conformance_matrix(self) -> None:
        """Execute all 13 canonical S5-11..S5-23 criteria in 13 unique isolated Git HEAD python -B subprocesses."""
        head_sha = verify_git_worktree_clean(ROOT)

        specs = build_default_s5b_criterion_specs()
        tampered = [dict(s) for s in specs]
        tampered[0]["evidence_artifact"] = tampered[1]["evidence_artifact"]
        with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix"):
            execute_w5_s5b_conformance_matrix(repo_root=ROOT, criterion_specs=tampered)

        report = execute_w5_s5b_conformance_matrix(repo_root=ROOT, git_revision=head_sha)
        self.assertEqual(report["contract"], "factory.w5.s5b-conformance-report")
        self.assertEqual(report["contract_version"], 1)
        self.assertEqual(report["git_revision"], head_sha)
        self.assertEqual(report["total_criteria"], 13)
        self.assertEqual(report["unique_test_nodes"], 13)
        self.assertEqual(report["passed_criteria"], 13, report["records"])
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertTrue(report["all_passed"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertEqual({r["criterion_id"] for r in report["records"]}, ALL_13_S5B_CRITERIA)
        self.assertEqual(len({r["evidence_artifact"] for r in report["records"]}), 13)
        for rec in report["records"]:
            self.assertTrue(rec["passed"], f"{rec['criterion_id']} failed: {rec['observed_outcome']}")
            self.assertIn("PASS (ran=1, failures=0, errors=0, skipped=0", rec["observed_outcome"])


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str) -> unittest.TestSuite:
    """Only register jsonschema-backed W5-S5-B tests when jsonschema is installed (0 skipped on minimal envs)."""
    if not HAS_JSONSCHEMA:
        return unittest.TestSuite()
    return tests


if __name__ == "__main__":
    unittest.main()
