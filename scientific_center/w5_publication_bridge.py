"""W5-S5-B: T11 Explicit Publication Boundary via UPKBSQLBridge, Transactional Outbox & UPKB-Native Integrity Verifier.

Implements Stage B (`S5-11`–`S5-23`) of frozen `docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`:
1. **Normative 57-Object `UPKB_DDL_MANIFEST_V0006` & Read-Only `verify_upkb_world_integrity()` (Section 6.3):**
   - Freezes exact SHA-256 digests of all 57 objects (23 tables, 24 indexes, 10 protective triggers — including
     `asset_nodes`, `exploration_edges`, `idx_exploration_edges_proj_task`, `schema_migrations`, and all 4 `0006`
     protective triggers) produced by frozen migrations `0001–0006`.
   - Enforces single-pass TOCTOU-safe defensive `frozen_snapshot` and explicit `dict(frozen_snapshot.items())`
     RFC 8785 JCS conversion verified against `UPKB_DDL_MANIFEST_V0006_JCS_SHA256` and Trust-Root-signed
     `trust_bundle.upkb_ddl_manifest_jcs_sha256` BEFORE inspecting the DB (`UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED`).
   - Verifies exact 57-object `sqlite_master` DDL via `canonicalize_sqlite_ddl_v1` (rejecting altered/no-op triggers
     or modified tables/indexes with `UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED`), `PRAGMA integrity_check`,
     `PRAGMA foreign_key_check`, per-project `world_events` hash chain, deterministic event replay vs.
     `world_assertions`, and relational linkage across `research`, `claims`, `sources`, `evidence`, and `agents`.
   - Zero edits to standalone `WorldKnowledgeStore` or migrations `0001–0006`.
2. **Immutable `PublicationPolicy`, Single-Use `PublicationAuthorization v1` & Signed `PublicationReceipt v1` (Section 5):**
   - Fail-closed `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` guard, bounded skew caps, `G5`/`G6` gate proof bindings,
     exclusive internal Bridge clock via `W5S5BridgeExecutorContext` (zero caller timestamp/skew overrides).
3. **Allowlisted Parameterized `T11` Publication via `UPKBSQLBridge` & Crash Recovery (Sections 5.2, 5.3, 6.1, 6.2):**
   - ZERO raw SQL; only `ASSERT_NEW`, `SUPERSEDE_REVISION`, and `COMPENSATE_RETRACT` (zero `DELETE`!).
   - Exact Section 5.3 column-by-column relational mapping against `0001–0006` (zero auto-creation of `projects` or `agents`).
   - Single `BEGIN IMMEDIATE ... COMMIT` authoritative commit with pre-insert per-project hash-chained `world_events`
     transactional outbox (`event_id = "W5-T11-PUB:" + t11_idempotency_key`).
   - Three-phase crash-safe protocol + deterministic `recover_inflight_publications()` (`BURNED_ABORTED` before commit;
     idempotent `PUBLISHED` finalization with zero duplicate UPKB writes after commit).
4. **Live Isolated Section 9.2 Conformance Matrix Harness (`S5-11`–`S5-23`, 13 unique `git archive <HEAD>` nodes).**
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from types import MappingProxyType
from typing import Any, Callable, Mapping
from urllib.parse import quote

from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _ed25519_verify_payload,
    _parse_iso_utc,
    _validate_exact_keys,
    _validate_finite_num,
    _validate_lower_hex,
    _validate_nonempty_trimmed,
    jcs_canonical_utf8,
    jcs_sha256,
    parse_strict_json,
)
from .w5_execution_supervisor import (
    _GIT_SHA40_RE,
    _export_git_head_tar_bytes,
    _run_unittest_node_live,
    verify_evidence_artifact,
    verify_git_worktree_clean,
)
from .w5_independent_critic import (
    _ED25519_SIG_LOWER_RE,
    _GIT_SHA40_LOWER_RE,
    _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S,
    _MAX_ALLOWED_FUTURE_SKEW_S,
    _SHA256_LOWER_RE,
    _VALID_TRUST_TIERS,
    _deep_freeze,
    _freeze_root_key_map,
    _unfreeze_for_json,
    _utc_now_iso,
    _validate_positive_int,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_knowledge_proposal import (
    EPISTEMIC_STATUS_TO_CATEGORY,
    UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    VALID_OPERATION_KINDS,
    ProposalEnvelopeVerifier,
    ProposalPolicy,
    W5S5PublicationStagingStore,
    W5S5TrustBundle,
    canonicalize_sqlite_ddl_v1,
    compute_w5_t11_idempotency_key,
)
from .w5_verification_gate import (
    VerificationDecisionVerifier,
    VerificationGatePolicy,
    _verify_parent_chain_no_symlinks,
    _verify_sqlite_sidecars_no_symlinks,
    _capture_file_identity,
)

# ---------------------------------------------------------------------------
# 1. Domain Separation Tags, Constants & Normative 57-Object DDL Manifest
# ---------------------------------------------------------------------------

DOMAIN_PUBLICATION_AUTHORIZATION_V1 = b"factory.w5.publication-authorization.v1"
DOMAIN_PUBLICATION_RECEIPT_V1 = b"factory.w5.publication-receipt.v1"

UPKB_WORLD_GENESIS_HASH = "0" * 64

_AUTH_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_NONCE_HEX_RE = re.compile(r"^[0-9a-f]{32,64}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_KEY_RE = re.compile(r"^(?:table|index|trigger):[A-Za-z0-9_]+$")

_STATUS_TO_UPKB_CLAIM_SECTION_5_3: Mapping[str, str] = MappingProxyType(
    {
        "observed": "supported",
        "derived": "supported",
        "inferred": "unverified",
        "predicted": "unverified",
        "counterfactual": "unverified",
        "normative": "unverified",
        "disputed": "challenged",
        "retracted": "refuted",
    }
)
_VALID_UPKB_SOURCE_TYPES: frozenset[str] = frozenset(
    {"repository", "file", "webpage", "paper", "dataset", "conversation", "runtime", "other"}
)

_PUB_AUTH_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "authorization_id",
        "nonce",
        "project_id",
        "research_task_id",
        "proposal_id",
        "proposal_jcs_sha256",
        "proposal_canonical_sha256",
        "proposal_envelope_digest",
        "attestation_id",
        "attestation_jcs_sha256",
        "evidence_digest",
        "operation_kind",
        "expected_active_version",
        "expected_active_assertion_id",
        "g5_epistemic_audit_passed",
        "g5_proof_digest",
        "g6_publication_safety_passed",
        "g6_proof_digest",
        "bridge_executor_id",
        "publication_policy_digest",
        "publication_authorizer_id",
        "publication_authorizer_key_id",
        "trust_bundle_version",
        "trust_bundle_epoch",
        "revocation_snapshot_seq",
        "issued_at",
        "expires_at",
        "signature_algorithm",
        "signature",
    }
)

_PUB_RECEIPT_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "receipt_id",
        "project_id",
        "research_task_id",
        "proposal_id",
        "authorization_id",
        "idempotency_key",
        "operation_kind",
        "published_assertion_id",
        "published_version",
        "superseded_assertion_id",
        "upkb_research_id",
        "upkb_claim_id",
        "upkb_source_ids",
        "upkb_evidence_ids",
        "upkb_world_event_id",
        "upkb_world_event_hash",
        "proposal_author_id",
        "critic_id",
        "verifier_agent_id",
        "publication_authorizer_id",
        "bridge_executor_id",
        "bridge_executor_key_id",
        "published_at",
        "signature_algorithm",
        "signature",
    }
)

# Normative 57-Object DDL Integrity Manifest for frozen migrations 0001-0006 (Section 6.3.3)
# Verified byte-for-byte identical across Windows SQLite 3.49.1 & Linux SQLite 3.46.1 via UPKB/SQL/migrate.py
UPKB_DDL_MANIFEST_V0006: Mapping[str, str] = MappingProxyType(
    {
        "table:access_audit_log": "a14980e8965e8292fc3654489ba2585bc14e2f6febe325b751e2a17752539839",
        "table:agents": "197c956799d5a7be07819fb6966635439b0d478f012c0df9e87e7e7157072c1d",
        "table:artifacts": "0a100d40809eaafdc808bff2aa5a610ca05dbf715754d440a83a118e14b58991",
        "table:asset_nodes": "c52a975272f23ecbda22c6528a34f5ba87ffd78a1c4dd0fda297daceacd8d17b",
        "table:checkpoints": "e3dd5138a9a75665a1fa576ba4e97f49bdff1e987dd54d9a9f1189db1583fdcb",
        "table:claims": "a1b023ab2111e01bca75f8624f9440a4a4f431c6b548d21d1e321523be33a91a",
        "table:decisions": "a6af0ad9bae3256cc59ea9a3c94e1b36ae78691d10cb81fa51bf50cbff9fbf29",
        "table:entity_links": "a8fe6e5f2ac475894516eabdf92a235eb38e5cc3d0c52444fdded2782851c2e8",
        "table:evidence": "fc9e178bf6804349344aff64d9339d2ec11cbb3ddf882c233b3de3a7724a7a21",
        "table:experiments": "7252d8ca05b23b7a8801b9e304dd20300db98acc8b1cd206f02ba70047f6229e",
        "table:exploration_edges": "14a3ddc04244146c06bfc99122be6dc7a96777cf8c8362d504193336a6dbeadd",
        "table:legacy_records": "1e193196a50f3073dede4e9532494b2402a904c13d7e6f2412b3e52be842fe97",
        "table:project_repositories": "8324e781013d7070ed6f6881ae7358b82f13efe265fc738e625ebc5bf501cbcb",
        "table:projects": "78adf1d390e142ef450c51d97a8c74930ea54d0dcef3de4f1ec54d08ba1c624d",
        "table:repositories": "c5d0ac3e679a940007c4ae24a49b3f513699bb2a36f27f47f4d4a64c704f9e5e",
        "table:research": "104b36e480cc9f502495684ab6abc757fbcd0d049620f0de0fb4bbc8981ad92b",
        "table:schema_migrations": "61fb2c5fada8e1e957326b9d03e21de022ea9ba490b9a0b06dbd2b50edcb3da4",
        "table:sessions": "d1a27f3f8eaad3685a0b580bebd18a633d5c220e116b68a569495989e44b3557",
        "table:sources": "db7fe834fc442625abea5ccbf8729e6d9085306c156217e07d937b0bb09a5a33",
        "table:task_events": "4b02de41e1171c86536ddaeea7d09a16ee7eca72143a47b09f9803d6a6a584f3",
        "table:tasks": "7f6a5df26b286e6ad7e2d8a000c2843748f3c4ee02088d3a587ac48e11e67fd4",
        "table:world_assertions": "c71845bc7d5ec3d780afece639992f0d6adef7ac1e6918064dc24b6391d7e5d8",
        "table:world_events": "a9ddfbace9bacfe34bc66da194adc422b16bda3794e259feb95d15b735a44953",
        "index:idx_access_audit_actor_time": "5519d50cf53417f67e1803b80a5bd849f448e3be4bd5b4f2e6011c7a3a554eff",
        "index:idx_access_audit_project_time": "65dca0648bc2c1f302c25aa033a273766255256b1d7026b7e5ff541fdbe5f11d",
        "index:idx_artifacts_project_created": "c17eca8e025161e0b73770369e232f43075388a3186b86ba2e3c528ffcfbc676",
        "index:idx_checkpoints_project_created": "f87a9c4007aea532f695167bdd295de470c9269519baba349a55146987a318d4",
        "index:idx_claims_research_status": "6452213b5e668e62bf4ab88e544516741910dfec252537ee22a30717c11999b3",
        "index:idx_decisions_project_status": "96adad67d8aa5fd3a9f3a0ba799d4b48a5e34e55aa783269d7eb046d79657597",
        "index:idx_evidence_claim_status": "efcdfec42a24a9fcef0e7943297155d253f90440addfca9c59eb75d6e20160a6",
        "index:idx_experiments_project_status": "068015d6575e91cb71394405532a6646747de9a564dcffe18fcae56287083e36",
        "index:idx_exploration_edges_proj_task": "5dc0d6a7f7dae42d5c5e3b97e7065925f549b1b50c8fbcb21d5bfbae91f96115",
        "index:idx_legacy_records_batch": "f29b4932ee56c7e2ecf119dc8fd3a813c0408f6ce870b19a2735ccd61af17494",
        "index:idx_legacy_records_project_type": "8b6be3c6619cc9a2926eb3585e0968831ceac2d3696795932005bcc4589f2453",
        "index:idx_legacy_records_type_id": "155e1b9aed583480e400db9e30ce641600c0ca895cdea112f36a18f10973a784",
        "index:idx_links_from": "459b9c2bf71a466560279f21dc5c2987d95353e4de32c69a5f9febf6974b30f3",
        "index:idx_links_to": "57b3485f98d4c68b99e67afe6bca269201e094912588c71e46b8f79ae15c25b9",
        "index:idx_project_repositories_one_primary": "1310fc85e58dba9f79064b6d174338064deb928c4df51b3652fa8086a9fd3143",
        "index:idx_project_repositories_repository": "2b6cd3ecb7ead3d6353b791af8fb6c7569b257ef34b67b1bc62c65cdb401bdbf",
        "index:idx_research_project_status": "9dcfdb949e3796b7710b7ad23f84529d1d4be652987640ce853dbb116eddd137",
        "index:idx_sources_project_observed": "8684a49a15320537baa770b262dd6925de4d63061c2f6262c3dce88d9125b7e2",
        "index:idx_task_events_task_sequence": "4977c606dc9cd8fc2b17e67ba40a63312bf3262d29f77bb220e9b607e29cb855",
        "index:idx_tasks_project_status": "79a0c5e152a6fd4bc87a2b8957e3dbfac4f2332a6f46b4dc0fb95e5eaf96b960",
        "index:idx_tasks_updated": "1350946b8d56a4f08fc898aeca52ecfeed9339b439b969b059eddd0126b45d26",
        "index:idx_world_assertions_proj_cat": "1473cba709a23fbb1987252205de15f691df50fb6ecdcf60ad35ab01d8a4ea57",
        "index:idx_world_assertions_proj_subj_pred": "b4769121ba89019a799232e9d4a0e18c1545c5b37a6008b0be3264bcb1f5ca80",
        "index:idx_world_events_proj_seq": "fe3e13810f22eba1bcb64bfa9e9b5fd53253022eb09f3af00d73364ebf992464",
        "trigger:access_audit_log_no_delete": "46991555e33a5cddecaf6e7e0faf866a22d537f5a53a7f32a93080f508a30890",
        "trigger:access_audit_log_no_update": "2997ff6f2549e82642450f6d2f74b9aaba8c51cf9cd9cc64261912417b6eea33",
        "trigger:legacy_records_no_delete": "411e8848a9c011b8a4f7fcaa580bf2869c57abf2ae123a763aa6283e3bc33e9a",
        "trigger:legacy_records_no_update": "9b5841d9fa9ec0ed65db400d0993ba9012097dc0c4280644bee6206946cbe33e",
        "trigger:task_events_no_delete": "0cff403f14475bd947f6496057e6d052f955ddd0d1e067a71e5dd9a295b534fd",
        "trigger:task_events_no_update": "fb40bd8f472cf59a9d45ed5294a64617d52bd1ccc6ac5352a09d5c799e446c4f",
        "trigger:world_assertions_no_delete": "2b79fdd8e044c3e79fd73d6f3a98ad0b39069c1628e8cfd4c6fe4be4f8c6f971",
        "trigger:world_assertions_only_retract_update": "a051b53be4fbe619eea638e7ee5406fcddf7b2f2339a6169be9ab79f9b38341d",
        "trigger:world_events_no_delete": "ec231067beb5022e9bdd407887d725f436d16af671065d1a653a709117affaf6",
        "trigger:world_events_no_update": "c4f170ec94ef7f7dfd86a7c1bbfc124f0569220a1e1b28f98aa8bc883298f9ef",
    }
)


def compute_upkb_world_event_hash(
    *,
    project_id: str,
    event_id: str,
    event_type: str,
    actor_id: str,
    occurred_at: str,
    payload_sha256: str,
    previous_hash: str,
) -> str:
    """Compute normative Section 6.1 pre-insert `world_events.event_hash` (chain_version=1)."""
    return jcs_sha256(
        {
            "chain_version": 1,
            "project_id": project_id,
            "event_id": event_id,
            "event_type": event_type,
            "actor_id": actor_id,
            "occurred_at": occurred_at,
            "payload_sha256": payload_sha256,
            "previous_hash": previous_hash,
        }
    )


def compute_upkb_assertion_content_sha256(
    *,
    assertion_id: str,
    project_id: str,
    subject: str,
    predicate: str,
    object_value: str,
    layer: str,
    version: int,
    confidence: float,
    uncertainty: float,
    source: str,
    method: str,
    valid_time: str,
    observed_time: str,
    evidence_sha256: str,
) -> str:
    """Canonical SHA-256 over all immutable content columns of a `world_assertions` row."""
    return jcs_sha256(
        {
            "assertion_id": assertion_id,
            "project_id": project_id,
            "subject": subject,
            "predicate": predicate,
            "object_value": object_value,
            "layer": layer,
            "version": int(version),
            "confidence": float(confidence),
            "uncertainty": float(uncertainty),
            "source": source,
            "method": method,
            "valid_time": valid_time,
            "observed_time": observed_time,
            "evidence_sha256": evidence_sha256,
        }
    )


def compute_upkb_research_row_sha256(
    *,
    research_id: str,
    project_id: str,
    title: str,
    question: str,
    lifecycle_status: str,
    confidence_status: str,
    owner_agent_id: str | None,
    created_at: str,
    updated_at: str,
    conclusions_json: str,
) -> str:
    """Canonical JCS SHA-256 over all 10 columns of an authoritative UPKB `research` row."""
    return jcs_sha256(
        {
            "table": "research",
            "research_id": research_id,
            "project_id": project_id,
            "title": title,
            "question": question,
            "lifecycle_status": lifecycle_status,
            "confidence_status": confidence_status,
            "owner_agent_id": owner_agent_id,
            "created_at": created_at,
            "updated_at": updated_at,
            "conclusions_json": conclusions_json,
        }
    )


def compute_upkb_claim_row_sha256(
    *,
    claim_id: str,
    research_id: str,
    statement: str,
    status: str,
    confidence: float,
    created_at: str,
) -> str:
    """Canonical JCS SHA-256 over all 6 columns of an authoritative UPKB `claims` row."""
    return jcs_sha256(
        {
            "table": "claims",
            "claim_id": claim_id,
            "research_id": research_id,
            "statement": statement,
            "status": status,
            "confidence": float(confidence),
            "created_at": created_at,
        }
    )


def compute_upkb_source_row_sha256(
    *,
    source_id: str,
    project_id: str,
    source_type: str,
    canonical_uri: str,
    title: str,
    publisher: str | None,
    observed_at: str,
    content_sha256: str,
    license_id: str | None,
    provenance_json: str,
) -> str:
    """Canonical JCS SHA-256 over all 10 columns of an authoritative UPKB `sources` row."""
    return jcs_sha256(
        {
            "table": "sources",
            "source_id": source_id,
            "project_id": project_id,
            "source_type": source_type,
            "canonical_uri": canonical_uri,
            "title": title,
            "publisher": publisher,
            "observed_at": observed_at,
            "content_sha256": content_sha256,
            "license_id": license_id,
            "provenance_json": provenance_json,
        }
    )


def compute_upkb_evidence_row_sha256(
    *,
    evidence_id: str,
    claim_id: str,
    source_id: str,
    evidence_role: str,
    excerpt: str | None,
    locator: str | None,
    verifier_agent_id: str | None,
    verification_status: str,
    observed_at: str | None,
    artifact_sha256: str | None,
) -> str:
    """Canonical JCS SHA-256 over all 10 columns of an authoritative UPKB `evidence` row."""
    return jcs_sha256(
        {
            "table": "evidence",
            "evidence_id": evidence_id,
            "claim_id": claim_id,
            "source_id": source_id,
            "evidence_role": evidence_role,
            "excerpt": excerpt,
            "locator": locator,
            "verifier_agent_id": verifier_agent_id,
            "verification_status": verification_status,
            "observed_at": observed_at,
            "artifact_sha256": artifact_sha256,
        }
    )


# ---------------------------------------------------------------------------
# 2. UPKB-Native Read-Only World Integrity Verifier (Section 6.3, P1-02)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UPKBWorldIntegrityReport:
    ok: bool
    project_id: str
    ddl_manifest_jcs_sha256: str
    verified_schema_objects: int
    world_events_count: int
    world_assertions_count: int
    head_event_hash: str
    verified_claims_count: int
    verified_evidence_count: int


def _snapshot_and_self_verify_ddl_manifest(
    *,
    ddl_manifest: Mapping[str, str] | None,
    trust_bundle: W5S5TrustBundle | None,
) -> tuple[Mapping[str, str], str]:
    """Single-pass TOCTOU-safe defensive snapshot + explicit MappingProxyType->dict JCS check (Section 6.3.2)."""
    source = UPKB_DDL_MANIFEST_V0006 if ddl_manifest is None else ddl_manifest
    if not isinstance(source, Mapping):
        raise PermissionError("UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: manifest must be a Mapping")

    snapshot_dict: dict[str, str] = {}
    try:
        items_iter = list(source.items())
    except Exception as exc:
        raise PermissionError(f"UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: cannot read manifest: {exc}") from exc

    for raw_k, raw_v in items_iter:
        if type(raw_k) is not str or not _MANIFEST_KEY_RE.fullmatch(raw_k):
            raise PermissionError(
                f"UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: invalid manifest key {raw_k!r}"
            )
        if type(raw_v) is not str or not _SHA256_LOWER_RE.fullmatch(raw_v):
            raise PermissionError(
                f"UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: invalid digest for {raw_k!r}"
            )
        if raw_k in snapshot_dict:
            raise PermissionError(
                f"UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: duplicate manifest key {raw_k!r}"
            )
        snapshot_dict[raw_k] = raw_v

    # Freeze immediately; NEVER read from `source` again!
    frozen_snapshot = MappingProxyType(snapshot_dict)
    # Explicit MappingProxyType -> JSON-native plain dict conversion before RFC 8785 JCS
    plain_jcs_obj: dict[str, str] = dict(frozen_snapshot.items())
    manifest_digest = jcs_sha256(plain_jcs_obj)

    if manifest_digest != UPKB_DDL_MANIFEST_V0006_JCS_SHA256:
        raise PermissionError(
            f"UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: manifest JCS digest {manifest_digest!r} "
            f"!= pinned {UPKB_DDL_MANIFEST_V0006_JCS_SHA256!r}"
        )
    if trust_bundle is not None:
        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle or None")
        if manifest_digest != trust_bundle.upkb_ddl_manifest_jcs_sha256:
            raise PermissionError(
                f"UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED: manifest JCS digest {manifest_digest!r} "
                f"!= trust_bundle pinned {trust_bundle.upkb_ddl_manifest_jcs_sha256!r}"
            )
    return frozen_snapshot, manifest_digest


def _verify_upkb_ddl_on_connection(
    conn: sqlite3.Connection,
    *,
    frozen_snapshot: Mapping[str, str],
) -> int:
    """Verify exact 57-object `sqlite_master` DDL against `frozen_snapshot` + SQLite PRAGMAs."""
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name != 'sqlite_sequence'"
    ).fetchall()
    actual_map: dict[str, str] = {}
    for obj_type, name, raw_sql in rows:
        key = f"{obj_type}:{name}"
        try:
            canon = canonicalize_sqlite_ddl_v1(str(raw_sql))
        except ValueError as exc:
            raise PermissionError(
                f"UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED: invalid SQL on {key!r}: {exc}"
            ) from exc
        actual_map[key] = hashlib.sha256(canon.encode("utf-8")).hexdigest()

    expected_keys = set(frozen_snapshot.keys())
    actual_keys = set(actual_map.keys())
    if actual_keys != expected_keys:
        missing = sorted(expected_keys - actual_keys)
        extra = sorted(actual_keys - expected_keys)
        raise PermissionError(
            f"UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED: schema object set mismatch "
            f"(missing={missing!r}, extra={extra!r})"
        )
    for key, expected_digest in frozen_snapshot.items():
        if actual_map[key] != expected_digest:
            raise PermissionError(
                f"UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED: DDL digest mismatch on {key!r}"
            )

    ic = conn.execute("PRAGMA integrity_check;").fetchall()
    if len(ic) != 1 or str(ic[0][0]).lower() != "ok":
        raise PermissionError(f"UPKB_INTEGRITY_PRAGMA_CHECK_FAILED: integrity_check={ic!r}")
    fk = conn.execute("PRAGMA foreign_key_check;").fetchall()
    if fk:
        raise PermissionError(f"UPKB_INTEGRITY_PRAGMA_CHECK_FAILED: foreign_key_check violations={fk!r}")
    return len(actual_map)


def verify_upkb_world_integrity(
    upkb_db_path: Path | str,
    *,
    project_id: str,
    trust_bundle: W5S5TrustBundle | None = None,
    ddl_manifest: Mapping[str, str] | None = None,
) -> UPKBWorldIntegrityReport:
    """Read-only UPKB-native integrity verifier operating directly on normalized `0001–0006` (Section 6.3).

    Performs zero writes to the inspected database and never calls `WorldKnowledgeStore`.
    """
    clean_proj = _validate_nonempty_trimmed(project_id, "project_id")

    # Step 1: Single-pass TOCTOU-safe defensive snapshot & self-check BEFORE inspecting DB
    frozen_snapshot, manifest_digest = _snapshot_and_self_verify_ddl_manifest(
        ddl_manifest=ddl_manifest,
        trust_bundle=trust_bundle,
    )

    # Verify DB path and parent chain have no symlinks/junctions
    db_abs = _verify_parent_chain_no_symlinks(Path(str(upkb_db_path)))
    if not db_abs.exists():
        raise PermissionError(f"upkb_db_missing: {str(db_abs)!r}")
    _capture_file_identity(db_abs, open_check=True)
    _verify_sqlite_sidecars_no_symlinks(db_abs, open_check=True)

    # Open strictly read-only inside an explicit single-snapshot read transaction (`BEGIN`..`ROLLBACK`)
    # so concurrent writers cannot produce torn multi-table reads across world_events/world_assertions/claims.
    conn = sqlite3.connect(f"{db_abs.as_uri()}?mode=ro", uri=True, timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("BEGIN;")

        # Step 2: Exact 57-object sqlite_master DDL verification using frozen_snapshot exclusively
        obj_count = _verify_upkb_ddl_on_connection(conn, frozen_snapshot=frozen_snapshot)

        # Step 3: Walk world_events WHERE project_id = ? ORDER BY sequence_no ASC
        ev_rows = conn.execute(
            "SELECT sequence_no, event_id, project_id, event_type, actor_id, occurred_at, "
            "payload_json, previous_hash, event_hash "
            "FROM world_events WHERE project_id = ? ORDER BY sequence_no ASC",
            (clean_proj,),
        ).fetchall()

        prev_seq = 0
        expected_prev_hash = UPKB_WORLD_GENESIS_HASH
        replayed_assertions: dict[str, dict[str, Any]] = {}
        replayed_research: dict[str, str] = {}
        replayed_sources: dict[str, str] = {}
        replayed_events_meta: list[dict[str, Any]] = []

        for r in ev_rows:
            seq_no = int(r[0])
            ev_id = str(r[1])
            ev_proj = str(r[2])
            ev_type = str(r[3])
            actor_id = str(r[4])
            occurred_at = str(r[5])
            payload_json_str = str(r[6])
            prev_hash = str(r[7])
            ev_hash = str(r[8])

            if seq_no <= prev_seq:
                raise PermissionError(
                    f"UPKB_INTEGRITY_WORLD_EVENT_CHAIN_BROKEN: non-monotonic sequence_no {seq_no} <= {prev_seq}"
                )
            prev_seq = seq_no
            if ev_proj != clean_proj:
                raise PermissionError("UPKB_INTEGRITY_WORLD_EVENT_CHAIN_BROKEN: cross-project event leakage")
            if prev_hash != expected_prev_hash:
                raise PermissionError(
                    f"UPKB_INTEGRITY_WORLD_EVENT_CHAIN_BROKEN: event {ev_id!r} previous_hash "
                    f"{prev_hash!r} != expected {expected_prev_hash!r}"
                )
            try:
                payload_obj = parse_strict_json(payload_json_str)
            except Exception as exc:
                raise PermissionError(
                    f"UPKB_INTEGRITY_WORLD_EVENT_CHAIN_BROKEN: invalid payload_json on {ev_id!r}: {exc}"
                ) from exc
            if not isinstance(payload_obj, Mapping):
                raise PermissionError(
                    f"UPKB_INTEGRITY_WORLD_EVENT_CHAIN_BROKEN: non-object payload_json on {ev_id!r}"
                )
            payload_sha = hashlib.sha256(jcs_canonical_utf8(payload_obj)).hexdigest()
            expected_hash = compute_upkb_world_event_hash(
                project_id=ev_proj,
                event_id=ev_id,
                event_type=ev_type,
                actor_id=actor_id,
                occurred_at=occurred_at,
                payload_sha256=payload_sha,
                previous_hash=prev_hash,
            )
            if ev_hash != expected_hash:
                raise PermissionError(
                    f"UPKB_INTEGRITY_WORLD_EVENT_CHAIN_BROKEN: event {ev_id!r} event_hash mismatch"
                )
            expected_prev_hash = ev_hash

            if ev_type in {"w5_t11_knowledge_published", "w5_t11_knowledge_retracted"}:
                # Section 6.1 mandatory provenance bindings check (P1-2)
                chain_ver = payload_obj.get("chain_version")
                if isinstance(chain_ver, bool) or chain_ver != 1:
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} invalid chain_version={chain_ver!r}"
                    )
                idem_key = payload_obj.get("idempotency_key")
                if not isinstance(idem_key, str) or not _HEX64_RE.fullmatch(idem_key) or ev_id != f"W5-T11-PUB:{idem_key}":
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} missing/mismatched idempotency_key"
                    )
                for hex_field in (
                    "canonical_publish_digest",
                    "proposal_jcs_sha256",
                    "authorization_digest",
                    "attestation_jcs_sha256",
                    "published_assertion_content_sha256",
                    "assertion_content_sha256",
                    "evidence_digest",
                    "research_row_sha256",
                    "claim_row_sha256",
                ):
                    hv = payload_obj.get(hex_field)
                    if not isinstance(hv, str) or not _HEX64_RE.fullmatch(hv):
                        raise PermissionError(
                            f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} missing/invalid {hex_field}"
                        )
                if payload_obj["published_assertion_content_sha256"] != payload_obj["assertion_content_sha256"]:
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} assertion content digest mismatch"
                    )
                for str_field in (
                    "proposal_id",
                    "authorization_id",
                    "attestation_id",
                    "operation_kind",
                    "published_assertion_id",
                    "upkb_research_id",
                    "upkb_claim_id",
                    "proposal_author_id",
                    "critic_id",
                    "verifier_agent_id",
                    "publication_authorizer_id",
                    "bridge_executor_id",
                ):
                    sv = payload_obj.get(str_field)
                    if not isinstance(sv, str) or not sv.strip():
                        raise PermissionError(
                            f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} missing/empty {str_field}"
                        )
                if str(payload_obj["bridge_executor_id"]) != actor_id:
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} bridge_executor_id != actor_id"
                    )

                src_ids_raw = payload_obj.get("upkb_source_ids")
                ev_ids_raw = payload_obj.get("upkb_evidence_ids")
                src_hashes_raw = payload_obj.get("source_row_sha256s")
                ev_hashes_raw = payload_obj.get("evidence_row_sha256s")
                if (
                    not isinstance(src_ids_raw, list)
                    or not src_ids_raw
                    or not isinstance(ev_ids_raw, list)
                    or not ev_ids_raw
                    or not isinstance(src_hashes_raw, Mapping)
                    or not isinstance(ev_hashes_raw, Mapping)
                ):
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} missing source/evidence row hashes"
                    )
                src_id_list = [str(s) for s in src_ids_raw]
                ev_id_list = [str(e) for e in ev_ids_raw]
                if set(src_hashes_raw.keys()) != set(src_id_list) or set(ev_hashes_raw.keys()) != set(ev_id_list):
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} source/evidence hash map key mismatch"
                    )
                for sid_k, sh_v in src_hashes_raw.items():
                    if not isinstance(sh_v, str) or not _HEX64_RE.fullmatch(sh_v):
                        raise PermissionError(
                            f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} invalid source_row_sha256 for {sid_k!r}"
                        )
                    if sid_k in replayed_sources and replayed_sources[sid_k] != sh_v:
                        raise PermissionError(
                            f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: source {sid_k!r} digest mutated across events"
                        )
                    replayed_sources[sid_k] = sh_v
                for eid_k, eh_v in ev_hashes_raw.items():
                    if not isinstance(eh_v, str) or not _HEX64_RE.fullmatch(eh_v):
                        raise PermissionError(
                            f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} invalid evidence_row_sha256 for {eid_k!r}"
                        )

                replayed_research[str(payload_obj["upkb_research_id"])] = str(payload_obj["research_row_sha256"])

                aid = str(payload_obj.get("published_assertion_id", ""))
                if not aid or aid in replayed_assertions:
                    raise PermissionError(
                        f"UPKB_INTEGRITY_REPLAY_MISMATCH: missing or duplicate assertion_id {aid!r} in {ev_id!r}"
                    )
                replayed_assertions[aid] = {
                    "assertion_id": aid,
                    "subject": str(payload_obj["subject"]),
                    "predicate": str(payload_obj["predicate"]),
                    "version": int(payload_obj["published_version"]),
                    "content_sha256": str(payload_obj["published_assertion_content_sha256"]),
                    "status": str(payload_obj["target_status"]),
                    "knowledge_category": str(payload_obj["target_category"]),
                    "superseded_by": None,
                    "evidence_sha256": str(payload_obj["evidence_digest"]),
                    "operation_kind": str(payload_obj["operation_kind"]),
                }
                for required_nullable_key in (
                    "retracted_prior_assertion_id",
                    "superseded_assertion_id",
                    "retracted_assertion_content_sha256",
                ):
                    if required_nullable_key not in payload_obj:
                        raise PermissionError(
                            f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} "
                            f"missing required key {required_nullable_key}"
                        )
                retracted_prior_id = payload_obj["retracted_prior_assertion_id"]
                superseded_id = payload_obj["superseded_assertion_id"]
                retracted_sha = payload_obj["retracted_assertion_content_sha256"]
                if retracted_prior_id != superseded_id:
                    raise PermissionError(
                        f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} superseded_assertion_id mismatch"
                    )
                if retracted_prior_id is not None:
                    prior_key = str(retracted_prior_id)
                    if prior_key not in replayed_assertions:
                        raise PermissionError(
                            f"UPKB_INTEGRITY_REPLAY_MISMATCH: event {ev_id!r} retracts unknown assertion {prior_key!r}"
                        )
                    prior_state = replayed_assertions[prior_key]
                    if prior_state["status"] == "retracted" or prior_state["superseded_by"] is not None:
                        raise PermissionError(
                            f"UPKB_INTEGRITY_REPLAY_MISMATCH: event {ev_id!r} double-retracts {prior_key!r}"
                        )
                    if (
                        not isinstance(retracted_sha, str)
                        or not _HEX64_RE.fullmatch(retracted_sha)
                        or retracted_sha != prior_state["content_sha256"]
                    ):
                        raise PermissionError(
                            f"UPKB_INTEGRITY_REPLAY_MISMATCH: event {ev_id!r} retracted_assertion_content_sha256 mismatch"
                        )
                    prior_state["status"] = "retracted"
                    prior_state["knowledge_category"] = "retracted"
                    prior_state["superseded_by"] = aid
                else:
                    if retracted_sha is not None:
                        raise PermissionError(
                            f"UPKB_INTEGRITY_OUTBOX_PROVENANCE_INCOMPLETE: event {ev_id!r} unexpected retracted_assertion_content_sha256"
                        )
                replayed_events_meta.append(dict(payload_obj))

        # Step 4: Replay verification against actual `world_assertions` rows (zero unlogged assertions!)
        wa_rows = conn.execute(
            "SELECT assertion_id, project_id, subject, predicate, object_value, layer, status, "
            "knowledge_category, version, confidence, uncertainty, source, method, valid_time, "
            "observed_time, superseded_by, evidence_sha256 "
            "FROM world_assertions WHERE project_id = ? ORDER BY seq ASC",
            (clean_proj,),
        ).fetchall()

        actual_wa_ids: set[str] = set()
        seen_versions_by_key: dict[tuple[str, str], list[int]] = {}
        for r in wa_rows:
            aid = str(r[0])
            actual_wa_ids.add(aid)
            if aid not in replayed_assertions:
                raise PermissionError(
                    f"UPKB_INTEGRITY_UNLOGGED_ASSERTION: world_assertions row {aid!r} has no matching world_events record"
                )
            exp = replayed_assertions[aid]
            actual_content_sha = compute_upkb_assertion_content_sha256(
                assertion_id=aid,
                project_id=str(r[1]),
                subject=str(r[2]),
                predicate=str(r[3]),
                object_value=str(r[4]),
                layer=str(r[5]),
                version=int(r[8]),
                confidence=float(r[9]),
                uncertainty=float(r[10]),
                source=str(r[11]),
                method=str(r[12]),
                valid_time=str(r[13]),
                observed_time=str(r[14]),
                evidence_sha256=str(r[16]),
            )
            if actual_content_sha != exp["content_sha256"]:
                raise PermissionError(f"UPKB_INTEGRITY_REPLAY_MISMATCH: tampered content on {aid!r}")
            if str(r[6]) != exp["status"] or str(r[7]) != exp["knowledge_category"]:
                raise PermissionError(
                    f"UPKB_INTEGRITY_REPLAY_MISMATCH: tampered status/category on {aid!r} "
                    f"(got {r[6]!r}/{r[7]!r}, expected {exp['status']!r}/{exp['knowledge_category']!r})"
                )
            if r[15] != exp["superseded_by"]:
                raise PermissionError(
                    f"UPKB_INTEGRITY_REPLAY_MISMATCH: tampered superseded_by on {aid!r}"
                )
            if str(r[6]) != "retracted" and r[15] is not None:
                raise PermissionError(
                    f"UPKB_INTEGRITY_REPLAY_MISMATCH: active assertion {aid!r} has non-null superseded_by"
                )
            sp_key = (str(r[2]), str(r[3]))
            seen_versions_by_key.setdefault(sp_key, []).append(int(r[8]))

        if actual_wa_ids != set(replayed_assertions.keys()):
            missing_wa = sorted(set(replayed_assertions.keys()) - actual_wa_ids)
            raise PermissionError(
                f"UPKB_INTEGRITY_REPLAY_MISMATCH: world_events references missing world_assertions {missing_wa!r}"
            )

        for sp_key, vers in seen_versions_by_key.items():
            if len(vers) != len(set(vers)) or vers != sorted(vers) or vers != list(range(1, len(vers) + 1)):
                raise PermissionError(
                    f"UPKB_INTEGRITY_REPLAY_MISMATCH: non-monotonic or duplicate versions {vers!r} for {sp_key!r}"
                )

        # Step 5: Full relational lineage & column-level content cross-check (research, claims, sources, evidence, agents)
        for res_id, expected_res_sha in replayed_research.items():
            res_row = conn.execute(
                "SELECT research_id, project_id, title, question, lifecycle_status, confidence_status, "
                "owner_agent_id, created_at, updated_at, conclusions_json "
                "FROM research WHERE research_id = ?",
                (res_id,),
            ).fetchone()
            if res_row is None or str(res_row[1]) != clean_proj:
                raise PermissionError(f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: invalid research row {res_id!r}")
            actual_res_sha = compute_upkb_research_row_sha256(
                research_id=str(res_row[0]),
                project_id=str(res_row[1]),
                title=str(res_row[2]),
                question=str(res_row[3]),
                lifecycle_status=str(res_row[4]),
                confidence_status=str(res_row[5]),
                owner_agent_id=None if res_row[6] is None else str(res_row[6]),
                created_at=str(res_row[7]),
                updated_at=str(res_row[8]),
                conclusions_json=str(res_row[9]),
            )
            if actual_res_sha != expected_res_sha:
                raise PermissionError(
                    f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: research row {res_id!r} content tampered"
                )

        for sid, expected_src_sha in replayed_sources.items():
            s_row = conn.execute(
                "SELECT source_id, project_id, source_type, canonical_uri, title, publisher, "
                "observed_at, content_sha256, license_id, provenance_json "
                "FROM sources WHERE source_id = ?",
                (sid,),
            ).fetchone()
            if s_row is None or str(s_row[1]) != clean_proj:
                raise PermissionError(f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: invalid source row {sid!r}")
            actual_src_sha = compute_upkb_source_row_sha256(
                source_id=str(s_row[0]),
                project_id=str(s_row[1]),
                source_type=str(s_row[2]),
                canonical_uri=str(s_row[3]),
                title=str(s_row[4]),
                publisher=None if s_row[5] is None else str(s_row[5]),
                observed_at=str(s_row[6]),
                content_sha256=str(s_row[7]),
                license_id=None if s_row[8] is None else str(s_row[8]),
                provenance_json=str(s_row[9]),
            )
            if actual_src_sha != expected_src_sha:
                raise PermissionError(
                    f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: source row {sid!r} content tampered"
                )

        verified_claims = 0
        verified_evidence = 0
        for meta in replayed_events_meta:
            res_id = str(meta["upkb_research_id"])
            claim_id = str(meta["upkb_claim_id"])
            src_ids = list(meta["upkb_source_ids"])
            ev_ids = list(meta["upkb_evidence_ids"])
            aid = str(meta["published_assertion_id"])
            ev_digest = str(meta["evidence_digest"])
            op_kind = str(meta["operation_kind"])
            expected_claim_sha = str(meta["claim_row_sha256"])
            expected_ev_hashes = meta["evidence_row_sha256s"]
            expected_verifier_id = str(meta["verifier_agent_id"])

            clm_row = conn.execute(
                "SELECT claim_id, research_id, statement, status, confidence, created_at "
                "FROM claims WHERE claim_id = ?",
                (claim_id,),
            ).fetchone()
            if clm_row is None or str(clm_row[1]) != res_id:
                raise PermissionError(f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: invalid claim row {claim_id!r}")
            actual_claim_sha = compute_upkb_claim_row_sha256(
                claim_id=str(clm_row[0]),
                research_id=str(clm_row[1]),
                statement=str(clm_row[2]),
                status=str(clm_row[3]),
                confidence=float(clm_row[4]),
                created_at=str(clm_row[5]),
            )
            if actual_claim_sha != expected_claim_sha:
                raise PermissionError(
                    f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: claim row {claim_id!r} content tampered"
                )
            verified_claims += 1

            expected_ev_role = "contradicts" if op_kind == "COMPENSATE_RETRACT" else "supports"
            expected_ver_status = "REJECTED" if op_kind == "COMPENSATE_RETRACT" else "VERIFIED"
            for evid in ev_ids:
                e_row = conn.execute(
                    "SELECT evidence_id, claim_id, source_id, evidence_role, excerpt, locator, "
                    "verifier_agent_id, verification_status, observed_at, artifact_sha256 "
                    "FROM evidence WHERE evidence_id = ?",
                    (str(evid),),
                ).fetchone()
                if e_row is None:
                    raise PermissionError(f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: missing evidence row {evid!r}")
                if (
                    str(e_row[1]) != claim_id
                    or str(e_row[2]) not in src_ids
                    or str(e_row[3]) != expected_ev_role
                    or str(e_row[6] or "") != expected_verifier_id
                    or str(e_row[7]) != expected_ver_status
                    or str(e_row[9]) != ev_digest
                ):
                    raise PermissionError(
                        f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: evidence row {evid!r} binding mismatch for {aid!r}"
                    )
                actual_ev_sha = compute_upkb_evidence_row_sha256(
                    evidence_id=str(e_row[0]),
                    claim_id=str(e_row[1]),
                    source_id=str(e_row[2]),
                    evidence_role=str(e_row[3]),
                    excerpt=None if e_row[4] is None else str(e_row[4]),
                    locator=None if e_row[5] is None else str(e_row[5]),
                    verifier_agent_id=None if e_row[6] is None else str(e_row[6]),
                    verification_status=str(e_row[7]),
                    observed_at=None if e_row[8] is None else str(e_row[8]),
                    artifact_sha256=None if e_row[9] is None else str(e_row[9]),
                )
                if actual_ev_sha != str(expected_ev_hashes[str(evid)]):
                    raise PermissionError(
                        f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: evidence row {evid!r} content tampered for {aid!r}"
                    )
                ver_agent = str(e_row[6] or "")
                ag_row = conn.execute(
                    "SELECT agent_kind, trust_level FROM agents WHERE agent_id = ?",
                    (ver_agent,),
                ).fetchone()
                if ag_row is None or str(ag_row[0]) != "verifier" or str(ag_row[1]) != "verified":
                    raise PermissionError(
                        f"UPKB_INTEGRITY_RELATIONAL_MISMATCH: evidence {evid!r} verifier {ver_agent!r} "
                        f"not registered as verified verifier in agents"
                    )
                verified_evidence += 1

        return UPKBWorldIntegrityReport(
            ok=True,
            project_id=clean_proj,
            ddl_manifest_jcs_sha256=manifest_digest,
            verified_schema_objects=obj_count,
            world_events_count=len(ev_rows),
            world_assertions_count=len(wa_rows),
            head_event_hash=expected_prev_hash,
            verified_claims_count=verified_claims,
            verified_evidence_count=verified_evidence,
        )
    finally:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# 3. Immutable PublicationPolicy & W5S5BridgeExecutorContext
# ---------------------------------------------------------------------------


class PublicationPolicy:
    """Immutable policy governing W5-S5-B `T11` authoritative publication via `UPKBSQLBridge`."""

    __slots__ = (
        "_policy_version",
        "_allowed_projects",
        "_allowed_operation_kinds",
        "_max_cross_domain_clock_skew_s",
        "_max_future_skew_s",
        "_max_authorization_age_s",
        "_require_post_commit_integrity_check",
        "_trust_tier",
        "_external_anti_rollback",
        "_digest",
    )

    def __init__(
        self,
        *,
        allowed_projects: frozenset[str] | tuple[str, ...] | list[str],
        policy_version: str = "w5-s5-publication-policy-v1",
        allowed_operation_kinds: frozenset[str] | tuple[str, ...] | list[str] = tuple(sorted(VALID_OPERATION_KINDS)),
        max_cross_domain_clock_skew_s: float = _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S,
        max_future_skew_s: float = _MAX_ALLOWED_FUTURE_SKEW_S,
        max_authorization_age_s: float = 3600.0,
        require_post_commit_integrity_check: bool = True,
        trust_tier: str = "ci_same_host_supervisor",
        external_anti_rollback: bool = False,
    ) -> None:
        if trust_tier not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {trust_tier!r}")
        if not isinstance(external_anti_rollback, bool):
            raise TypeError("external_anti_rollback must be a bool")
        if trust_tier == "isolated_privileged_service" or external_anti_rollback:
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: W5-S5-B runs without an external trusted "
                "checkpoint/anti-rollback service; trust_tier='isolated_privileged_service' and "
                "external_anti_rollback=True are rejected fail-closed"
            )
        if not isinstance(require_post_commit_integrity_check, bool):
            raise TypeError("require_post_commit_integrity_check must be a bool")
        if not require_post_commit_integrity_check:
            raise PermissionError("post_commit_integrity_check_mandatory: cannot disable post-commit UPKB integrity check")

        pv = _validate_nonempty_trimmed(policy_version, "policy_version")
        projs = frozenset(_validate_nonempty_trimmed(p, "allowed_project") for p in allowed_projects)
        if not projs:
            raise ValueError("allowed_projects must be non-empty")
        ops = frozenset(allowed_operation_kinds)
        if not ops or not ops.issubset(VALID_OPERATION_KINDS):
            raise ValueError(f"allowed_operation_kinds must be a non-empty subset of {sorted(VALID_OPERATION_KINDS)}")

        cross_skew = _validate_finite_num(
            max_cross_domain_clock_skew_s, "max_cross_domain_clock_skew_s", allow_zero=True
        )
        if cross_skew > _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S:
            raise ValueError(f"max_cross_domain_clock_skew_s {cross_skew} exceeds cap {_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S}")
        fut_skew = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
        if fut_skew > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(f"max_future_skew_s {fut_skew} exceeds cap {_MAX_ALLOWED_FUTURE_SKEW_S}")
        max_auth_age = _validate_finite_num(max_authorization_age_s, "max_authorization_age_s", allow_zero=False)

        canonical = {
            "contract": "factory.w5.publication-policy",
            "contract_version": 1,
            "policy_version": pv,
            "allowed_projects": sorted(projs),
            "allowed_operation_kinds": sorted(ops),
            "max_cross_domain_clock_skew_s": cross_skew,
            "max_future_skew_s": fut_skew,
            "max_authorization_age_s": max_auth_age,
            "require_post_commit_integrity_check": True,
            "trust_tier": trust_tier,
            "external_anti_rollback": False,
        }
        digest = jcs_sha256(canonical)

        object.__setattr__(self, "_policy_version", pv)
        object.__setattr__(self, "_allowed_projects", projs)
        object.__setattr__(self, "_allowed_operation_kinds", ops)
        object.__setattr__(self, "_max_cross_domain_clock_skew_s", cross_skew)
        object.__setattr__(self, "_max_future_skew_s", fut_skew)
        object.__setattr__(self, "_max_authorization_age_s", max_auth_age)
        object.__setattr__(self, "_require_post_commit_integrity_check", True)
        object.__setattr__(self, "_trust_tier", trust_tier)
        object.__setattr__(self, "_external_anti_rollback", False)
        object.__setattr__(self, "_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"PublicationPolicy is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"PublicationPolicy is immutable; cannot delete attribute {name!r}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def allowed_projects(self) -> frozenset[str]:
        return self._allowed_projects

    @property
    def allowed_operation_kinds(self) -> frozenset[str]:
        return self._allowed_operation_kinds

    @property
    def max_cross_domain_clock_skew_s(self) -> float:
        return self._max_cross_domain_clock_skew_s

    @property
    def max_future_skew_s(self) -> float:
        return self._max_future_skew_s

    @property
    def max_authorization_age_s(self) -> float:
        return self._max_authorization_age_s

    @property
    def require_post_commit_integrity_check(self) -> bool:
        return self._require_post_commit_integrity_check

    @property
    def trust_tier(self) -> str:
        return self._trust_tier

    @property
    def external_anti_rollback(self) -> bool:
        return self._external_anti_rollback

    @property
    def digest(self) -> str:
        return self._digest


class W5S5BridgeExecutorContext:
    """Constructor-bound Bridge Executor context with exclusive internal monotonic clock & mandatory staging."""

    def __init__(
        self,
        *,
        bridge_executor_id: str,
        bridge_executor_private_key_seed_hex: str,
        trust_bundle: W5S5TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        publication_policy: PublicationPolicy,
        proposal_policy: ProposalPolicy,
        verification_gate_policy: VerificationGatePolicy,
        expected_critic_policy_digest: str,
        expected_critic_code_revision: str,
        expected_evaluator_config_digest: str,
        staging_store: W5S5PublicationStagingStore,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        self._bridge_executor_id = validate_canonical_agent_id(
            bridge_executor_id, "bridge_executor_id", forbid_placeholders=True
        )
        self._seed_hex = _validate_lower_hex(
            bridge_executor_private_key_seed_hex, _SHA256_LOWER_RE, "bridge_executor_private_key_seed_hex"
        )
        self._pubkey_hex = _ed25519_public_key_from_seed(bytes.fromhex(self._seed_hex)).hex()
        self._bridge_executor_key_id = derive_key_id(self._pubkey_hex)

        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle")
        if not isinstance(publication_policy, PublicationPolicy):
            raise TypeError("publication_policy must be a PublicationPolicy")
        if not isinstance(proposal_policy, ProposalPolicy):
            raise TypeError("proposal_policy must be a ProposalPolicy")
        if not isinstance(verification_gate_policy, VerificationGatePolicy):
            raise TypeError("verification_gate_policy must be a VerificationGatePolicy")
        if not isinstance(staging_store, W5S5PublicationStagingStore):
            raise TypeError("staging_store is mandatory and must be a W5S5PublicationStagingStore")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if proposal_policy.required_approval_policy_digest != publication_policy.digest:
            raise PermissionError(
                "approval_policy_digest_mismatch: proposal_policy.required_approval_policy_digest != publication_policy.digest"
            )

        self._trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._publication_policy = publication_policy
        self._proposal_policy = proposal_policy
        self._verification_gate_policy = verification_gate_policy
        self._expected_critic_policy_digest = _validate_lower_hex(
            expected_critic_policy_digest, _SHA256_LOWER_RE, "expected_critic_policy_digest"
        )
        self._expected_critic_code_revision = _validate_lower_hex(
            expected_critic_code_revision, _GIT_SHA40_LOWER_RE, "expected_critic_code_revision"
        )
        self._expected_evaluator_config_digest = _validate_lower_hex(
            expected_evaluator_config_digest, _SHA256_LOWER_RE, "expected_evaluator_config_digest"
        )
        self._staging_store = staging_store
        self._clock = clock
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: datetime | None = None

    @property
    def bridge_executor_id(self) -> str:
        return self._bridge_executor_id

    @property
    def bridge_executor_key_id(self) -> str:
        return self._bridge_executor_key_id

    @property
    def staging_store(self) -> W5S5PublicationStagingStore:
        return self._staging_store

    @property
    def publication_policy(self) -> PublicationPolicy:
        return self._publication_policy

    @property
    def trust_bundle(self) -> W5S5TrustBundle:
        return self._trust_bundle

    def read_trusted_clock(self) -> tuple[str, datetime]:
        try:
            raw = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: Bridge clock callback failed: {exc}") from exc
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError("trusted_clock_unavailable: Bridge clock returned empty/non-string timestamp")
        try:
            dt = _parse_iso_utc(raw.strip(), "trusted_clock")
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: invalid timestamp {raw!r}: {exc}") from exc
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError(
                f"clock_regression: Bridge clock moved backwards from {self._last_clock_dt.isoformat()} to {dt.isoformat()}"
            )
        self._last_clock_dt = dt
        return raw.strip(), dt

    def assert_local_bridge_trust(self) -> tuple[str, datetime]:
        now_ts, now_dt = self.read_trusted_clock()
        st_ep, st_seq = self._staging_store.get_trust_watermarks()
        min_ep = max(self._min_bundle_epoch, st_ep)
        min_seq = max(self._min_revocation_seq, st_seq)
        self._trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=min_ep,
            min_revocation_seq=min_seq,
            max_future_skew_seconds=self._publication_policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        pinned_pub = self._trust_bundle.resolve_bridge_executor_pubkey(
            bridge_executor_id=self._bridge_executor_id,
            key_id=self._bridge_executor_key_id,
        )
        if pinned_pub != self._pubkey_hex:
            raise PermissionError(
                "TRUST_ANCHOR_UNAUTHENTICATED: bridge_executor private key does not match externally pinned pubkey"
            )
        return now_ts, now_dt


# ---------------------------------------------------------------------------
# 4. Single-Use PublicationAuthorization v1 & PublicationReceipt v1 Helpers
# ---------------------------------------------------------------------------


def sign_publication_authorization(
    *,
    authorization_id: str,
    nonce: str,
    proposal_envelope: Mapping[str, Any],
    bridge_executor_id: str,
    publication_policy: PublicationPolicy,
    g5_proof_digest: str,
    g6_proof_digest: str,
    publication_authorizer_id: str,
    publication_authorizer_private_key_seed_hex: str,
    trust_bundle: W5S5TrustBundle,
    issued_at: str,
    expires_at: str,
    g5_epistemic_audit_passed: bool = True,
    g6_publication_safety_passed: bool = True,
    require_production_crypto: bool = False,
) -> Mapping[str, Any]:
    """Create an Ed25519-signed single-use `PublicationAuthorization v1` (Section 5.1)."""
    auth_id = _validate_nonempty_trimmed(authorization_id, "authorization_id")
    if not _AUTH_ID_RE.fullmatch(auth_id):
        raise ValueError(f"invalid authorization_id: {auth_id!r}")
    clean_nonce = _validate_lower_hex(nonce, _NONCE_HEX_RE, "nonce")
    if not isinstance(publication_policy, PublicationPolicy):
        raise TypeError("publication_policy must be a PublicationPolicy")
    if not isinstance(trust_bundle, W5S5TrustBundle):
        raise TypeError("trust_bundle must be a W5S5TrustBundle")
    if g5_epistemic_audit_passed is not True or g6_publication_safety_passed is not True:
        raise PermissionError("g5_or_g6_unproven: PublicationAuthorization requires G5 and G6 gates passed")

    env = _unfreeze_for_json(proposal_envelope)
    bridge_id = validate_canonical_agent_id(bridge_executor_id, "bridge_executor_id", forbid_placeholders=True)
    pub_auth_id = validate_canonical_agent_id(
        publication_authorizer_id, "publication_authorizer_id", forbid_placeholders=True
    )
    seed = _validate_lower_hex(
        publication_authorizer_private_key_seed_hex, _SHA256_LOWER_RE, "publication_authorizer_private_key_seed_hex"
    )
    pub_hex = _ed25519_public_key_from_seed(bytes.fromhex(seed)).hex()
    key_id = derive_key_id(pub_hex)
    g5_sha = _validate_lower_hex(g5_proof_digest, _SHA256_LOWER_RE, "g5_proof_digest")
    g6_sha = _validate_lower_hex(g6_proof_digest, _SHA256_LOWER_RE, "g6_proof_digest")

    iss_dt = _parse_iso_utc(issued_at, "issued_at")
    exp_dt = _parse_iso_utc(expires_at, "expires_at")
    if exp_dt <= iss_dt:
        raise ValueError("PublicationAuthorization expires_at must be strictly after issued_at")

    unsigned: dict[str, Any] = {
        "contract": "factory.w5.publication-authorization",
        "contract_version": 1,
        "authorization_id": auth_id,
        "nonce": clean_nonce,
        "project_id": str(env["project_id"]),
        "research_task_id": str(env["research_task_id"]),
        "proposal_id": str(env["proposal_id"]),
        "proposal_jcs_sha256": str(env["proposal_jcs_sha256"]),
        "proposal_canonical_sha256": str(env["proposal_canonical_sha256"]),
        "proposal_envelope_digest": jcs_sha256(env),
        "attestation_id": str(env["attestation_id"]),
        "attestation_jcs_sha256": str(env["attestation_jcs_sha256"]),
        "evidence_digest": str(env["evidence_digest"]),
        "operation_kind": str(env["operation_kind"]),
        "expected_active_version": int(env["expected_active_version"]),
        "expected_active_assertion_id": env["expected_active_assertion_id"],
        "g5_epistemic_audit_passed": True,
        "g5_proof_digest": g5_sha,
        "g6_publication_safety_passed": True,
        "g6_proof_digest": g6_sha,
        "bridge_executor_id": bridge_id,
        "publication_policy_digest": publication_policy.digest,
        "publication_authorizer_id": pub_auth_id,
        "publication_authorizer_key_id": key_id,
        "trust_bundle_version": trust_bundle.trust_bundle_version,
        "trust_bundle_epoch": trust_bundle.trust_bundle_epoch,
        "revocation_snapshot_seq": trust_bundle.revocation_snapshot_seq,
        "issued_at": issued_at.strip(),
        "expires_at": expires_at.strip(),
        "signature_algorithm": "Ed25519",
    }
    sig = _ed25519_sign_payload(
        seed,
        _domain_signing_bytes(DOMAIN_PUBLICATION_AUTHORIZATION_V1, unsigned),
        require_production_crypto=require_production_crypto,
    )
    signed = dict(unsigned)
    signed["signature"] = sig
    return _deep_freeze(signed)


def _verify_publication_authorization_at(
    *,
    publication_authorization: Any,
    expected_proposal_envelope: Mapping[str, Any],
    expected_bridge_executor_id: str,
    publication_policy: PublicationPolicy,
    trust_bundle: W5S5TrustBundle,
    trusted_clock_dt: datetime,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    if not isinstance(publication_authorization, Mapping):
        raise PermissionError("missing_separate_authorization: PublicationAuthorization v1 must be a JSON object")
    auth = _unfreeze_for_json(publication_authorization)
    try:
        _validate_exact_keys(auth, _PUB_AUTH_KEYS, "publication_authorization")
    except ValueError as exc:
        raise PermissionError(f"invalid_publication_authorization: {exc}") from exc

    if (
        auth["contract"] != "factory.w5.publication-authorization"
        or auth["contract_version"] != 1
        or auth["signature_algorithm"] != "Ed25519"
    ):
        raise PermissionError("invalid_publication_authorization: wrong contract/version/signature_algorithm")
    if auth["g5_epistemic_audit_passed"] is not True or auth["g6_publication_safety_passed"] is not True:
        raise PermissionError("g5_or_g6_unproven: G5 and G6 proofs must both be True")
    _validate_lower_hex(auth["g5_proof_digest"], _SHA256_LOWER_RE, "g5_proof_digest")
    _validate_lower_hex(auth["g6_proof_digest"], _SHA256_LOWER_RE, "g6_proof_digest")
    auth_id = _validate_nonempty_trimmed(auth["authorization_id"], "authorization_id")
    if not _AUTH_ID_RE.fullmatch(auth_id):
        raise PermissionError(f"invalid_publication_authorization: bad authorization_id {auth_id!r}")
    _validate_lower_hex(auth["nonce"], _NONCE_HEX_RE, "nonce")

    pub_auth_id = validate_canonical_agent_id(
        auth["publication_authorizer_id"], "publication_authorizer_id", forbid_placeholders=True
    )
    pub_auth_kid = _validate_lower_hex(
        auth["publication_authorizer_key_id"], _SHA256_LOWER_RE, "publication_authorizer_key_id"
    )
    sig = _validate_lower_hex(auth["signature"], _ED25519_SIG_LOWER_RE, "publication_authorization.signature")
    pinned_pub = trust_bundle.resolve_publication_authorizer_pubkey(
        publication_authorizer_id=pub_auth_id,
        key_id=pub_auth_kid,
        authorization_id=auth_id,
    )
    unsigned = {k: v for k, v in auth.items() if k != "signature"}
    if not _ed25519_verify_payload(
        pinned_pub,
        _domain_signing_bytes(DOMAIN_PUBLICATION_AUTHORIZATION_V1, unsigned),
        sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("invalid_publication_authorization_signature: Ed25519 verification failed")

    # Exact target & policy bindings
    env = _unfreeze_for_json(expected_proposal_envelope)
    if (
        auth["project_id"] != env["project_id"]
        or auth["research_task_id"] != env["research_task_id"]
        or auth["proposal_id"] != env["proposal_id"]
        or auth["proposal_jcs_sha256"] != env["proposal_jcs_sha256"]
        or auth["proposal_canonical_sha256"] != env["proposal_canonical_sha256"]
        or auth["proposal_envelope_digest"] != jcs_sha256(env)
        or auth["attestation_id"] != env["attestation_id"]
        or auth["attestation_jcs_sha256"] != env["attestation_jcs_sha256"]
        or auth["evidence_digest"] != env["evidence_digest"]
        or auth["operation_kind"] != env["operation_kind"]
        or auth["expected_active_version"] != env["expected_active_version"]
        or auth["expected_active_assertion_id"] != env["expected_active_assertion_id"]
    ):
        raise PermissionError("publication_authorization_binding_mismatch: authorization does not match proposal/attestation")

    if auth["bridge_executor_id"] != expected_bridge_executor_id:
        raise PermissionError(
            f"bridge_executor_mismatch: authorization targeted {auth['bridge_executor_id']!r}, "
            f"got {expected_bridge_executor_id!r}"
        )
    if auth["publication_policy_digest"] != publication_policy.digest:
        raise PermissionError("publication_policy_digest_mismatch")

    # Causal & freshness timestamp checks
    iss_dt = _parse_iso_utc(str(auth["issued_at"]), "publication_authorization.issued_at")
    exp_dt = _parse_iso_utc(str(auth["expires_at"]), "publication_authorization.expires_at")
    prop_created_dt = _parse_iso_utc(str(env["created_at"]), "proposal.created_at")
    if exp_dt <= iss_dt:
        raise PermissionError("publication_authorization_invalid_expiry")
    if (prop_created_dt - iss_dt).total_seconds() > publication_policy.max_cross_domain_clock_skew_s:
        raise PermissionError(
            "causal_timestamp_violation: PublicationAuthorization.issued_at precedes proposal.created_at"
        )
    if (iss_dt - trusted_clock_dt).total_seconds() > publication_policy.max_future_skew_s:
        raise PermissionError("publication_authorization_future_timestamp")
    if trusted_clock_dt > exp_dt:
        raise PermissionError("publication_authorization_expired")
    if (trusted_clock_dt - iss_dt).total_seconds() > publication_policy.max_authorization_age_s:
        raise PermissionError("publication_authorization_stale")
    return auth


class PublicationReceiptVerifier:
    """Independent verifier for Ed25519-signed `PublicationReceipt v1` with exclusive internal clock."""

    def __init__(
        self,
        *,
        trust_bundle: W5S5TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        clock: Callable[[], str] = _utc_now_iso,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle")
        if not callable(clock):
            raise TypeError("clock must be callable")
        self._trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._clock = clock
        self._require_production_crypto = bool(require_production_crypto)

    def verify(self, *, receipt: Mapping[str, Any]) -> Mapping[str, Any]:
        """Verify Ed25519-signed `PublicationReceipt v1` using exclusive internal clock (zero caller time override)."""
        now_ts = self._clock()
        self._trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            require_production_crypto=self._require_production_crypto,
        )
        if not isinstance(receipt, Mapping):
            raise PermissionError("publication_receipt must be a JSON object")
        rec = _unfreeze_for_json(receipt)
        try:
            _validate_exact_keys(rec, _PUB_RECEIPT_KEYS, "publication_receipt")
        except ValueError as exc:
            raise PermissionError(f"invalid_publication_receipt: {exc}") from exc
        if (
            rec["contract"] != "factory.w5.publication-receipt"
            or rec["contract_version"] != 1
            or rec["signature_algorithm"] != "Ed25519"
        ):
            raise PermissionError("invalid_publication_receipt: wrong contract/version/signature_algorithm")
        bid = validate_canonical_agent_id(rec["bridge_executor_id"], "bridge_executor_id", forbid_placeholders=True)
        bkid = _validate_lower_hex(rec["bridge_executor_key_id"], _SHA256_LOWER_RE, "bridge_executor_key_id")
        sig = _validate_lower_hex(rec["signature"], _ED25519_SIG_LOWER_RE, "publication_receipt.signature")
        pub = self._trust_bundle.resolve_bridge_executor_pubkey(bridge_executor_id=bid, key_id=bkid)
        unsigned = {k: v for k, v in rec.items() if k != "signature"}
        if not _ed25519_verify_payload(
            pub,
            _domain_signing_bytes(DOMAIN_PUBLICATION_RECEIPT_V1, unsigned),
            sig,
            require_production_crypto=self._require_production_crypto,
        ):
            raise PermissionError("invalid_publication_receipt_signature: Ed25519 verification failed")
        return _deep_freeze(rec)


def verify_publication_receipt(
    *,
    receipt: Mapping[str, Any],
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    require_production_crypto: bool = False,
) -> Mapping[str, Any]:
    """One-shot independent verification helper using the live internal UTC clock (zero caller time override)."""
    return PublicationReceiptVerifier(
        trust_bundle=trust_bundle,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        clock=_utc_now_iso,
        require_production_crypto=require_production_crypto,
    ).verify(receipt=receipt)


# ---------------------------------------------------------------------------
# 5. Result Dataclasses & Three-Phase Crash-Safe T11 Bridge Execution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W5S5PublicationResult:
    proposal_id: str
    authorization_id: str
    t11_idempotency_key: str
    operation_kind: str
    published_assertion_id: str
    published_version: int
    superseded_assertion_id: str | None
    upkb_research_id: str
    upkb_claim_id: str
    upkb_source_ids: tuple[str, ...]
    upkb_evidence_ids: tuple[str, ...]
    upkb_world_event_id: str
    upkb_world_event_hash: str
    publication_receipt: Mapping[str, Any]
    integrity_report: UPKBWorldIntegrityReport
    replayed: bool


@dataclass(frozen=True)
class W5S5CrashRecoveryReport:
    scanned_inflight: int
    aborted_burned_ids: tuple[str, ...]
    finalized_published_ids: tuple[str, ...]
    recovered_receipts: tuple[Mapping[str, Any], ...]


def _sign_publication_receipt(
    *,
    ctx: W5S5BridgeExecutorContext,
    project_id: str,
    research_task_id: str,
    proposal_id: str,
    authorization_id: str,
    t11_idempotency_key: str,
    operation_kind: str,
    published_assertion_id: str,
    published_version: int,
    superseded_assertion_id: str | None,
    upkb_research_id: str,
    upkb_claim_id: str,
    upkb_source_ids: list[str],
    upkb_evidence_ids: list[str],
    upkb_world_event_id: str,
    upkb_world_event_hash: str,
    proposal_author_id: str,
    critic_id: str,
    verifier_agent_id: str,
    publication_authorizer_id: str,
    published_at: str,
) -> dict[str, Any]:
    rec_seed = jcs_sha256(
        {
            "t11_idempotency_key": t11_idempotency_key,
            "published_assertion_id": published_assertion_id,
            "upkb_world_event_hash": upkb_world_event_hash,
            "authorization_id": authorization_id,
            "bridge_executor_id": ctx.bridge_executor_id,
        }
    )
    unsigned: dict[str, Any] = {
        "contract": "factory.w5.publication-receipt",
        "contract_version": 1,
        "receipt_id": f"PR-{rec_seed[:16].upper()}",
        "project_id": project_id,
        "research_task_id": research_task_id,
        "proposal_id": proposal_id,
        "authorization_id": authorization_id,
        "idempotency_key": t11_idempotency_key,
        "operation_kind": operation_kind,
        "published_assertion_id": published_assertion_id,
        "published_version": int(published_version),
        "superseded_assertion_id": superseded_assertion_id,
        "upkb_research_id": upkb_research_id,
        "upkb_claim_id": upkb_claim_id,
        "upkb_source_ids": list(upkb_source_ids),
        "upkb_evidence_ids": list(upkb_evidence_ids),
        "upkb_world_event_id": upkb_world_event_id,
        "upkb_world_event_hash": upkb_world_event_hash,
        "proposal_author_id": proposal_author_id,
        "critic_id": critic_id,
        "verifier_agent_id": verifier_agent_id,
        "publication_authorizer_id": publication_authorizer_id,
        "bridge_executor_id": ctx.bridge_executor_id,
        "bridge_executor_key_id": ctx.bridge_executor_key_id,
        "published_at": published_at,
        "signature_algorithm": "Ed25519",
    }
    sig = _ed25519_sign_payload(
        ctx._seed_hex,
        _domain_signing_bytes(DOMAIN_PUBLICATION_RECEIPT_V1, unsigned),
        require_production_crypto=ctx._require_production_crypto,
    )
    signed = dict(unsigned)
    signed["signature"] = sig
    return signed


def _compute_canonical_publish_digest(
    *,
    project_id: str,
    research_task_id: str,
    proposal_id: str,
    proposal_jcs_sha256: str,
    proposal_canonical_sha256: str,
    proposal_envelope_digest: str,
    operation_kind: str,
    expected_active_version: int,
    expected_active_assertion_id: str | None,
    attestation_id: str,
    attestation_jcs_sha256: str,
    evidence_digest: str,
) -> str:
    """Deterministic digest of the exact T11 publication intent (independent of transient authorization_id/nonce)."""
    return jcs_sha256(
        {
            "project_id": project_id,
            "research_task_id": research_task_id,
            "proposal_id": proposal_id,
            "proposal_jcs_sha256": proposal_jcs_sha256,
            "proposal_canonical_sha256": proposal_canonical_sha256,
            "proposal_envelope_digest": proposal_envelope_digest,
            "operation_kind": operation_kind,
            "expected_active_version": int(expected_active_version),
            "expected_active_assertion_id": expected_active_assertion_id,
            "attestation_id": attestation_id,
            "attestation_jcs_sha256": attestation_jcs_sha256,
            "evidence_digest": evidence_digest,
        }
    )


def _check_t11_pairwise_role_disjointness(
    *,
    pub_auth_id: str,
    bridge_executor_id: str,
    proposal_author_id: str,
    decision_envelope: Mapping[str, Any],
    research_task: Mapping[str, Any],
    hypothesis_set: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    manifest: Mapping[str, Any],
    recording_provenance: Mapping[str, Any],
    extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str],
) -> None:
    """Enforce Section 3.1 / S5-SEC-04 / S5-SEC-05 pairwise role disjointness for Publication Authorizer & Bridge Executor."""
    id_proof = decision_envelope.get("identity_disjointness_proof") or {}
    upstream_roles: dict[str, str] = {
        "proposal_author": proposal_author_id,
        "planner": str(research_task.get("created_by", "")),
        "hypothesis_author": str(hypothesis_set.get("author_id", "")),
        "executor": str(execution_receipt.get("executor_id", "")),
        "attestor": str(manifest.get("attestor_id", "")),
        "recording_actor": str(recording_provenance.get("recording_actor_id", "")),
    }
    if isinstance(id_proof, Mapping):
        for k in (
            "verifier_agent_id",
            "critic_agent_id",
            "executor_agent_id",
            "author_agent_id",
            "planner_agent_id",
            "attestor_agent_id",
            "provenance_issuer_id",
            "recording_actor_id",
        ):
            if isinstance(id_proof.get(k), str):
                upstream_roles[f"s4.{k}"] = str(id_proof[k])
        for i, sa in enumerate(id_proof.get("source_actor_ids", ()) or ()):
            if isinstance(sa, str):
                upstream_roles[f"s4.source_actor[{i}]"] = sa
    for i, ex in enumerate(extra_upstream_participant_ids):
        if isinstance(ex, str):
            upstream_roles[f"extra[{i}]"] = ex

    pa_low = pub_auth_id.lower()
    be_low = bridge_executor_id.lower()
    if pa_low == be_low:
        raise PermissionError(
            f"self_approval_forbidden: publication_authorizer {pub_auth_id!r} cannot equal bridge_executor {bridge_executor_id!r}"
        )
    for label, other in upstream_roles.items():
        olow = other.strip().lower()
        if not olow:
            continue
        if pa_low == olow:
            raise PermissionError(
                f"self_approval_forbidden: publication_authorizer {pub_auth_id!r} collides with {label}={other!r}"
            )
        if be_low == olow:
            raise PermissionError(
                f"bridge_role_collision: bridge_executor {bridge_executor_id!r} collides with {label}={other!r}"
            )


def _execute_t11_publish_via_bridge(
    *,
    upkb_db_path: Path | str,
    bridge_allowed_projects: frozenset[str],
    executor_ctx: W5S5BridgeExecutorContext,
    knowledge_write_proposal: Mapping[str, Any],
    proposal_envelope: Mapping[str, Any],
    publication_authorization: Mapping[str, Any],
    decision_envelope: Mapping[str, Any],
    verification_attestation: Mapping[str, Any],
    research_task: Mapping[str, Any],
    hypothesis_set: Mapping[str, Any],
    evidence_bundle: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    manifest: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    raw_provenance_receipt: str,
    telemetry_envelope: Mapping[str, Any],
    source_actor_provenance: Mapping[str, Any],
    recording_provenance: Mapping[str, Any],
    critic_report: Mapping[str, Any],
    critic_review_envelope: Mapping[str, Any],
    expected_input_digest: str,
    expected_output_digest: str,
    input_artifacts: Mapping[str, bytes] | None = None,
    output_artifacts: Mapping[str, bytes] | None = None,
    expected_prebound_critic_id: str | None = None,
    extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
    task_evidence_v2_context: Any = None,
    _crash_hook_before_upkb_commit: Callable[[], None] | None = None,
    _crash_hook_after_upkb_commit: Callable[[], None] | None = None,
) -> W5S5PublicationResult:
    """Execute full three-phase crash-safe `T11` publication into authoritative UPKB SQL Core (`0001–0006`)."""
    if not isinstance(executor_ctx, W5S5BridgeExecutorContext):
        raise TypeError("executor_ctx must be a W5S5BridgeExecutorContext")

    # Step 1: Exclusive internal Bridge clock + TrustBundle + Bridge Executor pin verification
    now_ts, now_dt = executor_ctx.assert_local_bridge_trust()

    # Step 2: Independently re-verify T10 proposal & envelope (mandatory active staging membership!)
    prop_verifier = ProposalEnvelopeVerifier(
        trust_bundle=executor_ctx._trust_bundle,
        pinned_trust_root_pubkeys=executor_ctx._pinned_roots,
        policy=executor_ctx._proposal_policy,
        staging_store=executor_ctx._staging_store,
        clock=lambda: now_ts,
        min_bundle_epoch=executor_ctx._min_bundle_epoch,
        min_revocation_seq=executor_ctx._min_revocation_seq,
        require_production_crypto=executor_ctx._require_production_crypto,
    )
    verified_prop = prop_verifier.verify(
        knowledge_write_proposal=knowledge_write_proposal,
        proposal_envelope=proposal_envelope,
        evidence_bundle=evidence_bundle,
        verification_attestation=verification_attestation,
    )
    prop = _unfreeze_for_json(verified_prop.knowledge_write_proposal)
    env = _unfreeze_for_json(verified_prop.proposal_envelope)

    project_id = verified_prop.project_id
    if project_id not in bridge_allowed_projects or project_id not in executor_ctx._publication_policy.allowed_projects:
        raise PermissionError(f"access_denied: project {project_id!r} outside allowed_projects")
    op_kind = verified_prop.operation_kind
    if op_kind not in executor_ctx._publication_policy.allowed_operation_kinds:
        raise PermissionError(f"unallowlisted_operation_kind: {op_kind!r} disallowed by PublicationPolicy")

    # Step 3: Independently re-verify single-use PublicationAuthorization v1
    auth = _verify_publication_authorization_at(
        publication_authorization=publication_authorization,
        expected_proposal_envelope=env,
        expected_bridge_executor_id=executor_ctx.bridge_executor_id,
        publication_policy=executor_ctx._publication_policy,
        trust_bundle=executor_ctx._trust_bundle,
        trusted_clock_dt=now_dt,
        require_production_crypto=executor_ctx._require_production_crypto,
    )
    authorization_id = str(auth["authorization_id"])
    authorization_digest = jcs_sha256(auth)
    nonce = str(auth["nonce"])
    pub_auth_id = str(auth["publication_authorizer_id"])

    # Step 4: Independently re-verify full upstream S1-S4 chain (VERIFIED_PROPOSAL mandatory!)
    s4_verifier = VerificationDecisionVerifier(
        trust_bundle=executor_ctx._trust_bundle.s4_trust_bundle,
        pinned_trust_root_pubkeys=executor_ctx._pinned_roots,
        policy=executor_ctx._verification_gate_policy,
        expected_critic_policy_digest=executor_ctx._expected_critic_policy_digest,
        expected_critic_code_revision=executor_ctx._expected_critic_code_revision,
        expected_evaluator_config_digest=executor_ctx._expected_evaluator_config_digest,
        clock=lambda: now_ts,
        min_bundle_epoch=1,
        min_revocation_seq=1,
        require_production_crypto=executor_ctx._require_production_crypto,
    )
    verified_s4 = s4_verifier.verify(
        decision_envelope=decision_envelope,
        verification_attestation=verification_attestation,
        research_task=research_task,
        hypothesis_set=hypothesis_set,
        evidence_bundle=evidence_bundle,
        experiment_spec=experiment_spec,
        manifest=manifest,
        execution_receipt=execution_receipt,
        raw_provenance_receipt=raw_provenance_receipt,
        telemetry_envelope=telemetry_envelope,
        source_actor_provenance=source_actor_provenance,
        recording_provenance=recording_provenance,
        critic_report=critic_report,
        critic_review_envelope=critic_review_envelope,
        expected_input_digest=expected_input_digest,
        expected_output_digest=expected_output_digest,
        input_artifacts=input_artifacts,
        output_artifacts=output_artifacts,
        expected_prebound_critic_id=expected_prebound_critic_id,
        extra_upstream_participant_ids=extra_upstream_participant_ids,
        task_evidence_v2_context=task_evidence_v2_context,
    )
    if (
        verified_s4.decision_kind != "VERIFIED_PROPOSAL"
        or verified_s4.verdict != "VERIFIED"
        or verified_s4.epistemic_outcome != "VERIFIED"
        or verified_s4.critic_recommendation != "APPROVE_FOR_VERIFICATION"
        or verified_s4.verification_attestation is None
    ):
        raise PermissionError("s4_not_verified: T11 requires verified S4 VERIFIED_PROPOSAL")

    att = _unfreeze_for_json(verified_s4.verification_attestation)
    dec_env = _unfreeze_for_json(verified_s4.decision_envelope)
    rt_plain = _unfreeze_for_json(research_task)
    eb_plain = _unfreeze_for_json(evidence_bundle)
    es_plain = _unfreeze_for_json(experiment_spec)
    er_plain = _unfreeze_for_json(execution_receipt)
    cr_env_plain = _unfreeze_for_json(critic_review_envelope)

    # Cross-check upstream digests against signed proposal envelope
    if (
        jcs_sha256(rt_plain) != env["research_task_digest"]
        or jcs_sha256(eb_plain) != env["evidence_bundle_digest"]
        or jcs_sha256(es_plain) != env["experiment_spec_digest"]
        or jcs_sha256(er_plain) != env["execution_receipt_digest"]
        or jcs_sha256(dec_env) != env["verification_decision_envelope_digest"]
        or jcs_sha256(att) != env["attestation_jcs_sha256"]
    ):
        raise PermissionError("upstream_digest_mismatch: upstream artifacts do not match signed proposal envelope")

    # Step 5: Full pairwise role disjointness (S5-SEC-04, S5-SEC-05)
    _check_t11_pairwise_role_disjointness(
        pub_auth_id=pub_auth_id,
        bridge_executor_id=executor_ctx.bridge_executor_id,
        proposal_author_id=verified_prop.proposal_author_id,
        decision_envelope=dec_env,
        research_task=rt_plain,
        hypothesis_set=_unfreeze_for_json(hypothesis_set),
        execution_receipt=er_plain,
        manifest=_unfreeze_for_json(manifest),
        recording_provenance=_unfreeze_for_json(recording_provenance),
        extra_upstream_participant_ids=extra_upstream_participant_ids,
    )

    # Step 6: Pre-commit UPKB integrity & exact 57-object DDL verification (before opening write txn!)
    pre_integrity = verify_upkb_world_integrity(
        upkb_db_path,
        project_id=project_id,
        trust_bundle=executor_ctx._trust_bundle,
    )
    _ = pre_integrity

    # Step 7: Deterministic T11 identifiers & canonical publish digest
    t11_idem_key = compute_w5_t11_idempotency_key(
        research_task_id=verified_prop.research_task_id,
        proposal_id=verified_prop.proposal_id,
    )
    canonical_pub_digest = _compute_canonical_publish_digest(
        project_id=project_id,
        research_task_id=verified_prop.research_task_id,
        proposal_id=verified_prop.proposal_id,
        proposal_jcs_sha256=verified_prop.proposal_jcs_sha256,
        proposal_canonical_sha256=verified_prop.proposal_canonical_sha256,
        proposal_envelope_digest=verified_prop.envelope_digest,
        operation_kind=op_kind,
        expected_active_version=verified_prop.expected_active_version,
        expected_active_assertion_id=verified_prop.expected_active_assertion_id,
        attestation_id=verified_prop.attestation_id,
        attestation_jcs_sha256=str(env["attestation_jcs_sha256"]),
        evidence_digest=verified_prop.evidence_digest,
    )

    # Phase 1: Staging Reserve (`BEGIN IMMEDIATE` on W5S5PublicationStagingStore)
    reserve_status, replayed_receipt = executor_ctx._staging_store.reserve_publication_inflight(
        authorization_id=authorization_id,
        nonce=nonce,
        t11_idempotency_key=t11_idem_key,
        proposal_id=verified_prop.proposal_id,
        project_id=project_id,
        canonical_publish_digest=canonical_pub_digest,
        reserved_at=now_ts,
        bundle_epoch=executor_ctx._trust_bundle.trust_bundle_epoch,
        revocation_seq=executor_ctx._trust_bundle.revocation_snapshot_seq,
    )
    if reserve_status == "REPLAYED_PUBLISHED":
        assert replayed_receipt is not None
        post_rep = verify_upkb_world_integrity(
            upkb_db_path,
            project_id=project_id,
            trust_bundle=executor_ctx._trust_bundle,
        )
        return W5S5PublicationResult(
            proposal_id=str(replayed_receipt["proposal_id"]),
            authorization_id=str(replayed_receipt["authorization_id"]),
            t11_idempotency_key=str(replayed_receipt["idempotency_key"]),
            operation_kind=str(replayed_receipt["operation_kind"]),
            published_assertion_id=str(replayed_receipt["published_assertion_id"]),
            published_version=int(replayed_receipt["published_version"]),
            superseded_assertion_id=replayed_receipt["superseded_assertion_id"],
            upkb_research_id=str(replayed_receipt["upkb_research_id"]),
            upkb_claim_id=str(replayed_receipt["upkb_claim_id"]),
            upkb_source_ids=tuple(str(s) for s in replayed_receipt["upkb_source_ids"]),
            upkb_evidence_ids=tuple(str(e) for e in replayed_receipt["upkb_evidence_ids"]),
            upkb_world_event_id=str(replayed_receipt["upkb_world_event_id"]),
            upkb_world_event_hash=str(replayed_receipt["upkb_world_event_hash"]),
            publication_receipt=replayed_receipt,
            integrity_report=post_rep,
            replayed=True,
        )

    # Deterministic Section 5.3 identifiers
    assertion_id = (
        f"WA-W5-{jcs_sha256({'project_id': project_id, 'proposal_id': verified_prop.proposal_id, 'idempotency_key': t11_idem_key})[:16].upper()}"
    )
    research_id = f"RES-W5:{project_id}:{verified_prop.research_task_id}"
    claim_id = f"CLM-W5:{project_id}:{assertion_id}"
    world_event_id = f"W5-T11-PUB:{t11_idem_key}"
    world_event_type = (
        "w5_t11_knowledge_retracted" if op_kind == "COMPENSATE_RETRACT" else "w5_t11_knowledge_published"
    )
    cand = prop["assertion_candidate"]
    verifier_agent_id = str(att["verifier_agent_id"])
    verifier_key_id = str(att["verifier_key_id"])
    pinned_verifier_pub = executor_ctx._trust_bundle.s4_trust_bundle.resolve_verifier_pubkey(
        verifier_agent_id=verifier_agent_id,
        key_id=verifier_key_id,
        attestation_id=verified_prop.attestation_id,
    )
    critic_id = str(cr_env_plain["reviewer_identity"])
    sorted_sources = sorted(
        (dict(s) for s in eb_plain["sources"]),
        key=lambda s: str(s["source_id"]),
    )
    source_rows_plan: list[tuple[str, dict[str, Any]]] = []
    for src in sorted_sources:
        src_type = str(src["source_type"])
        if src_type not in _VALID_UPKB_SOURCE_TYPES:
            raise PermissionError(f"invalid_upkb_source_type: {src_type!r}")
        src_pk = f"SRC-W5:{jcs_sha256({'identity_version': 1, 'project_id': project_id, 'source_id': str(src['source_id']), 'canonical_uri': str(src['canonical_uri']), 'content_sha256': str(src['content_sha256'])})}"
        source_rows_plan.append((src_pk, src))
    upkb_source_ids = [pk for pk, _ in source_rows_plan]
    upkb_evidence_ids = [f"EV-W5:{project_id}:{assertion_id}:{i:03d}" for i in range(len(source_rows_plan))]

    # Phase 2: Authoritative Atomic Commit (`BEGIN IMMEDIATE` on authoritative UPKB)
    db_abs = _verify_parent_chain_no_symlinks(Path(str(upkb_db_path)))
    _verify_sqlite_sidecars_no_symlinks(db_abs, open_check=True)
    frozen_ddl, _ = _snapshot_and_self_verify_ddl_manifest(
        ddl_manifest=None,
        trust_bundle=executor_ctx._trust_bundle,
    )

    replayed_from_upkb = False
    retracted_prior_id: str | None = None
    event_hash = ""
    published_at = now_ts

    conn = sqlite3.connect(str(db_abs), timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("BEGIN IMMEDIATE;")
        try:
            # Verify 57-object DDL inside the exclusive write lock
            _verify_upkb_ddl_on_connection(conn, frozen_snapshot=frozen_ddl)

            # 1. Check transactional outbox for idempotent replay vs. digest conflict
            outbox_row = conn.execute(
                "SELECT payload_json, event_hash, occurred_at FROM world_events WHERE event_id = ?",
                (world_event_id,),
            ).fetchone()
            if outbox_row is not None:
                stored_payload = parse_strict_json(str(outbox_row[0]))
                if (
                    not isinstance(stored_payload, Mapping)
                    or str(stored_payload.get("canonical_publish_digest")) != canonical_pub_digest
                ):
                    raise PermissionError(
                        f"publication_idempotency_conflict: world_events {world_event_id!r} has conflicting digest"
                    )
                event_hash = str(outbox_row[1])
                published_at = str(outbox_row[2])
                retracted_prior_id = stored_payload.get("retracted_prior_assertion_id")
                replayed_from_upkb = True
                conn.execute("COMMIT;")
            else:
                # 2. Verify pre-existing project (NEVER auto-create projects!)
                proj_row = conn.execute(
                    "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
                ).fetchone()
                if proj_row is None:
                    raise PermissionError(
                        f"unknown_upkb_project: project {project_id!r} does not exist in authoritative UPKB"
                    )

                # 3. Verify pre-registered verifier in UPKB `agents` matching external pin (NEVER auto-create agents!)
                ag_row = conn.execute(
                    "SELECT agent_kind, trust_level, metadata_json FROM agents WHERE agent_id = ?",
                    (verifier_agent_id,),
                ).fetchone()
                if ag_row is None:
                    raise PermissionError(
                        f"unregistered_upkb_verifier: verifier {verifier_agent_id!r} not registered in UPKB agents"
                    )
                if str(ag_row[0]) != "verifier" or str(ag_row[1]) != "verified":
                    raise PermissionError(
                        f"untrusted_upkb_verifier: verifier {verifier_agent_id!r} has kind={ag_row[0]!r}, trust={ag_row[1]!r}"
                    )
                ag_meta = parse_strict_json(str(ag_row[2] or "{}"))
                if not isinstance(ag_meta, Mapping):
                    raise PermissionError(f"untrusted_upkb_verifier: invalid metadata_json for {verifier_agent_id!r}")
                if ag_meta.get("ed25519_key_revoked") is True:
                    raise PermissionError(
                        f"revoked_upkb_verifier: verifier {verifier_agent_id!r} marked revoked in UPKB agents"
                    )
                db_pub = ag_meta.get("ed25519_public_key_hex")
                if not isinstance(db_pub, str) or db_pub.strip().lower() != pinned_verifier_pub:
                    raise PermissionError(
                        f"verifier_pubkey_pin_mismatch: UPKB agents pubkey missing or != external pin for {verifier_agent_id!r}"
                    )

                # 4. Enforce Section 5.2 history & optimistic CAS revision rules
                subj = str(cand["subject"])
                pred = str(cand["predicate"])
                cnt_max = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(version), 0) FROM world_assertions "
                    "WHERE project_id = ? AND subject = ? AND predicate = ?",
                    (project_id, subj, pred),
                ).fetchone()
                existing_count, max_version = int(cnt_max[0]), int(cnt_max[1])

                retracted_prior_content_sha: str | None = None
                if op_kind == "ASSERT_NEW":
                    # P2-02: MUST have COUNT(*) == 0 AND MAX(version) == 0 (including retracted history!)
                    if existing_count != 0 or max_version != 0:
                        raise PermissionError(
                            f"expected_revision_conflict: ASSERT_NEW requires zero prior history for "
                            f"({project_id!r}, {subj!r}, {pred!r}), found count={existing_count}, max_version={max_version}"
                        )
                elif op_kind == "SUPERSEDE_REVISION":
                    if max_version != verified_prop.expected_active_version:
                        raise PermissionError(
                            f"expected_revision_conflict: expected max_version={verified_prop.expected_active_version}, "
                            f"actual max_version={max_version}"
                        )
                    prior_row = conn.execute(
                        "SELECT assertion_id, status, superseded_by, "
                        "project_id, subject, predicate, object_value, layer, version, "
                        "confidence, uncertainty, source, method, valid_time, observed_time, evidence_sha256 "
                        "FROM world_assertions "
                        "WHERE project_id = ? AND subject = ? AND predicate = ? AND version = ?",
                        (project_id, subj, pred, verified_prop.expected_active_version),
                    ).fetchone()
                    if prior_row is None or str(prior_row[0]) != verified_prop.expected_active_assertion_id:
                        raise PermissionError(
                            f"expected_revision_conflict: expected prior assertion_id "
                            f"{verified_prop.expected_active_assertion_id!r} at version {verified_prop.expected_active_version}"
                        )
                    if str(prior_row[1]) != "retracted" and prior_row[2] is None:
                        retracted_prior_id = str(prior_row[0])
                        retracted_prior_content_sha = compute_upkb_assertion_content_sha256(
                            assertion_id=str(prior_row[0]),
                            project_id=str(prior_row[3]),
                            subject=str(prior_row[4]),
                            predicate=str(prior_row[5]),
                            object_value=str(prior_row[6]),
                            layer=str(prior_row[7]),
                            version=int(prior_row[8]),
                            confidence=float(prior_row[9]),
                            uncertainty=float(prior_row[10]),
                            source=str(prior_row[11]),
                            method=str(prior_row[12]),
                            valid_time=str(prior_row[13]),
                            observed_time=str(prior_row[14]),
                            evidence_sha256=str(prior_row[15]),
                        )
                elif op_kind == "COMPENSATE_RETRACT":
                    if max_version != verified_prop.expected_active_version:
                        raise PermissionError(
                            f"expected_revision_conflict: expected max_version={verified_prop.expected_active_version}, "
                            f"actual max_version={max_version}"
                        )
                    prior_row = conn.execute(
                        "SELECT assertion_id, status, superseded_by, "
                        "project_id, subject, predicate, object_value, layer, version, "
                        "confidence, uncertainty, source, method, valid_time, observed_time, evidence_sha256 "
                        "FROM world_assertions "
                        "WHERE project_id = ? AND subject = ? AND predicate = ? AND version = ?",
                        (project_id, subj, pred, verified_prop.expected_active_version),
                    ).fetchone()
                    if prior_row is None or str(prior_row[0]) != verified_prop.expected_active_assertion_id:
                        raise PermissionError(
                            f"expected_revision_conflict: expected active assertion_id "
                            f"{verified_prop.expected_active_assertion_id!r} at version {verified_prop.expected_active_version}"
                        )
                    if str(prior_row[1]) == "retracted" or prior_row[2] is not None:
                        raise PermissionError(
                            f"expected_revision_conflict: COMPENSATE_RETRACT target {prior_row[0]!r} is already retracted"
                        )
                    retracted_prior_id = str(prior_row[0])
                    retracted_prior_content_sha = compute_upkb_assertion_content_sha256(
                        assertion_id=str(prior_row[0]),
                        project_id=str(prior_row[3]),
                        subject=str(prior_row[4]),
                        predicate=str(prior_row[5]),
                        object_value=str(prior_row[6]),
                        layer=str(prior_row[7]),
                        version=int(prior_row[8]),
                        confidence=float(prior_row[9]),
                        uncertainty=float(prior_row[10]),
                        source=str(prior_row[11]),
                        method=str(prior_row[12]),
                        valid_time=str(prior_row[13]),
                        observed_time=str(prior_row[14]),
                        evidence_sha256=str(prior_row[15]),
                    )
                else:
                    raise PermissionError(f"unallowlisted_operation_kind: {op_kind!r}")

                # 5. Upsert `research` row (strictly checking project_id match if existing; zero auto-creation of agents)
                existing_res = conn.execute(
                    "SELECT project_id FROM research WHERE research_id = ?", (research_id,)
                ).fetchone()
                if existing_res is not None:
                    if str(existing_res[0]) != project_id:
                        raise PermissionError(
                            f"research_project_mismatch: existing research {research_id!r} belongs to {existing_res[0]!r}"
                        )
                    conn.execute(
                        "UPDATE research SET lifecycle_status = 'verified', confidence_status = 'VERIFIED', "
                        "updated_at = ? WHERE research_id = ?",
                        (published_at, research_id),
                    )
                else:
                    owner_candidate = str(rt_plain.get("created_by", "")).strip()
                    owner_exists = (
                        conn.execute("SELECT 1 FROM agents WHERE agent_id = ?", (owner_candidate,)).fetchone()
                        is not None
                        if owner_candidate
                        else False
                    )
                    owner_agent_id = owner_candidate if owner_exists else None
                    conn.execute(
                        "INSERT INTO research ("
                        "research_id, project_id, title, question, lifecycle_status, confidence_status, "
                        "owner_agent_id, created_at, updated_at, conclusions_json"
                        ") VALUES (?, ?, ?, ?, 'verified', 'VERIFIED', ?, ?, ?, '[]')",
                        (
                            research_id,
                            project_id,
                            f"W5 ResearchTask {verified_prop.research_task_id}",
                            str(rt_plain["question"]),
                            owner_agent_id,
                            str(rt_plain["created_at"]),
                            published_at,
                        ),
                    )
                res_after = conn.execute(
                    "SELECT research_id, project_id, title, question, lifecycle_status, confidence_status, "
                    "owner_agent_id, created_at, updated_at, conclusions_json "
                    "FROM research WHERE research_id = ?",
                    (research_id,),
                ).fetchone()
                assert res_after is not None
                research_row_sha256 = compute_upkb_research_row_sha256(
                    research_id=str(res_after[0]),
                    project_id=str(res_after[1]),
                    title=str(res_after[2]),
                    question=str(res_after[3]),
                    lifecycle_status=str(res_after[4]),
                    confidence_status=str(res_after[5]),
                    owner_agent_id=None if res_after[6] is None else str(res_after[6]),
                    created_at=str(res_after[7]),
                    updated_at=str(res_after[8]),
                    conclusions_json=str(res_after[9]),
                )

                # 6. Insert new `world_assertions` row (+ allowed one-way retraction on active prior row if applicable)
                wa_source = f"W5-EB:{env['evidence_bundle_id']}:{str(env['evidence_bundle_provenance_digest'])[:16]}"
                wa_method = f"w5_s5_t11:{op_kind}:{env['allowlisted_tool_id']}"
                conn.execute(
                    "INSERT INTO world_assertions ("
                    "assertion_id, project_id, subject, predicate, object_value, layer, status, "
                    "knowledge_category, version, confidence, uncertainty, source, method, "
                    "valid_time, observed_time, superseded_by, evidence_sha256"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                    (
                        assertion_id,
                        project_id,
                        subj,
                        pred,
                        str(cand["object_value"]),
                        str(cand["layer"]),
                        str(prop["target_status"]),
                        str(prop["target_category"]),
                        int(cand["version"]),
                        float(cand["confidence"]),
                        float(cand["uncertainty"]),
                        wa_source,
                        wa_method,
                        str(cand["valid_time"]),
                        str(cand["observed_time"]),
                        verified_prop.evidence_digest,
                    ),
                )
                if retracted_prior_id is not None:
                    conn.execute(
                        "UPDATE world_assertions "
                        "SET status = 'retracted', knowledge_category = 'retracted', superseded_by = ? "
                        "WHERE assertion_id = ?",
                        (assertion_id, retracted_prior_id),
                    )

                # 7. Insert content-addressed `sources[]`, `claims`, and `evidence[]` + compute full row digests
                source_row_sha256s: dict[str, str] = {}
                for src_pk, src in source_rows_plan:
                    origin = src.get("origin")
                    publisher = str(origin["kind"]) if isinstance(origin, Mapping) and origin.get("kind") else None
                    prov_json = json.dumps(
                        {
                            "evidence_bundle_id": str(env["evidence_bundle_id"]),
                            "evidence_bundle_digest": str(env["evidence_bundle_digest"]),
                            "evidence_bundle_provenance_digest": str(env["evidence_bundle_provenance_digest"]),
                            "source_actor_provenance_digest": str(env["source_actor_provenance_digest"]),
                            "original_source_id": str(src["source_id"]),
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    )
                    existing_src = conn.execute(
                        "SELECT source_id, project_id, source_type, canonical_uri, title, publisher, "
                        "observed_at, content_sha256, license_id, provenance_json "
                        "FROM sources WHERE source_id = ?",
                        (src_pk,),
                    ).fetchone()
                    if existing_src is not None:
                        if (
                            str(existing_src[1]) != project_id
                            or str(existing_src[2]) != str(src["source_type"])
                            or str(existing_src[3]) != str(src["canonical_uri"])
                            or str(existing_src[7]) != str(src["content_sha256"])
                            or existing_src[8] != src.get("license_id")
                        ):
                            raise PermissionError(
                                f"source_content_conflict: existing UPKB source {src_pk!r} conflicts with proposal"
                            )
                        source_row_sha256s[src_pk] = compute_upkb_source_row_sha256(
                            source_id=str(existing_src[0]),
                            project_id=str(existing_src[1]),
                            source_type=str(existing_src[2]),
                            canonical_uri=str(existing_src[3]),
                            title=str(existing_src[4]),
                            publisher=None if existing_src[5] is None else str(existing_src[5]),
                            observed_at=str(existing_src[6]),
                            content_sha256=str(existing_src[7]),
                            license_id=None if existing_src[8] is None else str(existing_src[8]),
                            provenance_json=str(existing_src[9]),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO sources ("
                            "source_id, project_id, source_type, canonical_uri, title, publisher, "
                            "observed_at, content_sha256, license_id, provenance_json"
                            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                src_pk,
                                project_id,
                                str(src["source_type"]),
                                str(src["canonical_uri"]),
                                str(src["source_id"]),
                                publisher,
                                str(src["observed_at"]),
                                str(src["content_sha256"]),
                                src.get("license_id"),
                                prov_json,
                            ),
                        )
                        source_row_sha256s[src_pk] = compute_upkb_source_row_sha256(
                            source_id=src_pk,
                            project_id=project_id,
                            source_type=str(src["source_type"]),
                            canonical_uri=str(src["canonical_uri"]),
                            title=str(src["source_id"]),
                            publisher=publisher,
                            observed_at=str(src["observed_at"]),
                            content_sha256=str(src["content_sha256"]),
                            license_id=None if src.get("license_id") is None else str(src.get("license_id")),
                            provenance_json=prov_json,
                        )

                claim_status = _STATUS_TO_UPKB_CLAIM_SECTION_5_3[str(prop["target_status"])]
                claim_statement = (
                    f"[{prop['target_category']}|v{int(cand['version'])}|{cand['layer']}] "
                    f"{subj}.{pred} = {cand['object_value']}"
                )
                conn.execute(
                    "INSERT INTO claims (claim_id, research_id, statement, status, confidence, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (claim_id, research_id, claim_statement, claim_status, float(cand["confidence"]), published_at),
                )
                claim_row_sha256 = compute_upkb_claim_row_sha256(
                    claim_id=claim_id,
                    research_id=research_id,
                    statement=claim_statement,
                    status=claim_status,
                    confidence=float(cand["confidence"]),
                    created_at=published_at,
                )

                ev_role = "contradicts" if op_kind == "COMPENSATE_RETRACT" else "supports"
                ev_ver_status = "REJECTED" if op_kind == "COMPENSATE_RETRACT" else "VERIFIED"
                evidence_row_sha256s: dict[str, str] = {}
                for i, (src_pk, _) in enumerate(source_rows_plan):
                    ev_excerpt = f"W5-S5 T11 {op_kind} proposal={verified_prop.proposal_id} attestation={verified_prop.attestation_id}"
                    ev_locator = f"w5:proposal:{verified_prop.proposal_id}:attestation:{verified_prop.attestation_id}"
                    ev_obs = str(cand["observed_time"])
                    conn.execute(
                        "INSERT INTO evidence ("
                        "evidence_id, claim_id, source_id, evidence_role, excerpt, locator, "
                        "verifier_agent_id, verification_status, observed_at, artifact_sha256"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            upkb_evidence_ids[i],
                            claim_id,
                            src_pk,
                            ev_role,
                            ev_excerpt,
                            ev_locator,
                            verifier_agent_id,
                            ev_ver_status,
                            ev_obs,
                            verified_prop.evidence_digest,
                        ),
                    )
                    evidence_row_sha256s[upkb_evidence_ids[i]] = compute_upkb_evidence_row_sha256(
                        evidence_id=upkb_evidence_ids[i],
                        claim_id=claim_id,
                        source_id=src_pk,
                        evidence_role=ev_role,
                        excerpt=ev_excerpt,
                        locator=ev_locator,
                        verifier_agent_id=verifier_agent_id,
                        verification_status=ev_ver_status,
                        observed_at=ev_obs,
                        artifact_sha256=verified_prop.evidence_digest,
                    )

                # 8. Compute pre-insert per-project hash-chained `world_events` outbox row (Section 6.1)
                prev_ev_row = conn.execute(
                    "SELECT event_hash FROM world_events WHERE project_id = ? ORDER BY sequence_no DESC LIMIT 1",
                    (project_id,),
                ).fetchone()
                prev_hash = str(prev_ev_row[0]) if prev_ev_row is not None else UPKB_WORLD_GENESIS_HASH

                assertion_content_sha = compute_upkb_assertion_content_sha256(
                    assertion_id=assertion_id,
                    project_id=project_id,
                    subject=subj,
                    predicate=pred,
                    object_value=str(cand["object_value"]),
                    layer=str(cand["layer"]),
                    version=int(cand["version"]),
                    confidence=float(cand["confidence"]),
                    uncertainty=float(cand["uncertainty"]),
                    source=wa_source,
                    method=wa_method,
                    valid_time=str(cand["valid_time"]),
                    observed_time=str(cand["observed_time"]),
                    evidence_sha256=verified_prop.evidence_digest,
                )
                outbox_payload = {
                    "chain_version": 1,
                    "idempotency_key": t11_idem_key,
                    "t11_idempotency_key": t11_idem_key,
                    "canonical_publish_digest": canonical_pub_digest,
                    "project_id": project_id,
                    "research_task_id": verified_prop.research_task_id,
                    "proposal_id": verified_prop.proposal_id,
                    "proposal_jcs_sha256": verified_prop.proposal_jcs_sha256,
                    "authorization_id": authorization_id,
                    "authorization_digest": authorization_digest,
                    "attestation_id": verified_prop.attestation_id,
                    "attestation_jcs_sha256": str(env["attestation_jcs_sha256"]),
                    "operation_kind": op_kind,
                    "published_assertion_id": assertion_id,
                    "published_assertion_content_sha256": assertion_content_sha,
                    "assertion_content_sha256": assertion_content_sha,
                    "published_version": int(cand["version"]),
                    "superseded_assertion_id": retracted_prior_id,
                    "supersedes_assertion_id": cand.get("supersedes_assertion_id"),
                    "retracted_prior_assertion_id": retracted_prior_id,
                    "retracted_assertion_content_sha256": retracted_prior_content_sha,
                    "subject": subj,
                    "predicate": pred,
                    "target_status": str(prop["target_status"]),
                    "target_category": str(prop["target_category"]),
                    "evidence_digest": verified_prop.evidence_digest,
                    "upkb_research_id": research_id,
                    "upkb_claim_id": claim_id,
                    "upkb_source_ids": upkb_source_ids,
                    "upkb_evidence_ids": upkb_evidence_ids,
                    "research_row_sha256": research_row_sha256,
                    "claim_row_sha256": claim_row_sha256,
                    "source_row_sha256s": source_row_sha256s,
                    "evidence_row_sha256s": evidence_row_sha256s,
                    "proposal_author_id": verified_prop.proposal_author_id,
                    "critic_id": critic_id,
                    "verifier_agent_id": verifier_agent_id,
                    "publication_authorizer_id": pub_auth_id,
                    "bridge_executor_id": executor_ctx.bridge_executor_id,
                }
                payload_bytes = jcs_canonical_utf8(outbox_payload)
                payload_sha = hashlib.sha256(payload_bytes).hexdigest()
                event_hash = compute_upkb_world_event_hash(
                    project_id=project_id,
                    event_id=world_event_id,
                    event_type=world_event_type,
                    actor_id=executor_ctx.bridge_executor_id,
                    occurred_at=published_at,
                    payload_sha256=payload_sha,
                    previous_hash=prev_hash,
                )
                conn.execute(
                    "INSERT INTO world_events ("
                    "event_id, project_id, event_type, actor_id, occurred_at, payload_json, previous_hash, event_hash"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        world_event_id,
                        project_id,
                        world_event_type,
                        executor_ctx.bridge_executor_id,
                        published_at,
                        payload_bytes.decode("utf-8"),
                        prev_hash,
                        event_hash,
                    ),
                )

                if _crash_hook_before_upkb_commit is not None:
                    _crash_hook_before_upkb_commit()

                conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except Exception:
                pass
            # Burn the single-use grant in staging on authoritative failure
            try:
                executor_ctx._staging_store.finalize_publication_aborted(
                    authorization_id=authorization_id,
                    finalized_at=now_ts,
                    reason="authoritative_upkb_transaction_aborted",
                )
            except Exception:
                pass
            raise
    finally:
        conn.close()

    if _crash_hook_after_upkb_commit is not None:
        _crash_hook_after_upkb_commit()

    # Phase 3: Sign PublicationReceipt v1 & finalize staging IN_FLIGHT_COMMITTING -> PUBLISHED
    receipt = _sign_publication_receipt(
        ctx=executor_ctx,
        project_id=project_id,
        research_task_id=verified_prop.research_task_id,
        proposal_id=verified_prop.proposal_id,
        authorization_id=authorization_id,
        t11_idempotency_key=t11_idem_key,
        operation_kind=op_kind,
        published_assertion_id=assertion_id,
        published_version=int(cand["version"]),
        superseded_assertion_id=retracted_prior_id or cand.get("supersedes_assertion_id"),
        upkb_research_id=research_id,
        upkb_claim_id=claim_id,
        upkb_source_ids=upkb_source_ids,
        upkb_evidence_ids=upkb_evidence_ids,
        upkb_world_event_id=world_event_id,
        upkb_world_event_hash=event_hash,
        proposal_author_id=verified_prop.proposal_author_id,
        critic_id=critic_id,
        verifier_agent_id=verifier_agent_id,
        publication_authorizer_id=pub_auth_id,
        published_at=published_at,
    )
    stored_receipt = executor_ctx._staging_store.finalize_publication_published(
        authorization_id=authorization_id,
        t11_idempotency_key=t11_idem_key,
        proposal_id=verified_prop.proposal_id,
        project_id=project_id,
        canonical_publish_digest=canonical_pub_digest,
        receipt=receipt,
        finalized_at=now_ts,
    )

    # Mandatory post-commit UPKB-native integrity verification
    post_integrity = verify_upkb_world_integrity(
        upkb_db_path,
        project_id=project_id,
        trust_bundle=executor_ctx._trust_bundle,
    )

    return W5S5PublicationResult(
        proposal_id=verified_prop.proposal_id,
        authorization_id=authorization_id,
        t11_idempotency_key=t11_idem_key,
        operation_kind=op_kind,
        published_assertion_id=assertion_id,
        published_version=int(cand["version"]),
        superseded_assertion_id=retracted_prior_id or cand.get("supersedes_assertion_id"),
        upkb_research_id=research_id,
        upkb_claim_id=claim_id,
        upkb_source_ids=tuple(upkb_source_ids),
        upkb_evidence_ids=tuple(upkb_evidence_ids),
        upkb_world_event_id=world_event_id,
        upkb_world_event_hash=event_hash,
        publication_receipt=stored_receipt,
        integrity_report=post_integrity,
        replayed=replayed_from_upkb,
    )


def _recover_t11_inflight_via_bridge(
    *,
    upkb_db_path: Path | str,
    executor_ctx: W5S5BridgeExecutorContext,
) -> W5S5CrashRecoveryReport:
    """Deterministic Section 6.2 crash / `SIGKILL` recovery reconciling staging against UPKB `world_events` outbox."""
    if not isinstance(executor_ctx, W5S5BridgeExecutorContext):
        raise TypeError("executor_ctx must be a W5S5BridgeExecutorContext")
    now_ts, _ = executor_ctx.assert_local_bridge_trust()

    inflight = executor_ctx._staging_store.list_inflight_publications()
    if not inflight:
        return W5S5CrashRecoveryReport(
            scanned_inflight=0,
            aborted_burned_ids=(),
            finalized_published_ids=(),
            recovered_receipts=(),
        )

    db_abs = _verify_parent_chain_no_symlinks(Path(str(upkb_db_path)))
    if not db_abs.exists():
        raise PermissionError(f"upkb_db_missing: {str(db_abs)!r}")
    _capture_file_identity(db_abs, open_check=True)
    _verify_sqlite_sidecars_no_symlinks(db_abs, open_check=True)
    aborted: list[str] = []
    published: list[str] = []
    receipts: list[Mapping[str, Any]] = []

    conn = sqlite3.connect(f"{db_abs.as_uri()}?mode=ro", uri=True, timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("BEGIN;")
        for res in inflight:
            auth_id = str(res["authorization_id"])
            idem_key = str(res["t11_idempotency_key"])
            pid = str(res["proposal_id"])
            proj = str(res["project_id"])
            expected_dig = str(res["canonical_publish_digest"])
            ev_id = f"W5-T11-PUB:{idem_key}"

            row = conn.execute(
                "SELECT payload_json, event_hash, occurred_at FROM world_events WHERE event_id = ?",
                (ev_id,),
            ).fetchone()
            if row is None:
                # Crash happened BEFORE authoritative UPKB COMMIT -> burn single-use grant cleanly!
                executor_ctx._staging_store.finalize_publication_aborted(
                    authorization_id=auth_id,
                    finalized_at=now_ts,
                    reason="crash_recovery_before_authoritative_commit",
                )
                aborted.append(auth_id)
            else:
                # Crash happened AFTER authoritative UPKB COMMIT before staging finalize!
                payload_obj = parse_strict_json(str(row[0]))
                if (
                    not isinstance(payload_obj, Mapping)
                    or str(payload_obj.get("canonical_publish_digest")) != expected_dig
                ):
                    raise PermissionError(
                        f"crash_recovery_digest_conflict: UPKB outbox {ev_id!r} conflicts with staging reservation {auth_id!r}"
                    )
                verify_upkb_world_integrity(
                    upkb_db_path,
                    project_id=proj,
                    trust_bundle=executor_ctx._trust_bundle,
                )
                receipt = _sign_publication_receipt(
                    ctx=executor_ctx,
                    project_id=proj,
                    research_task_id=str(payload_obj["research_task_id"]),
                    proposal_id=pid,
                    authorization_id=auth_id,
                    t11_idempotency_key=idem_key,
                    operation_kind=str(payload_obj["operation_kind"]),
                    published_assertion_id=str(payload_obj["published_assertion_id"]),
                    published_version=int(payload_obj["published_version"]),
                    superseded_assertion_id=payload_obj.get("retracted_prior_assertion_id")
                    or payload_obj.get("supersedes_assertion_id"),
                    upkb_research_id=str(payload_obj["upkb_research_id"]),
                    upkb_claim_id=str(payload_obj["upkb_claim_id"]),
                    upkb_source_ids=[str(s) for s in payload_obj["upkb_source_ids"]],
                    upkb_evidence_ids=[str(e) for e in payload_obj["upkb_evidence_ids"]],
                    upkb_world_event_id=ev_id,
                    upkb_world_event_hash=str(row[1]),
                    proposal_author_id=str(payload_obj["proposal_author_id"]),
                    critic_id=str(payload_obj["critic_id"]),
                    verifier_agent_id=str(payload_obj["verifier_agent_id"]),
                    publication_authorizer_id=str(payload_obj["publication_authorizer_id"]),
                    published_at=str(row[2]),
                )
                stored_rec = executor_ctx._staging_store.finalize_publication_published(
                    authorization_id=auth_id,
                    t11_idempotency_key=idem_key,
                    proposal_id=pid,
                    project_id=proj,
                    canonical_publish_digest=expected_dig,
                    receipt=receipt,
                    finalized_at=now_ts,
                    reason="crash_recovery_after_authoritative_commit",
                )
                published.append(auth_id)
                receipts.append(stored_rec)
    finally:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        conn.close()

    return W5S5CrashRecoveryReport(
        scanned_inflight=len(inflight),
        aborted_burned_ids=tuple(aborted),
        finalized_published_ids=tuple(published),
        recovered_receipts=tuple(receipts),
    )


# ---------------------------------------------------------------------------
# 6. Live Isolated Section 9.2 Conformance Matrix Harness (S5-11..S5-23)
# ---------------------------------------------------------------------------

ALL_13_S5B_CRITERIA: frozenset[str] = frozenset(f"S5-{i:02d}" for i in range(11, 24))


@dataclass(frozen=True)
class W5S5BConformanceRecord:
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


def build_default_s5b_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return canonical 1-to-1 Section 9.2 mapping for W5-S5-B criteria `S5-11`–`S5-23` (13 unique nodes)."""
    _ = platform_name
    base = "tests/test_w5_s5b_publication_bridge.py::TestW5S5BPublicationBridgeConformance."
    return (
        {
            "criterion_id": "S5-11",
            "attack_scenario": "Valid T11 ASSERT_NEW via UPKBSQLBridge on real 0001-0006 UPKB DB with PublicationAuthorization v1 + G5/G6",
            "expected_invariant": "S5-SEC-02,S5-SEC-05,S5-SEC-12",
            "evidence_artifact": f"{base}test_s5_11_valid_t11_assert_new_via_upkb_sql_bridge_on_0001_0006",
        },
        {
            "criterion_id": "S5-12",
            "attack_scenario": "Reject publication without separate PublicationAuthorization v1 or signed by S4 Critic/Verifier",
            "expected_invariant": "S5-SEC-02,S5-SEC-05",
            "evidence_artifact": f"{base}test_s5_12_rejects_missing_auth_or_critic_verifier_signed_auth",
        },
        {
            "criterion_id": "S5-13",
            "attack_scenario": "Self-approval attack: Proposal Author, Planner/Author, Executor, or Bridge Executor signs PublicationAuthorization",
            "expected_invariant": "S5-SEC-04",
            "evidence_artifact": f"{base}test_s5_13_rejects_self_approval_in_publication_authorization",
        },
        {
            "criterion_id": "S5-14",
            "attack_scenario": "Raw SQL / unknown operation_kind / SQL-injection strings in proposal fields fail closed; triggers intact",
            "expected_invariant": "S5-SEC-03",
            "evidence_artifact": f"{base}test_s5_14_rejects_raw_sql_and_parameterizes_sql_injection_strings",
        },
        {
            "criterion_id": "S5-15",
            "attack_scenario": "Single-field mutation on KnowledgeWriteProposal, ProposalEnvelope, PublicationAuthorization, or VerificationAttestation",
            "expected_invariant": "S5-SEC-06,S5-SEC-10",
            "evidence_artifact": f"{base}test_s5_15_single_field_mutation_fails_signature_and_digest_checks",
        },
        {
            "criterion_id": "S5-16",
            "attack_scenario": "Expired/revoked PublicationAuthorization, unknown project_id, cross-project mismatch, unregistered/unpinned verifier",
            "expected_invariant": "S5-SEC-06,S5-SEC-10",
            "evidence_artifact": f"{base}test_s5_16_rejects_expired_revoked_unknown_project_and_unregistered_verifier",
        },
        {
            "criterion_id": "S5-17",
            "attack_scenario": "SUPERSEDE_REVISION (v1 -> v2, and v3 re-assertion after COMPENSATE_RETRACT v2) preserving history & integrity",
            "expected_invariant": "S5-SEC-08,S5-SEC-12",
            "evidence_artifact": f"{base}test_s5_17_supersede_revision_and_reassertion_after_retract",
        },
        {
            "criterion_id": "S5-18",
            "attack_scenario": "COMPENSATE_RETRACT (zero DELETE), ASSERT_NEW rejected after retract, tampered no-op trigger, asset_nodes DDL & TOCTOU manifest",
            "expected_invariant": "S5-SEC-08,S5-SEC-12",
            "evidence_artifact": f"{base}test_s5_18_compensate_retract_and_upkb_integrity_tamper_detection",
        },
        {
            "criterion_id": "S5-19",
            "attack_scenario": "Stale expected_active_version / expected_active_assertion_id optimistic CAS conflict rolls back cleanly",
            "expected_invariant": "S5-SEC-07",
            "evidence_artifact": f"{base}test_s5_19_stale_expected_revision_conflict_rolls_back",
        },
        {
            "criterion_id": "S5-20",
            "attack_scenario": "Single-use authorization_id/nonce replay rejected; T11 idempotent replay returns stored receipt; digest conflict fails closed",
            "expected_invariant": "S5-SEC-07",
            "evidence_artifact": f"{base}test_s5_20_single_use_grant_replay_idempotency_and_digest_conflict",
        },
        {
            "criterion_id": "S5-21",
            "attack_scenario": "Real multiprocess OS race: 6 concurrent subprocesses racing to publish against same 0001-0006 UPKB DB",
            "expected_invariant": "S5-SEC-07,S5-SEC-11",
            "evidence_artifact": f"{base}test_s5_21_real_multiprocess_six_subprocess_race_on_0001_0006",
        },
        {
            "criterion_id": "S5-22",
            "attack_scenario": "Real OS SIGKILL/kill BEFORE authoritative UPKB COMMIT + recover_inflight_publications() burns grant; fresh auth succeeds",
            "expected_invariant": "S5-SEC-11",
            "evidence_artifact": f"{base}test_s5_22_real_os_kill_before_upkb_commit_and_recovery",
        },
        {
            "criterion_id": "S5-23",
            "attack_scenario": "Real OS SIGKILL/kill AFTER authoritative UPKB COMMIT before staging finalize + recover_inflight_publications() zero dupes",
            "expected_invariant": "S5-SEC-11",
            "evidence_artifact": f"{base}test_s5_23_real_os_kill_after_upkb_commit_and_recovery",
        },
    )


