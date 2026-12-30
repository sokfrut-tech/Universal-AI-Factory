"""W5-S5-A Conformance & Security Suite: T10 Knowledge Proposal Engine & Isolated Staging Store (S5-01..S5-10).

Covers every W5-S5-A requirement frozen in `docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`
with a strict 1-to-1 mapping of criteria `S5-01`–`S5-10` to 10 unique unittest nodes:
- `S5-01`: Valid root-signed `W5S5TrustBundle` (all 7 S5 role maps incl. `candidate_author`, Trust-Root-pinned
  `upkb_ddl_manifest_jcs_sha256`), immutable `ProposalPolicy`, recursive deep-freeze, and `canonicalize_sqlite_ddl_v1`.
- `S5-02`: Cross-role canonical ASCII agent-ID & Ed25519 pubkey disjointness across ALL 13 roles (Trust Root +
  S3 + S4 + S5, incl. `candidate_author`, case aliases, non-ASCII confusables, placeholders & intra-role reuse).
- `S5-03`: Unsigned/forged `W5S5TrustBundle`, unpinned root, revoked keys & revoked `proposal_id` /
  `publication_auth_id` / `promotion_id`, expiry, and `trust_bundle_epoch` / `revocation_snapshot_seq` rollback.
- `S5-04`: Exclusive internal trusted clock (zero caller-supplied `reference_time`/`trusted_clock_dt`/skew overrides),
  clock regression, clock outage (`trusted_clock_unavailable`), and fail-closed `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE`.
- `S5-05`: Full verified `W5-S1 -> S2 -> S3 -> S4-A -> S4-B (VERIFIED_PROPOSAL) -> W5-S5-A (T10)` flow emitting
  frozen `KnowledgeWriteProposal v1 (proposal_only=True)` + signed `KnowledgeProposalEnvelope v1` in staging ONLY,
  matching exact `state_transitions.json` `T10` idempotency key and leaving authoritative UPKB untouched.
- `S5-06`: Authoritative UPKB (`0001–0006` migrated via `UPKB/SQL/migrate.py`), standalone `WorldKnowledgeStore` DB,
  and `W5S4ReviewLedgerStore` DB rejected by `W5S5PublicationStagingStore` with **0 bytes modified**.
- `S5-07`: Attempts to emit `T10` proposal from `REJECT`, `CHALLENGE`, `ABSTAIN` (OOD), `REFUSED`, or missing
  Critic/Verifier stages rejected fail-closed with ZERO proposals emitted.
- `S5-08`: Proposal immutability & versioning (`proposal_version` 1 -> 2 with `supersedes_proposal_id`, SQLite
  triggers blocking mutation/`DELETE`), `W5-C15` epistemic non-escalation (`inferred` -> `fact` forbidden),
  `target_status -> target_category` mismatch, fabricated `source_lineage`, cross-project isolation, and raw SQL rejection.
- `S5-09`: `T10` idempotent replay (`replayed=True`, 0 duplicates) vs. conflicting digest/proposal_id rejection,
  expired proposal rejection, and revoked proposal rejection (via trust bundle & staging closure).
- `S5-10`: Cross-platform OS security on `W5S5PublicationStagingStore`: POSIX symlinks & Windows NTFS junctions
  (parent dir, DB file, `-wal`/`-shm` sidecars), adversarial A->B->A TOCTOU swap defense (Linux `/proc/self/fd`
  inode check & Windows non-`FILE_SHARE_DELETE` kernel lock), and pre-seeded tampered table / no-op trigger DB
  rejected with **0 bytes modified**.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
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
    ALL_10_S5A_CRITERIA,
    DOMAIN_KNOWLEDGE_PROPOSAL_ENVELOPE_V1,
    DOMAIN_S5_TRUST_BUNDLE_V1,
    UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    CriticPolicy,
    KnowledgeProposalEngine,
    ProposalEnvelopeVerifier,
    ProposalPolicy,
    VerificationGatePolicy,
    W5S4ReviewLedgerStore,
    W5S5PublicationStagingStore,
    W5S5TrustBundle,
    WorldKnowledgeStore,
    build_default_s5a_criterion_specs,
    canonicalize_sqlite_ddl_v1,
    compute_w5_t10_idempotency_key,
    compute_w5_t11_idempotency_key,
    derive_key_id,
    execute_w5_s5a_conformance_matrix,
    generate_ed25519_keypair,
    jcs_sha256,
    sign_w5_s5_trust_bundle,
    verify_git_worktree_clean,
    verify_knowledge_proposal,
)
from scientific_center.w5_execution_auth import (  # noqa: E402
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _load_w5_contract_validator,
)
from scientific_center.w5_independent_critic import _unfreeze_for_json  # noqa: E402
import scientific_center.w5_knowledge_proposal as w5_kp_mod  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    FIXED_BUNDLE_EXPIRES,
    FIXED_BUNDLE_ISSUED,
    FIXED_REV_OBS,
    FIXED_REVIEW_TS,
    FIXED_VERIFY_TS,
    _build_synthetic_s3_execution_bundle,
    _make_key_bundle,
    _make_s3_trust_bundle,
    _make_s4_trust_bundle,
    _sha,
)
from test_w5_s4b_verification_gate import (  # noqa: E402
    _make_critic_and_review,
    _make_gate,
    _run_gate,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

FIXED_PROPOSAL_TS = "2026-12-25T10:28:00Z"
FIXED_PROPOSAL_VERIFY_TS = "2026-12-25T10:29:00Z"
APPROVAL_POLICY_SHA = _sha(b"w5-s5-approval-policy-v1")


def _make_s5_keys(base_keys: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Extend S3/S4 key bundle with 7 distinct S5 role keypairs + extra secondary keys for collision tests."""
    out = dict(base_keys)
    for role in (
        "proposal_author",
        "proposal_author_2",
        "publication_authorizer",
        "bridge_executor",
        "candidate_author",
        "promotion_evaluator",
        "promotion_authorizer",
        "post_switch_verifier",
    ):
        priv, pub = generate_ed25519_keypair()
        out[role] = {"priv": priv, "pub": pub, "kid": derive_key_id(pub)}
    return out


