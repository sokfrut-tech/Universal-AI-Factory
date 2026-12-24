"""Prerequisite gate closure tests for W5 gates G1, G2, G3, and G4.

Scope strictly covers prerequisite verification against existing components:
- G1: Canonical assertion digest binds status, knowledge_category, version, and
      superseded_by alongside event-replay verification, with per-field tamper tests.
- G2: Full UPKBSQLBridge conformance against a fresh database created by the
      authoritative UPKB/SQL/migrate.py runner (migrations 0001-0006).
- G3: End-to-end positive and negative Ed25519 Critic/Verifier boundary tests,
      including role/trust checks, actor/source/executor/critic/verifier collisions,
      key revocation, altered evidence, malformed signatures, and stale attestations.
- G4: Real Task Evidence v2 builder -> coordinator -> Scientific Center pipeline
      compatibility, fail-closed negative checks, and v1 default preservation.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "UPKB" / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from build_task_evidence_v2_context import build_trusted_task_evidence_context  # noqa: E402
from emit_json_logs import MARKER as JSON_MARKER, build_markers as build_json_markers  # noqa: E402
from emit_junit_logs import MARKER as JUNIT_MARKER, build_log_markers  # noqa: E402
from verify_github_actions_evidence import verify_collected_evidence  # noqa: E402

from factory_runner.task_evidence_v2_coordinator import (  # noqa: E402
    TaskEvidenceV2CoordinatorError,
    append_verified_task_evidence_v2,
    consume_trusted_task_evidence_v2_context,
)
from factory_runner.task_ledger import (  # noqa: E402
    GENESIS_HASH,
    VerificationContext,
    append_event,
    audit_verification_status,
    read_ledger,
)
from scientific_center import (  # noqa: E402
    PipelineConfig,
    UPKBSQLBridge,
    VerificationAttestation,
    WorldKnowledgeStore,
    build_evidence_provenance_receipt,
    generate_ed25519_keypair,
    run_scientific_center_mvp,
)

REPO = "sokfrut-tech/Universal-AI-Factory"
MERGE_SHA = "1" * 40
SOURCE_SHA = "2" * 40
BASE_SHA = "3" * 40
EXPECTED_MIGRATIONS = [
    "0001_initial_core",
    "0002_legacy_record_archive",
    "0003_project_repository_links",
    "0004_legacy_records_append_only",
    "0005_access_audit_log",
    "0006_world_intelligence_tables",
]


def _load_authoritative_migrator():
    migrate_path = ROOT / "UPKB" / "SQL" / "migrate.py"
    spec = importlib.util.spec_from_file_location("upkb_sql_migrate_g2", migrate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load authoritative migrator from {migrate_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


def _migrate_fresh_upkb_db(db_path: Path) -> list[str]:
    migrate_fn = _load_authoritative_migrator()
    migrations_dir = ROOT / "UPKB" / "SQL" / "migrations"
    return migrate_fn(db_path, migrations_dir)


def _register_agent(
    db_path: Path,
    *,
    agent_id: str,
    agent_kind: str,
    trust_level: str,
    public_key_hex: str | None = None,
    revoked: bool = False,
) -> None:
    meta: dict[str, object] = {}
    if public_key_hex is not None:
        meta["ed25519_public_key_hex"] = public_key_hex
    if revoked:
        meta["ed25519_key_revoked"] = True
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        with conn:
            conn.execute(
                """
                INSERT INTO agents(
                    agent_id, display_name, provider, agent_kind, trust_level, metadata_json
                ) VALUES (?, ?, 'factory', ?, ?, ?)
                """,
                (agent_id, agent_id, agent_kind, trust_level, json.dumps(meta)),
            )
    finally:
        conn.close()


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _junit_xml(suite_name: str, count: int) -> bytes:
    cases = "".join(
        f'<testcase classname="{suite_name}.Tests" name="test_{idx}"/>'
        for idx in range(count)
    )
    return (
        f'<testsuites tests="{count}" failures="0" errors="0" skipped="0">'
        f'<testsuite name="{suite_name}" tests="{count}" failures="0" errors="0" skipped="0">'
        f"{cases}</testsuite></testsuites>"
    ).encode("utf-8")


class _LiveFormatFakeGitHubAPI:
    """Fake GitHub Actions API emitting live-format job logs (including _SUMMARY lines)."""

    def __init__(self, *, workflow_name: str = "Factory Core & Scientific Center Tests", job_name: str = "core-tests"):
        self.workflow_name = workflow_name
        self.job_name = job_name
        workflow_path = (
            ".github/workflows/factory-core-tests.yml"
            if job_name == "core-tests"
            else ".github/workflows/upkb-validation.yml"
        )
        self.repository = {"full_name": REPO, "default_branch": "main"}
        self.runs = {
            501: {
                "id": 501,
                "name": workflow_name,
                "path": workflow_path,
                "event": "pull_request",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "head_branch": "feat/w5-prerequisite-gates",
                "head_sha": MERGE_SHA,
                "head_commit": {"id": MERGE_SHA},
                "repository": {"full_name": REPO},
                "head_repository": {"full_name": REPO},
                "pull_requests": [{
                    "number": 68,
                    "head": {"sha": SOURCE_SHA},
                    "base": {"sha": BASE_SHA},
                }],
            },
            901: {
                "id": 901,
                "name": "Trusted GitHub Actions Evidence Collector",
                "path": ".github/workflows/trusted-evidence-collector.yml",
                "event": "workflow_run",
                "status": "completed",
                "conclusion": "success",
                "head_branch": "main",
                "repository": {"full_name": REPO},
            },
        }
        self.jobs = {
            501: [{
                "id": 601,
                "name": job_name,
                "status": "completed",
                "conclusion": "success",
                "runner_id": 101,
            }],
            901: [
                {"id": 911, "name": "collect", "status": "completed", "conclusion": "success", "runner_id": 201},
                {"id": 912, "name": "verify", "status": "completed", "conclusion": "success", "runner_id": 202},
                {"id": 913, "name": "context", "status": "completed", "conclusion": "success", "runner_id": 203},
            ],
        }
        self.logs: dict[int, bytes] = {}

    def get_repository(self):
        return dict(self.repository)

    def get_run(self, run_id: int):
        return dict(self.runs[run_id])

    def get_jobs(self, run_id: int):
        return [dict(item) for item in self.jobs[run_id]]

    def download_job_logs(self, job_id: int) -> bytes:
        return self.logs[job_id]


def _build_live_format_v2_fixture(
    *,
    workflow_name: str = "Factory Core & Scientific Center Tests",
    job_name: str = "core-tests",
    verified_at_override: str | None = None,
):
    api = _LiveFormatFakeGitHubAPI(workflow_name=workflow_name, job_name=job_name)
    workflow_path = api.runs[501]["path"]
    event = {
        "repository": {"full_name": REPO, "default_branch": "main"},
        "workflow_run": {
            "id": 501,
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "head_branch": "feat/w5-prerequisite-gates",
            "head_sha": MERGE_SHA,
            "head_repository": {"full_name": REPO},
            "pull_requests": [{
                "number": 68,
                "head": {"sha": SOURCE_SHA},
                "base": {"sha": BASE_SHA},
            }],
        },
    }
    if job_name == "core-tests":
        junit_payloads = {
            "factory-core-tests.xml": _junit_xml("factory-core-tests", 55),
            "event-intelligence-e0.xml": _junit_xml("event-intelligence-e0", 12),
            "upkb-contract-tests.xml": _junit_xml("upkb-contract-tests", 105),
        }
    else:
        junit_payloads = {
            "upkb-contract-tests.xml": _junit_xml("upkb-contract-tests", 105),
            "worker-contract-tests.xml": _junit_xml("worker-contract-tests", 6),
        }

    # Include real live-format _SUMMARY diagnostic lines (PR #66 regression parity).
    source_lines: list[str] = []
    for report_name, xml_bytes in sorted(junit_payloads.items()):
        markers = build_log_markers(report_name, xml_bytes)
        source_lines.extend(markers)
        source_lines.append(
            f"{JUNIT_MARKER}_SUMMARY: name={report_name} chunks={len(markers)} status=EMITTED"
        )
    api.logs[601] = ("\n".join(source_lines) + "\n").encode("utf-8")

    collector_report = {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "collection_status": "COLLECTED",
        "verification_class": "PLATFORM_METADATA_ONLY",
        "collected_at": "2026-12-24T06:00:00Z",
        "repository": REPO,
        "run_id": 501,
        "run": {
            "id": 501,
            "name": workflow_name,
            "workflow_id": 77,
            "path": workflow_path,
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "head_branch": "feat/w5-prerequisite-gates",
            "checked_out_commit_sha": MERGE_SHA,
            "source_commit_sha": SOURCE_SHA,
            "base_commit_sha": BASE_SHA,
            "pull_request_number": 68,
            "created_at": None,
            "run_started_at": None,
            "updated_at": None,
            "html_url": None,
        },
        "required_jobs": [job_name],
        "jobs": [{
            "id": 601,
            "name": job_name,
            "status": "completed",
            "conclusion": "success",
            "started_at": None,
            "completed_at": None,
            "runner_id": 101,
            "runner_name": "ubuntu-latest",
            "runner_group_name": "GitHub Actions",
            "check_run_url": None,
            "html_url": None,
            "steps": [],
        }],
        "artifacts": [],
        "trust_limitations": {
            "api_metadata_source": "GitHub Actions REST API over HTTPS using a read-only token",
            "runner_identity": "NOT_AUTHENTICATED_BY_THIS_CONTRACT",
            "process_independence": "NOT_PROVEN",
            "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
            "artifact_execution": (
                "NO_ARTIFACTS_REQUIRED; this evidence flow reads plain-text job logs "
                "and does not download or execute Actions artifacts"
            ),
            "scope": (
                "read-only run/job/artifact metadata; semantic JUnit summaries "
                "are rechecked from bounded source job logs"
            ),
        },
    }
    collector_bytes = _json_bytes(collector_report)
    verifier_report = verify_collected_evidence(
        api,
        event,
        collector_report,
        repository=REPO,
        observer_run_id=901,
        required_source_job=job_name,
    )
    verifier_bytes = _json_bytes(verifier_report)

    collect_markers = build_json_markers("collect", collector_bytes)
    verify_markers = build_json_markers("verify", verifier_bytes)
    api.logs[911] = (
        "\n".join(collect_markers + [f"{JSON_MARKER}_SUMMARY: kind=collect chunks={len(collect_markers)} status=EMITTED"])
        + "\n"
    ).encode("utf-8")
    api.logs[912] = (
        "\n".join(verify_markers + [f"{JSON_MARKER}_SUMMARY: kind=verify chunks={len(verify_markers)} status=EMITTED"])
        + "\n"
    ).encode("utf-8")

    context_report = build_trusted_task_evidence_context(
        api,
        event,
        repository=REPO,
        observer_run_id=901,
        required_source_job=job_name,
    )
    if verified_at_override is not None:
        context_report["verified_at"] = verified_at_override
    context_bytes = _json_bytes(context_report)
    context_markers = build_json_markers("context", context_bytes)
    api.logs[913] = (
        "\n".join(context_markers + [f"{JSON_MARKER}_SUMMARY: kind=context chunks={len(context_markers)} status=EMITTED"])
        + "\n"
    ).encode("utf-8")
    return api, event, context_report


class TestGateG1AssertionIntegrity(unittest.TestCase):
    """G1: Canonical assertion digest binds status, knowledge_category, version, and superseded_by."""

    def test_g1_canonical_digest_binds_all_four_epistemic_fields(self) -> None:
        store = WorldKnowledgeStore()
        try:
            base = store.record(
                subject="thermal_model",
                predicate="stability",
                object_value="bounded",
                layer="physical",
                status="inferred",
                raw_evidence="g1_digest_binding_fixture",
            )
            base_digest = base.canonical_digest()
            self.assertEqual(base_digest, WorldKnowledgeStore.assertion_content_sha256(base))
            self.assertEqual(len(base_digest), 64)

            mutations = {
                "status": replace(base, status="observed"),
                "knowledge_category": replace(base, knowledge_category="fact"),
                "version": replace(base, version=base.version + 1),
                "superseded_by": replace(base, superseded_by="WA-999999"),
            }
            seen_digests = {base_digest}
            for field_name, mutated in mutations.items():
                with self.subTest(field=field_name):
                    mutated_digest = mutated.canonical_digest()
                    self.assertNotEqual(mutated_digest, base_digest)
                    self.assertNotIn(mutated_digest, seen_digests)
                    seen_digests.add(mutated_digest)
        finally:
            store.close()

    def test_g1_independent_tamper_each_field_on_active_assertion(self) -> None:
        cases = [
            ("status", "status = 'observed'", "tampered_assertion_status"),
            ("knowledge_category", "knowledge_category = 'fact'", "tampered_assertion_category"),
            ("version", "version = 9", "tampered_assertion_version"),
            ("superseded_by", "superseded_by = 'WA-999999'", "tampered_assertion_superseded_by"),
        ]
        for field_name, sql_set, expected_tag in cases:
            with self.subTest(field=field_name):
                with tempfile.TemporaryDirectory() as tmp:
                    db = Path(tmp) / f"g1_active_{field_name}.sqlite"
                    store = WorldKnowledgeStore(db_path=db)
                    assertion = store.record(
                        subject="g1_subject",
                        predicate="g1_predicate",
                        object_value="candidate_val",
                        layer="technological",
                        status="inferred",
                        raw_evidence=f"g1_active_{field_name}",
                    )
                    self.assertTrue(store.verify_integrity()[0])
                    store.close()

                    conn = sqlite3.connect(str(db))
                    try:
                        conn.execute("DROP TRIGGER world_assertions_only_retract_update")
                        conn.execute(
                            f"UPDATE world_assertions SET {sql_set} WHERE assertion_id = ?",
                            (assertion.assertion_id,),
                        )
                        conn.commit()
                    finally:
                        conn.close()

                    reopened = WorldKnowledgeStore(db_path=db)
                    try:
                        ok, detail = reopened.verify_integrity()
                        self.assertFalse(ok)
                        self.assertIn(expected_tag, detail)
                        self.assertIn("digest_mismatch", detail)
                    finally:
                        reopened.close()

    def test_g1_independent_tamper_each_field_on_retracted_assertion(self) -> None:
        cases = [
            ("status", "status = 'observed'", "tampered_assertion_status"),
            ("knowledge_category", "knowledge_category = 'fact'", "tampered_assertion_category"),
            ("version", "version = 5", "tampered_assertion_version"),
            ("superseded_by", "superseded_by = 'WA-888888'", "tampered_assertion_superseded_by"),
            ("superseded_by_null", "superseded_by = NULL", "tampered_assertion_superseded_by"),
        ]
        for field_name, sql_set, expected_tag in cases:
            with self.subTest(field=field_name):
                with tempfile.TemporaryDirectory() as tmp:
                    db = Path(tmp) / f"g1_retracted_{field_name}.sqlite"
                    store = WorldKnowledgeStore(db_path=db)
                    v1 = store.record(
                        subject="g1_retract",
                        predicate="state",
                        object_value="old_value",
                        layer="technological",
                        status="observed",
                        raw_evidence="g1_v1",
                    )
                    v2 = store.record(
                        subject="g1_retract",
                        predicate="state",
                        object_value="new_value",
                        layer="technological",
                        status="observed",
                        supersede_active=True,
                        raw_evidence="g1_v2",
                    )
                    events = store.read_events()
                    self.assertEqual(events[-1].event_type, "assertion_superseded")
                    retracted_map = events[-1].payload["retracted_content_sha256"]
                    self.assertIn(v1.assertion_id, retracted_map)
                    self.assertNotEqual(retracted_map[v1.assertion_id], v1.canonical_digest())
                    self.assertTrue(store.verify_integrity()[0])
                    self.assertEqual(v2.version, 2)
                    store.close()

                    conn = sqlite3.connect(str(db))
                    try:
                        conn.execute("DROP TRIGGER world_assertions_only_retract_update")
                        conn.execute(
                            f"UPDATE world_assertions SET {sql_set} WHERE assertion_id = ?",
                            (v1.assertion_id,),
                        )
                        conn.commit()
                    finally:
                        conn.close()

                    reopened = WorldKnowledgeStore(db_path=db)
                    try:
                        ok, detail = reopened.verify_integrity()
                        self.assertFalse(ok)
                        self.assertIn(expected_tag, detail)
                        self.assertIn("digest_mismatch", detail)
                    finally:
                        reopened.close()

    def test_g1_backward_compatible_with_legacy_v1_database_and_v2_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "legacy_v1_world.sqlite"
            # Initialize schema using current store, then populate exact legacy v1 rows & events
            # (NO assertion_digest_version, NO retracted_content_sha256, 13-field v1 digests).
            init_store = WorldKnowledgeStore(db_path=db)
            init_store.close()

            ev_sha_1 = hashlib.sha256(b"legacy_v1_evidence_1").hexdigest()
            ev_sha_2 = hashlib.sha256(b"legacy_v1_evidence_2").hexdigest()
            t1 = "2026-12-20T10:00:00+00:00"
            t2 = "2026-12-20T11:00:00+00:00"
            digest_v1_a1 = WorldKnowledgeStore._assertion_content_sha256_v1(
                assertion_id="WA-000001",
                subject="legacy_sensor",
                predicate="mode",
                object_value="alpha",
                layer="technological",
                version=1,
                confidence=0.8,
                uncertainty=0.2,
                source="legacy_source",
                method="direct_observation",
                valid_time=t1,
                observed_time=t1,
                evidence_sha256=ev_sha_1,
            )
            digest_v1_a2 = WorldKnowledgeStore._assertion_content_sha256_v1(
                assertion_id="WA-000002",
                subject="legacy_sensor",
                predicate="mode",
                object_value="beta",
                layer="technological",
                version=2,
                confidence=0.9,
                uncertainty=0.1,
                source="legacy_source",
                method="direct_observation",
                valid_time=t2,
                observed_time=t2,
                evidence_sha256=ev_sha_2,
            )

            def _event_hash(seq: int, eid: str, etype: str, actor: str, ts: str, payload: dict, prev: str) -> str:
                mat = json.dumps(
                    {
                        "sequence_no": seq,
                        "event_id": eid,
                        "event_type": etype,
                        "actor_id": actor,
                        "occurred_at": ts,
                        "payload": payload,
                        "previous_hash": prev,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                )
                return hashlib.sha256(mat.encode("utf-8")).hexdigest()

            p1 = {
                "assertion_id": "WA-000001",
                "subject": "legacy_sensor",
                "predicate": "mode",
                "version": 1,
                "status": "observed",
                "knowledge_category": "fact",
                "evidence_sha256": ev_sha_1,
                "assertion_content_sha256": digest_v1_a1,
                "retracted_ids": [],
            }
            h1 = _event_hash(1, "WE-000001", "assertion_recorded", "LEGACY-ACTOR", t1, p1, GENESIS_HASH)
            p2 = {
                "assertion_id": "WA-000002",
                "subject": "legacy_sensor",
                "predicate": "mode",
                "version": 2,
                "status": "observed",
                "knowledge_category": "fact",
                "evidence_sha256": ev_sha_2,
                "assertion_content_sha256": digest_v1_a2,
                "retracted_ids": ["WA-000001"],
            }
            h2 = _event_hash(2, "WE-000002", "assertion_superseded", "LEGACY-ACTOR", t2, p2, h1)

            conn = sqlite3.connect(str(db))
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO world_assertions(
                            seq, assertion_id, subject, predicate, object_value, layer, status,
                            knowledge_category, version, confidence, uncertainty, source,
                            method, valid_time, observed_time, superseded_by, evidence_sha256
                        ) VALUES
                            (1, 'WA-000001', 'legacy_sensor', 'mode', 'alpha', 'technological',
                             'retracted', 'retracted', 1, 0.8, 0.2, 'legacy_source',
                             'direct_observation', ?, ?, 'WA-000002', ?),
                            (2, 'WA-000002', 'legacy_sensor', 'mode', 'beta', 'technological',
                             'observed', 'fact', 2, 0.9, 0.1, 'legacy_source',
                             'direct_observation', ?, ?, NULL, ?)
                        """,
                        (t1, t1, ev_sha_1, t2, t2, ev_sha_2),
                    )
                    conn.execute(
                        """
                        INSERT INTO world_events(
                            sequence_no, event_id, event_type, actor_id, occurred_at,
                            payload_json, previous_hash, event_hash
                        ) VALUES
                            (1, 'WE-000001', 'assertion_recorded', 'LEGACY-ACTOR', ?, ?, ?, ?),
                            (2, 'WE-000002', 'assertion_superseded', 'LEGACY-ACTOR', ?, ?, ?, ?)
                        """,
                        (
                            t1,
                            json.dumps(p1, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                            GENESIS_HASH,
                            h1,
                            t2,
                            json.dumps(p2, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                            h1,
                            h2,
                        ),
                    )
            finally:
                conn.close()

            # 1. Existing legacy v1 DB (with retracted assertion) passes verify_integrity() without rewriting history.
            legacy_store = WorldKnowledgeStore(db_path=db)
            ok_legacy, head_legacy = legacy_store.verify_integrity()
            self.assertTrue(ok_legacy, head_legacy)
            self.assertEqual(head_legacy, h2)

            # 2. Appending a new v2 supersession on top of the legacy v1 DB preserves old events bit-for-bit
            #    and passes verify_integrity() for both legacy v1 and new v2 rows.
            a3 = legacy_store.record(
                subject="legacy_sensor",
                predicate="mode",
                object_value="gamma",
                layer="technological",
                status="observed",
                supersede_active=True,
                raw_evidence="v2_continuation_evidence",
                actor_id="MODERN-ACTOR",
            )
            self.assertEqual(a3.assertion_id, "WA-000003")
            events_after = legacy_store.read_events()
            self.assertEqual(len(events_after), 3)
            self.assertEqual(events_after[0].event_hash, h1)
            self.assertEqual(events_after[1].event_hash, h2)
            self.assertEqual(events_after[2].payload["assertion_digest_version"], 2)
            self.assertIn("WA-000002", events_after[2].payload["retracted_content_sha256"])
            ok_mixed, detail_mixed = legacy_store.verify_integrity()
            self.assertTrue(ok_mixed, detail_mixed)
            legacy_store.close()

            # 3. Tampering with a legacy v1 row still fails closed.
            conn = sqlite3.connect(str(db))
            try:
                conn.execute("DROP TRIGGER world_assertions_only_retract_update")
                conn.execute(
                    "UPDATE world_assertions SET status = 'observed' WHERE assertion_id = 'WA-000001'"
                )
                conn.commit()
            finally:
                conn.close()

            reopened = WorldKnowledgeStore(db_path=db)
            try:
                ok_tamper, detail_tamper = reopened.verify_integrity()
                self.assertFalse(ok_tamper)
                self.assertIn("tampered_assertion_status", detail_tamper)
            finally:
                reopened.close()


class TestGateG2AuthoritativeSQLAuthority(unittest.TestCase):
    """G2: Full UPKBSQLBridge conformance against the authoritative 0001-0006 migrated DB."""

    def test_g2_full_bridge_lifecycle_on_authoritative_migrated_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            upkb_db = root / "upkb_authoritative.sqlite"
            world_db_a = root / "world_a.sqlite"
            world_db_b = root / "world_b.sqlite"

            # 1. Create fresh DB via authoritative migration runner (0001-0006) & verify idempotency.
            applied = _migrate_fresh_upkb_db(upkb_db)
            self.assertEqual(applied, EXPECTED_MIGRATIONS)
            self.assertEqual(_migrate_fresh_upkb_db(upkb_db), [])

            # 2. Record initial assertions in Project A world store & export.
            store_a = WorldKnowledgeStore(db_path=world_db_a)
            a_fact = store_a.record(
                subject="scheduler",
                predicate="latency_ms",
                object_value="14.2",
                layer="technological",
                status="observed",
                source="runtime://bench/scheduler",
                raw_evidence="run1=14.2ms",
                actor_id="ANALYST-A",
            )
            a_hyp = store_a.record(
                subject="scheduler",
                predicate="root_cause",
                object_value="lock_contention",
                layer="technological",
                status="inferred",
                source="runtime://analysis/scheduler",
                raw_evidence="hyp1=lock_contention",
                actor_id="ANALYST-A",
            )
            store_a.close()

            # 3. Restart & replay from disk before export.
            replayed_a = WorldKnowledgeStore(db_path=world_db_a)
            ok_int, _ = replayed_a.verify_integrity()
            self.assertTrue(ok_int)

            bridge_a = UPKBSQLBridge(upkb_db, allowed_projects=frozenset({"PROJECT-A"}))
            first_counts = bridge_a.export_store_to_upkb(
                replayed_a, project_id="PROJECT-A", research_id="RES-A-1"
            )
            self.assertEqual(first_counts, {"claims": 2, "evidence": 2})

            # 4. Idempotent re-export produces identical counts and zero duplicates.
            second_counts = bridge_a.export_store_to_upkb(
                replayed_a, project_id="PROJECT-A", research_id="RES-A-1"
            )
            self.assertEqual(second_counts, {"claims": 2, "evidence": 2})

            rows = {r["claim_id"]: r for r in bridge_a.read_project_claims("PROJECT-A")}
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[f"PROJECT-A:{a_fact.assertion_id}"]["verification_status"], "REPORTED")
            self.assertEqual(rows[f"PROJECT-A:{a_hyp.assertion_id}"]["verification_status"], "UNVERIFIED")

            # 5. Retraction / supersession updates projected claim & evidence cleanly.
            a_fact_v2 = replayed_a.record(
                subject="scheduler",
                predicate="latency_ms",
                object_value="9.8",
                layer="technological",
                status="observed",
                source="runtime://bench/scheduler",
                raw_evidence="run2=9.8ms",
                supersede_active=True,
                actor_id="ANALYST-A",
            )
            self.assertTrue(replayed_a.verify_integrity()[0])
            retract_counts = bridge_a.export_store_to_upkb(
                replayed_a, project_id="PROJECT-A", research_id="RES-A-1"
            )
            self.assertEqual(retract_counts, {"claims": 3, "evidence": 3})

            rows_after = {r["claim_id"]: r for r in bridge_a.read_project_claims("PROJECT-A")}
            self.assertEqual(rows_after[f"PROJECT-A:{a_fact.assertion_id}"]["status"], "refuted")
            self.assertTrue(rows_after[f"PROJECT-A:{a_fact.assertion_id}"]["statement"].startswith("[retracted|"))
            self.assertEqual(rows_after[f"PROJECT-A:{a_fact.assertion_id}"]["verification_status"], "REJECTED")
            self.assertEqual(rows_after[f"PROJECT-A:{a_fact_v2.assertion_id}"]["status"], "supported")
            self.assertEqual(rows_after[f"PROJECT-A:{a_fact_v2.assertion_id}"]["verification_status"], "REPORTED")

            # 6. Project isolation: PROJECT-B cannot access PROJECT-A or steal RES-A-1.
            store_b = WorldKnowledgeStore(db_path=world_db_b)
            b_fact = store_b.record(
                subject="isolation",
                predicate="owner",
                object_value="project_b",
                layer="technological",
                status="observed",
                raw_evidence="project_b_only",
                actor_id="ANALYST-B",
            )
            bridge_b = UPKBSQLBridge(upkb_db, allowed_projects=frozenset({"PROJECT-B"}))
            with self.assertRaises(PermissionError):
                bridge_b.read_project_claims("PROJECT-A")
            with self.assertRaisesRegex(PermissionError, "research_project_mismatch"):
                bridge_b.export_store_to_upkb(
                    store_b, project_id="PROJECT-B", research_id="RES-A-1"
                )
            bridge_b.export_store_to_upkb(
                store_b, project_id="PROJECT-B", research_id="RES-B-1"
            )
            b_rows = bridge_b.read_project_claims("PROJECT-B")
            self.assertEqual(len(b_rows), 1)
            self.assertEqual(b_rows[0]["claim_id"], f"PROJECT-B:{b_fact.assertion_id}")
            self.assertEqual(len(bridge_a.read_project_claims("PROJECT-A")), 3)

            # 7. Authoritative DB passes full integrity_check and foreign_key_check.
            conn = sqlite3.connect(str(upkb_db))
            try:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM sources WHERE project_id = 'PROJECT-A'"
                    ).fetchone()[0],
                    3,
                )
            finally:
                conn.close()
            replayed_a.close()
            store_b.close()

    def test_g2_transactional_rollback_on_mid_export_failure_against_migrated_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            upkb_db = root / "upkb_rollback.sqlite"
            world_db = root / "world_rollback.sqlite"
            self.assertEqual(_migrate_fresh_upkb_db(upkb_db), EXPECTED_MIGRATIONS)

            verifier_priv, verifier_pub = generate_ed25519_keypair()
            prov_priv, prov_pub = generate_ed25519_keypair()
            _register_agent(
                upkb_db,
                agent_id="VERIFIER-RB",
                agent_kind="verifier",
                trust_level="verified",
                public_key_hex=verifier_pub,
            )
            _register_agent(
                upkb_db,
                agent_id="PROVENANCE-SVC-RB",
                agent_kind="service",
                trust_level="verified",
                public_key_hex=prov_pub,
            )

            store = WorldKnowledgeStore(db_path=world_db)
            a1_receipt = build_evidence_provenance_receipt(
                project_id="PROJECT-RB",
                subject="tx",
                predicate="step_1",
                executor_id="EXECUTOR-1",
                critic_id="CRITIC-RB",
                author_id="AUTHOR-RB",
                evidence_payload="tx_step_1",
                issuer_agent_id="PROVENANCE-SVC-RB",
                issuer_private_key_seed_hex=prov_priv,
            )
            a1 = store.record(
                subject="tx",
                predicate="step_1",
                object_value="ok",
                layer="technological",
                status="observed",
                raw_evidence=a1_receipt,
                actor_id="EXECUTOR-1",
            )
            a2 = store.record(
                subject="tx",
                predicate="step_2",
                object_value="fails_mid_export",
                layer="technological",
                status="observed",
                raw_evidence="tx_step_2",
                actor_id="EXECUTOR-1",
            )

            bridge = UPKBSQLBridge(
                upkb_db,
                allowed_projects=frozenset({"PROJECT-RB"}),
                pinned_verifier_pubkeys={"VERIFIER-RB": verifier_pub},
                pinned_provenance_issuer_pubkeys={"PROVENANCE-SVC-RB": prov_pub},
            )

            # Case A: Assertion #1 has valid attestation, assertion #2 fails attestation_evidence_mismatch.
            att1 = VerificationAttestation.sign(
                assertion_id=a1.assertion_id,
                verifier_agent_id="VERIFIER-RB",
                verdict="VERIFIED",
                evidence_sha256=a1.evidence_sha256,
                private_key_seed_hex=verifier_priv,
            )
            att2_bad_digest = VerificationAttestation.sign(
                assertion_id=a2.assertion_id,
                verifier_agent_id="VERIFIER-RB",
                verdict="VERIFIED",
                evidence_sha256="f" * 64,
                private_key_seed_hex=verifier_priv,
            )
            with self.assertRaisesRegex(ValueError, "attestation_evidence_mismatch"):
                bridge.export_store_to_upkb(
                    store,
                    project_id="PROJECT-RB",
                    research_id="RES-RB-1",
                    attestations=(att1, att2_bad_digest),
                    provenance_receipts_by_assertion={a1.assertion_id: a1_receipt},
                )

            conn = sqlite3.connect(str(upkb_db))
            try:
                for table in ("projects", "research", "sources", "claims", "evidence"):
                    with self.subTest(failure="mid_attestation_mismatch", table=table):
                        self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            finally:
                conn.close()

            # Case B: SQLite trigger aborts only on the SECOND evidence row -> entire export rolls back.
            conn = sqlite3.connect(str(upkb_db))
            try:
                with conn:
                    conn.execute(
                        f"""
                        CREATE TRIGGER abort_second_evidence_insert
                        BEFORE INSERT ON evidence
                        WHEN NEW.evidence_id = 'EV:PROJECT-RB:{a2.assertion_id}'
                        BEGIN
                            SELECT RAISE(ABORT, 'forced_second_row_failure');
                        END;
                        """
                    )
            finally:
                conn.close()

            with self.assertRaisesRegex(sqlite3.IntegrityError, "forced_second_row_failure"):
                bridge.export_store_to_upkb(
                    store,
                    project_id="PROJECT-RB",
                    research_id="RES-RB-2",
                )

            conn = sqlite3.connect(str(upkb_db))
            try:
                for table in ("projects", "research", "sources", "claims", "evidence"):
                    with self.subTest(failure="mid_sql_trigger_abort", table=table):
                        self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                conn.close()
            store.close()


