"""Verification tests for all 6 PR #61 review findings (P0: A, B, C; P1: D, E, F)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from scientific_center import (
    ActionConsequencePredictor,
    CandidateAction,
    CausalSample,
    CausalVerifier,
    CognitiveControlLoop,
    ControlledSelfImprovementGate,
    DJEPACandidateScorer,
    DualGraphMemory,
    ExecutionOutcome,
    ModelPromotionManager,
    OutcomeEpisode,
    RetesterAssessment,
    UPKBSQLBridge,
    VerificationAttestation,
    WorldKnowledgeStore,
    build_evidence_provenance_receipt,
    generate_ed25519_keypair,
    validate_sha256_hex,
)
from scientific_center.ed25519_pure import public_key_from_seed, sign_bytes, verify_bytes
import scientific_center.ed25519_pure as ed25519_pure


# Exact core DDL constraints from PR #60 `UPKB/SQL/migrations/0001_initial_core.sql`
_PR60_CORE_DDL = """
PRAGMA foreign_keys = ON;
CREATE TABLE projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    lifecycle_status TEXT NOT NULL DEFAULT 'active'
        CHECK(lifecycle_status IN ('active','paused','archived','blocked')),
    confidence_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK(confidence_status IN ('VERIFIED','REPORTED','PLANNED','UNKNOWN')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
);
CREATE TABLE agents (
    agent_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT,
    agent_kind TEXT NOT NULL DEFAULT 'assistant'
        CHECK(agent_kind IN ('assistant','critic','verifier','planner','executor','human','service')),
    trust_level TEXT NOT NULL DEFAULT 'unverified'
        CHECK(trust_level IN ('unverified','reported','verified')),
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
);
CREATE TABLE research (
    research_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    lifecycle_status TEXT NOT NULL DEFAULT 'planned'
        CHECK(lifecycle_status IN ('planned','collecting','analyzing','challenged','verified','rejected','archived')),
    confidence_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK(confidence_status IN ('VERIFIED','REPORTED','PLANNED','UNKNOWN')),
    owner_agent_id TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    conclusions_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(conclusions_json))
);
CREATE TABLE sources (
    source_id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(project_id) ON DELETE RESTRICT,
    source_type TEXT NOT NULL
        CHECK(source_type IN ('repository','file','webpage','paper','dataset','conversation','runtime','other')),
    canonical_uri TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    publisher TEXT,
    observed_at TEXT NOT NULL,
    content_sha256 TEXT CHECK(content_sha256 IS NULL OR length(content_sha256) = 64),
    license_id TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(provenance_json))
);
CREATE TABLE claims (
    claim_id TEXT PRIMARY KEY,
    research_id TEXT NOT NULL REFERENCES research(research_id) ON DELETE RESTRICT,
    statement TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unverified'
        CHECK(status IN ('unverified','supported','challenged','refuted','inconclusive')),
    confidence REAL CHECK(confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    created_at TEXT NOT NULL
);
CREATE TABLE evidence (
    evidence_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id) ON DELETE RESTRICT,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    evidence_role TEXT NOT NULL DEFAULT 'supports'
        CHECK(evidence_role IN ('supports','contradicts','context')),
    excerpt TEXT NOT NULL DEFAULT '',
    locator TEXT NOT NULL DEFAULT '',
    verifier_agent_id TEXT REFERENCES agents(agent_id) ON DELETE SET NULL,
    verification_status TEXT NOT NULL DEFAULT 'UNVERIFIED'
        CHECK(verification_status IN ('VERIFIED','REPORTED','UNVERIFIED','REJECTED')),
    observed_at TEXT NOT NULL,
    artifact_sha256 TEXT CHECK(artifact_sha256 IS NULL OR length(artifact_sha256) = 64)
);
"""


class PR61P0P1FixesTests(unittest.TestCase):
    def test_p0_a_retester_gates_transition_learning_and_separates_goal_failure(self) -> None:
        store = WorldKnowledgeStore()
        dual = DualGraphMemory()
        scorer = DJEPACandidateScorer()
        predictor = ActionConsequencePredictor(state_dim=2, action_dim=2)
        loop = CognitiveControlLoop(store=store, dual_graph=dual, scorer=scorer, predictor=predictor)

        cand = CandidateAction("a1", "act_1", {"grounded": 0.8, "low_risk": 0.9, "reversibility": 1.0})

        # Case 1: Retester rejects transition authenticity (Worker spoofed state) -> NO updates at all
        res1 = loop.run_step(
            task_id="t_unverified",
            layer="technological",
            current_state=[0.0, 0.0],
            goal_state=[1.0, 0.0],
            candidates=[(cand, [1.0, 0.0])],
            worker_executor=lambda _: ExecutionOutcome([1.0, 0.0], True, "spoofed_log"),
            independent_retester=lambda _p, _o: RetesterAssessment(
                transition_verified=False,
                goal_succeeded=False,
                reason="state_telemetry_mismatch",
            ),
            learn_online=True,
        )
        self.assertFalse(res1.transition_verified)
        self.assertFalse(res1.predictor_updated)
        self.assertFalse(res1.scorer_updated)
        self.assertEqual(predictor.updates, 0)
        self.assertEqual(scorer.updates, 0)

        # Case 2: Legacy bool False callback also fails closed -> NO updates
        res2 = loop.run_step(
            task_id="t_bool_false",
            layer="technological",
            current_state=[0.0, 0.0],
            goal_state=[1.0, 0.0],
            candidates=[(cand, [1.0, 0.0])],
            worker_executor=lambda _: ExecutionOutcome([-1.0, 0.0], True, "bad_log"),
            independent_retester=lambda _p, _o: False,
            learn_online=True,
        )
        self.assertFalse(res2.predictor_updated)
        self.assertEqual(predictor.updates, 0)

        # Case 3: Transition independently verified, but goal failed -> predictor learns dynamics, scorer gets negative label
        res3 = loop.run_step(
            task_id="t_verified_failure",
            layer="technological",
            current_state=[0.0, 0.0],
            goal_state=[1.0, 0.0],
            candidates=[(cand, [1.0, 0.0])],
            worker_executor=lambda _: ExecutionOutcome([-0.5, 0.0], False, "verified_failure_telemetry"),
            independent_retester=lambda _p, _o: RetesterAssessment(
                transition_verified=True,
                goal_succeeded=False,
                reason="transition_confirmed_goal_missed",
            ),
            learn_online=True,
        )
        self.assertTrue(res3.transition_verified)
        self.assertFalse(res3.goal_succeeded)
        self.assertEqual(res3.retester_verdict, "REJECTED")
        self.assertTrue(res3.predictor_updated)
        self.assertTrue(res3.scorer_updated)
        self.assertEqual(predictor.updates, 1)
        self.assertEqual(scorer.updates, 1)
        store.close()
        dual.close()

    def test_p0_b_upkb_real_pr60_ddl_schema_no_auto_verified(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        mig_0006 = (repo_root / "UPKB" / "SQL" / "migrations" / "0006_world_intelligence_tables.sql").read_text(encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            upkb_db = Path(tmp) / "upkb_pr60_real.sqlite"
            world_db = Path(tmp) / "world.sqlite"

            # Apply full PR #60 core DDL + migration 0006 (NOT ensure_compatible_schema!)
            conn = sqlite3.connect(str(upkb_db))
            try:
                conn.executescript(_PR60_CORE_DDL)
                conn.executescript(mig_0006)
            finally:
                conn.close()

            # Generate distinct Ed25519 keypairs: legitimate verifier, provenance service, rogue attacker, self-author, untrusted agent
            legit_priv, legit_pub = generate_ed25519_keypair()
            prov_priv, prov_pub = generate_ed25519_keypair()
            rogue_priv, _rogue_pub = generate_ed25519_keypair()
            self_priv, self_pub = generate_ed25519_keypair()
            untrusted_priv, untrusted_pub = generate_ed25519_keypair()

            store = WorldKnowledgeStore(db_path=world_db)
            obs_receipt = build_evidence_provenance_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                subject="engine_core",
                predicate="latency_ms",
                executor_id="BENCH-EXECUTOR-1",
                critic_id="BENCH-CRITIC-1",
                author_id="BENCH-AUTHOR-1",
                evidence_payload="bench_stdout_1",
                issuer_agent_id="PROVENANCE-SVC-1",
                issuer_private_key_seed_hex=prov_priv,
            )
            a_obs = store.record(
                subject="engine_core",
                predicate="latency_ms",
                object_value="12.4",
                layer="technological",
                status="observed",
                raw_evidence=obs_receipt,
            )
            a_inf = store.record(
                subject="engine_core",
                predicate="bottleneck",
                object_value="io_wait",
                layer="technological",
                status="inferred",
                raw_evidence="analyst_hypothesis_1",
            )

            bridge = UPKBSQLBridge(
                upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys={"INDEPENDENT-VERIFIER-1": legit_pub},
                pinned_provenance_issuer_pubkeys={"PROVENANCE-SVC-1": prov_pub},
            )
            # 1. Export WITHOUT attestations -> observed is REPORTED, inferred is UNVERIFIED (never VERIFIED!)
            bridge.export_store_to_upkb(store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60")
            rows = {r["claim_id"]: r for r in bridge.read_project_claims("UNIVERSAL_AI_FACTORY")}
            self.assertEqual(rows[f"UNIVERSAL_AI_FACTORY:{a_obs.assertion_id}"]["verification_status"], "REPORTED")
            self.assertEqual(rows[f"UNIVERSAL_AI_FACTORY:{a_inf.assertion_id}"]["verification_status"], "UNVERIFIED")

            # 2. Unregistered verifier MUST fail closed (bridge must NOT auto-register agents!)
            att_unreg = VerificationAttestation.sign(
                assertion_id=a_obs.assertion_id,
                verifier_agent_id="UNREGISTERED-VERIFIER",
                verdict="VERIFIED",
                evidence_sha256=a_obs.evidence_sha256,
                private_key_seed_hex=rogue_priv,
            )
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_unreg,)
                )

            # 3. Pre-register agents with pinned Ed25519 public keys in metadata_json
            conn = sqlite3.connect(str(upkb_db))
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO agents(agent_id, display_name, provider, agent_kind, trust_level, metadata_json) "
                        "VALUES (?, 'Untrusted', 'factory', 'verifier', 'unverified', ?)",
                        ("UNTRUSTED-V", json.dumps({"ed25519_public_key_hex": untrusted_pub})),
                    )
                    conn.execute(
                        "INSERT INTO agents(agent_id, display_name, provider, agent_kind, trust_level, metadata_json) "
                        "VALUES (?, 'SelfAuthor', 'factory', 'verifier', 'verified', ?)",
                        ("SCIENTIFIC-CENTER", json.dumps({"ed25519_public_key_hex": self_pub})),
                    )
                    conn.execute(
                        "INSERT INTO agents(agent_id, display_name, provider, agent_kind, trust_level, metadata_json) "
                        "VALUES (?, 'IndVerifier', 'factory', 'verifier', 'verified', ?)",
                        ("INDEPENDENT-VERIFIER-1", json.dumps({"ed25519_public_key_hex": legit_pub})),
                    )
                    conn.execute(
                        "INSERT INTO agents(agent_id, display_name, provider, agent_kind, trust_level, metadata_json) "
                        "VALUES (?, 'ProvService', 'factory', 'service', 'verified', ?)",
                        ("PROVENANCE-SVC-1", json.dumps({"ed25519_public_key_hex": prov_pub})),
                    )
            finally:
                conn.close()

            # 3a. Untrusted verifier fails closed
            att_untrusted = VerificationAttestation.sign(
                assertion_id=a_obs.assertion_id,
                verifier_agent_id="UNTRUSTED-V",
                verdict="VERIFIED",
                evidence_sha256=a_obs.evidence_sha256,
                private_key_seed_hex=untrusted_priv,
            )
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_untrusted,)
                )

            # 3b. Self-verification (recording actor_id == verifier_agent_id) fails closed
            att_self = VerificationAttestation.sign(
                assertion_id=a_obs.assertion_id,
                verifier_agent_id="SCIENTIFIC-CENTER",
                verdict="VERIFIED",
                evidence_sha256=a_obs.evidence_sha256,
                private_key_seed_hex=self_priv,
            )
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_self,)
                )

            # 3c. Forged attestation: caller knows legit verifier_agent_id but signs with WRONG private key -> FAIL CLOSED
            att_forged_key = VerificationAttestation.sign(
                assertion_id=a_obs.assertion_id,
                verifier_agent_id="INDEPENDENT-VERIFIER-1",
                verdict="VERIFIED",
                evidence_sha256=a_obs.evidence_sha256,
                private_key_seed_hex=rogue_priv,
            )
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_forged_key,)
                )

            # 3d. Tampered verdict after valid Ed25519 signing -> FAIL CLOSED
            att_valid = VerificationAttestation.sign(
                assertion_id=a_obs.assertion_id,
                verifier_agent_id="INDEPENDENT-VERIFIER-1",
                verdict="VERIFIED",
                evidence_sha256=a_obs.evidence_sha256,
                private_key_seed_hex=legit_priv,
            )
            att_tampered_verdict = VerificationAttestation(
                assertion_id=att_valid.assertion_id,
                verifier_agent_id=att_valid.verifier_agent_id,
                verdict="REJECTED",
                evidence_sha256=att_valid.evidence_sha256,
                checked_at=att_valid.checked_at,
                signature_hex=att_valid.signature_hex,
            )
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_tampered_verdict,)
                )

            # 3e. Missing external trust anchor (key only in SQLite DB, no pinned_verifier_pubkeys) MUST FAIL CLOSED
            bridge_no_pin = UPKBSQLBridge(upkb_db, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            with self.assertRaises(PermissionError):
                bridge_no_pin.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_valid,)
                )

            # 3e-2. Key-swap attack in SQLite `agents` table blocked by external pinned_verifier_pubkeys
            bridge_pin_check = UPKBSQLBridge(
                upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys={"INDEPENDENT-VERIFIER-1": _rogue_pub},
            )
            with self.assertRaises(PermissionError):
                bridge_pin_check.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_valid,)
                )

            # 3f. Revoked verifier public key (revocation list) fails closed
            bridge_revoked = UPKBSQLBridge(
                upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                revoked_verifier_pubkeys=frozenset({legit_pub}),
            )
            with self.assertRaises(PermissionError):
                bridge_revoked.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_valid,)
                )

            # 3g. Revoked key flag in agents.metadata_json fails closed
            conn = sqlite3.connect(str(upkb_db))
            try:
                with conn:
                    conn.execute(
                        "UPDATE agents SET metadata_json = ? WHERE agent_id = 'INDEPENDENT-VERIFIER-1'",
                        (json.dumps({"ed25519_public_key_hex": legit_pub, "ed25519_key_revoked": True}),),
                    )
            finally:
                conn.close()
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(
                    store, project_id="UNIVERSAL_AI_FACTORY", research_id="RES-PR60", attestations=(att_valid,)
                )
            # Restore active key status for step 4
            conn = sqlite3.connect(str(upkb_db))
            try:
                with conn:
                    conn.execute(
                        "UPDATE agents SET metadata_json = ? WHERE agent_id = 'INDEPENDENT-VERIFIER-1'",
                        (json.dumps({"ed25519_public_key_hex": legit_pub}),),
                    )
            finally:
                conn.close()

            # 4. Authentic Ed25519-signed attestation from pre-registered independent verifier succeeds
            bridge.export_store_to_upkb(
                store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-PR60",
                attestations=(att_valid,),
                provenance_receipts_by_assertion={a_obs.assertion_id: obs_receipt},
            )
            rows2 = {r["claim_id"]: r for r in bridge.read_project_claims("UNIVERSAL_AI_FACTORY")}
            self.assertEqual(rows2[f"UNIVERSAL_AI_FACTORY:{a_obs.assertion_id}"]["verification_status"], "VERIFIED")
            self.assertEqual(rows2[f"UNIVERSAL_AI_FACTORY:{a_inf.assertion_id}"]["verification_status"], "UNVERIFIED")

            # Verify zero FK violations across entire PR #60 schema
            conn = sqlite3.connect(str(upkb_db))
            try:
                fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
                self.assertEqual(fk_errors, [])
            finally:
                conn.close()
            store.close()

    def test_p0_c_model_promotion_manager_atomic_switch_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "world.sqlite")
            gate = ControlledSelfImprovementGate(store)
            mgr = ModelPromotionManager(registry_dir=root / "registry", store=store, gate=gate)

            # Save initial champion weights
            champ = DJEPACandidateScorer(weights={"grounded": 0.5, "low_risk": 0.5}, bias=-0.2)
            champ_src = root / "champ_src.json"
            champ.save_weights(champ_src)
            champ_file_sha = mgr.install_initial_champion(champ_src)

            # Train a new candidate model
            cand = DJEPACandidateScorer()
            cand.train_on_outcomes(
                [
                    OutcomeEpisode(
                        winner=CandidateAction("w", "good", {"grounded": 0.9, "low_risk": 0.9}),
                        loser=CandidateAction("l", "bad", {"grounded": 0.1, "low_risk": 0.1}),
                        winner_passed=True,
                    )
                ],
                epochs=5,
            )
            cand_src = root / "cand_src.json"
            cand.save_weights(cand_src)
            cand_file_sha = mgr._file_sha256(cand_src)
            self.assertNotEqual(champ_file_sha, cand_file_sha)

            # 1. Post-switch verifier fails -> active file MUST be rolled back to exact champion SHA-256
            res_rb = mgr.execute_promotion(
                candidate_id="cand_post_fail",
                candidate_weights_path=cand_src,
                champion_domains={"physical": 0.9, "biological": 0.9, "social": 0.9, "technological": 0.8},
                candidate_domains={"physical": 0.95, "biological": 0.95, "social": 0.95, "technological": 0.95},
                champion_brier=0.15,
                candidate_brier=0.09,
                retester_approved=True,
                post_switch_verifier=lambda _active_path: False,
            )
            self.assertEqual(res_rb.final_status, "ROLLED_BACK")
            self.assertEqual(res_rb.reason, "post_switch_verification_failed")
            self.assertEqual(res_rb.active_weights_sha256, champ_file_sha)
            self.assertEqual(mgr._file_sha256(mgr.active_weights_path), champ_file_sha)

            # 2. Post-switch verifier succeeds -> active file atomically switches to candidate SHA-256
            res_ok = mgr.execute_promotion(
                candidate_id="cand_verified",
                candidate_weights_path=cand_src,
                champion_domains={"physical": 0.9, "biological": 0.9, "social": 0.9, "technological": 0.8},
                candidate_domains={"physical": 0.95, "biological": 0.95, "social": 0.95, "technological": 0.95},
                champion_brier=0.15,
                candidate_brier=0.09,
                retester_approved=True,
                post_switch_verifier=lambda active_path: DJEPACandidateScorer.load_weights(active_path).updates > 0,
            )
            self.assertEqual(res_ok.final_status, "PROMOTED")
            self.assertTrue(res_ok.post_switch_verified)
            self.assertEqual(res_ok.active_weights_sha256, cand_file_sha)
            self.assertEqual(mgr._file_sha256(mgr.active_weights_path), cand_file_sha)
            self.assertTrue(res_ok.champion_backup_path is not None and res_ok.champion_backup_path.exists())

            ok_int, _ = store.verify_integrity()
            self.assertTrue(ok_int)
            store.close()

    def test_p1_d_e_transition_baseline_label_and_causal_positivity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "trans.json"
            model = ActionConsequencePredictor(state_dim=2, action_dim=1)
            model.save(p_path)
            saved = json.loads(p_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["model_kind"], "jepa_style_transition_baseline")

        # CausalVerifier positivity violation: stratum Z=1 has ONLY X=1 (no X=0 control)
        verifier = CausalVerifier()
        no_overlap = (
            [CausalSample(x=1, y=1, z=1, is_intervention=False)] * 5
            + [CausalSample(x=0, y=0, z=0, is_intervention=False)] * 5
        )
        res = verifier.verify(cause="X", effect="Y", samples=no_overlap, require_intervention=False)
        self.assertFalse(res.positivity_satisfied)
        self.assertFalse(res.causal_claim_supported)
        self.assertEqual(res.reason, "positivity_violated_insufficient_treatment_control_overlap")
        self.assertEqual(res.evidence_scope, "causal_verification_prototype")
        self.assertGreaterEqual(len(res.unverified_assumptions), 2)

    def test_p1_f_strict_hex_digest_and_direct_sqlite_tamper_detection(self) -> None:
        # Non-hex 64-char digest must fail closed
        with self.assertRaises(ValueError):
            validate_sha256_hex("z" * 64)

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "tamper_test.sqlite"
            store = WorldKnowledgeStore(db_path=db)

            with self.assertRaises(ValueError):
                store.record(
                    subject="s1",
                    predicate="p1",
                    object_value="v1",
                    evidence_sha256="g" * 64,
                )

            a1 = store.record(
                subject="s1",
                predicate="p1",
                object_value="original_value",
                raw_evidence="raw_1",
            )
            ok1, _ = store.verify_integrity()
            self.assertTrue(ok1)
            store.close()

            # Direct SQLite UPDATE / DELETE on world_assertions must be blocked by triggers
            conn = sqlite3.connect(str(db))
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(
                        "UPDATE world_assertions SET object_value = 'TAMPERED' WHERE assertion_id = ?",
                        (a1.assertion_id,),
                    )
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("DELETE FROM world_assertions WHERE assertion_id = ?", (a1.assertion_id,))

                # Even if an attacker drops the trigger and edits the row directly, verify_integrity() MUST catch it!
                conn.execute("DROP TRIGGER world_assertions_only_retract_update")
                conn.execute(
                    "UPDATE world_assertions SET object_value = 'SILENTLY_TAMPERED' WHERE assertion_id = ?",
                    (a1.assertion_id,),
                )
                conn.commit()
            finally:
                conn.close()

            reopened = WorldKnowledgeStore(db_path=db)
            ok2, detail = reopened.verify_integrity()
            self.assertFalse(ok2)
            self.assertIn("tampered_assertion_row", detail)
            reopened.close()

    def test_p1_f_status_category_and_superseded_by_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "status_tamper.sqlite"
            store = WorldKnowledgeStore(db_path=db)
            a_inf = store.record(
                subject="claim_x",
                predicate="state",
                object_value="maybe_true",
                layer="technological",
                status="inferred",
                raw_evidence="hyp_1",
            )
            ok0, _ = store.verify_integrity()
            self.assertTrue(ok0)
            store.close()

            # Drop trigger and tamper ONLY with status + knowledge_category (inferred -> observed/fact)
            conn = sqlite3.connect(str(db))
            try:
                conn.execute("DROP TRIGGER world_assertions_only_retract_update")
                conn.execute(
                    "UPDATE world_assertions SET status = 'observed', knowledge_category = 'fact' "
                    "WHERE assertion_id = ?",
                    (a_inf.assertion_id,),
                )
                conn.commit()
            finally:
                conn.close()

            reopened = WorldKnowledgeStore(db_path=db)
            ok1, detail1 = reopened.verify_integrity()
            self.assertFalse(ok1)
            self.assertIn("tampered_assertion_status", detail1)
            reopened.close()

            # Drop recreated trigger, restore status, tamper ONLY with superseded_by
            conn = sqlite3.connect(str(db))
            try:
                conn.execute("DROP TRIGGER IF EXISTS world_assertions_only_retract_update")
                conn.execute(
                    "UPDATE world_assertions SET status = 'inferred', knowledge_category = 'hypothesis', "
                    "superseded_by = 'WA-999999' WHERE assertion_id = ?",
                    (a_inf.assertion_id,),
                )
                conn.commit()
            finally:
                conn.close()

            reopened2 = WorldKnowledgeStore(db_path=db)
            ok2, detail2 = reopened2.verify_integrity()
            self.assertFalse(ok2)
            self.assertIn("tampered_assertion_superseded_by", detail2)
            reopened2.close()

    def test_p0_c_promotion_manager_serializes_concurrent_promotions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "world_lock.sqlite")
            gate = ControlledSelfImprovementGate(store)
            mgr = ModelPromotionManager(registry_dir=root / "reg", store=store, gate=gate)

            champ = DJEPACandidateScorer(weights={"grounded": 0.4}, bias=-0.1)
            champ_src = root / "c0.json"
            champ.save_weights(champ_src)
            mgr.install_initial_champion(champ_src)

            # Simulate an active promotion lock held by another process -> second caller times out fail-closed
            with mgr._promotion_lock(timeout_s=1.0):
                with self.assertRaises(TimeoutError):
                    mgr.execute_promotion(
                        candidate_id="cand_blocked",
                        candidate_weights_path=champ_src,
                        champion_domains={"physical": 0.9},
                        candidate_domains={"physical": 0.95},
                        champion_brier=0.15,
                        candidate_brier=0.10,
                        retester_approved=True,
                        post_switch_verifier=lambda _p: True,
                        lock_timeout_s=0.05,
                    )
            # After lock release, lock file is cleaned up and promotion succeeds
            self.assertFalse(mgr.lock_path.exists())
            res = mgr.execute_promotion(
                candidate_id="cand_after_lock",
                candidate_weights_path=champ_src,
                champion_domains={"physical": 0.9},
                candidate_domains={"physical": 0.95},
                champion_brier=0.15,
                candidate_brier=0.10,
                retester_approved=True,
                post_switch_verifier=lambda _p: True,
            )
            self.assertEqual(res.final_status, "PROMOTED")
            self.assertFalse(mgr.lock_path.exists())

            # Crash during post-switch verification -> champion restored & lock cleanly released
            cand2 = DJEPACandidateScorer(weights={"grounded": 0.99}, bias=-0.2)
            cand2_src = root / "c2.json"
            cand2.save_weights(cand2_src)
            champ_sha_before = mgr._file_sha256(mgr.active_weights_path)

            def _crashing_verifier(_path: Path) -> bool:
                raise RuntimeError("simulated crash during post-switch check")

            res_crash = mgr.execute_promotion(
                candidate_id="cand_crash",
                candidate_weights_path=cand2_src,
                champion_domains={"physical": 0.9},
                candidate_domains={"physical": 0.95},
                champion_brier=0.15,
                candidate_brier=0.10,
                retester_approved=True,
                post_switch_verifier=_crashing_verifier,
            )
            self.assertEqual(res_crash.final_status, "ROLLED_BACK")
            self.assertEqual(res_crash.active_weights_sha256, champ_sha_before)
            self.assertEqual(mgr._file_sha256(mgr.active_weights_path), champ_sha_before)
            self.assertFalse(mgr.lock_path.exists())

            # Stale lock recovery (valid lock metadata left by dead/crashed process) + locked explicit rollback
            mgr.lock_path.write_text(
                json.dumps({"pid": 99999999, "owner_token": "stale_dead_owner_tok", "created_at_epoch": 1.0}),
                encoding="utf-8",
            )
            res_recovered = mgr.execute_promotion(
                candidate_id="cand_after_stale",
                candidate_weights_path=cand2_src,
                champion_domains={"physical": 0.9},
                candidate_domains={"physical": 0.95},
                champion_brier=0.15,
                candidate_brier=0.10,
                retester_approved=True,
                post_switch_verifier=lambda _p: True,
                stale_lock_ttl_s=1.0,
            )
            self.assertEqual(res_recovered.final_status, "PROMOTED")
            self.assertIsNotNone(res_recovered.champion_backup_path)
            rb_explicit = mgr.rollback_to_backup(res_recovered.champion_backup_path)
            self.assertEqual(rb_explicit.final_status, "ROLLED_BACK")
            self.assertEqual(rb_explicit.active_weights_sha256, champ_sha_before)
            self.assertTrue(store.verify_integrity()[0])
            store.close()

    def test_p0_c_promotion_manager_true_multiprocess_serialization(self) -> None:
        import time

        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "mp_world.sqlite"
            reg_dir = root / "mp_reg"
            p1_entered = root / "p1_entered.txt"
            p1_exiting = root / "p1_exiting.txt"
            p2_entered = root / "p2_entered.txt"

            store = WorldKnowledgeStore(db_path=db_path)
            gate = ControlledSelfImprovementGate(store)
            mgr = ModelPromotionManager(registry_dir=reg_dir, store=store, gate=gate)

            c0 = root / "c0.json"
            c1 = root / "c1.json"
            c2 = root / "c2.json"
            DJEPACandidateScorer(weights={"grounded": 0.3}, bias=0.0).save_weights(c0)
            DJEPACandidateScorer(weights={"grounded": 0.7}, bias=0.1).save_weights(c1)
            DJEPACandidateScorer(weights={"grounded": 0.9}, bias=0.2).save_weights(c2)
            mgr.install_initial_champion(c0)
            store.close()

            worker_code = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from scientific_center import WorldKnowledgeStore, ControlledSelfImprovementGate, ModelPromotionManager\n"
                "store = WorldKnowledgeStore(db_path=Path(sys.argv[2]))\n"
                "mgr = ModelPromotionManager(registry_dir=Path(sys.argv[3]), store=store, gate=ControlledSelfImprovementGate(store))\n"
                "entered_file = Path(sys.argv[6])\n"
                "exiting_file = Path(sys.argv[7]) if sys.argv[7] else None\n"
                "hold_s = float(sys.argv[8])\n"
                "def _synchronized_verifier(_p):\n"
                "    entered_file.write_text(f'{time.time():.6f}', encoding='utf-8')\n"
                "    if hold_s > 0:\n"
                "        time.sleep(hold_s)\n"
                "    if exiting_file is not None:\n"
                "        exiting_file.write_text(f'{time.time():.6f}', encoding='utf-8')\n"
                "    return True\n"
                "res = mgr.execute_promotion(\n"
                "    candidate_id=sys.argv[4],\n"
                "    candidate_weights_path=Path(sys.argv[5]),\n"
                "    champion_domains={'physical': 0.9},\n"
                "    candidate_domains={'physical': 0.95},\n"
                "    champion_brier=0.15,\n"
                "    candidate_brier=0.10,\n"
                "    retester_approved=True,\n"
                "    post_switch_verifier=_synchronized_verifier,\n"
                "    lock_timeout_s=15.0,\n"
                "    stale_lock_ttl_s=0.05,\n"
                ")\n"
                "assert res.final_status == 'PROMOTED'\n"
                "store.close()\n"
            )
            # Launch Process 1 (holds critical section for 0.35s — longer than stale_lock_ttl_s=0.05!)
            p1 = subprocess.Popen(
                [
                    sys.executable, "-c", worker_code,
                    str(repo_root), str(db_path), str(reg_dir), "mp_c1", str(c1),
                    str(p1_entered), str(p1_exiting), "0.35",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            # Deterministic barrier: wait until Process 1 is strictly INSIDE critical section before starting Process 2
            deadline = time.monotonic() + 10.0
            while not p1_entered.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(p1_entered.exists(), "Process 1 did not enter critical section")

            # Launch Process 2 while Process 1 holds the lock -> must WAIT and NEVER steal live PID lock
            p2 = subprocess.Popen(
                [
                    sys.executable, "-c", worker_code,
                    str(repo_root), str(db_path), str(reg_dir), "mp_c2", str(c2),
                    str(p2_entered), "", "0.0",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            out1, err1 = p1.communicate(timeout=20)
            out2, err2 = p2.communicate(timeout=20)
            self.assertEqual(p1.returncode, 0, f"p1 failed: {out1} {err1}")
            self.assertEqual(p2.returncode, 0, f"p2 failed: {out2} {err2}")

            # Prove strict mutual exclusion: Process 2 entered critical section AFTER Process 1 exited
            t1_exit = float(p1_exiting.read_text(encoding="utf-8"))
            t2_enter = float(p2_entered.read_text(encoding="utf-8"))
            self.assertGreaterEqual(t2_enter, t1_exit)

            self.assertFalse((reg_dir / ".promotion.lock").exists())
            verify_store = WorldKnowledgeStore(db_path=db_path)
            self.assertTrue(verify_store.verify_integrity()[0])
            events = verify_store.read_events()
            # Live lock was NEVER stolen even though hold_s (0.35s) > stale_lock_ttl_s (0.05s)
            self.assertEqual([e for e in events if e.event_type == "stale_promotion_lock_recovered"], [])
            self.assertEqual(len([e for e in events if e.event_type == "model_switch_verified"]), 2)
            verify_store.close()

    def test_p0_c_concurrent_two_process_stale_lock_recovery(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "dual_rec_world.sqlite"
            reg_dir = root / "dual_rec_reg"
            store = WorldKnowledgeStore(db_path=db_path)
            mgr = ModelPromotionManager(registry_dir=reg_dir, store=store, gate=ControlledSelfImprovementGate(store))

            c0 = root / "c0.json"
            c1 = root / "c1.json"
            DJEPACandidateScorer(weights={"grounded": 0.3}, bias=0.0).save_weights(c0)
            DJEPACandidateScorer(weights={"grounded": 0.8}, bias=0.1).save_weights(c1)
            champ_sha = mgr.install_initial_champion(c0)
            backup_path, _ = mgr._backup_current_champion()
            # Simulate hard-crashed dead PID leaving both lock and mid-switch intent
            mgr._atomic_copy(c1, mgr.active_weights_path)
            mgr.lock_path.write_text(
                json.dumps({"pid": 99999999, "owner_token": "dead_tok", "created_at_epoch": 1.0}),
                encoding="utf-8",
            )
            mgr._write_intent_atomic(
                {
                    "pid": 99999999,
                    "owner_token": "dead_tok",
                    "candidate_id": "dead_cand",
                    "champion_backup": str(backup_path),
                    "champion_sha256": champ_sha,
                    "state": "SWITCHING",
                }
            )
            store.close()

            rec_code = (
                "import sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from scientific_center import WorldKnowledgeStore, ControlledSelfImprovementGate, ModelPromotionManager\n"
                "store = WorldKnowledgeStore(db_path=Path(sys.argv[2]))\n"
                "mgr = ModelPromotionManager(registry_dir=Path(sys.argv[3]), store=store, gate=ControlledSelfImprovementGate(store))\n"
                "mgr.recover_if_needed(lock_timeout_s=10.0)\n"
                "store.close()\n"
            )
            p1 = subprocess.Popen([sys.executable, "-c", rec_code, str(repo_root), str(db_path), str(reg_dir)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            p2 = subprocess.Popen([sys.executable, "-c", rec_code, str(repo_root), str(db_path), str(reg_dir)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            o1, e1 = p1.communicate(timeout=15)
            o2, e2 = p2.communicate(timeout=15)
            self.assertEqual(p1.returncode, 0, f"p1 failed: {o1} {e1}")
            self.assertEqual(p2.returncode, 0, f"p2 failed: {o2} {e2}")

            vs = WorldKnowledgeStore(db_path=db_path)
            vm = ModelPromotionManager(registry_dir=reg_dir, store=vs, gate=ControlledSelfImprovementGate(vs))
            self.assertEqual(vm._file_sha256(vm.active_weights_path), champ_sha)
            evs = vs.read_events()
            # Exactly one process recovered the dead lock and rolled back the interrupted switch
            self.assertEqual(len([e for e in evs if e.event_type == "stale_promotion_lock_recovered"]), 1)
            self.assertEqual(len([e for e in evs if e.event_type == "crashed_promotion_auto_rolled_back"]), 1)
            self.assertTrue(vs.verify_integrity()[0])
            vs.close()

    def test_p0_c_promotion_manager_real_sigkill_mid_switch_recovery(self) -> None:
        import time

        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "sigkill_world.sqlite"
            reg_dir = root / "sigkill_reg"
            marker = root / "switched.flag"
            store = WorldKnowledgeStore(db_path=db_path)
            mgr = ModelPromotionManager(registry_dir=reg_dir, store=store, gate=ControlledSelfImprovementGate(store))

            c0 = root / "champ.json"
            c1 = root / "cand.json"
            DJEPACandidateScorer(weights={"grounded": 0.3}, bias=0.0).save_weights(c0)
            DJEPACandidateScorer(weights={"grounded": 0.95}, bias=0.4).save_weights(c1)
            champ_sha = mgr.install_initial_champion(c0)
            cand_sha = mgr._file_sha256(c1)
            self.assertNotEqual(champ_sha, cand_sha)
            store.close()

            # Child OS process switches active_weights.json, signals marker, and hangs until hard-killed (proc.kill)
            killer_child = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from scientific_center import WorldKnowledgeStore, ControlledSelfImprovementGate, ModelPromotionManager\n"
                "store = WorldKnowledgeStore(db_path=Path(sys.argv[2]))\n"
                "mgr = ModelPromotionManager(registry_dir=Path(sys.argv[3]), store=store, gate=ControlledSelfImprovementGate(store))\n"
                "def _hang_after_switch(_active_path):\n"
                "    Path(sys.argv[5]).write_text('switched', encoding='utf-8')\n"
                "    time.sleep(60)\n"
                "    return True\n"
                "mgr.execute_promotion(\n"
                "    candidate_id='cand_killed_mid_switch',\n"
                "    candidate_weights_path=Path(sys.argv[4]),\n"
                "    champion_domains={'physical': 0.9},\n"
                "    candidate_domains={'physical': 0.95},\n"
                "    champion_brier=0.15,\n"
                "    candidate_brier=0.10,\n"
                "    retester_approved=True,\n"
                "    post_switch_verifier=_hang_after_switch,\n"
                ")\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", killer_child, str(repo_root), str(db_path), str(reg_dir), str(c1), str(marker)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 10.0
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(marker.exists(), "child did not reach post-switch point in time")

            # Hard-kill child process (SIGKILL / TerminateProcess): finally NEVER runs!
            proc.kill()
            proc.wait(timeout=10)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

            # Confirm dirty crash state: lock + WAL intent remain and active_weights holds unverified candidate
            self.assertTrue((reg_dir / ".promotion.lock").exists())
            self.assertTrue((reg_dir / ".promotion_intent.json").exists())
            self.assertEqual(mgr._file_sha256(reg_dir / "active" / "active_weights.json"), cand_sha)

            # Recovery detects dead PID, removes stale lock, rolls back active_weights to exact champion SHA-256
            rec_store = WorldKnowledgeStore(db_path=db_path)
            rec_mgr = ModelPromotionManager(
                registry_dir=reg_dir, store=rec_store, gate=ControlledSelfImprovementGate(rec_store)
            )
            rec_info = rec_mgr.recover_if_needed()
            self.assertIsNotNone(rec_info)
            self.assertTrue(rec_info["recovered"])
            self.assertEqual(rec_info["restored_champion_sha256"], champ_sha)
            self.assertEqual(rec_mgr._file_sha256(rec_mgr.active_weights_path), champ_sha)
            self.assertFalse(rec_mgr.lock_path.exists())
            self.assertFalse(rec_mgr.intent_path.exists())

            ev_types = [e.event_type for e in rec_store.read_events()]
            self.assertIn("stale_promotion_lock_recovered", ev_types)
            self.assertIn("crashed_promotion_auto_rolled_back", ev_types)
            self.assertTrue(rec_store.verify_integrity()[0])
            rec_store.close()

    def test_p0_c_atomic_promotion_lock_never_publishes_partial_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "atomic_lock.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=root / "atomic_lock_registry",
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            payload = json.dumps(
                {
                    "pid": os.getpid(),
                    "process_start_token": mgr._process_start_token(os.getpid()),
                    "owner_token": "atomic-owner",
                }
            ).encode("utf-8")
            mgr._publish_promotion_lock_atomically(payload)
            self.assertEqual(json.loads(mgr.lock_path.read_text(encoding="utf-8"))["owner_token"], "atomic-owner")
            self.assertEqual(
                list(mgr.registry_dir.glob(".promotion.lock.*.tmp")),
                [],
                "temporary lock staging files should be cleaned after publication",
            )
            # Existing locks must never be replaced by a competing publisher.
            with self.assertRaises(FileExistsError):
                mgr._publish_promotion_lock_atomically(b'{"owner_token":"intruder"}')
            self.assertEqual(json.loads(mgr.lock_path.read_text(encoding="utf-8"))["owner_token"], "atomic-owner")
            mgr.lock_path.unlink()
            store.close()

    def test_p0_c_sigkill_during_lock_staging_leaves_no_partial_final_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = root / "staging_registry"
            marker = root / "staging_ready.flag"
            script = r"""
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch
from scientific_center import ControlledSelfImprovementGate, ModelPromotionManager, WorldKnowledgeStore

