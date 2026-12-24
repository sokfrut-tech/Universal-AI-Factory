"""Acceptance test suite for W5-S2-A EvidenceRouter (S2-01 through S2-08, S2-13, S2-14, S2-16..S2-18).

Directly verifies every W5-S2-A acceptance criterion from
`docs/W5_S2_DESIGN_AND_ACCEPTANCE_2026-12-24.md`:
- S2-01: Accepts ONLY validated ResearchTask v1 + HypothesisSet v1 bound to same task & project.
- S2-02: Project isolation — any cross-project source or mismatched project_id fails closed.
- S2-03: Source integrity — invalid/missing SHA-256 or byte-digest mismatch fails closed.
- S2-04: Freshness — expired source or future-skewed timestamp relative to assembled_at fails closed.
- S2-05: License policy — null, blank, unknown, denied, untrimmed, or conflicting license fails closed
         against versioned `license-policy:v1` registry, and policy version binds into provenance_digest.
- S2-06: Independence — DOI/arXiv/Git mirrors and byte-identical copies collapse into one `origin:v1`
         `independence_group`; distinct origins remain separate; conflicting origins for identical bytes fail closed.
- S2-07: Referential integrity — dangling source_id, mismatched hypothesis_id, unknown target hypothesis fail closed.
- S2-08 / S2-18: Provenance & reproducibility — identical inputs + seed (even in different input order)
         produce byte-identical EvidenceBundle JSON and provenance_digest; default deterministic mode
         rejects assembled_at=None.
- S2-13 / S2-14: Idempotency & conflict handling — exact replay deduplicates (including opt-in wall-clock
         replay across second boundaries via semantic_digest), while altered payloads fail closed.
- S2-16: Read-only boundary — authoritative UPKB (0001-0006), WorldKnowledgeStore, and foreign SQLite DBs
         are refused read-only without touching bytes; `PipelineConfig.evidence_mode` remains "v1".
- S2-17: State machine boundary — EvidenceRouter returns proposal-only result (`state_committed=False`,
         `proposed_state="EVIDENCE_READY"`) and never commits `RUNNING` or `VERIFIED`.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from validate_w5_contracts import (  # noqa: E402
    W5ContractValidationError,
    canonical_contract_digest,
    validate_w5_contract,
)

from scientific_center import (  # noqa: E402
    DEFAULT_LICENSE_POLICY_REGISTRY,
    LICENSE_POLICY_VERSION,
    ORIGIN_NORMALIZER_VERSION,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    LicensePolicyEntry,
    LicensePolicyRegistry,
    OriginIdentity,
    PipelineConfig,
    ResearchTaskRequest,
    WorldKnowledgeStore,
    SourceCandidate,
    compute_origin_fingerprint,
    run_w5_s1_readonly_slice,
)

FIXED_TASK_TS = "2026-12-24T09:00:00Z"
FIXED_OBS_TS = "2026-12-24T09:15:00Z"
FIXED_ASSEMBLED_TS = "2026-12-24T09:30:00Z"

PAPER_BYTES = b"Primary paper bytes: chronological holdout prevents temporal leakage."
MIRROR_PDF_BYTES = b"%PDF-1.7 mirror rendering of the same DOI paper."
DATASET_BYTES = b"Independent dataset v1.2 evaluation table rows."
EXCERPT_A_BYTES = b"Excerpt A: holdout F1 >= 0.88 on chronological split."
EXCERPT_B_BYTES = b"Excerpt B: baseline dataset metric reproduction."


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_authoritative_migrator():
    migrate_path = ROOT / "UPKB" / "SQL" / "migrate.py"
    spec = importlib.util.spec_from_file_location("upkb_sql_migrate_s2a", migrate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load authoritative migrator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


def _make_s1_fixtures(project_id: str = "UNIVERSAL_AI_FACTORY", seed: int = 42):
    req = ResearchTaskRequest(
        question="Does chronological holdout prevent leakage on E0 streams?",
        project_id=project_id,
        allowed_projects=frozenset({project_id}),
        domains=("technological",),
        out_of_scope=("production_writes",),
        constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
        success_criteria=(
            {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
        ),
        budget={"max_wall_seconds": 120.0, "max_experiments": 2, "max_cost_usd": 0.0},
        created_by="W5-PLANNER-S2A-TEST",
        seed=seed,
        created_at=FIXED_TASK_TS,
    )
    res = run_w5_s1_readonly_slice(req)
    return res.planned.task, res.hypotheses.hypothesis_set


def _valid_sources(project_id: str = "UNIVERSAL_AI_FACTORY") -> tuple[SourceCandidate, ...]:
    return (
        SourceCandidate(
            source_id="SRC-PAPER-1",
            project_id=project_id,
            source_type="paper",
            canonical_uri="https://doi.org/10.1234/factory.2026.001",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(PAPER_BYTES),
            license_id="CC-BY-4.0",
            document_license_id="CC-BY-4.0",
            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.001"),
            freshness_max_age_seconds=7200.0,
            raw_content_bytes=PAPER_BYTES,
        ),
        SourceCandidate(
            source_id="SRC-DATASET-1",
            project_id=project_id,
            source_type="dataset",
            canonical_uri="https://datasets.example.org/e0-chronological/v1.2",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(DATASET_BYTES),
            license_id="MIT",
            origin=OriginIdentity(kind="dataset", publisher="example.org", identifier="e0-chronological", version="1.2"),
            raw_content_bytes=DATASET_BYTES,
        ),
    )


def _valid_items(target_hypothesis_id: str) -> tuple[EvidenceItemCandidate, ...]:
    return (
        EvidenceItemCandidate(
            evidence_id="EV-1",
            source_id="SRC-PAPER-1",
            evidence_role="supports",
            excerpt="Holdout F1 >= 0.88 on chronological split.",
            locator="section:4.2:table-1",
            artifact_sha256=_sha(EXCERPT_A_BYTES),
            hypothesis_id=target_hypothesis_id,
            raw_artifact_bytes=EXCERPT_A_BYTES,
        ),
        EvidenceItemCandidate(
            evidence_id="EV-2",
            source_id="SRC-DATASET-1",
            evidence_role="context",
            excerpt="Independent dataset benchmark baseline.",
            locator="rows:1-500",
            artifact_sha256=_sha(EXCERPT_B_BYTES),
            hypothesis_id=target_hypothesis_id,
            raw_artifact_bytes=EXCERPT_B_BYTES,
        ),
    )


class TestW5S2AEvidenceRouter(unittest.TestCase):
    """Comprehensive W5-S2-A acceptance suite."""

    def test_s2_01_valid_contracts_routed_and_invalid_contracts_rejected(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        store = EphemeralW5S2Store()
        try:
            router = EvidenceRouter(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), store=store)
            result = router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=_valid_sources(),
                    evidence_items=_valid_items(target_hyp),
                    seed=7,
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )
            self.assertEqual(result.proposed_state, "EVIDENCE_READY")
            self.assertFalse(result.state_committed)
            self.assertFalse(result.replayed)
            self.assertEqual(validate_w5_contract(result.bundle), [])
            self.assertEqual(result.bundle_digest, canonical_contract_digest(result.bundle))
            self.assertEqual(result.bundle["provenance_digest"], result.provenance_digest)
            self.assertEqual(store.count_evidence_bundles(), 1)

            # Wrong contract type (HypothesisSet passed as research_task) fails closed
            with self.assertRaises(W5ContractValidationError):
                router.route_evidence(
                    EvidenceRouteRequest(
                        research_task=hset,
                        hypothesis_set=hset,
                        target_hypothesis_id=target_hyp,
                        sources=_valid_sources(),
                        evidence_items=_valid_items(target_hyp),
                        assembled_at=FIXED_ASSEMBLED_TS,
                    )
                )

            # Unknown extra property on ResearchTask fails closed
            bad_task = copy.deepcopy(task)
            bad_task["extra_field"] = True
            with self.assertRaises(W5ContractValidationError):
                router.route_evidence(
                    EvidenceRouteRequest(
                        research_task=bad_task,
                        hypothesis_set=hset,
                        target_hypothesis_id=target_hyp,
                        sources=_valid_sources(),
                        evidence_items=_valid_items(target_hyp),
                        assembled_at=FIXED_ASSEMBLED_TS,
                    )
                )

            # Mismatched research_task_id binding between task and hypothesis_set fails closed
            other_task, _ = _make_s1_fixtures(seed=999)
            with self.assertRaisesRegex(ValueError, "contract_binding_mismatch"):
                router.route_evidence(
                    EvidenceRouteRequest(
                        research_task=other_task,
                        hypothesis_set=hset,
                        target_hypothesis_id=target_hyp,
                        sources=_valid_sources(),
                        evidence_items=_valid_items(target_hyp),
                        assembled_at=FIXED_ASSEMBLED_TS,
                    )
                )
        finally:
            store.close()

    def test_s2_02_project_isolation_rejects_cross_project_sources_and_routers(self) -> None:
        task, hset = _make_s1_fixtures(project_id="UNIVERSAL_AI_FACTORY")
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        store = EphemeralW5S2Store()
        try:
            # Router restricted to OTHER_PROJECT rejects UNIVERSAL_AI_FACTORY task
            other_router = EvidenceRouter(allowed_projects=frozenset({"OTHER_PROJECT"}), store=store)
            with self.assertRaisesRegex(PermissionError, "access_denied"):
                other_router.route_evidence(
                    EvidenceRouteRequest(
                        research_task=task,
                        hypothesis_set=hset,
                        target_hypothesis_id=target_hyp,
                        sources=_valid_sources(),
                        evidence_items=_valid_items(target_hyp),
                        assembled_at=FIXED_ASSEMBLED_TS,
                    )
                )

            # Cross-project source mixed into valid project task fails closed
            router = EvidenceRouter(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}), store=store)
            s1, s2 = _valid_sources()
            foreign_source = SourceCandidate(
                source_id=s2.source_id,
                project_id="FOREIGN_SECRET_PROJECT",
                source_type=s2.source_type,
                canonical_uri=s2.canonical_uri,
                observed_at=s2.observed_at,
                content_sha256=s2.content_sha256,
                license_id=s2.license_id,
                origin=s2.origin,
            )
            with self.assertRaisesRegex(PermissionError, "access_denied"):
                router.route_evidence(
                    EvidenceRouteRequest(
                        research_task=task,
                        hypothesis_set=hset,
                        target_hypothesis_id=target_hyp,
                        sources=(s1, foreign_source),
                        evidence_items=_valid_items(target_hyp),
                        assembled_at=FIXED_ASSEMBLED_TS,
                    )
                )
            self.assertEqual(store.count_evidence_bundles(), 0)
        finally:
            store.close()

    def test_s2_03_source_and_artifact_sha256_integrity_fail_closed(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        router = EvidenceRouter()
        s1, s2 = _valid_sources()

        # Invalid non-hex SHA-256 on source fails closed
        bad_sha_src = SourceCandidate(
            source_id=s1.source_id,
            project_id=s1.project_id,
            source_type=s1.source_type,
            canonical_uri=s1.canonical_uri,
            observed_at=s1.observed_at,
            content_sha256="not-a-valid-sha256",
            license_id=s1.license_id,
        )
        with self.assertRaises(ValueError):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(bad_sha_src, s2),
                    evidence_items=_valid_items(target_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # Tampered raw_content_bytes vs declared content_sha256 fails closed
        tampered_src = SourceCandidate(
            source_id=s1.source_id,
            project_id=s1.project_id,
            source_type=s1.source_type,
            canonical_uri=s1.canonical_uri,
            observed_at=s1.observed_at,
            content_sha256=s1.content_sha256,
            license_id=s1.license_id,
            raw_content_bytes=b"tampered bytes",
        )
        with self.assertRaisesRegex(ValueError, "content_sha256_mismatch"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(tampered_src, s2),
                    evidence_items=_valid_items(target_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # Tampered raw_artifact_bytes vs artifact_sha256 fails closed
        ev1, ev2 = _valid_items(target_hyp)
        tampered_ev = EvidenceItemCandidate(
            evidence_id=ev1.evidence_id,
            source_id=ev1.source_id,
            evidence_role=ev1.evidence_role,
            excerpt=ev1.excerpt,
            locator=ev1.locator,
            artifact_sha256=ev1.artifact_sha256,
            hypothesis_id=target_hyp,
            raw_artifact_bytes=b"forged excerpt artifact",
        )
        with self.assertRaisesRegex(ValueError, "artifact_sha256_mismatch"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(s1, s2),
                    evidence_items=(tampered_ev, ev2),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

    def test_s2_04_freshness_expired_and_future_skewed_sources_fail_closed(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        router = EvidenceRouter(max_source_age_seconds=3600.0, max_future_skew_seconds=60.0)
        s1, s2 = _valid_sources()

        # Expired against router max_source_age_seconds (observed 2 hours before assembled_at)
        stale_src = SourceCandidate(
            source_id=s1.source_id,
            project_id=s1.project_id,
            source_type=s1.source_type,
            canonical_uri=s1.canonical_uri,
            observed_at="2026-12-24T07:00:00Z",
            content_sha256=s1.content_sha256,
            license_id=s1.license_id,
        )
        with self.assertRaisesRegex(ValueError, "stale_source"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(stale_src, s2),
                    evidence_items=_valid_items(target_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # Expired against tighter per-source freshness_max_age_seconds (600s vs 900s age)
        tight_src = SourceCandidate(
            source_id=s1.source_id,
            project_id=s1.project_id,
            source_type=s1.source_type,
            canonical_uri=s1.canonical_uri,
            observed_at=FIXED_OBS_TS,
            content_sha256=s1.content_sha256,
            license_id=s1.license_id,
            freshness_max_age_seconds=600.0,
        )
        with self.assertRaisesRegex(ValueError, "stale_source"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(tight_src, s2),
                    evidence_items=_valid_items(target_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # Future-skewed source timestamp (10 minutes ahead of assembled_at) fails closed
        future_src = SourceCandidate(
            source_id=s1.source_id,
            project_id=s1.project_id,
            source_type=s1.source_type,
            canonical_uri=s1.canonical_uri,
            observed_at="2026-12-24T09:40:00Z",
            content_sha256=s1.content_sha256,
            license_id=s1.license_id,
        )
        with self.assertRaisesRegex(ValueError, "future_source_timestamp"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(future_src, s2),
                    evidence_items=_valid_items(target_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

    def test_s2_05_strict_versioned_license_policy_fail_closed_and_provenance_bound(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        router = EvidenceRouter()
        s1, s2 = _valid_sources()

        rejected_cases = [
            ("null_license", None, None, ("research_analysis",)),
            ("empty_license", "", None, ("research_analysis",)),
            ("untrimmed_license", " MIT ", None, ("research_analysis",)),
            ("unknown_license", "SPDX-NONEXISTENT-9.9", None, ("research_analysis",)),
            ("denied_proprietary", "Proprietary", None, ("research_analysis",)),
            ("denied_noai", "LicenseRef-Restricted-NoAI", None, ("research_analysis",)),
            ("denied_revoked", "LicenseRef-Revoked", None, ("research_analysis",)),
            ("conflicting_doc_license", "MIT", "Proprietary", ("research_analysis",)),
            ("disallowed_use_cc_by_sa", "CC-BY-SA-4.0", None, ("derivative_summary",)),
            ("empty_required_uses", "MIT", None, ()),
            ("blank_required_use", "MIT", None, ("   ",)),
        ]
        for label, lic_id, doc_lic, uses in rejected_cases:
            with self.subTest(case=label):
                bad_src = SourceCandidate(
                    source_id=s1.source_id,
                    project_id=s1.project_id,
                    source_type=s1.source_type,
                    canonical_uri=s1.canonical_uri,
                    observed_at=s1.observed_at,
                    content_sha256=s1.content_sha256,
                    license_id=lic_id,
                    document_license_id=doc_lic,
                    required_uses=uses,
                )
                with self.assertRaisesRegex(PermissionError, "license_policy_"):
                    router.route_evidence(
                        EvidenceRouteRequest(
                            research_task=task,
                            hypothesis_set=hset,
                            target_hypothesis_id=target_hyp,
                            sources=(bad_src, s2),
                            evidence_items=_valid_items(target_hyp),
                            assembled_at=FIXED_ASSEMBLED_TS,
                        )
                    )

        # Changing the license policy version changes provenance_digest WITHOUT altering EvidenceBundle schema!
        v2_registry = LicensePolicyRegistry(
            entries=(
                LicensePolicyEntry("CC-BY-4.0", "ALLOW", ("research_analysis",), ("attribution_required",), "license-policy:v2"),
                LicensePolicyEntry("MIT", "ALLOW", ("research_analysis",), ("preserve_copyright_notice",), "license-policy:v2"),
            ),
            policy_version="license-policy:v2",
        )
        r_v1 = EvidenceRouter(license_registry=DEFAULT_LICENSE_POLICY_REGISTRY).route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(s1, s2),
                evidence_items=_valid_items(target_hyp),
                assembled_at=FIXED_ASSEMBLED_TS,
            )
        )
        r_v2 = EvidenceRouter(license_registry=v2_registry).route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(s1, s2),
                evidence_items=_valid_items(target_hyp),
                assembled_at=FIXED_ASSEMBLED_TS,
            )
        )
        self.assertEqual(LICENSE_POLICY_VERSION, "license-policy:v1")
        self.assertNotEqual(r_v1.provenance_digest, r_v2.provenance_digest)
        self.assertEqual(validate_w5_contract(r_v2.bundle), [])

    def test_s2_05_license_policy_registry_immutability_and_required_uses_guard(self) -> None:
        # 1. Passing mutable lists into LicensePolicyEntry must be defensively frozen into tuples
        mutable_uses = ["research_analysis"]
        mutable_constraints = ["attribution_required"]
        entry = LicensePolicyEntry(
            license_id="LicenseRef-Custom-Immutable",
            decision="ALLOW",
            allowed_uses=mutable_uses,  # type: ignore[arg-type]
            redistribution_constraints=mutable_constraints,  # type: ignore[arg-type]
        )
        registry = LicensePolicyRegistry(entries=[entry])  # type: ignore[arg-type]
        digest_before = registry.policy_digest

        # Mutate caller's original lists AFTER construction -> MUST NOT affect entry or registry!
        mutable_uses.append("commercial_resale")
        mutable_uses.remove("research_analysis")
        mutable_constraints.append("tampered_constraint")
        self.assertEqual(entry.allowed_uses, ("research_analysis",))
        self.assertEqual(entry.redistribution_constraints, ("attribution_required",))
        self.assertEqual(registry.policy_digest, digest_before)
        with self.assertRaisesRegex(PermissionError, "license_policy_rejected"):
            registry.check_admissible(
                license_id="LicenseRef-Custom-Immutable",
                source_id="SRC-MUT",
                required_uses=("commercial_resale",),
            )

        # 2. Internal mapping and attributes MUST be strictly immutable
        with self.assertRaises(TypeError):
            registry.entries["Injected-License"] = entry  # type: ignore[index]
        with self.assertRaises(TypeError):
            registry._entries["Injected-License"] = entry  # type: ignore[index]
        with self.assertRaises(AttributeError):
            registry.policy_digest = "0" * 64  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            registry._entries = {}  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            del registry.policy_digest  # type: ignore[misc]

        # 3. Direct check_admissible with empty required_uses MUST fail closed
        with self.assertRaisesRegex(PermissionError, "license_policy_rejected"):
            registry.check_admissible(
                license_id="LicenseRef-Custom-Immutable",
                source_id="SRC-EMPTY-USE",
                required_uses=(),
            )

        # 4. EvidenceRouter always enforces baseline "research_analysis" even if caller omits it
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        cite_only_registry = LicensePolicyRegistry(
            entries=(
                LicensePolicyEntry(
                    license_id="LicenseRef-Cite-Only",
                    decision="ALLOW",
                    allowed_uses=("citation_excerpt",),
                    redistribution_constraints=(),
                ),
            )
        )
        s1, _ = _valid_sources()
        cite_only_src = SourceCandidate(
            source_id=s1.source_id,
            project_id=s1.project_id,
            source_type=s1.source_type,
            canonical_uri=s1.canonical_uri,
            observed_at=s1.observed_at,
            content_sha256=s1.content_sha256,
            license_id="LicenseRef-Cite-Only",
            required_uses=("citation_excerpt",),
        )
        router = EvidenceRouter(license_registry=cite_only_registry)
        with self.assertRaisesRegex(PermissionError, "research_analysis"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(cite_only_src,),
                    evidence_items=(_valid_items(target_hyp)[0],),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # 5. DENY entry cannot declare allowed_uses; ALLOW entry cannot pass string instead of sequence
        with self.assertRaises(ValueError):
            LicensePolicyEntry(
                license_id="LicenseRef-Bad-Deny",
                decision="DENY",
                allowed_uses=("research_analysis",),
                redistribution_constraints=(),
            )
        with self.assertRaises(ValueError):
            LicensePolicyEntry(
                license_id="LicenseRef-Bad-Str",
                decision="ALLOW",
                allowed_uses="research_analysis",  # type: ignore[arg-type]
                redistribution_constraints=(),
            )

    def test_s2_06_independence_groups_deduplicate_mirrors_and_byte_copies(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        router = EvidenceRouter()

        # 1. Primary DOI paper + explicit mirror (different bytes/PDF rendering) + unattributed byte-identical copy
        #    MUST all collapse into ONE independence_group!
        doi_upstream = OriginIdentity(kind="doi", identifier="10.1234/factory.2026.001")
        src_primary = SourceCandidate(
            source_id="SRC-DOI-ORIG",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="paper",
            canonical_uri="https://doi.org/10.1234/factory.2026.001",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(PAPER_BYTES),
            license_id="CC-BY-4.0",
            origin=doi_upstream,
        )
        src_mirror = SourceCandidate(
            source_id="SRC-DOI-MIRROR",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="webpage",
            canonical_uri="https://mirror-cache.example.net/papers/factory-001.pdf",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(MIRROR_PDF_BYTES),
            license_id="CC-BY-4.0",
            origin=OriginIdentity(kind="mirror", upstream=doi_upstream),
        )
        src_unknown_byte_copy = SourceCandidate(
            source_id="SRC-UNKNOWN-COPY",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="file",
            canonical_uri="file:///cache/copied_paper.txt",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(PAPER_BYTES),  # identical bytes to SRC-DOI-ORIG!
            license_id="CC-BY-4.0",
            origin=OriginIdentity(kind="unknown"),
        )
        # 2. Two arXiv mirror URLs (abs vs ar5iv HTML) auto-normalized to the SAME preprint origin!
        src_arxiv_1 = SourceCandidate(
            source_id="SRC-ARXIV-ABS",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="paper",
            canonical_uri="https://arxiv.org/abs/2601.00042v1",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(b"arxiv abs page v1"),
            license_id="CC-BY-4.0",
        )
        src_arxiv_2 = SourceCandidate(
            source_id="SRC-ARXIV-HTML",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="webpage",
            canonical_uri="https://ar5iv.labs.arxiv.org/html/2601.00042v1",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(b"ar5iv html mirror v1"),
            license_id="CC-BY-4.0",
        )
        # 3. Two unknown-origin files with identical bytes collapse conservatively into ONE group;
        #    a third unknown-origin file with DIFFERENT bytes stays in its own group.
        dup_unknown_bytes = b"Same unattributed table copied twice."
        src_unk_a = SourceCandidate(
            source_id="SRC-UNK-A",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="file",
            canonical_uri="file:///tmp/a.csv",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(dup_unknown_bytes),
            license_id="CC0-1.0",
        )
        src_unk_b = SourceCandidate(
            source_id="SRC-UNK-B",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="file",
            canonical_uri="file:///tmp/b.csv",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(dup_unknown_bytes),
            license_id="CC0-1.0",
        )
        src_unk_distinct = SourceCandidate(
            source_id="SRC-UNK-DISTINCT",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="file",
            canonical_uri="file:///tmp/c.csv",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(b"Truly distinct content bytes with similar topic words."),
            license_id="CC0-1.0",
        )

        res = router.route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(
                    src_primary,
                    src_mirror,
                    src_unknown_byte_copy,
                    src_arxiv_1,
                    src_arxiv_2,
                    src_unk_a,
                    src_unk_b,
                    src_unk_distinct,
                ),
                evidence_items=(
                    EvidenceItemCandidate(
                        evidence_id="EV-DOI",
                        source_id="SRC-DOI-ORIG",
                        evidence_role="supports",
                        excerpt="Primary finding.",
                        locator="p.1",
                        artifact_sha256=_sha(EXCERPT_A_BYTES),
                    ),
                ),
                assembled_at=FIXED_ASSEMBLED_TS,
            )
        )
        self.assertEqual(validate_w5_contract(res.bundle), [])
        groups = res.bundle["independence_groups"]
        # Expected EXACTLY 4 independent groups (not 8!):
        #   1) {SRC-DOI-ORIG, SRC-DOI-MIRROR, SRC-UNKNOWN-COPY}
        #   2) {SRC-ARXIV-ABS, SRC-ARXIV-HTML}
        #   3) {SRC-UNK-A, SRC-UNK-B}
        #   4) {SRC-UNK-DISTINCT}
        self.assertEqual(len(groups), 4)
        member_sets = [set(g["source_ids"]) for g in groups]
        self.assertIn({"SRC-DOI-ORIG", "SRC-DOI-MIRROR", "SRC-UNKNOWN-COPY"}, member_sets)
        self.assertIn({"SRC-ARXIV-ABS", "SRC-ARXIV-HTML"}, member_sets)
        self.assertIn({"SRC-UNK-A", "SRC-UNK-B"}, member_sets)
        self.assertIn({"SRC-UNK-DISTINCT"}, member_sets)
        for g in groups:
            self.assertTrue(g["origin_fingerprint"].startswith(f"{ORIGIN_NORMALIZER_VERSION}:"))

        # Git origin requires immutable 40-char commit SHA (mutable branch name fails closed)
        with self.assertRaises(ValueError):
            compute_origin_fingerprint(
                OriginIdentity(kind="git", repo="https://github.com/org/repo", path="a.py", revision="main"),
                canonical_uri="https://github.com/org/repo/blob/main/a.py",
                content_sha256=_sha(b"code"),
            )

        # Contradictory known upstream origins for byte-identical content MUST fail closed
        src_conflict = SourceCandidate(
            source_id="SRC-CONFLICT-DOI",
            project_id="UNIVERSAL_AI_FACTORY",
            source_type="paper",
            canonical_uri="https://doi.org/10.9999/different.doi",
            observed_at=FIXED_OBS_TS,
            content_sha256=_sha(PAPER_BYTES),
            license_id="CC-BY-4.0",
            origin=OriginIdentity(kind="doi", identifier="10.9999/different.doi"),
        )
        with self.assertRaisesRegex(ValueError, "conflicting_origin_for_identical_content"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(src_primary, src_conflict),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-C",
                            source_id="SRC-DOI-ORIG",
                            evidence_role="supports",
                            excerpt="Conflict check.",
                            locator="p.1",
                            artifact_sha256=_sha(EXCERPT_A_BYTES),
                        ),
                    ),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

    def test_s2_07_referential_integrity_dangling_source_and_hypothesis_rejected(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        other_hyp = hset["hypotheses"][1]["hypothesis_id"]
        router = EvidenceRouter()

        # Unknown target_hypothesis_id fails closed
        with self.assertRaisesRegex(ValueError, "unknown_target_hypothesis"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id="HYP-DOES-NOT-EXIST",
                    sources=_valid_sources(),
                    evidence_items=_valid_items(target_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # Dangling source_id in evidence_items fails closed
        with self.assertRaisesRegex(ValueError, "dangling_source_reference"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=_valid_sources(),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-BAD-SRC",
                            source_id="SRC-MISSING",
                            evidence_role="supports",
                            excerpt="Missing source.",
                            locator="line:1",
                            artifact_sha256=_sha(EXCERPT_A_BYTES),
                        ),
                    ),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

        # Evidence item targeting a different hypothesis than target_hypothesis_id fails closed
        with self.assertRaisesRegex(ValueError, "hypothesis_reference_mismatch"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=_valid_sources(),
                    evidence_items=_valid_items(other_hyp),
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            )

    def test_s2_08_18_reproducible_provenance_order_invariance_and_deterministic_time_policy(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        router = EvidenceRouter()
        s1, s2 = _valid_sources()
        ev1, ev2 = _valid_items(target_hyp)

        r1 = router.route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(s1, s2),
                evidence_items=(ev1, ev2),
                seed=2026,
                assembled_at=FIXED_ASSEMBLED_TS,
            )
        )
        # Reversed input ordering MUST produce identical canonical JSON and digests!
        r2 = router.route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(s2, s1),
                evidence_items=(ev2, ev1),
                seed=2026,
                assembled_at=FIXED_ASSEMBLED_TS,
            )
        )
        self.assertEqual(r1.bundle, r2.bundle)
        self.assertEqual(r1.bundle_digest, r2.bundle_digest)
        self.assertEqual(r1.provenance_digest, r2.provenance_digest)

        # Different seed produces distinct provenance_digest
        r3 = router.route_evidence(
            EvidenceRouteRequest(
                research_task=task,
                hypothesis_set=hset,
                target_hypothesis_id=target_hyp,
                sources=(s1, s2),
                evidence_items=(ev1, ev2),
                seed=2027,
                assembled_at=FIXED_ASSEMBLED_TS,
            )
        )
        self.assertNotEqual(r1.provenance_digest, r3.provenance_digest)

        # Default deterministic mode MUST fail closed when assembled_at=None
        with self.assertRaisesRegex(ValueError, "deterministic_timestamp_required"):
            router.route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(s1, s2),
                    evidence_items=(ev1, ev2),
                    assembled_at=None,
                )
            )

    def test_s2_13_14_idempotency_wall_clock_replay_and_conflict_rejection(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]
        timestamps = iter(
            [
                "2026-12-24T09:30:00Z",
                "2026-12-24T09:30:05Z",
                "2026-12-24T09:30:10Z",
            ]
        )

        def ticking_clock() -> str:
            return next(timestamps)

        with tempfile.TemporaryDirectory() as tmp:
            store = EphemeralW5S2Store(db_path=Path(tmp) / "w5_s2_disposable.sqlite")
            try:
                fixed_key = "b" * 64
                router = EvidenceRouter(store=store, allow_wall_clock=True, clock=ticking_clock)
                req = EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=_valid_sources(),
                    evidence_items=_valid_items(target_hyp),
                    seed=11,
                    assembled_at=None,
                    idempotency_key=fixed_key,
                )
                first = router.route_evidence(req)
                self.assertFalse(first.replayed)
                self.assertEqual(first.bundle["assembled_at"], "2026-12-24T09:30:00Z")

                # Replay across second boundary MUST replay original bundle + digest with zero duplicates
                replay = router.route_evidence(req)
                self.assertTrue(replay.replayed)
                self.assertEqual(replay.bundle, first.bundle)
                self.assertEqual(replay.bundle_digest, first.bundle_digest)
                self.assertEqual(replay.bundle_digest, canonical_contract_digest(replay.bundle))
                self.assertEqual(store.count_evidence_bundles(), 1)

                # Reusing same idempotency_key with altered payload MUST fail closed
                altered = EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=_valid_sources(),
                    evidence_items=_valid_items(target_hyp),
                    seed=99,  # changed semantic input!
                    assembled_at=None,
                    idempotency_key=fixed_key,
                )
                with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
                    router.route_evidence(altered)

                # Reusing same idempotency_key with mismatched explicit assembled_at MUST fail closed
                mismatched_ts = EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=_valid_sources(),
                    evidence_items=_valid_items(target_hyp),
                    seed=11,
                    assembled_at="2026-12-24T09:45:00Z",
                    idempotency_key=fixed_key,
                )
                with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
                    router.route_evidence(mismatched_ts)
                self.assertEqual(store.count_evidence_bundles(), 1)
            finally:
                store.close()

    def test_s2_16_17_readonly_upkb_boundary_v1_default_and_no_state_commit(self) -> None:
        task, hset = _make_s1_fixtures()
        target_hyp = hset["hypotheses"][0]["hypothesis_id"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth_upkb_db = root / "upkb_authoritative.sqlite"
            world_db = root / "world_authoritative.sqlite"
            foreign_db = root / "foreign_unknown.sqlite"

            # 1. Authoritative UPKB DB (0001-0006) MUST be refused read-only and stay bit-for-bit identical
            migrate = _load_authoritative_migrator()
            migrate(auth_upkb_db, ROOT / "UPKB" / "SQL" / "migrations")
            upkb_before = hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_write_forbidden"):
                EphemeralW5S2Store(db_path=auth_upkb_db)
            self.assertEqual(hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest(), upkb_before)

            # 2. WorldKnowledgeStore DB and arbitrary foreign DBs MUST also be refused read-only
            world_store = WorldKnowledgeStore(db_path=world_db)
            world_store.close()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_write_forbidden"):
                EphemeralW5S2Store(db_path=world_db)

            fconn = sqlite3.connect(foreign_db)
            fconn.execute("CREATE TABLE custom_external_table (id INTEGER PRIMARY KEY)")
            fconn.commit()
            fconn.close()
            foreign_before = hashlib.sha256(foreign_db.read_bytes()).hexdigest()
            with self.assertRaisesRegex(PermissionError, "ephemeral_store_isolation_violation"):
                EphemeralW5S2Store(db_path=foreign_db)
            self.assertEqual(hashlib.sha256(foreign_db.read_bytes()).hexdigest(), foreign_before)

            # 3. Routing in a disposable store leaves authoritative UPKB untouched and does NOT commit state (S2-17)
            disp_store = EphemeralW5S2Store(db_path=root / "disposable_s2a.sqlite")
            try:
                router = EvidenceRouter(store=disp_store)
                res = router.route_evidence(
                    EvidenceRouteRequest(
                        research_task=task,
                        hypothesis_set=hset,
                        target_hypothesis_id=target_hyp,
                        sources=_valid_sources(),
                        evidence_items=_valid_items(target_hyp),
                        assembled_at=FIXED_ASSEMBLED_TS,
                    )
                )
                self.assertEqual(res.proposed_state, "EVIDENCE_READY")
                self.assertFalse(res.state_committed)
                self.assertNotIn(res.proposed_state, {"RUNNING", "EXECUTED", "VERIFIED", "PUBLISHED"})
            finally:
                disp_store.close()
            self.assertEqual(hashlib.sha256(auth_upkb_db.read_bytes()).hexdigest(), upkb_before)

            # 4. PipelineConfig.evidence_mode default remains "v1"
            cfg = PipelineConfig(
                query="verify v1 default",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=root / "out",
            )
            self.assertEqual(cfg.evidence_mode, "v1")


if __name__ == "__main__":
    unittest.main()