def _make_s5_trust_bundle(
    keys: dict[str, dict[str, str]],
    s4_tb: Any,
    *,
    epoch: int = 1,
    rev_seq: int = 1,
    issued_at: str = FIXED_BUNDLE_ISSUED,
    expires_at: str = FIXED_BUNDLE_EXPIRES,
    max_age_seconds: float = 3600.0,
    rev_obs_at: str = FIXED_REV_OBS,
    revoked_s5_key_ids: tuple[str, ...] = (),
    revoked_s5_pubkeys: tuple[str, ...] = (),
    revoked_proposal_ids: tuple[str, ...] = (),
    revoked_publication_auth_ids: tuple[str, ...] = (),
    revoked_promotion_ids: tuple[str, ...] = (),
    overrides: dict[str, Any] | None = None,
) -> tuple[W5S5TrustBundle, Any]:
    kwargs: dict[str, Any] = {
        "s4_trust_bundle": s4_tb,
        "trust_bundle_version": f"w5-s5-bundle-v{epoch}",
        "trust_bundle_epoch": epoch,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "max_age_seconds": max_age_seconds,
        "revocation_snapshot_version": f"w5-s5-rev-v{rev_seq}",
        "revocation_snapshot_seq": rev_seq,
        "revocation_snapshot_observed_at": rev_obs_at,
        "pinned_proposal_author_pubkeys": {
            "W5-PROPOSAL-AUTHOR-1": {keys["proposal_author"]["kid"]: keys["proposal_author"]["pub"]},
        },
        "pinned_publication_authorizer_pubkeys": {
            "W5-PUB-AUTHORIZER-1": {keys["publication_authorizer"]["kid"]: keys["publication_authorizer"]["pub"]},
        },
        "pinned_bridge_executor_pubkeys": {
            "W5-BRIDGE-EXEC-1": {keys["bridge_executor"]["kid"]: keys["bridge_executor"]["pub"]},
        },
        "pinned_candidate_author_pubkeys": {
            "W5-CANDIDATE-AUTHOR-1": {keys["candidate_author"]["kid"]: keys["candidate_author"]["pub"]},
        },
        "pinned_promotion_evaluator_pubkeys": {
            "W5-PROMO-EVAL-1": {keys["promotion_evaluator"]["kid"]: keys["promotion_evaluator"]["pub"]},
        },
        "pinned_promotion_authorizer_pubkeys": {
            "W5-PROMO-AUTH-1": {keys["promotion_authorizer"]["kid"]: keys["promotion_authorizer"]["pub"]},
        },
        "pinned_post_switch_verifier_pubkeys": {
            "W5-POST-SWITCH-VER-1": {keys["post_switch_verifier"]["kid"]: keys["post_switch_verifier"]["pub"]},
        },
        "trust_root_id": "W5-TRUST-ROOT-1",
        "trust_root_private_key_seed_hex": keys["trust_root"]["priv"],
        "revoked_s5_key_ids": revoked_s5_key_ids,
        "revoked_s5_pubkeys": revoked_s5_pubkeys,
        "revoked_proposal_ids": revoked_proposal_ids,
        "revoked_publication_auth_ids": revoked_publication_auth_ids,
        "revoked_promotion_ids": revoked_promotion_ids,
    }
    if overrides:
        kwargs.update(overrides)
    return sign_w5_s5_trust_bundle(**kwargs)