root = Path(sys.argv[1])
store = WorldKnowledgeStore(db_path=root / "staging_world.sqlite")
mgr = ModelPromotionManager(
    registry_dir=root / "staging_registry",
    store=store,
    gate=ControlledSelfImprovementGate(store),
)
def pause_before_publish(src, dst):
    (root / "staging_ready.flag").write_text("staged", encoding="utf-8")
    while True:
        time.sleep(1)
with patch("os.link", side_effect=pause_before_publish):
    mgr._publish_promotion_lock_atomically(b'{"pid":123,"owner_token":"never-published"}')
"""
            child = subprocess.Popen([sys.executable, "-c", script, str(root)])
            try:
                deadline = time.monotonic() + 10.0
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(marker.exists(), "child did not reach the pre-publication crash point")
            finally:
                child.kill()
                child.wait(timeout=10.0)

            final_lock = registry / ".promotion.lock"
            self.assertFalse(final_lock.exists(), "SIGKILL before atomic link must not expose a partial lock")
            self.assertTrue(list(registry.glob(".promotion.lock.*.tmp")), "staged temp file should be harmlessly orphaned")

            store = WorldKnowledgeStore(db_path=root / "staging_world.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=registry,
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            with mgr._promotion_lock(timeout_s=2.0):
                self.assertTrue(final_lock.exists())
                payload = json.loads(final_lock.read_text(encoding="utf-8"))
                self.assertTrue(payload.get("owner_token"))
                self.assertEqual(payload.get("pid"), os.getpid())
            self.assertFalse(final_lock.exists())
            store.close()

    def test_p0_c_invalid_owner_identity_metadata_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "invalid_owner.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=root / "invalid_owner_registry",
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            invalid_records = (
                {"owner_token": "missing-pid"},
                {"pid": 0, "owner_token": "zero-pid"},
                {"pid": -1, "owner_token": "negative-pid"},
                {"pid": str(os.getpid()), "owner_token": "string-pid"},
                {"pid": True, "owner_token": "boolean-pid"},
                {"pid": os.getpid(), "owner_token": ""},
                {"pid": os.getpid()},
                {
                    "pid": os.getpid(),
                    "owner_token": "corrupt-process-token",
                    "process_start_token": "not-a-valid-os-token",
                },
            )
            for record in invalid_records:
                with self.subTest(record=record):
                    mgr.lock_path.write_text(json.dumps(record), encoding="utf-8")
                    self.assertFalse(mgr._try_recover_stale_lock(0.0))
                    self.assertTrue(mgr.lock_path.exists())
            self.assertTrue(store.verify_integrity()[0])
            store.close()

    def test_p0_c_malformed_promotion_lock_fails_closed_even_after_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "malformed_lock.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=root / "malformed_lock_registry",
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            mgr.lock_path.write_text('{"pid":', encoding="utf-8")
            stat = mgr.lock_path.stat()

            # A malformed owner record cannot prove process death. Preserve it both
            # while fresh and long after TTL: TTL must never evict a possible live owner.
            with patch("scientific_center.cognitive_system.time.time", return_value=stat.st_mtime + 1):
                self.assertFalse(mgr._try_recover_stale_lock(60.0))
            with patch("scientific_center.cognitive_system.time.time", return_value=stat.st_mtime + 86400):
                self.assertFalse(mgr._try_recover_stale_lock(60.0))
            self.assertTrue(mgr.lock_path.exists())
            self.assertEqual(mgr.lock_path.read_text(encoding="utf-8"), '{"pid":')
            event_types = [event.event_type for event in store.read_events()]
            self.assertNotIn("malformed_promotion_lock_recovered", event_types)
            self.assertTrue(store.verify_integrity()[0])
            store.close()

    def test_p0_c_promotion_cleanup_does_not_unlink_malformed_unowned_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "cleanup_malformed.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=root / "cleanup_malformed_registry",
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            with mgr._promotion_lock(timeout_s=2.0):
                # Simulate corruption/replacement after acquisition. Cleanup must not
                # treat an unreadable owner token as proof that this process owns it.
                mgr.lock_path.write_text('{"pid":', encoding="utf-8")
            self.assertTrue(mgr.lock_path.exists())
            self.assertEqual(mgr.lock_path.read_text(encoding="utf-8"), '{"pid":')
            self.assertFalse(mgr._try_recover_stale_lock(0.0))
            self.assertTrue(mgr.lock_path.exists())
            self.assertTrue(store.verify_integrity()[0])
            store.close()

    def test_p0_c_stale_recovery_rejects_lock_inode_replacement_between_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "inode_race.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=root / "inode_race_registry",
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            dead_record = {"pid": 99999999, "owner_token": "dead-owner"}
            replacement_record = {"pid": 99999998, "owner_token": "replacement-owner"}
            mgr.lock_path.write_text(json.dumps(dead_record), encoding="utf-8")
            original_read_text = Path.read_text
            matching_reads = 0
            replaced = False

            def replace_during_read(path_obj: Path, *args, **kwargs):
                nonlocal matching_reads, replaced
                if path_obj == mgr.lock_path:
                    matching_reads += 1
                    # First read parses the owner. Replace only on the second read,
                    # after the recovery code has captured the original inode.
                    if matching_reads == 2:
                        replaced = True
                        replacement = mgr.lock_path.with_suffix(".replacement")
                        replacement.write_text(json.dumps(replacement_record), encoding="utf-8")
                        os.replace(replacement, mgr.lock_path)
                return original_read_text(path_obj, *args, **kwargs)

            with patch.object(Path, "read_text", replace_during_read), patch.object(
                mgr, "_is_process_owner_alive", return_value=False
            ):
                self.assertFalse(mgr._try_recover_stale_lock(0.0))

            self.assertTrue(replaced)
            self.assertEqual(json.loads(mgr.lock_path.read_text(encoding="utf-8")), replacement_record)
            self.assertTrue(store.verify_integrity()[0])
            store.close()

    def test_p0_c_posix_process_query_failures_are_fail_closed(self) -> None:
        # ESRCH proves the PID is absent; EPERM/EACCES and unknown errors do not.
        self.assertFalse(ModelPromotionManager._posix_kill_zero_failure_means_alive(3))
        for error_number in (1, 5, 13, 22, 0, 9876):
            with self.subTest(error_number=error_number):
                self.assertTrue(ModelPromotionManager._posix_kill_zero_failure_means_alive(error_number))

    def test_p0_c_windows_process_query_failures_are_fail_closed(self) -> None:
        # OpenProcess ERROR_INVALID_PARAMETER (87) is the only failure that proves
        # the PID is absent. ACCESS_DENIED and resource/unknown errors are inconclusive.
        self.assertFalse(ModelPromotionManager._windows_open_process_failure_means_alive(87))
        for error_code in (5, 6, 8, 14, 87_001):
            with self.subTest(error_code=error_code):
                self.assertTrue(ModelPromotionManager._windows_open_process_failure_means_alive(error_code))

        self.assertTrue(ModelPromotionManager._windows_exit_query_means_alive(False, 0))
        self.assertTrue(ModelPromotionManager._windows_exit_query_means_alive(True, 259))
        self.assertFalse(ModelPromotionManager._windows_exit_query_means_alive(True, 0))

    def test_p0_c_pid_reuse_is_detected_but_matching_process_identity_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorldKnowledgeStore(db_path=root / "pid_reuse.sqlite")
            mgr = ModelPromotionManager(
                registry_dir=root / "pid_reuse_registry",
                store=store,
                gate=ControlledSelfImprovementGate(store),
            )
            live_pid = os.getpid()
            token_prefix = "win-filetime:" if os.name == "nt" else "proc-starttime:"

            # A PID can still be live while belonging to a different process generation.
            mgr.lock_path.write_text(
                json.dumps(
                    {
                        "pid": live_pid,
                        "process_start_token": f"{token_prefix}111",
                        "owner_token": "stale-owner",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(ModelPromotionManager, "_is_pid_alive", return_value=True), patch.object(
                ModelPromotionManager,
                "_process_start_token",
                return_value=f"{token_prefix}222",
            ):
                self.assertTrue(mgr._try_recover_stale_lock(300.0))
            self.assertFalse(mgr.lock_path.exists())

            # A matching PID + process-start identity must remain protected.
            mgr.lock_path.write_text(
                json.dumps(
                    {
                        "pid": live_pid,
                        "process_start_token": f"{token_prefix}111",
                        "owner_token": "current-owner",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(ModelPromotionManager, "_is_pid_alive", return_value=True), patch.object(
                ModelPromotionManager,
                "_process_start_token",
                return_value=f"{token_prefix}111",
            ):
                self.assertFalse(mgr._try_recover_stale_lock(300.0))
            self.assertTrue(mgr.lock_path.exists())

            # Legacy locks without process identity remain fail-closed.
            legacy = root / "legacy-lock.json"
            legacy.write_text(
                json.dumps({"pid": live_pid, "owner_token": "legacy-owner"}),
                encoding="utf-8",
            )
            with patch.object(ModelPromotionManager, "_is_pid_alive", return_value=True):
                self.assertTrue(ModelPromotionManager._is_process_owner_alive(live_pid, None))
            self.assertTrue(mgr.store.verify_integrity()[0])
            store.close()

    def test_p0_c_recovery_guard_releases_after_sigkill_and_allows_recovery(self) -> None:
        import time

        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "recovery_guard_world.sqlite"
            reg_dir = root / "recovery_guard_reg"
            marker = root / "recovery_guard_held.flag"

            store = WorldKnowledgeStore(db_path=db_path)
            mgr = ModelPromotionManager(
                registry_dir=reg_dir, store=store, gate=ControlledSelfImprovementGate(store)
            )
            champ = root / "champion.json"
            candidate = root / "candidate.json"
            DJEPACandidateScorer(weights={"grounded": 0.25}, bias=-0.1).save_weights(champ)
            DJEPACandidateScorer(weights={"grounded": 0.95}, bias=0.4).save_weights(candidate)
            champion_sha = mgr.install_initial_champion(champ)
            backup_path, _ = mgr._backup_current_champion()
            self.assertIsNotNone(backup_path)

            # Reproduce a hard-killed promotion: candidate is active, intent and dead owner lock remain.
            mgr._atomic_copy(candidate, mgr.active_weights_path)
            mgr.lock_path.write_text(
                json.dumps({"pid": 99999999, "owner_token": "dead_promotion_owner"}),
                encoding="utf-8",
            )
            mgr._write_intent_atomic(
                {
                    "pid": 99999999,
                    "owner_token": "dead_promotion_owner",
                    "candidate_id": "candidate_interrupted",
                    "champion_backup": str(backup_path),
                    "champion_sha256": champion_sha,
                    "state": "SWITCHING",
                }
            )
            store.close()

            # A separate process acquires the recovery guard and is then forcibly killed.
            guard_child = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from scientific_center import WorldKnowledgeStore, ControlledSelfImprovementGate, ModelPromotionManager\n"
                "store = WorldKnowledgeStore(db_path=Path(sys.argv[2]))\n"
                "mgr = ModelPromotionManager(registry_dir=Path(sys.argv[3]), store=store, gate=ControlledSelfImprovementGate(store))\n"
                "fd = mgr._acquire_recovery_guard()\n"
                "assert fd is not None, 'child could not acquire recovery guard'\n"
                "Path(sys.argv[4]).write_text('held', encoding='utf-8')\n"
                "time.sleep(60)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", guard_child, str(repo_root), str(db_path), str(reg_dir), str(marker)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 10.0
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(marker.exists(), "child did not acquire the recovery guard")
            proc.kill()
            out, err = proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode, 0, f"child unexpectedly exited normally: {out} {err}")

            # The persistent guard file remains, but its OS advisory lock is released by process death.
            self.assertTrue((reg_dir / ".promotion.recovery.lock").exists())
            rec_store = WorldKnowledgeStore(db_path=db_path)
            rec_mgr = ModelPromotionManager(
                registry_dir=reg_dir, store=rec_store, gate=ControlledSelfImprovementGate(rec_store)
            )
            rec_info = rec_mgr.recover_if_needed(lock_timeout_s=3.0)
            self.assertIsNotNone(rec_info)
            self.assertTrue(rec_info["recovered"])
            self.assertEqual(rec_info["restored_champion_sha256"], champion_sha)
            self.assertEqual(rec_mgr._file_sha256(rec_mgr.active_weights_path), champion_sha)
            self.assertFalse(rec_mgr.lock_path.exists())
            self.assertFalse(rec_mgr.intent_path.exists())

            event_types = [event.event_type for event in rec_store.read_events()]
            self.assertEqual(event_types.count("stale_promotion_lock_recovered"), 1)
            self.assertEqual(event_types.count("crashed_promotion_auto_rolled_back"), 1)
            self.assertTrue(rec_store.verify_integrity()[0])
            rec_store.close()

    def test_p0_b_standalone_world_stores_fail_closed_on_upkb_sql_core_database(self) -> None:
        cases = (
            (WorldKnowledgeStore, {"world_assertions", "world_events"}),
            (DualGraphMemory, {"asset_nodes", "exploration_edges"}),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, (store_type, legacy_tables) in enumerate(cases):
                with self.subTest(store=store_type.__name__):
                    db_path = root / f"upkb-core-{index}.sqlite"
                    connection = sqlite3.connect(db_path)
                    try:
                        connection.executescript(
                            """
                            CREATE TABLE projects(project_id TEXT PRIMARY KEY);
                            CREATE TABLE schema_migrations(
                                version TEXT PRIMARY KEY,
                                applied_at TEXT NOT NULL,
                                checksum_sha256 TEXT NOT NULL
                            );
                            """
                        )
                    finally:
                        connection.close()

                    with self.assertRaisesRegex(
                        RuntimeError,
                        "cannot share an UPKB SQL Core database",
                    ):
                        store_type(db_path=db_path)

                    connection = sqlite3.connect(db_path)
                    try:
                        existing = {
                            str(row[0])
                            for row in connection.execute(
                                "SELECT name FROM sqlite_master WHERE type='table'"
                            )
                        }
                        self.assertTrue(legacy_tables.isdisjoint(existing))
                    finally:
                        connection.close()

    def test_p0_b_real_pr60_migration_runner_plus_pr61_0006_integration(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        pr60_root_value = os.environ.get("UPKB_SQL_CORE_ROOT")
        if pr60_root_value:
            pr60_root = Path(pr60_root_value).resolve()
        elif (repo_root / "UPKB" / "SQL" / "migrate.py").is_file():
            pr60_root = repo_root
        else:
            self.skipTest("set UPKB_SQL_CORE_ROOT to a checkout of the PR #60 SQL Core branch")
        migrate_path = pr60_root / "UPKB" / "SQL" / "migrate.py"
        source_migrations = pr60_root / "UPKB" / "SQL" / "migrations"
        self.assertTrue(migrate_path.is_file())
        self.assertTrue(source_migrations.is_dir())

        # Load the actual PR #60 migration runner without shadowing PR #61 modules.
        spec = importlib.util.spec_from_file_location("pr60_upkb_migrate", migrate_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        migration_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration_module)
        migrate = migration_module.migrate

        pr61_migration = repo_root / "UPKB" / "SQL" / "migrations" / "0006_world_intelligence_tables.sql"
        self.assertTrue(pr61_migration.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "joint_pr60_pr61.sqlite"
            migrations_dir = root / "migrations"
            migrations_dir.mkdir()

            expected_core = [
                "0001_initial_core.sql",
                "0002_legacy_record_archive.sql",
                "0003_project_repository_links.sql",
                "0004_legacy_records_append_only.sql",
                "0005_access_audit_log.sql",
            ]
            pr60_files = [
                p for p in sorted(source_migrations.glob("*.sql"))
                if p.name != pr61_migration.name
            ]
            self.assertEqual([p.name for p in pr60_files], expected_core)
            for source in pr60_files:
                (migrations_dir / source.name).write_bytes(source.read_bytes())
            (migrations_dir / pr61_migration.name).write_bytes(pr61_migration.read_bytes())

            expected_versions = [
                "0001_initial_core",
                "0002_legacy_record_archive",
                "0003_project_repository_links",
                "0004_legacy_records_append_only",
                "0005_access_audit_log",
                "0006_world_intelligence_tables",
            ]
            self.assertEqual(migrate(db_path, migrations_dir), expected_versions)
            self.assertEqual(migrate(db_path, migrations_dir), [])

            store = WorldKnowledgeStore(db_path=root / "world.sqlite")
            observed = store.record(
                subject="joint_integration",
                predicate="observed_state",
                object_value="stable",
                layer="technological",
                status="observed",
                raw_evidence="joint_pr60_pr61_integration_evidence",
            )
            inferred = store.record(
                subject="joint_integration",
                predicate="possible_cause",
                object_value="io_wait",
                layer="technological",
                status="inferred",
                raw_evidence="joint_pr60_pr61_integration_hypothesis",
            )
            bridge = UPKBSQLBridge(
                db_path,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            )
            counts = bridge.export_store_to_upkb(
                store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-JOINT-PR60-PR61",
            )
            self.assertEqual(counts, {"claims": 2, "evidence": 2})
            rows = {row["claim_id"]: row for row in bridge.read_project_claims("UNIVERSAL_AI_FACTORY")}
            self.assertEqual(
                rows[f"UNIVERSAL_AI_FACTORY:{observed.assertion_id}"]["verification_status"],
                "REPORTED",
            )
            self.assertEqual(
                rows[f"UNIVERSAL_AI_FACTORY:{inferred.assertion_id}"]["verification_status"],
                "UNVERIFIED",
            )

            conn = sqlite3.connect(db_path)
            try:
                applied = conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
                self.assertEqual([row[0] for row in applied], expected_versions)
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                conn.close()
            store.close()

    def test_p0_b_ed25519_all_backends_reject_small_order_points(self) -> None:
        original_private = ed25519_pure._CryptoEd25519PrivateKey
        original_public = ed25519_pure._CryptoEd25519PublicKey
        original_serialization = ed25519_pure._crypto_serialization
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        expected_pub = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
        expected_sig = (
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        identity = bytes([1]) + bytes(31)
        pub = bytes.fromhex(expected_pub)
        message = b"small-order-R-regression"
        h = ed25519_pure._sha512(seed)
        secret_scalar = ed25519_pure._clamp_scalar(h[:32])
        challenge = int.from_bytes(ed25519_pure._sha512(identity + pub + message), "little") % ed25519_pure._L
        forged_s = (challenge * secret_scalar) % ed25519_pure._L
        forged_small_r = identity + forged_s.to_bytes(32, "little")
        forged_identity_key = identity + bytes(32)

        try:
            # Exercise the native backend when present, then force the pure-Python fallback.
            for private_backend, public_backend, serialization_backend in (
                (original_private, original_public, original_serialization),
                (None, None, None),
            ):
                if public_backend is None and private_backend is None:
                    pass
                elif public_backend is None:
                    continue
                ed25519_pure._CryptoEd25519PrivateKey = private_backend
                ed25519_pure._CryptoEd25519PublicKey = public_backend
                ed25519_pure._crypto_serialization = serialization_backend

                actual_pub = ed25519_pure.public_key_from_seed(seed)
                self.assertEqual(actual_pub.hex(), expected_pub)
                actual_sig = ed25519_pure.sign_bytes(seed, b"")
                self.assertEqual(actual_sig.hex(), expected_sig)
                self.assertTrue(ed25519_pure.verify_bytes(actual_pub, b"", actual_sig))

                self.assertFalse(ed25519_pure.verify_bytes(identity, b"forged", forged_identity_key))
                self.assertFalse(ed25519_pure.verify_bytes(pub, message, forged_small_r))
        finally:
            ed25519_pure._CryptoEd25519PrivateKey = original_private
            ed25519_pure._CryptoEd25519PublicKey = original_public
            ed25519_pure._crypto_serialization = original_serialization

    def test_p0_b_ed25519_rfc8032_official_test_vector(self) -> None:
        # RFC 8032 Section 7.1 TEST 1 (empty message)
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        expected_pub = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
        expected_sig = (
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        pub = public_key_from_seed(seed)
        self.assertEqual(pub.hex(), expected_pub)
        sig = sign_bytes(seed, b"")
        self.assertEqual(sig.hex(), expected_sig)
        self.assertTrue(verify_bytes(pub, b"", sig))
        self.assertFalse(verify_bytes(pub, b"tampered", sig))


    def test_p0_b_upkb_bridge_rejects_cross_project_research_id_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "upkb.sqlite"
            world_path = Path(tmp) / "world.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                now = "2026-12-21T00:00:00Z"
                for project_id in ("PROJECT-A", "PROJECT-B"):
                    conn.execute(
                        "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        (project_id, project_id, now, now),
                    )
                conn.execute(
                    "INSERT INTO research(research_id, project_id, title, question, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("RES-COLLISION", "PROJECT-A", "Existing research", "Existing question", now, now),
                )
                conn.commit()
            finally:
                conn.close()

            store = WorldKnowledgeStore(db_path=world_path)
            assertion = store.record(
                subject="isolation",
                predicate="boundary",
                object_value="must_hold",
                layer="technological",
                status="observed",
                raw_evidence="cross_project_collision_regression",
            )
            bridge = UPKBSQLBridge(db_path, allowed_projects=frozenset({"PROJECT-B"}))

            with self.assertRaisesRegex(PermissionError, "research_project_mismatch"):
                bridge.export_store_to_upkb(
                    store,
                    project_id="PROJECT-B",
                    research_id="RES-COLLISION",
                )

            conn = sqlite3.connect(db_path)
            try:
                self.assertEqual(
                    conn.execute(
                        "SELECT project_id FROM research WHERE research_id = ?",
                        ("RES-COLLISION",),
                    ).fetchone()[0],
                    "PROJECT-A",
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)
            finally:
                conn.close()
                store.close()

    def test_p0_b_upkb_bridge_rejects_invalid_world_store_before_target_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "upkb.sqlite"
            world_path = Path(tmp) / "world.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                now = "2026-12-21T00:00:00Z"
                conn.execute(
                    "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("PROJECT-A", "PROJECT-A", now, now),
                )
                conn.commit()
            finally:
                conn.close()

            store = WorldKnowledgeStore(db_path=world_path)
            store.record(
                subject="integrity",
                predicate="gate",
                object_value="required",
                layer="technological",
                status="observed",
                raw_evidence="integrity_gate_regression",
            )
            bridge = UPKBSQLBridge(db_path, allowed_projects=frozenset({"PROJECT-A"}))

            with patch.object(
                store,
                "verified_snapshot",
                return_value=(False, "tampered_assertion_row:test", (), ()),
            ):
                with self.assertRaisesRegex(ValueError, "world_store_integrity_failed"):
                    bridge.export_store_to_upkb(
                        store,
                        project_id="PROJECT-A",
                        research_id="RES-INTEGRITY",
                    )

            conn = sqlite3.connect(db_path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM research").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)
            finally:
                conn.close()
                store.close()


    def test_p0_b_upkb_bridge_uses_single_verified_world_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "upkb.sqlite"
            world_path = root / "world.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                now = "2026-12-22T00:00:00Z"
                conn.execute(
                    "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("PROJECT-SNAPSHOT", "PROJECT-SNAPSHOT", now, now),
                )
                conn.commit()
            finally:
                conn.close()

            store = WorldKnowledgeStore(db_path=world_path)
            first = store.record(
                subject="snapshot",
                predicate="contains",
                object_value="first",
                layer="technological",
                status="observed",
                raw_evidence="snapshot_first",
            )
            bridge = UPKBSQLBridge(db_path, allowed_projects=frozenset({"PROJECT-SNAPSHOT"}))

            original_snapshot = store.verified_snapshot

            def snapshot_then_mutate():
                snapshot = original_snapshot()
                # Simulate a concurrent writer immediately after the verified snapshot
                # is captured but before the bridge consumes it.
                store.record(
                    subject="snapshot",
                    predicate="contains",
                    object_value="second",
                    layer="technological",
                    status="observed",
                    raw_evidence="snapshot_second",
                )
                return snapshot

            store.verified_snapshot = snapshot_then_mutate
            counts = bridge.export_store_to_upkb(
                store,
                project_id="PROJECT-SNAPSHOT",
                research_id="RES-SNAPSHOT",
            )
            self.assertEqual(counts, {"claims": 1, "evidence": 1})

            conn = sqlite3.connect(db_path)
            try:
                rows = conn.execute(
                    "SELECT claim_id, statement FROM claims ORDER BY claim_id"
                ).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][0], f"PROJECT-SNAPSHOT:{first.assertion_id}")
                self.assertIn("= first", rows[0][1])
            finally:
                conn.close()
                store.close()


    def test_p0_b_upkb_bridge_versions_same_uri_when_evidence_content_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "upkb.sqlite"
            world_path = Path(tmp) / "world.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                now = "2026-12-22T00:00:00Z"
                conn.execute(
                    "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("PROJECT-SOURCE-VERSION", "PROJECT-SOURCE-VERSION", now, now),
                )
                conn.commit()
            finally:
                conn.close()

            store = WorldKnowledgeStore(db_path=world_path)
            source_uri = "runtime://sensor/temperature"
            first = store.record(
                subject="sensor",
                predicate="temperature",
                object_value="20C",
                layer="technological",
                status="observed",
                source=source_uri,
                raw_evidence="reading=20C",
            )
            second = store.record(
                subject="sensor",
                predicate="temperature",
                object_value="21C",
                layer="technological",
                status="observed",
                source=source_uri,
                raw_evidence="reading=21C",
            )
            bridge = UPKBSQLBridge(
                db_path,
                allowed_projects=frozenset({"PROJECT-SOURCE-VERSION"}),
            )
            bridge.export_store_to_upkb(
                store,
                project_id="PROJECT-SOURCE-VERSION",
                research_id="RES-SOURCE-VERSION",
            )

            conn = sqlite3.connect(db_path)
            try:
                sources = conn.execute(
                    "SELECT source_id, canonical_uri, content_sha256 FROM sources "
                    "WHERE project_id = ? ORDER BY content_sha256",
                    ("PROJECT-SOURCE-VERSION",),
                ).fetchall()
                self.assertEqual(len(sources), 2)
                self.assertEqual({row[1] for row in sources}, {source_uri})
                self.assertEqual(
                    {row[2] for row in sources},
                    {first.evidence_sha256, second.evidence_sha256},
                )
                self.assertEqual(len({row[0] for row in sources}), 2)

                evidence_sources = conn.execute(
                    "SELECT source_id FROM evidence WHERE evidence_id IN (?, ?) ORDER BY evidence_id",
                    (
                        f"EV:PROJECT-SOURCE-VERSION:{first.assertion_id}",
                        f"EV:PROJECT-SOURCE-VERSION:{second.assertion_id}",
                    ),
                ).fetchall()
                self.assertEqual(len(evidence_sources), 2)
                self.assertEqual(len({row[0] for row in evidence_sources}), 2)
            finally:
                conn.close()
                store.close()


    def _build_attestation_validation_fixture(self, root: Path):
        db_path = root / "upkb.sqlite"
        world_path = root / "world.sqlite"
        conn = sqlite3.connect(db_path)
        try:
            conn.executescript(_PR60_CORE_DDL)
            now = "2026-12-22T00:00:00Z"
            conn.execute(
                "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("PROJECT-ATTESTATION", "PROJECT-ATTESTATION", now, now),
            )
            conn.commit()
        finally:
            conn.close()
        store = WorldKnowledgeStore(db_path=world_path)
        assertion = store.record(
            subject="attestation",
            predicate="validation",
            object_value="required",
            layer="technological",
            status="observed",
            raw_evidence="attestation_validation_fixture",
        )
        bridge = UPKBSQLBridge(
            db_path,
            allowed_projects=frozenset({"PROJECT-ATTESTATION"}),
        )
        attestation = VerificationAttestation.sign(
            assertion_id=assertion.assertion_id,
            verifier_agent_id="TEST-VERIFIER",
            verdict="VERIFIED",
            evidence_sha256=assertion.evidence_sha256,
            private_key_seed_hex="11" * 32,
        )
        return db_path, store, assertion, bridge, attestation

    def test_p0_b_upkb_bridge_rejects_duplicate_attestation_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path, store, assertion, bridge, attestation = (
                self._build_attestation_validation_fixture(Path(tmp))
            )
            try:
                with self.assertRaisesRegex(ValueError, "duplicate_attestation_assertion_id"):
                    bridge.export_store_to_upkb(
                        store,
                        project_id="PROJECT-ATTESTATION",
                        research_id="RES-DUPLICATE-ATTESTATION",
                        attestations=(attestation, attestation),
                    )
                conn = sqlite3.connect(db_path)
                try:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM research").fetchone()[0], 0)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 0)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)
                finally:
                    conn.close()
            finally:
                store.close()

    def test_p0_b_upkb_bridge_rejects_unknown_attestation_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path, store, assertion, bridge, _ = (
                self._build_attestation_validation_fixture(Path(tmp))
            )
            unknown = VerificationAttestation.sign(
                assertion_id="WA-UNKNOWN",
                verifier_agent_id="TEST-VERIFIER",
                verdict="VERIFIED",
                evidence_sha256=assertion.evidence_sha256,
                private_key_seed_hex="22" * 32,
            )
            try:
                with self.assertRaisesRegex(ValueError, "unknown_attestation_assertion_id"):
                    bridge.export_store_to_upkb(
                        store,
                        project_id="PROJECT-ATTESTATION",
                        research_id="RES-UNKNOWN-ATTESTATION",
                        attestations=(unknown,),
                    )
                conn = sqlite3.connect(db_path)
                try:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM research").fetchone()[0], 0)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 0)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)
                finally:
                    conn.close()
            finally:
                store.close()


    def test_p0_b_upkb_bridge_reduced_schema_initializer_rejects_nonempty_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "authoritative.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                before = conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
                ).fetchall()
            finally:
                conn.close()

            bridge = UPKBSQLBridge(
                db_path,
                allowed_projects=frozenset({"PROJECT-A"}),
            )
            with self.assertRaisesRegex(
                RuntimeError,
                "reduced_schema_initializer_requires_empty_database",
            ):
                bridge.ensure_compatible_schema()

            conn = sqlite3.connect(db_path)
            try:
                after = conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
                ).fetchall()
                self.assertEqual(after, before)
            finally:
                conn.close()


    def test_p0_b_upkb_bridge_rolls_back_all_rows_after_mid_export_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "upkb.sqlite"
            world_path = root / "world.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                now = "2026-12-22T00:00:00Z"
                conn.execute(
                    "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("PROJECT-ROLLBACK", "PROJECT-ROLLBACK", now, now),
                )
                conn.execute(
                    """
                    CREATE TRIGGER abort_evidence_insert
                    BEFORE INSERT ON evidence
                    BEGIN
                        SELECT RAISE(ABORT, 'forced_evidence_insert_failure');
                    END;
                    """
                )
                conn.commit()
            finally:
                conn.close()

            store = WorldKnowledgeStore(db_path=world_path)
            store.record(
                subject="rollback",
                predicate="must_be_atomic",
                object_value="yes",
                layer="technological",
                status="observed",
                source="runtime://rollback/source",
                raw_evidence="rollback_transaction_regression",
            )
            bridge = UPKBSQLBridge(
                db_path,
                allowed_projects=frozenset({"PROJECT-ROLLBACK"}),
            )
            try:
                with self.assertRaisesRegex(
                    sqlite3.IntegrityError,
                    "forced_evidence_insert_failure",
                ):
                    bridge.export_store_to_upkb(
                        store,
                        project_id="PROJECT-ROLLBACK",
                        research_id="RES-ROLLBACK",
                    )

                conn = sqlite3.connect(db_path)
                try:
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) FROM projects WHERE project_id = ?",
                            ("PROJECT-ROLLBACK",),
                        ).fetchone()[0],
                        1,
                    )
                    for table in ("research", "sources", "claims", "evidence"):
                        with self.subTest(table=table):
                            self.assertEqual(
                                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                                0,
                            )
                finally:
                    conn.close()
            finally:
                store.close()

    def test_p0_b_upkb_bridge_reexport_same_source_digest_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "upkb.sqlite"
            world_path = root / "world.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(_PR60_CORE_DDL)
                now = "2026-12-22T00:00:00Z"
                conn.execute(
                    "INSERT INTO projects(project_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("PROJECT-IDEMPOTENT", "PROJECT-IDEMPOTENT", now, now),
                )
                conn.commit()
            finally:
                conn.close()

            store = WorldKnowledgeStore(db_path=world_path)
            assertion = store.record(
                subject="sensor",
                predicate="temperature",
                object_value="20C",
                layer="technological",
                status="observed",
                source="runtime://sensor/temperature",
                raw_evidence="reading=20C",
            )
            bridge = UPKBSQLBridge(
                db_path,
                allowed_projects=frozenset({"PROJECT-IDEMPOTENT"}),
            )
            try:
                expected = {"claims": 1, "evidence": 1}
                self.assertEqual(
                    bridge.export_store_to_upkb(
                        store,
                        project_id="PROJECT-IDEMPOTENT",
                        research_id="RES-IDEMPOTENT",
                    ),
                    expected,
                )
                self.assertEqual(
                    bridge.export_store_to_upkb(
                        store,
                        project_id="PROJECT-IDEMPOTENT",
                        research_id="RES-IDEMPOTENT",
                    ),
                    expected,
                )

                conn = sqlite3.connect(db_path)
                try:
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) FROM sources WHERE project_id = ?",
                            ("PROJECT-IDEMPOTENT",),
                        ).fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) FROM claims WHERE claim_id = ?",
                            (f"PROJECT-IDEMPOTENT:{assertion.assertion_id}",),
                        ).fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) FROM evidence WHERE evidence_id = ?",
                            (f"EV:PROJECT-IDEMPOTENT:{assertion.assertion_id}",),
                        ).fetchone()[0],
                        1,
                    )
                finally:
                    conn.close()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