def execute_w5_s5b_conformance_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute Section 9.2 `S5-11`–`S5-23` criteria live from committed Git `HEAD` blobs in 13 isolated `python -B` subprocesses."""
    root = Path(repo_root).resolve()
    plat = (platform or ("windows" if sys.platform == "win32" else sys.platform)).strip()
    ts = generated_at.strip() if isinstance(generated_at, str) and generated_at.strip() else _utc_now_iso()
    _parse_iso_utc(ts, "generated_at")

    actual_head = verify_git_worktree_clean(root)
    if git_revision is not None:
        if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
            raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
        if git_revision.strip() != actual_head:
            raise ValueError(
                f"git_revision_mismatch: supplied git_revision {git_revision.strip()!r} != actual HEAD {actual_head!r}"
            )
    rev = actual_head

    canonical_specs = build_default_s5b_criterion_specs(plat)
    canonical_map = {s["criterion_id"]: s["evidence_artifact"] for s in canonical_specs}

    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for s in criterion_specs:
            cid = str(s.get("criterion_id", ""))
            art = str(s.get("evidence_artifact", ""))
            if cid in supplied_map:
                raise ValueError(f"duplicate criterion_id in criterion_specs: {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != ALL_13_S5B_CRITERIA:
            missing = sorted(ALL_13_S5B_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_13_S5B_CRITERIA)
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
    records: list[W5S5BConformanceRecord] = []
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
            W5S5BConformanceRecord(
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

    post_head = verify_git_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    passed_count = sum(1 for r in serialized if r["passed"])
    body: dict[str, Any] = {
        "contract": "factory.w5.s5b-conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "total_criteria": len(serialized),
        "unique_test_nodes": len(node_cache),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 13 and len(serialized) == 13 and len(node_cache) == 13,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report
