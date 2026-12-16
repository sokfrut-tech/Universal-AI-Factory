"""Positive and adversarial tests for trusted Task Evidence v2 context building."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from build_task_evidence_v2_context import (  # noqa: E402
    TrustedContextBuildError,
    build_trusted_task_evidence_context,
)
from verify_github_actions_evidence import verify_collected_evidence  # noqa: E402
from emit_junit_logs import build_log_markers  # noqa: E402
from emit_json_logs import build_markers as build_json_markers  # noqa: E402

REPO = "sokfrut-tech/Universal-AI-Factory"
MERGE_SHA = "a" * 40
SOURCE_SHA = "b" * 40
BASE_SHA = "c" * 40


def make_zip(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return output.getvalue()


class FakeAPI:
    def __init__(self):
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
            ],
        }
        self.repository = {"full_name": REPO, "default_branch": "main"}
        self.source_artifacts = []
        self.artifacts = []
        self.downloads = {}
        self.logs = {}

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

    def download_job_logs(self, job_id):
        return self.logs[job_id]


def event_payload() -> dict:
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


def collector_report() -> dict:
    return {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "collection_status": "COLLECTED",
        "verification_class": "PLATFORM_METADATA_ONLY",
        "collected_at": "2026-12-15T17:00:00Z",
        "repository": REPO,
        "run_id": 123,
        "run": {
            "id": 123,
            "name": "UPKB validation",
            "workflow_id": 77,
            "path": ".github/workflows/upkb-validation.yml",
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "head_branch": "feature/task",
            "checked_out_commit_sha": MERGE_SHA,
            "source_commit_sha": SOURCE_SHA,
            "base_commit_sha": BASE_SHA,
            "pull_request_number": 7,
            "created_at": None,
            "run_started_at": None,
            "updated_at": None,
            "html_url": None,
        },
        "required_jobs": ["validate"],
        "jobs": [{
            "id": 301,
            "name": "validate",
            "status": "completed",
            "conclusion": "success",
            "started_at": None,
            "completed_at": None,
            "runner_id": 11,
            "runner_name": "ubuntu",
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
            "artifact_execution": "NO_ARTIFACTS_REQUIRED; optional artifact ZIP members are never executed and are only hashed in memory",
            "scope": "read-only run/job/artifact metadata; semantic JUnit summaries are rechecked from bounded source job logs",
        },
    }


class TrustedContextBuilderTests(unittest.TestCase):
    @staticmethod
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

    def setUp(self):
        self.api = FakeAPI()
        self.event = event_payload()
        self.collector = collector_report()
        semantic_reports = {
            "upkb-contract-tests.xml": self.junit_report("upkb", 100),
            "worker-contract-tests.xml": self.junit_report("worker", 5),
        }
        markers = []
        for name, payload in sorted(semantic_reports.items()):
            markers.extend(build_log_markers(name, payload))
        self.api.logs[301] = make_zip({
            "2_Validate and emit reports.txt": ("\n".join(markers) + "\n").encode("utf-8")
        })
        self.collector["verification_class"] = "PLATFORM_METADATA_ONLY"
        self.collector["artifacts"] = []
        self.recomputed_result = verify_collected_evidence(
            self.api,
            self.event,
            self.collector,
            repository=REPO,
            observer_run_id=900,
            required_source_job="validate",
        )
        self.collector_bytes = (
            json.dumps(self.collector, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        self.verifier_bytes = (
            json.dumps(self.recomputed_result, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        collect_markers = build_json_markers("collect", self.collector_bytes)
        verify_markers = build_json_markers("verify", self.verifier_bytes)
        self.api.logs[901] = make_zip({
            "2_Collect evidence.txt": ("\n".join(collect_markers) + "\n").encode("utf-8")
        })
        self.api.logs[902] = make_zip({
            "2_Verify evidence.txt": ("\n".join(verify_markers) + "\n").encode("utf-8")
        })

    def build(self):
        return build_trusted_task_evidence_context(
            self.api,
            self.event,
            repository=REPO,
            observer_run_id=900,
            required_source_job="validate",
        )

    def test_builds_context_from_job_logs_and_fresh_api(self):
        report = self.build()
        context = report["trusted_context"]
        self.assertEqual(report["collection_status"], "TRUSTED_CONTEXT_BUILT")
        self.assertEqual(context["source_run_id"], 123)
        self.assertEqual(context["observer_run_id"], 900)
        self.assertEqual(context["source_job_id"], 301)
        self.assertEqual(context["collector_job_id"], 901)
        self.assertEqual(context["verifier_job_id"], 902)
        self.assertEqual(
            [context["source_runner_id"], context["collector_runner_id"], context["verifier_runner_id"]],
            [11, 22, 33],
        )
        self.assertEqual(context["report_sha256"], hashlib.sha256(self.verifier_bytes).hexdigest())
        self.assertEqual(context["report_uri"], f"https://github.com/{REPO}/actions/runs/900/job/902")
        self.assertEqual(report["collector_job_log"]["transport"], "GITHUB_ACTIONS_JOB_LOGS_API")
        self.assertEqual(report["verifier_job_log"]["transport"], "GITHUB_ACTIONS_JOB_LOGS_API")
        self.assertEqual(report["independent_verification"]["result"], self.recomputed_result)

    def test_rejects_missing_collector_job_log_receipt(self):
        self.api.logs[901] = make_zip({"step.txt": b"no collector receipt"})
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_duplicate_collector_job_identity(self):
        self.api.jobs[900].append(dict(self.api.jobs[900][0], id=904))
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_modified_verifier_result_against_fresh_api(self):
        altered = dict(self.recomputed_result)
        altered["source_commit_sha"] = "d" * 40
        raw = (json.dumps(altered, sort_keys=True, indent=2) + "\n").encode("utf-8")
        markers = build_json_markers("verify", raw)
        self.api.logs[902] = make_zip({
            "2_Verify evidence.txt": ("\n".join(markers) + "\n").encode("utf-8")
        })
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_runner_id_reuse_from_live_api(self):
        self.api.jobs[900][1]["runner_id"] = 22
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_missing_runner_id_from_live_api(self):
        self.api.jobs[123][0]["runner_id"] = None
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_source_run_event_sha_mismatch(self):
        self.event["workflow_run"]["head_sha"] = "f" * 40
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_event_default_branch_when_it_differs_from_github_repository_api(self):
        self.event["repository"]["default_branch"] = "untrusted-branch"
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_observer_with_another_workflow_path(self):
        self.api.runs[900]["path"] = ".github/workflows/untrusted.yml"
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_observer_not_on_default_branch(self):
        self.api.runs[900]["head_branch"] = "untrusted-branch"
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_zip_traversal_in_job_log(self):
        self.api.logs[902] = make_zip({
            "../outside.txt": b"no",
            "2_Verify evidence.txt": b"ordinary log",
        })
        with self.assertRaises(TrustedContextBuildError):
            self.build()

    def test_rejects_missing_verifier_json_marker(self):
        self.api.logs[902] = make_zip({"2_Verify evidence.txt": b"ordinary log only"})
        with self.assertRaises(TrustedContextBuildError):
            self.build()


if __name__ == "__main__":
    unittest.main()