class TestGateG3VerifierTrustBoundary(unittest.TestCase):
    """G3: Positive and negative Ed25519 tests for the Critic/Verifier trust boundary."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.upkb_db = self.root / "upkb_g3.sqlite"
        self.world_db = self.root / "world_g3.sqlite"
        self.assertEqual(_migrate_fresh_upkb_db(self.upkb_db), EXPECTED_MIGRATIONS)

        self.ref_dt = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
        self.ref_iso = self.ref_dt.isoformat(timespec="seconds")
        self.observed_iso = (self.ref_dt - timedelta(minutes=10)).isoformat(timespec="seconds")

        self.prov_priv, self.prov_pub = generate_ed25519_keypair()
        _register_agent(
            self.upkb_db,
            agent_id="PROVENANCE-SVC-1",
            agent_kind="service",
            trust_level="verified",
            public_key_hex=self.prov_pub,
        )

        self.store = WorldKnowledgeStore(db_path=self.world_db)
        self.provenance_receipt = build_evidence_provenance_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            subject="g3_experiment",
            predicate="holdout_f1",
            executor_id="EXECUTOR-1",
            critic_id="CRITIC-1",
            author_id="AUTHOR-1",
            evidence_payload="g3_experiment_stdout_artifact",
            issuer_agent_id="PROVENANCE-SVC-1",
            issuer_private_key_seed_hex=self.prov_priv,
            issued_at=self.observed_iso,
            source_actor_id="SOURCE-ACTOR-1",
        )
        self.assertion = self.store.record(
            subject="g3_experiment",
            predicate="holdout_f1",
            object_value="0.93",
            layer="technological",
            status="observed",
            source="SOURCE-ACTOR-1",
            observed_time=self.observed_iso,
            raw_evidence=self.provenance_receipt,
            actor_id="RECORDING-ACTOR-1",
        )

        self.keys = {
            "VERIFIER-1": generate_ed25519_keypair(),
            "CRITIC-1": generate_ed25519_keypair(),
            "EXECUTOR-1": generate_ed25519_keypair(),
            "UNTRUSTED-V": generate_ed25519_keypair(),
            "REPORTED-V": generate_ed25519_keypair(),
            "SOURCE-ACTOR-1": generate_ed25519_keypair(),
            "RECORDING-ACTOR-1": generate_ed25519_keypair(),
            "ROGUE": generate_ed25519_keypair(),
        }

        _register_agent(
            self.upkb_db,
            agent_id="VERIFIER-1",
            agent_kind="verifier",
            trust_level="verified",
            public_key_hex=self.keys["VERIFIER-1"][1],
        )
        _register_agent(
            self.upkb_db,
            agent_id="CRITIC-1",
            agent_kind="critic",
            trust_level="verified",
            public_key_hex=self.keys["CRITIC-1"][1],
        )
        _register_agent(
            self.upkb_db,
            agent_id="EXECUTOR-1",
            agent_kind="verifier",  # Registered as verifier to test explicit executor collision check
            trust_level="verified",
            public_key_hex=self.keys["EXECUTOR-1"][1],
        )
        _register_agent(
            self.upkb_db,
            agent_id="UNTRUSTED-V",
            agent_kind="verifier",
            trust_level="unverified",
            public_key_hex=self.keys["UNTRUSTED-V"][1],
        )
        _register_agent(
            self.upkb_db,
            agent_id="REPORTED-V",
            agent_kind="verifier",
            trust_level="reported",
            public_key_hex=self.keys["REPORTED-V"][1],
        )
        _register_agent(
            self.upkb_db,
            agent_id="SOURCE-ACTOR-1",
            agent_kind="verifier",
            trust_level="verified",
            public_key_hex=self.keys["SOURCE-ACTOR-1"][1],
        )
        _register_agent(
            self.upkb_db,
            agent_id="RECORDING-ACTOR-1",
            agent_kind="verifier",
            trust_level="verified",
            public_key_hex=self.keys["RECORDING-ACTOR-1"][1],
        )

        self.pinned = {agent_id: pub for agent_id, (_priv, pub) in self.keys.items()}
        self.pinned_issuers = {"PROVENANCE-SVC-1": self.prov_pub}
        self.bridge = UPKBSQLBridge(
            self.upkb_db,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            pinned_verifier_pubkeys=self.pinned,
            pinned_provenance_issuer_pubkeys=self.pinned_issuers,
            max_attestation_age_s=3600.0,
            max_future_skew_s=60.0,
        )

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _sign(
        self,
        agent_id: str,
        *,
        evidence_sha256: str | None = None,
        checked_at: str | None = None,
        priv_override: str | None = None,
    ) -> VerificationAttestation:
        priv = priv_override or self.keys[agent_id][0]
        return VerificationAttestation.sign(
            assertion_id=self.assertion.assertion_id,
            verifier_agent_id=agent_id,
            verdict="VERIFIED",
            evidence_sha256=evidence_sha256 or self.assertion.evidence_sha256,
            private_key_seed_hex=priv,
            checked_at=checked_at or self.ref_iso,
        )

    def test_g3_positive_preregistered_independent_fresh_ed25519_verifier(self) -> None:
        att = self._sign("VERIFIER-1")
        counts = self.bridge.export_store_to_upkb(
            self.store,
            project_id="UNIVERSAL_AI_FACTORY",
            research_id="RES-G3-OK",
            attestations=(att,),
            reference_time=self.ref_iso,
            provenance_receipts_by_assertion={
                self.assertion.assertion_id: self.provenance_receipt
            },
        )
        self.assertEqual(counts, {"claims": 1, "evidence": 1})
        rows = self.bridge.read_project_claims("UNIVERSAL_AI_FACTORY")
        self.assertEqual(rows[0]["verification_status"], "VERIFIED")

        conn = sqlite3.connect(str(self.upkb_db))
        try:
            ver_agent = conn.execute(
                "SELECT verifier_agent_id FROM evidence WHERE evidence_id = ?",
                (f"EV:UNIVERSAL_AI_FACTORY:{self.assertion.assertion_id}",),
            ).fetchone()[0]
            self.assertEqual(ver_agent, "VERIFIER-1")
        finally:
            conn.close()

    def test_g3_rejects_unregistered_wrong_role_and_wrong_trust_level(self) -> None:
        # Unregistered verifier (must also NOT auto-register in agents)
        att_unreg = self._sign("ROGUE")
        with self.assertRaisesRegex(PermissionError, "unregistered_verifier"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-UNREG",
                attestations=(att_unreg,),
                reference_time=self.ref_iso,
            )
        conn = sqlite3.connect(str(self.upkb_db))
        try:
            self.assertIsNone(
                conn.execute("SELECT 1 FROM agents WHERE agent_id = 'ROGUE'").fetchone()
            )
        finally:
            conn.close()

        # Wrong agent_kind ('critic' instead of 'verifier')
        with self.assertRaisesRegex(PermissionError, "untrusted_verifier"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-ROLE",
                attestations=(self._sign("CRITIC-1"),),
                reference_time=self.ref_iso,
            )

        # Wrong trust_level ('unverified' and 'reported')
        for agent_id in ("UNTRUSTED-V", "REPORTED-V"):
            with self.subTest(agent_id=agent_id):
                with self.assertRaisesRegex(PermissionError, "untrusted_verifier"):
                    self.bridge.export_store_to_upkb(
                        self.store,
                        project_id="UNIVERSAL_AI_FACTORY",
                        research_id="RES-G3-TRUST",
                        attestations=(self._sign(agent_id),),
                        reference_time=self.ref_iso,
                    )

    def test_g3_rejects_actor_source_executor_and_critic_identity_collisions(self) -> None:
        # 1. Recording actor collision
        with self.assertRaisesRegex(PermissionError, "self_verification_forbidden"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-COLL-ACTOR",
                attestations=(self._sign("RECORDING-ACTOR-1"),),
                reference_time=self.ref_iso,
            )

        # 2. Source identity collision
        with self.assertRaisesRegex(PermissionError, "self_verification_forbidden"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-COLL-SOURCE",
                attestations=(self._sign("SOURCE-ACTOR-1"),),
                reference_time=self.ref_iso,
            )

        # 3. Executor collision (supplied by Critic/Verifier boundary)
        with self.assertRaisesRegex(PermissionError, "self_verification_forbidden"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-COLL-EXEC",
                attestations=(self._sign("EXECUTOR-1"),),
                reference_time=self.ref_iso,
                disallowed_verifier_ids_by_assertion={
                    self.assertion.assertion_id: frozenset({"EXECUTOR-1"})
                },
            )

        # 4. Critic collision (even if same identity is registered as verifier)
        with self.assertRaisesRegex(PermissionError, "self_verification_forbidden"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-COLL-CRITIC",
                attestations=(self._sign("VERIFIER-1"),),
                reference_time=self.ref_iso,
                disallowed_verifier_ids_by_assertion={
                    self.assertion.assertion_id: frozenset({"VERIFIER-1"})
                },
            )

    def test_g3_rejects_revoked_key_altered_evidence_and_malformed_signatures(self) -> None:
        valid_att = self._sign("VERIFIER-1")

        # 1. External revocation list
        revoked_bridge = UPKBSQLBridge(
            self.upkb_db,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            pinned_verifier_pubkeys=self.pinned,
            revoked_verifier_pubkeys=frozenset({self.keys["VERIFIER-1"][1]}),
        )
        with self.assertRaisesRegex(PermissionError, "revoked_verifier_key"):
            revoked_bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-REVOKED-EXT",
                attestations=(valid_att,),
                reference_time=self.ref_iso,
            )

        # 2. Altered evidence digest (signed over wrong evidence hash -> ValueError)
        wrong_ev_att = self._sign("VERIFIER-1", evidence_sha256="a" * 64)
        with self.assertRaisesRegex(ValueError, "attestation_evidence_mismatch"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-EV-MISMATCH",
                attestations=(wrong_ev_att,),
                reference_time=self.ref_iso,
            )

        # 3. Altered evidence digest after signing -> signature verification fails closed
        tampered_ev_att = replace(valid_att, evidence_sha256="b" * 64)
        with self.assertRaisesRegex(PermissionError, "invalid_ed25519_signature"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-EV-TAMPER",
                attestations=(tampered_ev_att,),
                reference_time=self.ref_iso,
            )

        # 4. Malformed signatures: truncated, non-hex, and single-bit flipped valid signature
        flipped_first = "0" if valid_att.signature_hex[0] != "0" else "1"
        malformed_cases = {
            "truncated": replace(valid_att, signature_hex=valid_att.signature_hex[:64]),
            "non_hex": replace(valid_att, signature_hex="z" * 128),
            "bit_flipped": replace(valid_att, signature_hex=flipped_first + valid_att.signature_hex[1:]),
        }
        for label, bad_att in malformed_cases.items():
            with self.subTest(malformed=label):
                with self.assertRaisesRegex(PermissionError, "invalid_ed25519_signature"):
                    self.bridge.export_store_to_upkb(
                        self.store,
                        project_id="UNIVERSAL_AI_FACTORY",
                        research_id=f"RES-G3-SIG-{label}",
                        attestations=(bad_att,),
                        reference_time=self.ref_iso,
                    )

    def test_g3_rejects_stale_predated_future_and_invalid_timestamp_attestations(self) -> None:
        # 1. Stale attestation older than max_attestation_age_s (3600s)
        stale_ts = (self.ref_dt - timedelta(hours=2)).isoformat(timespec="seconds")
        with self.assertRaisesRegex(PermissionError, "stale_attestation"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-STALE",
                attestations=(self._sign("VERIFIER-1", checked_at=stale_ts),),
                reference_time=self.ref_iso,
            )

        # 2. Attestation within max age, but predating assertion observed_time
        predated_ts = (self.ref_dt - timedelta(minutes=20)).isoformat(timespec="seconds")
        with self.assertRaisesRegex(PermissionError, "stale_attestation_predates_assertion"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-PREDATED",
                attestations=(self._sign("VERIFIER-1", checked_at=predated_ts),),
                reference_time=self.ref_iso,
            )

        # 3. Future-dated attestation beyond max_future_skew_s (60s)
        future_ts = (self.ref_dt + timedelta(minutes=10)).isoformat(timespec="seconds")
        with self.assertRaisesRegex(PermissionError, "future_dated_attestation"):
            self.bridge.export_store_to_upkb(
                self.store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-G3-FUTURE",
                attestations=(self._sign("VERIFIER-1", checked_at=future_ts),),
                reference_time=self.ref_iso,
            )

        # 4. Naive / unparseable checked_at fails closed
        for bad_ts in ("2026-12-24T12:00:00", "not-a-timestamp"):
            with self.subTest(checked_at=bad_ts):
                with self.assertRaisesRegex(PermissionError, "invalid_attestation_timestamp"):
                    self.bridge.export_store_to_upkb(
                        self.store,
                        project_id="UNIVERSAL_AI_FACTORY",
                        research_id="RES-G3-BADTS",
                        attestations=(self._sign("VERIFIER-1", checked_at=bad_ts),),
                        reference_time=self.ref_iso,
                    )

    def test_g3_rejects_empty_naive_and_invalid_observed_time_fail_closed(self) -> None:
        # 1. WorldKnowledgeStore.record() rejects invalid observed_time upfront.
        for bad_obs in ("", "2026-12-24T12:00:00", "not-an-iso-timestamp"):
            with self.subTest(layer="record", observed_time=bad_obs):
                with self.assertRaises(ValueError):
                    self.store.record(
                        subject="bad_time",
                        predicate="obs",
                        object_value="x",
                        layer="technological",
                        status="observed",
                        observed_time=bad_obs,
                        raw_evidence="bad_obs_ev",
                    )

        # 2. Even if a pre-existing DB row contains empty/naive/invalid observed_time with a valid
        #    hash chain, UPKBSQLBridge.export_store_to_upkb() MUST fail closed (never skip check).
        for label, bad_obs in (
            ("empty", ""),
            ("naive", "2026-12-24T12:00:00"),
            ("malformed", "not-an-iso-timestamp"),
        ):
            with self.subTest(layer="bridge", case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    bad_world_db = Path(tmp) / f"bad_obs_{label}.sqlite"
                    bad_store = WorldKnowledgeStore(db_path=bad_world_db)
                    bad_store.close()

                    ev_sha = hashlib.sha256(f"bad_obs_{label}".encode("utf-8")).hexdigest()
                    content_sha = WorldKnowledgeStore._assertion_content_sha256(
                        assertion_id="WA-000001",
                        subject="legacy_bad_time",
                        predicate="metric",
                        object_value="42",
                        layer="technological",
                        status="observed",
                        knowledge_category="fact",
                        version=1,
                        confidence=0.8,
                        uncertainty=0.2,
                        source="SOURCE-ACTOR-1",
                        method="direct_observation",
                        valid_time=self.ref_iso,
                        observed_time=bad_obs,
                        superseded_by=None,
                        evidence_sha256=ev_sha,
                    )
                    payload = {
                        "assertion_id": "WA-000001",
                        "subject": "legacy_bad_time",
                        "predicate": "metric",
                        "version": 1,
                        "status": "observed",
                        "knowledge_category": "fact",
                        "evidence_sha256": ev_sha,
                        "assertion_digest_version": 2,
                        "assertion_content_sha256": content_sha,
                        "retracted_ids": [],
                        "retracted_content_sha256": {},
                    }
                    ev_hash = hashlib.sha256(
                        json.dumps(
                            {
                                "sequence_no": 1,
                                "event_id": "WE-000001",
                                "event_type": "assertion_recorded",
                                "actor_id": "RECORDING-ACTOR-1",
                                "occurred_at": self.ref_iso,
                                "payload": payload,
                                "previous_hash": GENESIS_HASH,
                            },
                            sort_keys=True,
                            separators=(",", ":"),
                            ensure_ascii=False,
                        ).encode("utf-8")
                    ).hexdigest()

                    conn = sqlite3.connect(str(bad_world_db))
                    try:
                        with conn:
                            conn.execute(
                                """
                                INSERT INTO world_assertions(
                                    seq, assertion_id, subject, predicate, object_value, layer, status,
                                    knowledge_category, version, confidence, uncertainty, source,
                                    method, valid_time, observed_time, superseded_by, evidence_sha256
                                ) VALUES (
                                    1, 'WA-000001', 'legacy_bad_time', 'metric', '42', 'technological',
                                    'observed', 'fact', 1, 0.8, 0.2, 'SOURCE-ACTOR-1',
                                    'direct_observation', ?, ?, NULL, ?
                                )
                                """,
                                (self.ref_iso, bad_obs, ev_sha),
                            )
                            conn.execute(
                                """
                                INSERT INTO world_events(
                                    sequence_no, event_id, event_type, actor_id, occurred_at,
                                    payload_json, previous_hash, event_hash
                                ) VALUES (1, 'WE-000001', 'assertion_recorded', 'RECORDING-ACTOR-1', ?, ?, ?, ?)
                                """,
                                (
                                    self.ref_iso,
                                    json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                                    GENESIS_HASH,
                                    ev_hash,
                                ),
                            )
                    finally:
                        conn.close()

                    reopened_bad = WorldKnowledgeStore(db_path=bad_world_db)
                    try:
                        self.assertTrue(reopened_bad.verify_integrity()[0])
                        att = VerificationAttestation.sign(
                            assertion_id="WA-000001",
                            verifier_agent_id="VERIFIER-1",
                            verdict="VERIFIED",
                            evidence_sha256=ev_sha,
                            private_key_seed_hex=self.keys["VERIFIER-1"][0],
                            checked_at=self.ref_iso,
                        )
                        with self.assertRaisesRegex(PermissionError, "invalid_assertion_observed_time"):
                            self.bridge.export_store_to_upkb(
                                reopened_bad,
                                project_id="UNIVERSAL_AI_FACTORY",
                                research_id=f"RES-G3-BADOBS-{label}",
                                attestations=(att,),
                                reference_time=self.ref_iso,
                            )
                    finally:
                        reopened_bad.close()

    def test_g3_enforces_ledger_verified_executor_critic_author_independence_without_caller_hint(self) -> None:
        # Register critic & author also as verified verifiers to prove independence is enforced
        # strictly from the tamper-evident world_events ledger WITHOUT caller-supplied hints.
        extra_keys = {
            "CRITIC-LEDGER": generate_ed25519_keypair(),
            "AUTHOR-LEDGER": generate_ed25519_keypair(),
        }
        for aid, (_priv, pub) in extra_keys.items():
            _register_agent(
                self.upkb_db,
                agent_id=aid,
                agent_kind="verifier",
                trust_level="verified",
                public_key_hex=pub,
            )
        all_pinned = dict(self.pinned)
        for aid, (_priv, pub) in extra_keys.items():
            all_pinned[aid] = pub
        bridge = UPKBSQLBridge(
            self.upkb_db,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            pinned_verifier_pubkeys=all_pinned,
            pinned_provenance_issuer_pubkeys=self.pinned_issuers,
            max_attestation_age_s=3600.0,
            max_future_skew_s=60.0,
        )

        with tempfile.TemporaryDirectory() as tmp:
            ledger_world = WorldKnowledgeStore(db_path=Path(tmp) / "ledger_participants.sqlite")
            try:
                ledger_receipt = build_evidence_provenance_receipt(
                    project_id="UNIVERSAL_AI_FACTORY",
                    subject="ledger_independence",
                    predicate="score",
                    executor_id="EXECUTOR-1",
                    critic_id="CRITIC-LEDGER",
                    author_id="AUTHOR-LEDGER",
                    evidence_payload="ledger_verified_participants",
                    issuer_agent_id="PROVENANCE-SVC-1",
                    issuer_private_key_seed_hex=self.prov_priv,
                    issued_at=self.observed_iso,
                    source_actor_id="SOURCE-ACTOR-1",
                )
                assertion = ledger_world.record(
                    subject="ledger_independence",
                    predicate="score",
                    object_value="0.95",
                    layer="technological",
                    status="observed",
                    source="SOURCE-ACTOR-1",
                    observed_time=self.observed_iso,
                    raw_evidence=ledger_receipt,
                    actor_id="RECORDING-ACTOR-1",
                    executor_id="EXECUTOR-1",
                    critic_id="CRITIC-LEDGER",
                    author_id="AUTHOR-LEDGER",
                )
                colliding_agents = {
                    "RECORDING-ACTOR-1": self.keys["RECORDING-ACTOR-1"][0],
                    "SOURCE-ACTOR-1": self.keys["SOURCE-ACTOR-1"][0],
                    "EXECUTOR-1": self.keys["EXECUTOR-1"][0],
                    "CRITIC-LEDGER": extra_keys["CRITIC-LEDGER"][0],
                    "AUTHOR-LEDGER": extra_keys["AUTHOR-LEDGER"][0],
                }
                for colliding_id, priv in colliding_agents.items():
                    with self.subTest(colliding_participant=colliding_id):
                        att = VerificationAttestation.sign(
                            assertion_id=assertion.assertion_id,
                            verifier_agent_id=colliding_id,
                            verdict="VERIFIED",
                            evidence_sha256=assertion.evidence_sha256,
                            private_key_seed_hex=priv,
                            checked_at=self.ref_iso,
                        )
                        # NOTE: disallowed_verifier_ids_by_assertion is intentionally NOT passed!
                        with self.assertRaisesRegex(PermissionError, "self_verification_forbidden"):
                            bridge.export_store_to_upkb(
                                ledger_world,
                                project_id="UNIVERSAL_AI_FACTORY",
                                research_id=f"RES-G3-LEDGER-{colliding_id}",
                                attestations=(att,),
                                reference_time=self.ref_iso,
                                provenance_receipts_by_assertion={assertion.assertion_id: ledger_receipt},
                            )

                # Truly independent verifier succeeds without needing caller hints.
                att_ok = VerificationAttestation.sign(
                    assertion_id=assertion.assertion_id,
                    verifier_agent_id="VERIFIER-1",
                    verdict="VERIFIED",
                    evidence_sha256=assertion.evidence_sha256,
                    private_key_seed_hex=self.keys["VERIFIER-1"][0],
                    checked_at=self.ref_iso,
                )
                counts = bridge.export_store_to_upkb(
                    ledger_world,
                    project_id="UNIVERSAL_AI_FACTORY",
                    research_id="RES-G3-LEDGER-OK",
                    attestations=(att_ok,),
                    reference_time=self.ref_iso,
                    provenance_receipts_by_assertion={assertion.assertion_id: ledger_receipt},
                )
                self.assertEqual(counts, {"claims": 1, "evidence": 1})
            finally:
                ledger_world.close()

    def test_g3_provenance_receipt_mandatory_and_blocks_omitted_record_participants(self) -> None:
        # Register hidden executor, critic, and author as verified verifiers with pinned Ed25519 keys.
        hidden_keys = {
            "HIDDEN-EXECUTOR": generate_ed25519_keypair(),
            "HIDDEN-CRITIC": generate_ed25519_keypair(),
            "HIDDEN-AUTHOR": generate_ed25519_keypair(),
        }
        for aid, (_priv, pub) in hidden_keys.items():
            _register_agent(
                self.upkb_db,
                agent_id=aid,
                agent_kind="verifier",
                trust_level="verified",
                public_key_hex=pub,
            )
        all_pinned = dict(self.pinned)
        for aid, (_priv, pub) in hidden_keys.items():
            all_pinned[aid] = pub
        bridge = UPKBSQLBridge(
            self.upkb_db,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            pinned_verifier_pubkeys=all_pinned,
            pinned_provenance_issuer_pubkeys=self.pinned_issuers,
            max_attestation_age_s=3600.0,
            max_future_skew_s=60.0,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Missing provenance receipt for VERIFIED promotion MUST fail closed.
            att_no_receipt = self._sign("VERIFIER-1")
            with self.assertRaisesRegex(PermissionError, "missing_verified_provenance_receipt"):
                bridge.export_store_to_upkb(
                    self.store,
                    project_id="UNIVERSAL_AI_FACTORY",
                    research_id="RES-G3-NO-RECEIPT",
                    attestations=(att_no_receipt,),
                    reference_time=self.ref_iso,
                )

            # 2. Tampered / mismatched provenance receipt (SHA-256 != evidence_sha256) MUST fail closed.
            tampered_receipt = build_evidence_provenance_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                subject="g3_experiment",
                predicate="holdout_f1",
                executor_id="OTHER-EXEC",
                critic_id="OTHER-CRITIC",
                author_id="OTHER-AUTHOR",
                evidence_payload="tampered_payload",
                issuer_agent_id="PROVENANCE-SVC-1",
                issuer_private_key_seed_hex=self.prov_priv,
                issued_at=self.observed_iso,
            )
            with self.assertRaisesRegex(PermissionError, "provenance_receipt_digest_mismatch"):
                bridge.export_store_to_upkb(
                    self.store,
                    project_id="UNIVERSAL_AI_FACTORY",
                    research_id="RES-G3-BAD-RECEIPT-SHA",
                    attestations=(att_no_receipt,),
                    reference_time=self.ref_iso,
                    provenance_receipts_by_assertion={self.assertion.assertion_id: tampered_receipt},
                )

            # 3. Incomplete signed provenance receipt (matching evidence_sha256, valid Ed25519 signature,
            #    but omitting required participant field) MUST fail closed.
            from scientific_center.ed25519_pure import sign_bytes as _ed_sign
            for omitted_field in ("executor_id", "critic_id", "author_id"):
                with self.subTest(omitted_field=omitted_field):
                    inc_body = {
                        "contract": "factory.evidence-provenance-receipt",
                        "contract_version": 2,
                        "project_id": "UNIVERSAL_AI_FACTORY",
                        "subject": "incomplete_prov",
                        "predicate": "val",
                        "issuer_agent_id": "PROVENANCE-SVC-1",
                        "issued_at": self.observed_iso,
                        "executor_id": "EXEC-X",
                        "critic_id": "CRITIC-X",
                        "author_id": "AUTHOR-X",
                        "evidence_payload_sha256": hashlib.sha256(b'"inc_payload"').hexdigest(),
                        "evidence_payload": "inc_payload",
                    }
                    del inc_body[omitted_field]
                    inc_sig = _ed_sign(
                        bytes.fromhex(self.prov_priv),
                        json.dumps(inc_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
                    ).hex()
                    inc_signed = dict(inc_body, signature_algorithm="Ed25519", signature_hex=inc_sig)
                    inc_raw = json.dumps(inc_signed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    inc_store = WorldKnowledgeStore(db_path=root / f"inc_{omitted_field}.sqlite")
                    try:
                        inc_a = inc_store.record(
                            subject="incomplete_prov",
                            predicate="val",
                            object_value="1",
                            layer="technological",
                            status="observed",
                            observed_time=self.observed_iso,
                            raw_evidence=inc_raw,
                        )
                        inc_att = VerificationAttestation.sign(
                            assertion_id=inc_a.assertion_id,
                            verifier_agent_id="VERIFIER-1",
                            verdict="VERIFIED",
                            evidence_sha256=inc_a.evidence_sha256,
                            private_key_seed_hex=self.keys["VERIFIER-1"][0],
                            checked_at=self.ref_iso,
                        )
                        with self.assertRaisesRegex(PermissionError, "incomplete_provenance_receipt"):
                            bridge.export_store_to_upkb(
                                inc_store,
                                project_id="UNIVERSAL_AI_FACTORY",
                                research_id=f"RES-G3-INC-{omitted_field}",
                                attestations=(inc_att,),
                                reference_time=self.ref_iso,
                                provenance_receipts_by_assertion={inc_a.assertion_id: inc_raw},
                            )
                    finally:
                        inc_store.close()

            # 4. Actual participants OMITTED from record() parameters AND omitted from
            #    disallowed_verifier_ids_by_assertion, present ONLY inside the Ed25519-signed
            #    provenance receipt: EVERY ONE of them is blocked fail-closed!
            hidden_receipt = build_evidence_provenance_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                subject="omitted_params",
                predicate="accuracy",
                executor_id="HIDDEN-EXECUTOR",
                critic_id="HIDDEN-CRITIC",
                author_id="HIDDEN-AUTHOR",
                evidence_payload="real_experiment_output",
                issuer_agent_id="PROVENANCE-SVC-1",
                issuer_private_key_seed_hex=self.prov_priv,
                issued_at=self.observed_iso,
            )
            omitted_store = WorldKnowledgeStore(db_path=root / "omitted_record_params.sqlite")
            try:
                # Intentionally DO NOT pass executor_id, critic_id, or author_id to record()!
                omitted_a = omitted_store.record(
                    subject="omitted_params",
                    predicate="accuracy",
                    object_value="0.97",
                    layer="technological",
                    status="observed",
                    source="NEUTRAL-SOURCE",
                    observed_time=self.observed_iso,
                    raw_evidence=hidden_receipt,
                    actor_id="NEUTRAL-RECORDER",
                )
                for hidden_id, (priv, _pub) in hidden_keys.items():
                    with self.subTest(omitted_from_record=hidden_id):
                        att_hidden = VerificationAttestation.sign(
                            assertion_id=omitted_a.assertion_id,
                            verifier_agent_id=hidden_id,
                            verdict="VERIFIED",
                            evidence_sha256=omitted_a.evidence_sha256,
                            private_key_seed_hex=priv,
                            checked_at=self.ref_iso,
                        )
                        with self.assertRaisesRegex(PermissionError, "self_verification_forbidden"):
                            bridge.export_store_to_upkb(
                                omitted_store,
                                project_id="UNIVERSAL_AI_FACTORY",
                                research_id=f"RES-G3-OMITTED-{hidden_id}",
                                attestations=(att_hidden,),
                                reference_time=self.ref_iso,
                                provenance_receipts_by_assertion={omitted_a.assertion_id: hidden_receipt},
                            )

                # Truly independent verifier succeeds with the same verified provenance receipt.
                att_ind = VerificationAttestation.sign(
                    assertion_id=omitted_a.assertion_id,
                    verifier_agent_id="VERIFIER-1",
                    verdict="VERIFIED",
                    evidence_sha256=omitted_a.evidence_sha256,
                    private_key_seed_hex=self.keys["VERIFIER-1"][0],
                    checked_at=self.ref_iso,
                )
                counts = bridge.export_store_to_upkb(
                    omitted_store,
                    project_id="UNIVERSAL_AI_FACTORY",
                    research_id="RES-G3-OMITTED-OK",
                    attestations=(att_ind,),
                    reference_time=self.ref_iso,
                    provenance_receipts_by_assertion={omitted_a.assertion_id: hidden_receipt},
                )
                self.assertEqual(counts, {"claims": 1, "evidence": 1})
            finally:
                omitted_store.close()

    def test_g3_forged_unsigned_untrusted_revoked_and_wrong_context_provenance_receipts_fail_closed(self) -> None:
        rogue_priv, rogue_pub = generate_ed25519_keypair()
        untrusted_priv, untrusted_pub = generate_ed25519_keypair()
        wrong_role_priv, wrong_role_pub = generate_ed25519_keypair()

        _register_agent(
            self.upkb_db,
            agent_id="UNTRUSTED-ISSUER",
            agent_kind="service",
            trust_level="unverified",
            public_key_hex=untrusted_pub,
        )
        _register_agent(
            self.upkb_db,
            agent_id="ASSISTANT-ISSUER",
            agent_kind="assistant",
            trust_level="verified",
            public_key_hex=wrong_role_pub,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def _record_and_sign_verifier(tag: str, receipt_str: str, subject: str = "ctx_subj", predicate: str = "ctx_pred"):
                ws = WorldKnowledgeStore(db_path=root / f"{tag}.sqlite")
                a = ws.record(
                    subject=subject,
                    predicate=predicate,
                    object_value="ok",
                    layer="technological",
                    status="observed",
                    source="NEUTRAL-SRC",
                    observed_time=self.observed_iso,
                    raw_evidence=receipt_str,
                    actor_id="NEUTRAL-ACTOR",
                )
                att = VerificationAttestation.sign(
                    assertion_id=a.assertion_id,
                    verifier_agent_id="VERIFIER-1",
                    verdict="VERIFIED",
                    evidence_sha256=a.evidence_sha256,
                    private_key_seed_hex=self.keys["VERIFIER-1"][0],
                    checked_at=self.ref_iso,
                )
                return ws, a, att

            # 1. Forged UNSIGNED receipt with exact matching assertion.evidence_sha256 -> MUST FAIL CLOSED
            unsigned_receipt = json.dumps(
                {
                    "contract": "factory.evidence-provenance-receipt",
                    "contract_version": 2,
                    "project_id": "UNIVERSAL_AI_FACTORY",
                    "subject": "ctx_subj",
                    "predicate": "ctx_pred",
                    "issuer_agent_id": "PROVENANCE-SVC-1",
                    "issued_at": self.observed_iso,
                    "executor_id": "FAKE-EXEC",
                    "critic_id": "FAKE-CRITIC",
                    "author_id": "FAKE-AUTHOR",
                    "evidence_payload_sha256": hashlib.sha256(b'"forged"').hexdigest(),
                    "evidence_payload": "forged",
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            ws, a, att = _record_and_sign_verifier("unsigned", unsigned_receipt)
            try:
                with self.assertRaisesRegex(PermissionError, "missing_provenance_receipt_signature"):
                    self.bridge.export_store_to_upkb(
                        ws,
                        project_id="UNIVERSAL_AI_FACTORY",
                        research_id="RES-G3-UNSIGNED",
                        attestations=(att,),
                        reference_time=self.ref_iso,
                        provenance_receipts_by_assertion={a.assertion_id: unsigned_receipt},
                    )
            finally:
                ws.close()

            # 2. Forged receipt claiming trusted issuer ID but signed with ROGUE private key (valid SHA-256)
            rogue_forged = build_evidence_provenance_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                subject="ctx_subj",
                predicate="ctx_pred",
                executor_id="FAKE-EXEC",
                critic_id="FAKE-CRITIC",
                author_id="FAKE-AUTHOR",
                evidence_payload="rogue_signed",
                issuer_agent_id="PROVENANCE-SVC-1",
                issuer_private_key_seed_hex=rogue_priv,
                issued_at=self.observed_iso,
            )
            ws, a, att = _record_and_sign_verifier("rogue_sig", rogue_forged)
            try:
                with self.assertRaisesRegex(PermissionError, "invalid_provenance_receipt_signature"):
                    self.bridge.export_store_to_upkb(
                        ws,
                        project_id="UNIVERSAL_AI_FACTORY",
                        research_id="RES-G3-ROGUE-SIG",
                        attestations=(att,),
                        reference_time=self.ref_iso,
                        provenance_receipts_by_assertion={a.assertion_id: rogue_forged},
                    )
            finally:
                ws.close()

            # 3. Unknown / unregistered provenance issuer -> MUST FAIL CLOSED
            unknown_issuer_receipt = build_evidence_provenance_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                subject="ctx_subj",
                predicate="ctx_pred",
                executor_id="EXEC-1",
                critic_id="CRITIC-1",
                author_id="AUTHOR-1",
                evidence_payload="unknown_issuer",
                issuer_agent_id="UNKNOWN-PROVENANCE-SVC",
                issuer_private_key_seed_hex=rogue_priv,
                issued_at=self.observed_iso,
            )
            ws, a, att = _record_and_sign_verifier("unknown_issuer", unknown_issuer_receipt)
            try:
                with self.assertRaisesRegex(PermissionError, "unregistered_provenance_issuer"):
                    self.bridge.export_store_to_upkb(
                        ws,
                        project_id="UNIVERSAL_AI_FACTORY",
                        research_id="RES-G3-UNREG-ISSUER",
                        attestations=(att,),
                        reference_time=self.ref_iso,
                        provenance_receipts_by_assertion={a.assertion_id: unknown_issuer_receipt},
                    )
            finally:
                ws.close()

            # 4. Untrusted issuer (trust_level='unverified') and wrong-role issuer ('assistant') -> FAIL CLOSED
            for label, issuer_id, priv, pub in (
                ("unverified_trust", "UNTRUSTED-ISSUER", untrusted_priv, untrusted_pub),
                ("wrong_role", "ASSISTANT-ISSUER", wrong_role_priv, wrong_role_pub),
            ):
                with self.subTest(issuer_case=label):
                    bad_issuer_bridge = UPKBSQLBridge(
                        self.upkb_db,
                        allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                        pinned_verifier_pubkeys=self.pinned,
                        pinned_provenance_issuer_pubkeys={issuer_id: pub},
                    )
                    bad_r = build_evidence_provenance_receipt(
                        project_id="UNIVERSAL_AI_FACTORY",
                        subject="ctx_subj",
                        predicate="ctx_pred",
                        executor_id="EXEC-1",
                        critic_id="CRITIC-1",
                        author_id="AUTHOR-1",
                        evidence_payload=label,
                        issuer_agent_id=issuer_id,
                        issuer_private_key_seed_hex=priv,
                        issued_at=self.observed_iso,
                    )
                    ws, a, att = _record_and_sign_verifier(label, bad_r)
                    try:
                        with self.assertRaisesRegex(PermissionError, "untrusted_provenance_issuer"):
                            bad_issuer_bridge.export_store_to_upkb(
                                ws,
                                project_id="UNIVERSAL_AI_FACTORY",
                                research_id=f"RES-G3-{label}",
                                attestations=(att,),
                                reference_time=self.ref_iso,
                                provenance_receipts_by_assertion={a.assertion_id: bad_r},
                            )
                    finally:
                        ws.close()

            # 5. Missing external provenance issuer trust anchor -> MUST FAIL CLOSED
            bridge_no_issuer_pin = UPKBSQLBridge(
                self.upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys=self.pinned,
            )
            with self.assertRaisesRegex(PermissionError, "missing_provenance_issuer_trust_anchor"):
                bridge_no_issuer_pin.export_store_to_upkb(
                    self.store,
                    project_id="UNIVERSAL_AI_FACTORY",
                    research_id="RES-G3-NO-ISSUER-PIN",
                    attestations=(self._sign("VERIFIER-1"),),
                    reference_time=self.ref_iso,
                    provenance_receipts_by_assertion={self.assertion.assertion_id: self.provenance_receipt},
                )

            # 6. Revoked provenance issuer key -> MUST FAIL CLOSED
            bridge_revoked_issuer = UPKBSQLBridge(
                self.upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys=self.pinned,
                pinned_provenance_issuer_pubkeys=self.pinned_issuers,
                revoked_provenance_issuer_pubkeys=frozenset({self.prov_pub}),
            )
            with self.assertRaisesRegex(PermissionError, "revoked_provenance_issuer_key"):
                bridge_revoked_issuer.export_store_to_upkb(
                    self.store,
                    project_id="UNIVERSAL_AI_FACTORY",
                    research_id="RES-G3-REVOKED-ISSUER",
                    attestations=(self._sign("VERIFIER-1"),),
                    reference_time=self.ref_iso,
                    provenance_receipts_by_assertion={self.assertion.assertion_id: self.provenance_receipt},
                )

            # 7. Context mismatch (validly Ed25519-signed receipt bound to a different project/subject/predicate)
            for label, r_proj, r_subj, r_pred in (
                ("wrong_project", "OTHER_PROJECT", "ctx_subj", "ctx_pred"),
                ("wrong_subject", "UNIVERSAL_AI_FACTORY", "other_subj", "ctx_pred"),
                ("wrong_predicate", "UNIVERSAL_AI_FACTORY", "ctx_subj", "other_pred"),
            ):
                with self.subTest(context_mismatch=label):
                    ctx_r = build_evidence_provenance_receipt(
                        project_id=r_proj,
                        subject=r_subj,
                        predicate=r_pred,
                        executor_id="EXEC-1",
                        critic_id="CRITIC-1",
                        author_id="AUTHOR-1",
                        evidence_payload=label,
                        issuer_agent_id="PROVENANCE-SVC-1",
                        issuer_private_key_seed_hex=self.prov_priv,
                        issued_at=self.observed_iso,
                    )
                    ws, a, att = _record_and_sign_verifier(label, ctx_r, subject="ctx_subj", predicate="ctx_pred")
                    try:
                        with self.assertRaisesRegex(PermissionError, "provenance_receipt_context_mismatch"):
                            self.bridge.export_store_to_upkb(
                                ws,
                                project_id="UNIVERSAL_AI_FACTORY",
                                research_id=f"RES-G3-CTX-{label}",
                                attestations=(att,),
                                reference_time=self.ref_iso,
                                provenance_receipts_by_assertion={a.assertion_id: ctx_r},
                            )
                    finally:
                        ws.close()


class TestGateG4TaskEvidenceV2Compatibility(unittest.TestCase):
    """G4: Real builder -> coordinator -> pipeline Task Evidence v2 compatibility + v1 default."""

    def test_g4_live_format_builder_to_coordinator_and_pipeline_v2_end_to_end(self) -> None:
        api, _event, context_report = _build_live_format_v2_fixture(
            workflow_name="Factory Core & Scientific Center Tests",
            job_name="core-tests",
        )
        task_ctx = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository=REPO,
            base_commit=BASE_SHA,
            tested_commit=MERGE_SHA,
            profile_id="scientific-center-mvp@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )

        # 1. Direct coordinator consumption of real builder output (with _SUMMARY lines in logs)
        trusted = consume_trusted_task_evidence_v2_context(
            api,
            repository=REPO,
            observer_run_id=901,
            task_context=task_ctx,
            required_source_job="core-tests",
            max_context_age_seconds=300.0,
        )
        self.assertEqual(trusted.source_run_id, 501)
        self.assertEqual(trusted.observer_run_id, 901)
        self.assertEqual(trusted.context_job_id, 913)
        self.assertEqual(
            trusted.verification_context.expected_independent_verification,
            context_report["trusted_context"],
        )

        # 2. Full Scientific Center pipeline opt-in v2 execution using the same live-format API
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "v2_run"
            result = run_scientific_center_mvp(
                PipelineConfig(
                    query="UPKB SQL Core migrations",
                    project_id="UNIVERSAL_AI_FACTORY",
                    upkb_root=ROOT / "UPKB",
                    output_dir=out_dir,
                    repository=REPO,
                    base_commit=BASE_SHA,
                    tested_commit=MERGE_SHA,
                    evidence_mode="v2",
                    observer_run_id=901,
                    github_actions_api=api,
                )
            )
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.evidence_contract, "factory.task-verification@2")
            self.assertEqual(result.verification_audit, "v2_verified")

    def test_g4_fail_closed_wrong_source_run_job_commit_mismatch_and_missing_context(self) -> None:
        api, _event, _ctx = _build_live_format_v2_fixture(
            workflow_name="Factory Core & Scientific Center Tests",
            job_name="core-tests",
        )
        task_ctx = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository=REPO,
            base_commit=BASE_SHA,
            tested_commit=MERGE_SHA,
            profile_id="scientific-center-mvp@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )

        # 1. Wrong required source job
        with self.assertRaisesRegex(
            TaskEvidenceV2CoordinatorError,
            "does not match the authoritative source workflow",
        ):
            consume_trusted_task_evidence_v2_context(
                api,
                repository=REPO,
                observer_run_id=901,
                task_context=task_ctx,
                required_source_job="validate",
            )

        # 2. Wrong / unallowlisted source workflow name
        api_bad_wf, _, _ = _build_live_format_v2_fixture()
        api_bad_wf.runs[501]["name"] = "Untrusted Custom Workflow"
        with self.assertRaisesRegex(
            TaskEvidenceV2CoordinatorError,
            "not in the reviewed verifier allowlist",
        ):
            consume_trusted_task_evidence_v2_context(
                api_bad_wf,
                repository=REPO,
                observer_run_id=901,
                task_context=task_ctx,
            )

        # 3. Base commit mismatch & tested commit mismatch
        for label, bad_base, bad_tested in (
            ("base_commit_mismatch", "9" * 40, MERGE_SHA),
            ("tested_commit_mismatch", BASE_SHA, "9" * 40),
        ):
            with self.subTest(case=label):
                wrong_ctx = VerificationContext(
                    project_id="UNIVERSAL_AI_FACTORY",
                    repository=REPO,
                    base_commit=bad_base,
                    tested_commit=bad_tested,
                    profile_id="scientific-center-mvp@v1",
                    required_check_ids=frozenset({"unit-tests"}),
                    allowed_evidence_hosts=frozenset({"github.com"}),
                )
                with self.assertRaises(TaskEvidenceV2CoordinatorError):
                    consume_trusted_task_evidence_v2_context(
                        api,
                        repository=REPO,
                        observer_run_id=901,
                        task_context=wrong_ctx,
                    )

        # 4. Missing context job (e.g., push observer run where context job was skipped)
        api_no_ctx, _, _ = _build_live_format_v2_fixture()
        api_no_ctx.jobs[901] = [j for j in api_no_ctx.jobs[901] if j["name"] != "context"]
        with self.assertRaisesRegex(
            TaskEvidenceV2CoordinatorError,
            "exactly one context job",
        ):
            consume_trusted_task_evidence_v2_context(
                api_no_ctx,
                repository=REPO,
                observer_run_id=901,
                task_context=task_ctx,
            )

        # 5. Missing context payload inside context job log
        api_empty_log, _, _ = _build_live_format_v2_fixture()
        api_empty_log.logs[913] = b"UAI_JSON_LOG_V1_SUMMARY: kind=context chunks=0 status=EMPTY\n"
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            consume_trusted_task_evidence_v2_context(
                api_empty_log,
                repository=REPO,
                observer_run_id=901,
                task_context=task_ctx,
            )

    def test_g4_fail_closed_stale_context_by_age_and_drifted_source(self) -> None:
        old_verified_at = "2026-12-23T00:00:00Z"
        ref_now = "2026-12-24T12:00:00Z"
        api_stale, _event, _ctx = _build_live_format_v2_fixture(
            verified_at_override=old_verified_at,
        )
        task_ctx = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository=REPO,
            base_commit=BASE_SHA,
            tested_commit=MERGE_SHA,
            profile_id="scientific-center-mvp@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )

        # 1. Stale context exceeding max_context_age_seconds fails closed
        with self.assertRaisesRegex(TaskEvidenceV2CoordinatorError, "stale"):
            consume_trusted_task_evidence_v2_context(
                api_stale,
                repository=REPO,
                observer_run_id=901,
                task_context=task_ctx,
                max_context_age_seconds=3600.0,
                reference_time=ref_now,
            )

        # 2. Stale context fails closed through append_verified_task_evidence_v2 before touching ledger
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "task.jsonl"
            snap = append_event(
                ledger, task_id="TASK-G4", actor="coord", event_type="task.created",
                payload={}, expected_head=GENESIS_HASH, event_id="e1", timestamp=ref_now,
            )
            snap = append_event(
                ledger, task_id="TASK-G4", actor="coord", event_type="task.claimed",
                payload={}, expected_head=snap.head_hash, event_id="e2", timestamp=ref_now,
            )
            snap = append_event(
                ledger, task_id="TASK-G4", actor="coord", event_type="task.started",
                payload={}, expected_head=snap.head_hash, event_id="e3", timestamp=ref_now,
            )
            with self.assertRaisesRegex(TaskEvidenceV2CoordinatorError, "stale"):
                append_verified_task_evidence_v2(
                    api_stale,
                    repository=REPO,
                    observer_run_id=901,
                    task_context=task_ctx,
                    ledger_path=ledger,
                    task_id="TASK-G4",
                    actor="coord",
                    event_type="task.verification_passed",
                    payload={"independent_verification": _ctx["independent_verification"]},
                    expected_head=snap.head_hash,
                    event_id="e4",
                    timestamp=ref_now,
                    max_context_age_seconds=3600.0,
                    reference_time=ref_now,
                )
            self.assertEqual(read_ledger(ledger, "TASK-G4").status, "running")
            self.assertEqual(audit_verification_status(read_ledger(ledger, "TASK-G4")), "unverified")

    def test_g4_standard_pipeline_v2_enforces_freshness_fail_closed(self) -> None:
        old_verified_at = "2026-12-23T00:00:00Z"
        ref_now = "2026-12-24T12:00:00Z"
        api_stale, _event, _ctx = _build_live_format_v2_fixture(
            workflow_name="Factory Core & Scientific Center Tests",
            job_name="core-tests",
            verified_at_override=old_verified_at,
        )

        with tempfile.TemporaryDirectory() as tmp:
            # 1. PipelineConfig defaults to positive finite v2_max_context_age_seconds (24h).
            default_cfg = PipelineConfig(
                query="UPKB SQL Core migrations",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=Path(tmp) / "v2_stale_default",
                repository=REPO,
                base_commit=BASE_SHA,
                tested_commit=MERGE_SHA,
                evidence_mode="v2",
                observer_run_id=901,
                github_actions_api=api_stale,
                v2_reference_time=ref_now,
            )
            self.assertEqual(default_cfg.v2_max_context_age_seconds, 86400.0)

            # 2. Standard run_scientific_center_mvp(evidence_mode="v2") rejects stale context fail-closed
            #    (36h old exceeds default 24h limit) without writing task_ledger.jsonl.
            with self.assertRaisesRegex(TaskEvidenceV2CoordinatorError, "stale"):
                run_scientific_center_mvp(default_cfg)
            self.assertFalse((default_cfg.output_dir / "task_ledger.jsonl").exists())

            # 3. Invalid v2_max_context_age_seconds fails closed before execution.
            for bad_age in (0, -60.0, float("nan"), True):
                with self.subTest(v2_max_context_age_seconds=bad_age):
                    bad_cfg = PipelineConfig(
                        query="UPKB SQL Core migrations",
                        project_id="UNIVERSAL_AI_FACTORY",
                        upkb_root=ROOT / "UPKB",
                        output_dir=Path(tmp) / f"v2_bad_age_{bad_age}",
                        repository=REPO,
                        base_commit=BASE_SHA,
                        tested_commit=MERGE_SHA,
                        evidence_mode="v2",
                        observer_run_id=901,
                        github_actions_api=api_stale,
                        v2_max_context_age_seconds=bad_age,  # type: ignore[arg-type]
                    )
                    with self.assertRaisesRegex(ValueError, "v2_max_context_age_seconds"):
                        run_scientific_center_mvp(bad_cfg)

    def test_g4_default_pipeline_mode_remains_offline_v1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                query="UPKB SQL Core migrations",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=Path(tmp) / "default_v1_run",
            )
            self.assertEqual(cfg.evidence_mode, "v1")
            self.assertIsNone(cfg.observer_run_id)
            self.assertIsNone(cfg.github_actions_api)

            result = run_scientific_center_mvp(cfg)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.evidence_contract, "factory.task-verification@1")
            self.assertEqual(result.verification_audit, "v1_verified")


if __name__ == "__main__":
    unittest.main()
