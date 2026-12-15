"""Positive and adversarial tests for trusted Task Evidence v2 consumption."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "UPKB" / "tools"
sys.path.insert(0, str(TOOLS))

from build_task_evidence_v2_context import build_trusted_task_evidence_context  # noqa: E402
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

REPO = "sokfrut-tech/Universal-AI-Factory"
TASK = "TASK-123"
ACTOR = "coordinator"
TIME = "2026-12-15T21:00:00+03:00"
MERGE_SHA = "a" * 40
SOURCE_SHA = "b" * 40
BASE_SHA = "c" * 40


def make_zip(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return output.getvalue()


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def junit_report(suite_name: str, count: int) -> bytes:
    cases = "".join(
        f'<testcase classname="{suite_name}.Tests" name="test_{index}"/>'
        for index in range(count)
    )
    xml = (
        f'<testsuites tests="{count}" failures="0" errors="0" skipped="0">'
        f'<testsuite name="{suite_name}" tests="{count}" failures="0" errors="0" skipped="0">'
        f'{cases}</testsuite></testsuites>'
    )
    return xml.encode("utf-8")


class FakeAPI:
    def __init__(self):
        self.repository = {"full_name": REPO, "default_branch": "main"}
        self.runs = {
            123: {
                "id": 123,
                "name": "UPKB validation",
                "path": ".github/workflows/upkb-validation.yml",
                "event": "pull_request",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "head_branch": "feature/task",
                "head_sha": MERGE_SHA,
                "head_commit": {"id": MERGE_SHA},
                "repository": {"full_name": REPO},
                "head_repository": {"full_name": REPO},
                "pull_requests": [{
                    "number": 7,
                    "head": {"sha": SOURCE_SHA},
                    "base": {"sha": BASE_SHA},
                }],
            },
            900: {
                "id": 900,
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
            123: [{
                "id": 301, "name": "validate", "status": "completed",
                "conclusion": "success", "runner_id": 11,
            }],
            900: [
                {"id": 901, "name": "collect", "status": "completed",
                 "conclusion": "success", "runner_id": 22},
                {"id": 902, "name": "verify", "status": "completed",
                 "conclusion": "success", "runner_id": 33},
                {"id": 903, "name": "context", "status": "completed",
                 "conclusion": "success", "runner_id": 44},
            ],
        }
        self.source_artifacts = []
        self.artifacts = []
        self.downloads = {}

    def get_repository(self):
        return dict(self.repository)

    def get_run(self, run_id):
        return dict(self.runs[run_id])

    def get_jobs(self, run_id):
        return [dict(item) for item in self.jobs[run_id]]

    def get_artifacts(self, run_id):
        return list(self.source_artifacts if run_id == 123 else self.artifacts)

    def download_artifact(self, artifact_id):
        return self.downloads[artifact_id]


def make_event() -> dict:
    return {
        "repository": {"full_name": REPO, "default_branch": "main"},
        "workflow_run": {
            "id": 123,
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "head_branch": "feature/task",
            "head_sha": MERGE_SHA,
            "head_repository": {"full_name": REPO},
            "pull_requests": [{
                "number": 7,
                "head": {"sha": SOURCE_SHA},
                "base": {"sha": BASE_SHA},
            }],
        },
    }


def make_collector_report() -> dict:
    return {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "collection_status": "COLLECTED",
        "verification_class": "PLATFORM_METADATA_ONLY",
        "collected_at": "2026-12-15T18:00:00Z",
        "repository": REPO,
        "run_id": 123,
        "run": {
            "id": 123, "name": "UPKB validation", "workflow_id": 77,
            "path": ".github/workflows/upkb-validation.yml",
            "event": "pull_request", "status": "completed", "conclusion": "success",
            "run_attempt": 1, "head_branch": "feature/task",
            "checked_out_commit_sha": MERGE_SHA, "source_commit_sha": SOURCE_SHA,
            "base_commit_sha": BASE_SHA, "pull_request_number": 7,
            "created_at": None, "run_started_at": None, "updated_at": None,
            "html_url": None,
        },
        "required_jobs": ["validate"],
        "jobs": [{
            "id": 301, "name": "validate", "status": "completed",
            "conclusion": "success", "started_at": None, "completed_at": None,
            "runner_id": 11, "runner_name": "ubuntu", "runner_group_name": "GitHub Actions",
            "check_run_url": None, "html_url": None, "steps": [],
        }],
        "artifacts": [],
        "trust_limitations": {
            "api_metadata_source": "GitHub Actions REST API over HTTPS using a read-only token",
            "runner_identity": "NOT_AUTHENTICATED_BY_THIS_CONTRACT",
            "process_independence": "NOT_PROVEN",
            "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
            "artifact_execution": "NEVER_EXECUTED; downloaded ZIP members are hashed in memory only",
            "scope": "read-only run/job/artifact metadata and optional bounded artifact hashing",
        },
    }


class TaskEvidenceV2CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.event = make_event()
        self.collector_report = make_collector_report()
        semantic_reports = {
            "upkb-contract-tests.xml": junit_report("upkb", 100),
            "worker-contract-tests.xml": junit_report("worker", 5),
        }
        semantic_zip = make_zip(semantic_reports)
        semantic_zip_sha = hashlib.sha256(semantic_zip).hexdigest()
        self.api.downloads[700] = semantic_zip
        self.api.source_artifacts = [{
            "id": 700,
            "name": "upkb-semantic-test-reports",
            "expired": False,
            "size_in_bytes": len(semantic_zip),
            "digest": "sha256:" + semantic_zip_sha,
            "workflow_run": {"id": 123},
        }]
        self.collector_report["verification_class"] = "PLATFORM_METADATA_PLUS_COLLECTOR_HASHES"
        self.collector_report["artifacts"] = [{
            "id": 700,
            "name": "upkb-semantic-test-reports",
            "expired": False,
            "size_in_bytes": len(semantic_zip),
            "created_at": "2026-12-15T18:00:00Z",
            "updated_at": "2026-12-15T18:01:00Z",
            "expires_at": "2027-01-14T18:00:00Z",
            "api_digest": "sha256:" + semantic_zip_sha,
            "digest_status": "COLLECTOR_RECOMPUTED",
            "zip_size_bytes": len(semantic_zip),
            "zip_sha256": semantic_zip_sha,
            "zip_digest_origin": "COLLECTOR_COMPUTED",
            "members": [
                {
                    "path": name,
                    "size_bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "digest_origin": "COLLECTOR_COMPUTED",
                }
                for name, payload in sorted(semantic_reports.items())
            ],
        }]
        self.collector_bytes = json_bytes(self.collector_report)
        self.verifier_report = verify_collected_evidence(
            self.api,
            self.event,
            self.collector_report,
            repository=REPO,
            observer_run_id=900,
            required_source_job="validate",
        )
        self.verifier_bytes = json_bytes(self.verifier_report)
        collector_zip = make_zip({"verifier-run-evidence.json": self.collector_bytes})
        verifier_zip = make_zip({"independent-verification-result.json": self.verifier_bytes})
        self.api.downloads.update({701: collector_zip, 702: verifier_zip})
        self.api.artifacts = [
            {
                "id": 701, "name": "verifier-evidence-123", "expired": False,
                "digest": "sha256:" + hashlib.sha256(collector_zip).hexdigest(),
                "workflow_run": {"id": 900},
            },
            {
                "id": 702, "name": "independent-verification-123", "expired": False,
                "digest": "sha256:" + hashlib.sha256(verifier_zip).hexdigest(),
                "workflow_run": {"id": 900},
            },
        ]
        self.context_report = build_trusted_task_evidence_context(
            self.api,
            self.event,
            repository=REPO,
            observer_run_id=900,
            required_source_job="validate",
        )
        self.context_bytes = json_bytes(self.context_report)
        context_zip = make_zip({
            "task-evidence-v2-trusted-context.json": self.context_bytes
        })
        self.api.downloads[703] = context_zip
        self.api.artifacts.append({
            "id": 703,
            "name": "task-evidence-v2-context-123",
            "expired": False,
            "digest": "sha256:" + hashlib.sha256(context_zip).hexdigest(),
            "workflow_run": {"id": 900},
        })
        self.task_context = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository=REPO,
            base_commit=BASE_SHA,
            tested_commit=MERGE_SHA,
            profile_id="factory-core@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )

    def consume(self, required_source_job=None):
        return consume_trusted_task_evidence_v2_context(
            self.api,
            repository=REPO,
            observer_run_id=900,
            task_context=self.task_context,
            required_source_job=required_source_job,
        )

    def v2_payload(self):
        return {
            "contract": "factory.task-verification",
            "contract_version": 2,
            "task_id": TASK,
            "project_id": "UNIVERSAL_AI_FACTORY",
            "repository": REPO,
            "base_commit": BASE_SHA,
            "tested_commit": MERGE_SHA,
            "profile_id": "factory-core@v1",
            "checks": [{
                "check_id": "unit-tests",
                "result": "passed",
                "exit_code": 0,
                "evidence": {
                    "kind": "workflow_run",
                    "uri": f"https://github.com/{REPO}/actions/runs/123",
                    "sha256": "e" * 64,
                },
            }],
            "verified_by": "independent-coordinator",
            "verified_at": TIME,
            "independent_verification": self.context_report["independent_verification"],
        }

    def seed_running_ledger(self, path: Path):
        snap = append_event(
            path, task_id=TASK, actor=ACTOR, event_type="task.created",
            payload={}, expected_head=GENESIS_HASH, event_id="event-1", timestamp=TIME,
        )
        snap = append_event(
            path, task_id=TASK, actor=ACTOR, event_type="task.claimed",
            payload={}, expected_head=snap.head_hash, event_id="event-2", timestamp=TIME,
        )
        return append_event(
            path, task_id=TASK, actor=ACTOR, event_type="task.started",
            payload={}, expected_head=snap.head_hash, event_id="event-3", timestamp=TIME,
        )

    def test_consumes_context_only_after_fresh_reconstruction(self):
        trusted = self.consume()
        self.assertEqual(trusted.source_run_id, 123)
        self.assertEqual(trusted.observer_run_id, 900)
        self.assertEqual(trusted.context_artifact_id, 703)
        self.assertEqual(
            trusted.context_artifact_sha256,
            hashlib.sha256(self.context_bytes).hexdigest(),
        )
        self.assertEqual(
            trusted.verification_context.expected_independent_verification,
            self.context_report["trusted_context"],
        )
        self.assertEqual(
            trusted.independent_verification,
            self.context_report["independent_verification"],
        )

    def test_rejects_required_job_that_does_not_match_authoritative_source_workflow(self):
        with self.assertRaisesRegex(
            TaskEvidenceV2CoordinatorError,
            "does not match the authoritative source workflow",
        ):
            self.consume(required_source_job="core-tests")

    def test_rejects_context_receipt_with_weaker_required_job(self):
        altered = dict(self.context_report)
        altered["trusted_context"] = dict(altered["trusted_context"])
        altered["trusted_context"]["required_source_job"] = "core-tests"
        raw_zip = make_zip({
            "task-evidence-v2-trusted-context.json": json_bytes(altered)
        })
        self.api.downloads[703] = raw_zip
        self.api.artifacts[-1]["digest"] = "sha256:" + hashlib.sha256(raw_zip).hexdigest()
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()


    def test_rejects_context_artifact_from_another_observer_run(self):
        self.api.artifacts[-1]["workflow_run"] = {"id": 901}
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_expired_context_artifact(self):
        self.api.artifacts[-1]["expired"] = True
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_github_artifact_zip_digest_mismatch(self):
        self.api.artifacts[-1]["digest"] = "sha256:" + ("0" * 64)
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_missing_or_ambiguous_context_artifact(self):
        self.api.artifacts = self.api.artifacts[:-1]
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()
        self.api.artifacts.append({
            "id": 704, "name": "task-evidence-v2-context-123", "expired": False,
            "workflow_run": {"id": 900},
        })
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_failed_or_wrong_observer_run(self):
        self.api.runs[900]["conclusion"] = "failure"
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()
        self.api.runs[900]["conclusion"] = "success"
        self.api.runs[900]["path"] = ".github/workflows/untrusted.yml"
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_observer_not_on_authoritative_default_branch(self):
        self.api.runs[900]["head_branch"] = "attacker-branch"
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_modified_context_report_even_after_zip_digest_refresh(self):
        altered = dict(self.context_report)
        altered["trusted_context"] = dict(altered["trusted_context"])
        altered["trusted_context"]["verifier_runner_id"] = 999
        payload = json_bytes(altered)
        raw_zip = make_zip({"task-evidence-v2-trusted-context.json": payload})
        self.api.downloads[703] = raw_zip
        self.api.artifacts[-1]["digest"] = "sha256:" + hashlib.sha256(raw_zip).hexdigest()
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_embedded_event_hash_mismatch(self):
        altered = dict(self.context_report)
        altered["source_event_payload"] = dict(altered["source_event_payload"])
        altered["source_event_payload"]["repository"] = {
            "full_name": REPO, "default_branch": "evil"
        }
        raw_zip = make_zip({
            "task-evidence-v2-trusted-context.json": json_bytes(altered)
        })
        self.api.downloads[703] = raw_zip
        self.api.artifacts[-1]["digest"] = "sha256:" + hashlib.sha256(raw_zip).hexdigest()
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            self.consume()

    def test_rejects_task_context_commit_mismatch(self):
        wrong = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository=REPO,
            base_commit=BASE_SHA,
            tested_commit="f" * 40,
            profile_id="factory-core@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            consume_trusted_task_evidence_v2_context(
                self.api, repository=REPO, observer_run_id=900, task_context=wrong
            )

    def test_rejects_task_context_repository_mismatch(self):
        wrong = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository="attacker/repo",
            base_commit=BASE_SHA,
            tested_commit=MERGE_SHA,
            profile_id="factory-core@v1",
            required_check_ids=frozenset({"unit-tests"}),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )
        with self.assertRaises(TaskEvidenceV2CoordinatorError):
            consume_trusted_task_evidence_v2_context(
                self.api, repository=REPO, observer_run_id=900, task_context=wrong
            )

    def test_appends_task_verification_through_v2_ledger_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "task.jsonl"
            snap = self.seed_running_ledger(path)
            completed = append_verified_task_evidence_v2(
                self.api,
                repository=REPO,
                observer_run_id=900,
                task_context=self.task_context,
                ledger_path=path,
                task_id=TASK,
                actor=ACTOR,
                event_type="task.verification_passed",
                payload=self.v2_payload(),
                expected_head=snap.head_hash,
                event_id="event-4",
                timestamp=TIME,
            )
            self.assertEqual(completed.status, "verified")
            self.assertEqual(audit_verification_status(completed), "verification_unproven")
            self.assertEqual(
                audit_verification_status(
                    completed,
                    self.consume().verification_context,
                ),
                "v2_verified",
            )

    def test_rejects_payload_result_that_differs_from_fresh_observer_result(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "task.jsonl"
            snap = self.seed_running_ledger(path)
            payload = self.v2_payload()
            payload["independent_verification"]["result"]["source_runner_id"] = 999
            with self.assertRaises(TaskEvidenceV2CoordinatorError):
                append_verified_task_evidence_v2(
                    self.api, repository=REPO, observer_run_id=900,
                    task_context=self.task_context, ledger_path=path, task_id=TASK,
                    actor=ACTOR, event_type="task.verification_passed", payload=payload,
                    expected_head=snap.head_hash, event_id="event-4", timestamp=TIME,
                )
            self.assertEqual(read_ledger(path, TASK).status, "running")

    def test_completes_v2_task_only_after_reloading_live_context(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "task.jsonl"
            snap = self.seed_running_ledger(path)
            snap = append_verified_task_evidence_v2(
                self.api, repository=REPO, observer_run_id=900,
                task_context=self.task_context, ledger_path=path, task_id=TASK,
                actor=ACTOR, event_type="task.verification_passed",
                payload=self.v2_payload(), expected_head=snap.head_hash,
                event_id="event-4", timestamp=TIME,
            )
            completed = append_verified_task_evidence_v2(
                self.api, repository=REPO, observer_run_id=900,
                task_context=self.task_context, ledger_path=path, task_id=TASK,
                actor=ACTOR, event_type="task.completed",
                payload={"summary": "verified by independent runner context"},
                expected_head=snap.head_hash, event_id="event-5", timestamp=TIME,
            )
            self.assertEqual(completed.status, "completed")
            self.assertEqual(audit_verification_status(completed), "verification_unproven")
            self.assertEqual(
                audit_verification_status(completed, self.consume().verification_context),
                "v2_verified",
            )


if __name__ == "__main__":
    unittest.main()