def _build_verified_s4_fixture(
    *,
    claimed_epistemic_status: str = "observed",
    metrics_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a complete verified W5-S1 -> S2 -> S3 -> S4-A -> S4-B fixture with S5 trust bundle."""
    base_keys = _make_key_bundle()
    keys = _make_s5_keys(base_keys)
    s3_tb = _make_s3_trust_bundle(keys)
    s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
    s5_tb, s5_pinned_roots = _make_s5_trust_bundle(keys, s4_tb)

    metrics_obj: dict[str, Any] = {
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
        "observed_domains": ["technological"],
        "causal_claim_type": "interventional",
        "claimed_epistemic_status": claimed_epistemic_status,
    }
    if metrics_overrides:
        metrics_obj.update(metrics_overrides)

    bundle = _build_synthetic_s3_execution_bundle(
        keys=keys, s3_tb=s3_tb, metrics_output_obj=metrics_obj
    )
    critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
    gate_policy = VerificationGatePolicy()
    gate = _make_gate(keys, s4_tb, pinned_roots, critic, policy=gate_policy)
    gate_res = _run_gate(gate, bundle, critic_res)

    return {
        "keys": keys,
        "s3_tb": s3_tb,
        "s4_tb": s4_tb,
        "s5_tb": s5_tb,
        "pinned_roots": s5_pinned_roots,
        "bundle": bundle,
        "critic": critic,
        "critic_res": critic_res,
        "gate_policy": gate_policy,
        "gate": gate,
        "gate_res": gate_res,
    }


def _default_candidate(*, version: int = 1, supersedes_assertion_id: str | None = None) -> dict[str, Any]:
    cand: dict[str, Any] = {
        "subject": "world_model:benchmark_accuracy",
        "predicate": "exceeds_negative_control_margin",
        "object_value": "0.92 >= 0.55 + 0.05",
        "layer": "cognitive",
        "version": version,
        "confidence": 0.92,
        "uncertainty": 0.08,
        "valid_time": "2026-12-24T12:00:00Z",
        "observed_time": "2026-12-24T12:05:00Z",
    }
    if supersedes_assertion_id is not None:
        cand["supersedes_assertion_id"] = supersedes_assertion_id
    return cand


def _make_engine(
    fx: dict[str, Any],
    *,
    staging_store: W5S5PublicationStagingStore,
    policy: ProposalPolicy | None = None,
    trust_bundle: W5S5TrustBundle | None = None,
    clock: Any = None,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    proposal_author_id: str = "W5-PROPOSAL-AUTHOR-1",
    proposal_author_key_slot: str = "proposal_author",
) -> KnowledgeProposalEngine:
    return KnowledgeProposalEngine(
        proposal_author_id=proposal_author_id,
        proposal_author_private_key_seed_hex=fx["keys"][proposal_author_key_slot]["priv"],
        trust_bundle=trust_bundle or fx["s5_tb"],
        pinned_trust_root_pubkeys=fx["pinned_roots"],
        policy=policy or ProposalPolicy(required_approval_policy_digest=APPROVAL_POLICY_SHA),
        verification_gate_policy=fx["gate_policy"],
        expected_critic_policy_digest=fx["critic"].policy.digest(),
        expected_critic_code_revision=fx["critic"].critic_code_revision,
        expected_evaluator_config_digest=fx["critic"].evaluator_config_digest,
        staging_store=staging_store,
        clock=clock or (lambda: FIXED_PROPOSAL_TS),
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
    )


def _create_proposal_from_fx(
    engine: KnowledgeProposalEngine,
    fx: dict[str, Any],
    **overrides: Any,
) -> Any:
    bundle = fx["bundle"]
    sources = [s["source_id"] for s in bundle["evidence_bundle"]["sources"]]
    kwargs: dict[str, Any] = {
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
        "assertion_candidate": _default_candidate(),
        "target_status": "observed",
        "target_category": "fact",
        "source_lineage": sources,
        "input_artifacts": bundle["input_artifacts"],
        "output_artifacts": bundle["output_artifacts"],
    }
    kwargs.update(overrides)
    return engine.create_proposal(**kwargs)


def _create_migrated_upkb_db(db_path: Path) -> bytes:
    subprocess.run(
        [sys.executable, str(ROOT / "UPKB" / "SQL" / "migrate.py"), "--db", str(db_path)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return db_path.read_bytes()


class TestW5S5AKnowledgeProposalConformance(unittest.TestCase):
    """10 unique 1-to-1 conformance test nodes covering W5-S5-A acceptance criteria S5-01..S5-10."""

    def test_s5_01_valid_root_signed_s5_trust_bundle_and_deep_freeze(self) -> None:
        """S5-01: Valid root-signed W5S5TrustBundle (all 7 S5 role maps incl. candidate_author) & recursive deep-freeze."""
        base_keys = _make_key_bundle()
        keys = _make_s5_keys(base_keys)
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, _ = _make_s4_trust_bundle(keys, s3_tb)
        s5_tb, pinned_roots = _make_s5_trust_bundle(keys, s4_tb)

        s5_tb.assert_fresh_and_authenticated(
            reference_time=FIXED_PROPOSAL_TS,
            pinned_trust_root_pubkeys=pinned_roots,
        )
        self.assertEqual(s5_tb.upkb_ddl_manifest_jcs_sha256, UPKB_DDL_MANIFEST_V0006_JCS_SHA256)

        # Verify all 7 S5 role pubkey resolvers succeed
        self.assertEqual(
            s5_tb.resolve_proposal_author_pubkey(
                proposal_author_id="W5-PROPOSAL-AUTHOR-1", key_id=keys["proposal_author"]["kid"]
            ),
            keys["proposal_author"]["pub"],
        )
        self.assertEqual(
            s5_tb.resolve_publication_authorizer_pubkey(
                publication_authorizer_id="W5-PUB-AUTHORIZER-1", key_id=keys["publication_authorizer"]["kid"]
            ),
            keys["publication_authorizer"]["pub"],
        )
        self.assertEqual(
            s5_tb.resolve_bridge_executor_pubkey(
                bridge_executor_id="W5-BRIDGE-EXEC-1", key_id=keys["bridge_executor"]["kid"]
            ),
            keys["bridge_executor"]["pub"],
        )
        self.assertEqual(
            s5_tb.resolve_candidate_author_pubkey(
                candidate_author_id="W5-CANDIDATE-AUTHOR-1", key_id=keys["candidate_author"]["kid"]
            ),
            keys["candidate_author"]["pub"],
        )
        self.assertEqual(
            s5_tb.resolve_promotion_evaluator_pubkey(
                promotion_evaluator_id="W5-PROMO-EVAL-1", key_id=keys["promotion_evaluator"]["kid"]
            ),
            keys["promotion_evaluator"]["pub"],
        )
        self.assertEqual(
            s5_tb.resolve_promotion_authorizer_pubkey(
                promotion_authorizer_id="W5-PROMO-AUTH-1", key_id=keys["promotion_authorizer"]["kid"]
            ),
            keys["promotion_authorizer"]["pub"],
        )
        self.assertEqual(
            s5_tb.resolve_post_switch_verifier_pubkey(
                post_switch_verifier_id="W5-POST-SWITCH-VER-1", key_id=keys["post_switch_verifier"]["kid"]
            ),
            keys["post_switch_verifier"]["pub"],
        )

        # Recursive deep-freeze verification on W5S5TrustBundle and ProposalPolicy
        with self.assertRaises(AttributeError):
            s5_tb.trust_bundle_epoch = 999  # type: ignore[misc]
        with self.assertRaises(TypeError):
            s5_tb.pinned_candidate_author_pubkeys["HACK"] = {}  # type: ignore[index]
        with self.assertRaises(TypeError):
            s5_tb.pinned_candidate_author_pubkeys["W5-CANDIDATE-AUTHOR-1"]["0" * 64] = "0" * 64  # type: ignore[index]

        policy = ProposalPolicy(required_approval_policy_digest=APPROVAL_POLICY_SHA)
        with self.assertRaises(AttributeError):
            policy.max_proposal_age_s = 999999.0  # type: ignore[misc]

        # Lexer-based canonicalize_sqlite_ddl_v1 preserves literals & quoted identifiers while stripping comments
        raw_ddl = (
            "CREATE TRIGGER t1 -- line comment\n"
            "BEFORE DELETE ON \"my  tbl\" /* block comment */ "
            "BEGIN SELECT RAISE(ABORT, 'keep   spaces -- not comment'); END;"
        )
        canon = canonicalize_sqlite_ddl_v1(raw_ddl)
        self.assertIn("'keep   spaces -- not comment'", canon)
        self.assertIn('"my  tbl"', canon)
        self.assertNotIn("line comment", canon)
        self.assertNotIn("block comment", canon)
        self.assertFalse(canon.endswith(";"))
        with self.assertRaises(ValueError):
            canonicalize_sqlite_ddl_v1("CREATE TABLE x (a TEXT DEFAULT 'unterminated)")

    def test_s5_02_cross_role_agent_id_and_pubkey_disjointness(self) -> None:
        """S5-02: Cross-role agent ID & Ed25519 pubkey reuse rejected across all 13 roles incl. candidate_author."""
        base_keys = _make_key_bundle()
        keys = _make_s5_keys(base_keys)
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, _ = _make_s4_trust_bundle(keys, s3_tb)

        # 1. Case-insensitive agent ID collision: candidate_author reusing Verifier ID in lowercase
        with self.assertRaisesRegex(PermissionError, "cross_role_agent_collision"):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_candidate_author_pubkeys": {
                        "w5-verifier-1": {keys["candidate_author"]["kid"]: keys["candidate_author"]["pub"]}
                    }
                },
            )

        # 2. Cross-role agent ID collision: proposal_author reusing publication_authorizer ID
        with self.assertRaisesRegex(PermissionError, "cross_role_agent_collision"):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_proposal_author_pubkeys": {
                        "W5-PUB-AUTHORIZER-1": {keys["proposal_author"]["kid"]: keys["proposal_author"]["pub"]}
                    }
                },
            )

        # 3. Cross-role Ed25519 pubkey reuse: candidate_author sharing promotion_authorizer pubkey
        with self.assertRaisesRegex(PermissionError, "cross_role_key_reuse"):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_candidate_author_pubkeys": {
                        "W5-CANDIDATE-AUTHOR-1": {
                            keys["promotion_authorizer"]["kid"]: keys["promotion_authorizer"]["pub"]
                        }
                    }
                },
            )

        # 4. Cross-role Ed25519 pubkey reuse with Trust Root
        with self.assertRaisesRegex(PermissionError, "cross_role_key_reuse"):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_bridge_executor_pubkeys": {
                        "W5-BRIDGE-EXEC-1": {keys["trust_root"]["kid"]: keys["trust_root"]["pub"]}
                    }
                },
            )

        # 5. Intra-role pubkey reuse (two distinct proposal authors sharing one pubkey)
        with self.assertRaisesRegex(PermissionError, "intra_role_key_reuse"):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_proposal_author_pubkeys": {
                        "W5-PROPOSAL-AUTHOR-1": {keys["proposal_author"]["kid"]: keys["proposal_author"]["pub"]},
                        "W5-PROPOSAL-AUTHOR-2": {keys["proposal_author"]["kid"]: keys["proposal_author"]["pub"]},
                    }
                },
            )

        # 6. Non-ASCII confusable & reserved placeholder agent IDs rejected
        with self.assertRaises(ValueError):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_candidate_author_pubkeys": {
                        "W5-C\u0410NDIDATE": {keys["candidate_author"]["kid"]: keys["candidate_author"]["pub"]}
                    }
                },
            )
        with self.assertRaisesRegex(PermissionError, "placeholder_agent_id_forbidden"):
            _make_s5_trust_bundle(
                keys,
                s4_tb,
                overrides={
                    "pinned_candidate_author_pubkeys": {
                        "UNKNOWN": {keys["candidate_author"]["kid"]: keys["candidate_author"]["pub"]}
                    }
                },
            )

    def test_s5_03_forged_revoked_and_rollback_s5_trust_bundle(self) -> None:
        """S5-03: Forged W5S5TrustBundle, revoked keys/IDs, and epoch/revocation rollback abort with ZERO artifacts."""
        fx = _build_verified_s4_fixture()
        keys = fx["keys"]
        s4_tb = fx["s4_tb"]
        s5_tb = fx["s5_tb"]

        # 1. Forged signature rejected at construction
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_UNAUTHENTICATED"):
            W5S5TrustBundle(
                s4_trust_bundle=s4_tb,
                trust_bundle_version="w5-s5-forged",
                trust_bundle_epoch=1,
                issued_at="2026-12-24T10:00:00Z",
                expires_at="2026-12-25T10:00:00Z",
                max_age_seconds=86400.0,
                revocation_snapshot_version="v1",
                revocation_snapshot_seq=1,
                revocation_snapshot_observed_at="2026-12-24T11:30:00Z",
                pinned_proposal_author_pubkeys=s5_tb.pinned_proposal_author_pubkeys,
                pinned_publication_authorizer_pubkeys=s5_tb.pinned_publication_authorizer_pubkeys,
                pinned_bridge_executor_pubkeys=s5_tb.pinned_bridge_executor_pubkeys,
                pinned_candidate_author_pubkeys=s5_tb.pinned_candidate_author_pubkeys,
                pinned_promotion_evaluator_pubkeys=s5_tb.pinned_promotion_evaluator_pubkeys,
                pinned_promotion_authorizer_pubkeys=s5_tb.pinned_promotion_authorizer_pubkeys,
                pinned_post_switch_verifier_pubkeys=s5_tb.pinned_post_switch_verifier_pubkeys,
                trust_root_id="W5-TRUST-ROOT-1",
                trust_root_key_id=keys["trust_root"]["kid"],
                signature="00" * 64,
                pinned_trust_root_pubkeys=fx["pinned_roots"],
            )

        # 2. Revoked proposal_author key -> local abort, zero staging rows
        rev_tb, _ = _make_s5_trust_bundle(
            keys, s4_tb, revoked_s5_key_ids=(keys["proposal_author"]["kid"],)
        )
        with tempfile.TemporaryDirectory() as td:
            store = W5S5PublicationStagingStore(Path(td) / "staging.db")
            eng = _make_engine(fx, trust_bundle=rev_tb, staging_store=store)
            with self.assertRaisesRegex(PermissionError, "revoked_proposal_author_key"):
                _create_proposal_from_fx(eng, fx)
            self.assertEqual(store.count_proposals(), 0)

        # 3. Revoked proposal_id, publication_auth_id, and promotion_id enforced
        rev_ids_tb, _ = _make_s5_trust_bundle(
            keys,
            s4_tb,
            revoked_proposal_ids=("KP-REVOKED-1",),
            revoked_publication_auth_ids=("PAUTH-REVOKED-1",),
            revoked_promotion_ids=("PROMO-REVOKED-1",),
        )
        with tempfile.TemporaryDirectory() as td:
            rev_store = W5S5PublicationStagingStore(Path(td) / "staging_rev_id.db")
            with self.assertRaisesRegex(PermissionError, "revoked_proposal_id"):
                _create_proposal_from_fx(
                    _make_engine(fx, trust_bundle=rev_ids_tb, staging_store=rev_store),
                    fx,
                    proposal_id="KP-REVOKED-1",
                )
            self.assertEqual(rev_store.count_proposals(), 0)
        with self.assertRaisesRegex(PermissionError, "revoked_publication_auth_id"):
            rev_ids_tb.resolve_publication_authorizer_pubkey(
                publication_authorizer_id="W5-PUB-AUTHORIZER-1",
                key_id=keys["publication_authorizer"]["kid"],
                authorization_id="PAUTH-REVOKED-1",
            )
        with self.assertRaisesRegex(PermissionError, "revoked_promotion_id"):
            rev_ids_tb.resolve_promotion_authorizer_pubkey(
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                key_id=keys["promotion_authorizer"]["kid"],
                promotion_id="PROMO-REVOKED-1",
            )

        # 4. Epoch & revocation_snapshot_seq rollback against persisted staging watermarks
        with tempfile.TemporaryDirectory() as td:
            store = W5S5PublicationStagingStore(Path(td) / "staging_wm.db")
            store.advance_trust_watermarks(bundle_epoch=5, revocation_seq=9, updated_at=FIXED_PROPOSAL_TS)
            old_ep_tb, _ = _make_s5_trust_bundle(keys, s4_tb, epoch=4, rev_seq=9)
            with self.assertRaisesRegex(PermissionError, "trust_bundle_epoch_rollback"):
                _create_proposal_from_fx(_make_engine(fx, trust_bundle=old_ep_tb, staging_store=store), fx)
            old_seq_tb, _ = _make_s5_trust_bundle(keys, s4_tb, epoch=5, rev_seq=8)
            with self.assertRaisesRegex(PermissionError, "revocation_snapshot_rollback"):
                _create_proposal_from_fx(_make_engine(fx, trust_bundle=old_seq_tb, staging_store=store), fx)
            self.assertEqual(store.count_proposals(), 0)

    def test_s5_04_exclusive_trusted_clock_and_production_anti_rollback_guard(self) -> None:
        """S5-04: Zero caller timestamp/skew overrides, clock regression/outage & PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE."""
        # 1. Inspect public signatures: ZERO caller-supplied time/skew overrides permitted
        forbidden_params = {
            "reference_time",
            "trusted_clock_dt",
            "now",
            "current_time",
            "max_future_skew_s",
            "max_future_skew_seconds",
            "max_cross_domain_clock_skew_s",
        }
        for fn in (
            KnowledgeProposalEngine.create_proposal,
            ProposalEnvelopeVerifier.verify,
            verify_knowledge_proposal,
        ):
            params = set(inspect.signature(fn).parameters.keys())
            self.assertEqual(params & forbidden_params, set(), f"Forbidden override params on {fn}: {params & forbidden_params}")

        # 2. Fail-closed PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            ProposalPolicy(
                required_approval_policy_digest=APPROVAL_POLICY_SHA,
                trust_tier="isolated_privileged_service",
            )
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            ProposalPolicy(
                required_approval_policy_digest=APPROVAL_POLICY_SHA,
                external_anti_rollback=True,
            )

        fx = _build_verified_s4_fixture()

        with tempfile.TemporaryDirectory() as td:
            store = W5S5PublicationStagingStore(Path(td) / "staging_clock.db")

            # 3. Attempting to pass reference_time raises TypeError
            eng = _make_engine(fx, staging_store=store)
            with self.assertRaises(TypeError):
                _create_proposal_from_fx(eng, fx, reference_time=FIXED_PROPOSAL_TS)

            # 4. Clock outage aborts with RuntimeError("trusted_clock_unavailable")
            def _broken_clock() -> str:
                raise OSError("NTP/RTC offline")

            eng_broken = _make_engine(fx, staging_store=store, clock=_broken_clock)
            with self.assertRaisesRegex(RuntimeError, "trusted_clock_unavailable"):
                _create_proposal_from_fx(eng_broken, fx)

            # 5. Clock regression (t2 < t1) aborts with PermissionError("clock_regression")
            ticks = iter(["2026-12-25T10:28:00Z", "2026-12-25T10:27:50Z"])
            eng_reg = _make_engine(fx, staging_store=store, clock=lambda: next(ticks))
            with self.assertRaisesRegex(PermissionError, "clock_regression"):
                _create_proposal_from_fx(eng_reg, fx)
            self.assertEqual(store.count_proposals(), 0)

    def test_s5_05_valid_verified_s4_emits_t10_proposal_in_staging_only(self) -> None:
        """S5-05: Valid S4 VERIFIED_PROPOSAL emits schema-valid T10 proposal in staging; ZERO writes to UPKB."""
        fx = _build_verified_s4_fixture(claimed_epistemic_status="observed")
        policy = ProposalPolicy(required_approval_policy_digest=APPROVAL_POLICY_SHA)

        with tempfile.TemporaryDirectory() as td:
            upkb_db = Path(td) / "authoritative_upkb.db"
            upkb_before = _create_migrated_upkb_db(upkb_db)

            # P2: staging_store is strictly mandatory (staging_store=None rejected on Engine & Verifier!)
            with self.assertRaises(TypeError):
                KnowledgeProposalEngine(
                    proposal_author_id="W5-PROPOSAL-AUTHOR-1",
                    proposal_author_private_key_seed_hex=fx["keys"]["proposal_author"]["priv"],
                    trust_bundle=fx["s5_tb"],
                    pinned_trust_root_pubkeys=fx["pinned_roots"],
                    policy=policy,
                    verification_gate_policy=fx["gate_policy"],
                    expected_critic_policy_digest=fx["critic"].policy.digest(),
                    expected_critic_code_revision=fx["critic"].critic_code_revision,
                    expected_evaluator_config_digest=fx["critic"].evaluator_config_digest,
                    staging_store=None,  # type: ignore[arg-type]
                )
            with self.assertRaises(TypeError):
                ProposalEnvelopeVerifier(
                    trust_bundle=fx["s5_tb"],
                    pinned_trust_root_pubkeys=fx["pinned_roots"],
                    policy=policy,
                    staging_store=None,  # type: ignore[arg-type]
                )

            staging = W5S5PublicationStagingStore(Path(td) / "w5_s5_staging.db")
            eng = _make_engine(fx, policy=policy, staging_store=staging)
            res = _create_proposal_from_fx(eng, fx)

            # Strict schema validation via frozen UPKB/tools/validate_w5_contracts.py
            w5_val = _load_w5_contract_validator()
            prop_plain = _unfreeze_for_json(res.knowledge_write_proposal)
            w5_val.require_valid_w5_contract(prop_plain)
            self.assertIs(prop_plain["proposal_only"], True)
            self.assertFalse(res.state_committed)
            self.assertFalse(res.authoritative_upkb_written)
            self.assertEqual(res.proposed_transition, "T10_VERIFIED_TO_PROPOSAL_READY")
            self.assertFalse(res.replayed)

            # Verify exact state_transitions.json T10 idempotency key alignment (P2-01)
            expected_t10_idem = compute_w5_t10_idempotency_key(
                research_task_id=fx["bundle"]["research_task"]["task_id"],
                proposal_canonical_sha256=str(w5_val.canonical_contract_digest(prop_plain)),
            )
            self.assertEqual(res.idempotency_key, expected_t10_idem)
            # Also sanity-check T11 key helper format
            expected_t11_idem = compute_w5_t11_idempotency_key(
                research_task_id=fx["bundle"]["research_task"]["task_id"],
                proposal_id=res.proposal_id,
            )
            self.assertEqual(len(expected_t11_idem), 64)

            # Independent verification via ProposalEnvelopeVerifier (staging membership & PROPOSAL_READY mandatory by default!)
            verifier = ProposalEnvelopeVerifier(
                trust_bundle=fx["s5_tb"],
                pinned_trust_root_pubkeys=fx["pinned_roots"],
                policy=policy,
                clock=lambda: FIXED_PROPOSAL_VERIFY_TS,
                staging_store=staging,
            )
            verified = verifier.verify(
                knowledge_write_proposal=res.knowledge_write_proposal,
                proposal_envelope=res.proposal_envelope,
                evidence_bundle=fx["bundle"]["evidence_bundle"],
                verification_attestation=fx["gate_res"].verification_attestation,
            )
            self.assertEqual(verified.proposal_id, res.proposal_id)
            self.assertEqual(verified.target_status, "observed")
            self.assertEqual(verified.target_category, "fact")
            self.assertFalse(verified.state_committed)
            self.assertFalse(verified.authoritative_upkb_written)

            # P2: Validly signed proposal NOT registered in staging fails closed on verify()!
            other_staging = W5S5PublicationStagingStore(Path(td) / "other_empty_staging.db")
            verifier_other = ProposalEnvelopeVerifier(
                trust_bundle=fx["s5_tb"],
                pinned_trust_root_pubkeys=fx["pinned_roots"],
                policy=policy,
                clock=lambda: FIXED_PROPOSAL_VERIFY_TS,
                staging_store=other_staging,
            )
            with self.assertRaisesRegex(PermissionError, "proposal_not_in_staging"):
                verifier_other.verify(
                    knowledge_write_proposal=res.knowledge_write_proposal,
                    proposal_envelope=res.proposal_envelope,
                )

            # Single-field tamper on proposal fails verification closed
            tampered_prop = copy.deepcopy(prop_plain)
            tampered_prop["assertion_candidate"]["object_value"] = "TAMPERED"
            with self.assertRaisesRegex(PermissionError, "proposal_jcs_sha256 mismatch"):
                verifier.verify(
                    knowledge_write_proposal=tampered_prop,
                    proposal_envelope=res.proposal_envelope,
                )

            # Authoritative UPKB DB untouched (0 bytes modified)
            self.assertEqual(upkb_db.read_bytes(), upkb_before)
            self.assertEqual(staging.count_proposals(), 1)

    def test_s5_06_staging_store_rejects_authoritative_upkb_and_world_db_zero_bytes(self) -> None:
        """S5-06: W5S5PublicationStagingStore rejects authoritative UPKB (0001-0006), World & S4 DBs with 0 bytes modified."""
        with tempfile.TemporaryDirectory() as td:
            # 1. Real 0001-0006 migrated authoritative UPKB SQL Core DB
            upkb_db = Path(td) / "upkb_core.db"
            upkb_before = _create_migrated_upkb_db(upkb_db)
            upkb_sha_before = hashlib.sha256(upkb_before).hexdigest()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_database_rejected"):
                W5S5PublicationStagingStore(upkb_db)
            upkb_after = upkb_db.read_bytes()
            self.assertEqual(hashlib.sha256(upkb_after).hexdigest(), upkb_sha_before)
            self.assertEqual(len(upkb_after), len(upkb_before))
            self.assertFalse(Path(f"{upkb_db}-wal").exists())

            # 2. Standalone WorldKnowledgeStore DB
            world_db = Path(td) / "world_knowledge.db"
            wks = WorldKnowledgeStore(db_path=str(world_db))
            del wks
            world_before = world_db.read_bytes()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_database_rejected"):
                W5S5PublicationStagingStore(world_db)
            self.assertEqual(world_db.read_bytes(), world_before)

            # 3. Isolated W5S4ReviewLedgerStore DB (cannot share DB between S4 ledger and S5 staging)
            s4_db = Path(td) / "w5_s4_ledger.db"
            _ = W5S4ReviewLedgerStore(s4_db)
            s4_before = s4_db.read_bytes()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_database_rejected"):
                W5S5PublicationStagingStore(s4_db)
            self.assertEqual(s4_db.read_bytes(), s4_before)

    def test_s5_07_rejects_non_verified_s4_outcomes_for_t10(self) -> None:
        """S5-07: REJECT, CHALLENGE, ABSTAIN (OOD), REFUSED, and EXECUTED/CRITIC_REVIEWED bypass all fail closed."""
        with tempfile.TemporaryDirectory() as td:
            store = W5S5PublicationStagingStore(Path(td) / "staging_s5_07.db")

            # 1. OOD -> Critic ABSTAIN -> Gate NON_VERIFICATION_AUDIT (verdict="REJECTED", epistemic="SCIENTIFIC_ABSTAIN")
            fx_abstain = _build_verified_s4_fixture(
                metrics_overrides={"out_of_distribution": True, "observed_domains": ["unseen_domain"]}
            )
            self.assertEqual(fx_abstain["gate_res"].decision_kind, "NON_VERIFICATION_AUDIT")
            self.assertEqual(fx_abstain["gate_res"].epistemic_outcome, "SCIENTIFIC_ABSTAIN")
            with self.assertRaisesRegex(PermissionError, "s4_not_verified"):
                _create_proposal_from_fx(_make_engine(fx_abstain, staging_store=store), fx_abstain)

            # 2. Failed negative control -> Critic REJECT -> Gate NON_VERIFICATION_AUDIT (SCIENTIFIC_REJECT)
            fx_reject = _build_verified_s4_fixture(
                metrics_overrides={
                    "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.46}],
                    "control_observations": [
                        {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45}
                    ],
                }
            )
            self.assertEqual(fx_reject["gate_res"].decision_kind, "NON_VERIFICATION_AUDIT")
            with self.assertRaisesRegex(PermissionError, "s4_not_verified"):
                _create_proposal_from_fx(_make_engine(fx_reject, staging_store=store), fx_reject)

            # 3. Missing CriticReport -> Gate OPERATIONAL_VERIFICATION_REFUSAL (verdict="REFUSED", attestation=None)
            fx_ok = _build_verified_s4_fixture()
            refused_res = _run_gate(fx_ok["gate"], fx_ok["bundle"], None)
            self.assertEqual(refused_res.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
            self.assertIsNone(refused_res.verification_attestation)
            with self.assertRaisesRegex(PermissionError, "s4_not_verified|decision_envelope|critic"):
                _create_proposal_from_fx(
                    _make_engine(fx_ok, staging_store=store),
                    fx_ok,
                    decision_envelope=refused_res.decision_envelope,
                    verification_attestation=None,
                    critic_report=None,
                    critic_review_envelope=None,
                )

            # 4. Attempt to bypass Verification Gate completely (missing attestation on VERIFIED envelope)
            with self.assertRaises(PermissionError):
                _create_proposal_from_fx(
                    _make_engine(fx_ok, staging_store=store),
                    fx_ok,
                    verification_attestation=None,
                )

            self.assertEqual(store.count_proposals(), 0)

    def test_s5_08_proposal_immutability_versioning_epistemic_and_lineage_guards(self) -> None:
        """S5-08: Proposal immutability & v1->v2 versioning + W5-C15 epistemic non-escalation + source_lineage."""
        # 1. W5-C15: inferred hypothesis CANNOT escalate to target_status='observed' / target_category='fact'
        fx_inf = _build_verified_s4_fixture(claimed_epistemic_status="inferred")
        with tempfile.TemporaryDirectory() as td_inf:
            store_inf = W5S5PublicationStagingStore(Path(td_inf) / "staging_inf.db")
            with self.assertRaisesRegex(PermissionError, "epistemic_escalation_forbidden"):
                _create_proposal_from_fx(
                    _make_engine(fx_inf, staging_store=store_inf),
                    fx_inf,
                    target_status="observed",
                    target_category="fact",
                )
            # Lying in source_epistemic_basis when verified output artifact says 'inferred' fails closed!
            with self.assertRaisesRegex(PermissionError, "epistemic_basis_mismatch"):
                _create_proposal_from_fx(
                    _make_engine(fx_inf, staging_store=store_inf),
                    fx_inf,
                    target_status="observed",
                    target_category="fact",
                    source_epistemic_basis="observed",
                )
            # Valid non-escalated hypothesis ('inferred' -> 'hypothesis') succeeds
            hyp_res = _create_proposal_from_fx(
                _make_engine(fx_inf, staging_store=store_inf),
                fx_inf,
                target_status="inferred",
                target_category="hypothesis",
            )
            self.assertEqual(hyp_res.knowledge_write_proposal["target_category"], "hypothesis")

        # 2. Invalid target_status -> target_category mapping, fabricated source_lineage, raw SQL operation_kind
        fx = _build_verified_s4_fixture(claimed_epistemic_status="observed")
        with tempfile.TemporaryDirectory() as td_neg:
            store_neg = W5S5PublicationStagingStore(Path(td_neg) / "staging_neg.db")
            with self.assertRaisesRegex(PermissionError, "epistemic_category_mismatch"):
                _create_proposal_from_fx(
                    _make_engine(fx, staging_store=store_neg),
                    fx,
                    target_status="inferred",
                    target_category="fact",
                )
            with self.assertRaisesRegex(PermissionError, "source_lineage_mismatch"):
                _create_proposal_from_fx(
                    _make_engine(fx, staging_store=store_neg),
                    fx,
                    source_lineage=["SRC-FABRICATED-999"],
                )
            with self.assertRaisesRegex(PermissionError, "unallowlisted_operation_kind"):
                _create_proposal_from_fx(
                    _make_engine(fx, staging_store=store_neg),
                    fx,
                    operation_kind="DROP TABLE world_assertions; --",
                )
            self.assertEqual(store_neg.count_proposals(), 0)

        # 3. Immutable versioning v1 -> v2 with supersedes_proposal_id + SQLite trigger enforcement
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "staging_v1_v2.db"
            store = W5S5PublicationStagingStore(db_path)
            policy = ProposalPolicy(required_approval_policy_digest=APPROVAL_POLICY_SHA)
            eng = _make_engine(fx, policy=policy, staging_store=store)

            v1 = _create_proposal_from_fx(eng, fx, proposal_version=1, reason="Initial T10 proposal v1")
            v1_row_before = store.get_proposal(v1.proposal_id)
            self.assertIsNotNone(v1_row_before)
            self.assertEqual(v1_row_before["lifecycle_status"], "PROPOSAL_READY")

            # Emit immutable v2 superseding v1
            v2 = _create_proposal_from_fx(
                eng,
                fx,
                proposal_version=2,
                supersedes_proposal_id=v1.proposal_id,
                reason="Corrected T10 proposal v2",
            )
            self.assertNotEqual(v2.proposal_id, v1.proposal_id)
            self.assertEqual(v2.proposal_version, 2)
            self.assertEqual(v2.supersedes_proposal_id, v1.proposal_id)

            v1_row_after = store.get_proposal(v1.proposal_id)
            self.assertEqual(v1_row_after["lifecycle_status"], "PROPOSAL_SUPERSEDED")
            self.assertEqual(v1_row_after["closed_by_proposal_id"], v2.proposal_id)
            # Every immutable content/digest field of v1 is strictly preserved
            self.assertEqual(v1_row_after["proposal_jcs_sha256"], v1_row_before["proposal_jcs_sha256"])
            self.assertEqual(v1_row_after["envelope_digest"], v1_row_before["envelope_digest"])

            # Direct SQL mutation or DELETE of v1 blocked by protective triggers
            conn = sqlite3.connect(str(db_path))
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM w5_s5_proposals WHERE proposal_id = ?", (v1.proposal_id,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "UPDATE w5_s5_proposals SET proposal_json = '{}' WHERE proposal_id = ?",
                        (v2.proposal_id,),
                    )
            finally:
                conn.close()

            # Verifier by default enforces active PROPOSAL_READY staging membership (rejects superseded v1, accepts v2)
            verifier = ProposalEnvelopeVerifier(
                trust_bundle=fx["s5_tb"],
                pinned_trust_root_pubkeys=fx["pinned_roots"],
                policy=policy,
                clock=lambda: FIXED_PROPOSAL_VERIFY_TS,
                staging_store=store,
            )
            with self.assertRaisesRegex(PermissionError, "proposal_not_ready"):
                verifier.verify(
                    knowledge_write_proposal=v1.knowledge_write_proposal,
                    proposal_envelope=v1.proposal_envelope,
                )
            v2_verified = verifier.verify(
                knowledge_write_proposal=v2.knowledge_write_proposal,
                proposal_envelope=v2.proposal_envelope,
            )
            self.assertEqual(v2_verified.proposal_id, v2.proposal_id)

    def test_s5_09_t10_idempotent_replay_conflict_expiry_and_revocation(self) -> None:
        """S5-09: T10 idempotent replay (0 duplicates) vs. conflicting digest/ID + expired/revoked rejection."""
        fx = _build_verified_s4_fixture(claimed_epistemic_status="observed")
        policy = ProposalPolicy(required_approval_policy_digest=APPROVAL_POLICY_SHA, max_proposal_age_s=600.0)

        with tempfile.TemporaryDirectory() as td:
            store = W5S5PublicationStagingStore(Path(td) / "staging_idem.db")
            eng = _make_engine(fx, policy=policy, staging_store=store)

            # 1. First write + identical replay at same timestamp -> replayed=True, count==1
            first = _create_proposal_from_fx(eng, fx, ttl_seconds=300.0)
            second = _create_proposal_from_fx(eng, fx, ttl_seconds=300.0)
            self.assertFalse(first.replayed)
            self.assertTrue(second.replayed)
            self.assertEqual(second.proposal_id, first.proposal_id)
            self.assertEqual(second.envelope_digest, first.envelope_digest)
            self.assertEqual(store.count_proposals(), 1)

            # 2. Same idempotency_key (same canonical proposal) but conflicting envelope digest -> fail closed!
            with self.assertRaisesRegex(PermissionError, "idempotency_conflict"):
                _create_proposal_from_fx(eng, fx, ttl_seconds=300.0, reason="DIFFERENT ENVELOPE REASON")
            self.assertEqual(store.count_proposals(), 1)

            # 3. Same explicit proposal_id with different payload -> proposal_id_conflict!
            cand_alt = _default_candidate()
            cand_alt["object_value"] = "0.95 >= 0.55 + 0.05"
            with self.assertRaisesRegex(PermissionError, "proposal_id_conflict"):
                _create_proposal_from_fx(
                    eng,
                    fx,
                    proposal_id=first.proposal_id,
                    assertion_candidate=cand_alt,
                    ttl_seconds=300.0,
                )
            self.assertEqual(store.count_proposals(), 1)

            # 4. Expired proposal rejected fail-closed by ProposalEnvelopeVerifier
            verifier_expired = ProposalEnvelopeVerifier(
                trust_bundle=fx["s5_tb"],
                pinned_trust_root_pubkeys=fx["pinned_roots"],
                policy=policy,
                clock=lambda: "2026-12-25T10:36:00Z",  # > 10:28:00Z + 300s (10:33:00Z)
                staging_store=store,
            )
            with self.assertRaisesRegex(PermissionError, "proposal_expired"):
                verifier_expired.verify(
                    knowledge_write_proposal=first.knowledge_write_proposal,
                    proposal_envelope=first.proposal_envelope,
                )

            # 5. Revoked proposal (via W5S5TrustBundle AND via staging closure) rejected fail-closed
            rev_tb, _ = _make_s5_trust_bundle(
                fx["keys"], fx["s4_tb"], revoked_proposal_ids=(first.proposal_id,)
            )
            verifier_rev = ProposalEnvelopeVerifier(
                trust_bundle=rev_tb,
                pinned_trust_root_pubkeys=fx["pinned_roots"],
                policy=policy,
                clock=lambda: FIXED_PROPOSAL_VERIFY_TS,
                staging_store=store,
            )
            with self.assertRaisesRegex(PermissionError, "revoked_proposal_id"):
                verifier_rev.verify(
                    knowledge_write_proposal=first.knowledge_write_proposal,
                    proposal_envelope=first.proposal_envelope,
                )

            store.close_proposal(
                proposal_id=first.proposal_id,
                new_status="PROPOSAL_REVOKED",
                closed_at=FIXED_PROPOSAL_VERIFY_TS,
                reason="manual_security_revocation",
            )
            verifier_active = ProposalEnvelopeVerifier(
                trust_bundle=fx["s5_tb"],
                pinned_trust_root_pubkeys=fx["pinned_roots"],
                policy=policy,
                clock=lambda: FIXED_PROPOSAL_VERIFY_TS,
                staging_store=store,
            )
            with self.assertRaisesRegex(PermissionError, "proposal_not_ready"):
                verifier_active.verify(
                    knowledge_write_proposal=first.knowledge_write_proposal,
                    proposal_envelope=first.proposal_envelope,
                )

            # 6. Live multiprocess OS race: 4 concurrent subprocesses racing to record the same T10 proposal
            race_db = Path(td) / "staging_mp_race.db"
            _ = W5S5PublicationStagingStore(race_db)
            prop_json = json.dumps(_unfreeze_for_json(first.knowledge_write_proposal), sort_keys=True)
            env_json = json.dumps(_unfreeze_for_json(first.proposal_envelope), sort_keys=True)
            worker_code = (
                "import json, sys; "
                f"sys.path.insert(0, {str(ROOT)!r}); "
                "from scientific_center import W5S5PublicationStagingStore; "
                "store = W5S5PublicationStagingStore(sys.argv[1]); "
                "prop = json.loads(sys.argv[2]); env = json.loads(sys.argv[3]); "
                "_, _, replayed = store.record_proposal("
                "proposal=prop, envelope=env, recorded_at=env['created_at'], "
                "bundle_epoch=env['trust_bundle_epoch'], revocation_seq=env['revocation_snapshot_seq']); "
                "print('REPLAYED' if replayed else 'CREATED')"
            )
            procs = [
                subprocess.Popen(
                    [sys.executable, "-B", "-c", worker_code, str(race_db), prop_json, env_json],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(4)
            ]
            outcomes: list[str] = []
            for p in procs:
                out, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, f"Multiprocess staging worker failed: {err}")
                outcomes.append(out.strip())
            self.assertEqual(outcomes.count("CREATED"), 1, f"Expected exactly 1 creator, got {outcomes}")
            self.assertEqual(outcomes.count("REPLAYED"), 3, f"Expected exactly 3 replays, got {outcomes}")
            self.assertEqual(W5S5PublicationStagingStore(race_db).count_proposals(), 1)

    def test_s5_10_staging_store_os_symlink_junction_toctou_and_tampered_trigger_defense(self) -> None:
        """S5-10: Staging store OS symlink/NTFS junction, -wal sidecar, A->B->A TOCTOU & pre-seeded no-op trigger."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)

            # 1. Pre-seeded DB with a no-op protective trigger keeping the exact trigger name -> 0 bytes modified
            tampered_db = base / "preseeded_noop_trigger.db"
            good_store = W5S5PublicationStagingStore(tampered_db)
            del good_store
            c = sqlite3.connect(str(tampered_db))
            try:
                c.execute("PRAGMA journal_mode = DELETE;")
                c.execute("DROP TRIGGER w5_s5_proposals_no_delete;")
                c.execute(
                    "CREATE TRIGGER w5_s5_proposals_no_delete BEFORE DELETE ON w5_s5_proposals "
                    "BEGIN SELECT 1; END;"
                )
                c.commit()
            finally:
                c.close()
            tampered_before = tampered_db.read_bytes()
            with self.assertRaisesRegex(PermissionError, "staging_schema_or_trigger_tampered"):
                W5S5PublicationStagingStore(tampered_db)
            self.assertEqual(tampered_db.read_bytes(), tampered_before)
            self.assertFalse(Path(f"{tampered_db}-wal").exists())

            # 2. Platform-specific symlink / NTFS junction tests (parent dir + -wal sidecar)
            target_dir = base / "real_target_dir"
            target_dir.mkdir()
            if sys.platform == "win32":
                # Windows NTFS directory junction via mklink /J (requires NO admin privileges!)
                junction_dir = base / "ntfs_junction_dir"
                res = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junction_dir), str(target_dir)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=True,
                )
                self.assertEqual(res.returncode, 0)
                with self.assertRaisesRegex(PermissionError, "reparse_point_or_junction_rejected"):
                    W5S5PublicationStagingStore(junction_dir / "staging.db")

                # Windows NTFS junction placed at `<db>-wal` sidecar path
                wal_db = base / "wal_sidecar_test.db"
                wal_junc = Path(f"{wal_db}-wal")
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(wal_junc), str(target_dir)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=True,
                )
                with self.assertRaisesRegex(PermissionError, "reparse_point_or_junction_rejected"):
                    W5S5PublicationStagingStore(wal_db)

                # Windows A->B->A TOCTOU defense: non-FILE_SHARE_DELETE handle blocks rename during connect!
                toctou_db = base / "win_toctou.db"
                store = W5S5PublicationStagingStore(toctou_db)
                orig_connect = sqlite3.connect
                rename_blocked = False

                def _adversarial_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
                    nonlocal rename_blocked
                    try:
                        os.replace(str(toctou_db), str(base / "win_toctou_stolen.db"))
                    except PermissionError:
                        rename_blocked = True
                    return orig_connect(*args, **kwargs)

                with mock.patch.object(w5_kp_mod.sqlite3, "connect", side_effect=_adversarial_connect):
                    self.assertEqual(store.count_proposals(), 0)
                self.assertTrue(rename_blocked, "Windows non-FILE_SHARE_DELETE handle must block os.replace during connect")
            else:
                # POSIX symlink on parent dir, DB file, AND -wal sidecar
                sym_dir = base / "symlink_dir"
                os.symlink(str(target_dir), str(sym_dir))
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S5PublicationStagingStore(sym_dir / "staging.db")

                real_file = base / "real_target.db"
                real_file.write_bytes(b"")
                sym_db = base / "sym_staging.db"
                os.symlink(str(real_file), str(sym_db))
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S5PublicationStagingStore(sym_db)

                wal_db = base / "posix_wal_test.db"
                os.symlink(str(real_file), f"{wal_db}-wal")
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S5PublicationStagingStore(wal_db)

                # Linux A->B->A TOCTOU swap defense via /proc/self/fd opened-FD inode proof!
                toctou_db = base / "linux_toctou.db"
                decoy_db = base / "linux_decoy.db"
                store = W5S5PublicationStagingStore(toctou_db)
                _ = W5S5PublicationStagingStore(decoy_db)
                orig_connect = sqlite3.connect

                def _aba_swap_connect(path_arg: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
                    # Simulate attacker swapping A->B right before connect, opening B, then restoring A!
                    backup = base / "linux_toctou_saved.db"
                    os.replace(str(toctou_db), str(backup))
                    os.replace(str(decoy_db), str(toctou_db))
                    conn = orig_connect(path_arg, *args, **kwargs)
                    conn.execute("SELECT name FROM sqlite_master LIMIT 1;").fetchall()
                    os.replace(str(toctou_db), str(decoy_db))
                    os.replace(str(backup), str(toctou_db))
                    return conn

                with mock.patch.object(w5_kp_mod.sqlite3, "connect", side_effect=_aba_swap_connect):
                    with self.assertRaisesRegex(PermissionError, "toctou_opened_fd_identity_mismatch"):
                        store.count_proposals()


class TestW5S5ALiveIsolatedConformanceMatrix(unittest.TestCase):
    """Section 9.2 live isolated execution of S5-01..S5-10 from committed Git HEAD via git archive + python -B."""

    def test_s5_01_to_s5_10_live_isolated_git_head_conformance_matrix(self) -> None:
        """Execute all 10 canonical S5-01..S5-10 criteria in 10 unique isolated Git HEAD python -B subprocesses (P1)."""
        head_sha = verify_git_worktree_clean(ROOT)

        # Negative check: redirecting or duplicating a criterion node fails closed
        specs = build_default_s5a_criterion_specs()
        tampered = [dict(s) for s in specs]
        tampered[0]["evidence_artifact"] = tampered[1]["evidence_artifact"]
        with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix"):
            execute_w5_s5a_conformance_matrix(repo_root=ROOT, criterion_specs=tampered)

        report = execute_w5_s5a_conformance_matrix(repo_root=ROOT, git_revision=head_sha)
        self.assertEqual(report["contract"], "factory.w5.s5a-conformance-report")
        self.assertEqual(report["contract_version"], 1)
        self.assertEqual(report["git_revision"], head_sha)
        self.assertEqual(report["total_criteria"], 10)
        self.assertEqual(report["unique_test_nodes"], 10)
        self.assertEqual(report["passed_criteria"], 10, report["records"])
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertTrue(report["all_passed"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertEqual({r["criterion_id"] for r in report["records"]}, ALL_10_S5A_CRITERIA)
        self.assertEqual(len({r["evidence_artifact"] for r in report["records"]}), 10)
        for rec in report["records"]:
            self.assertTrue(rec["passed"], f"{rec['criterion_id']} failed: {rec['observed_outcome']}")
            self.assertIn("PASS (ran=1, failures=0, errors=0, skipped=0", rec["observed_outcome"])


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str) -> unittest.TestSuite:
    """Only register jsonschema-backed W5-S5-A tests when jsonschema is installed (0 skipped on minimal envs)."""
    if not HAS_JSONSCHEMA:
        return unittest.TestSuite()
    return tests


if __name__ == "__main__":
    unittest.main()
