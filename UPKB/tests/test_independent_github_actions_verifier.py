"""Adversarial tests for the separate read-only verifier and job-log JUnit transport."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

from emit_junit_logs import build_log_markers  # noqa: E402
from verify_github_actions_evidence import (  # noqa: E402
    GitHubReadOnlyAPI,
    IndependentVerificationError,
    USER_AGENT,
    _SafeJobLogRedirectHandler,
    _safe_job_log_redirect,
    verify_collected_evidence,
)

REPO = "sokfrut-tech/Universal-AI-Factory"
MERGE_SHA = "a" * 40
SOURCE_SHA = "b" * 40
BASE_SHA = "c" * 40


class FakeAPI:
    def __init__(self):
        self.runs = {
            123: {
                "id": 123, "name": "UPKB validation", "workflow_id": 77,
                "path": ".github/workflows/upkb-validation.yml",
                "event": "pull_request", "status": "completed", "conclusion": "success",
                "run_attempt": 1, "head_branch": "feature/test", "head_sha": MERGE_SHA,
                "head_commit": {"id": MERGE_SHA}, "repository": {"full_name": REPO},
                "head_repository": {"full_name": REPO},
                "pull_requests": [{
                    "number": 9, "head": {"sha": SOURCE_SHA}, "base": {"sha": BASE_SHA},
                }],
            },
            900: {
                "id": 900, "name": "Trusted GitHub Actions Evidence Collector",
                "path": ".github/workflows/trusted-evidence-collector.yml",
                "event": "workflow_run", "status": "in_progress", "conclusion": None,
                "head_branch": "main", "repository": {"full_name": REPO},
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
                {"id": 902, "name": "verify", "status": "in_progress",
                 "conclusion": None, "runner_id": 33},
            ],
        }
        self.logs = {}

    def get_repository(self):
        return {"full_name": REPO, "default_branch": "main"}

    def get_run(self, run_id):
        return dict(self.runs[run_id])

    def get_jobs(self, run_id):
        return [dict(item) for item in self.jobs[run_id]]

    def download_job_logs(self, job_id):
        return self.logs[job_id]


def event_payload() -> dict:
    return {
        "repository": {"full_name": REPO},
        "workflow_run": {
            "id": 123, "event": "pull_request", "head_branch": "feature/test",
            "head_sha": MERGE_SHA, "head_repository": {"full_name": REPO},
            "pull_requests": [{
                "number": 9, "head": {"sha": SOURCE_SHA}, "base": {"sha": BASE_SHA},
            }],
        },
    }


def evidence_report() -> dict:
    return {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "collection_status": "COLLECTED",
        "verification_class": "PLATFORM_METADATA_ONLY",
        "collected_at": "2026-12-15T10:03:00Z",
        "repository": REPO,
        "run_id": 123,
        "run": {
            "id": 123, "name": "UPKB validation", "workflow_id": 77,
            "path": ".github/workflows/upkb-validation.yml",
            "event": "pull_request", "status": "completed", "conclusion": "success",
            "run_attempt": 1, "head_branch": "feature/test",
            "checked_out_commit_sha": MERGE_SHA, "source_commit_sha": SOURCE_SHA,
            "base_commit_sha": BASE_SHA, "pull_request_number": 9,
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
            "artifact_execution": "NO_ARTIFACTS_REQUIRED; this evidence flow reads plain-text job logs and does not download or execute Actions artifacts",
            "scope": "read-only run/job/artifact metadata; semantic JUnit summaries are rechecked from bounded source job logs",
        },
    }


class GitHubReadOnlyAPITests(unittest.TestCase):
    def test_get_repository_uses_exact_metadata_endpoint(self):
        expected_url = f"https://api.github.com/repos/{REPO}"
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.geturl.return_value = expected_url
        response.read.return_value = json.dumps({
            "full_name": REPO,
            "default_branch": "main",
        }).encode("utf-8")

        with patch(
            "verify_github_actions_evidence.urllib.request.urlopen",
            return_value=response,
        ) as urlopen:
            api = GitHubReadOnlyAPI(REPO, "test-read-only-token")
            metadata = api.get_repository()

        self.assertEqual(metadata, {"full_name": REPO, "default_branch": "main"})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, expected_url)
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 20)

    def test_repository_metadata_request_does_not_escape_configured_repository(self):
        api = GitHubReadOnlyAPI(REPO, "test-read-only-token")
        with self.assertRaisesRegex(
            IndependentVerificationError, "outside the configured repository"
        ):
            api.get_json("/repos/attacker/other-repository")

    def test_get_repository_rejects_non_object_json(self):
        expected_url = f"https://api.github.com/repos/{REPO}"
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.geturl.return_value = expected_url
        response.read.return_value = b"[]"

        with patch(
            "verify_github_actions_evidence.urllib.request.urlopen",
            return_value=response,
        ):
            api = GitHubReadOnlyAPI(REPO, "test-read-only-token")
            with self.assertRaisesRegex(
                IndependentVerificationError, "response must be an object"
            ):
                api.get_repository()


class JobLogRedirectSecurityTests(unittest.TestCase):
    def test_allows_only_reviewed_https_redirect_hosts(self):
        self.assertTrue(_safe_job_log_redirect("https://api.github.com/repos/example/repo/actions/jobs/1/logs"))
        self.assertTrue(_safe_job_log_redirect("https://productionresultssa1.blob.core.windows.net/actions/logs"))
        self.assertTrue(_safe_job_log_redirect("https://pipelines.actions.githubusercontent.com/token"))
        self.assertFalse(_safe_job_log_redirect("https://github.com/user-attachments/logs"))
        self.assertFalse(_safe_job_log_redirect("http://productionresultssa1.blob.core.windows.net/logs"))
        self.assertFalse(_safe_job_log_redirect("https://evil.example/logs"))
        self.assertFalse(_safe_job_log_redirect("https://user:pass@productionresultssa1.blob.core.windows.net/logs"))
        self.assertFalse(_safe_job_log_redirect("https://productionresultssa1.blob.core.windows.net:8443/logs"))
        self.assertFalse(_safe_job_log_redirect("https://productionresultssa1.blob.core.windows.net:not-a-port/logs"))

    def test_redirect_strips_github_bearer_token(self):
        source = urllib.request.Request(
            "https://api.github.com/repos/example/repo/actions/jobs/123/logs",
            headers={
                "Authorization": "Bearer SECRET_GITHUB_TOKEN",
                "Accept": "application/vnd.github+json",
                "User-Agent": "Factory-Test-Agent",
            },
            method="GET",
        )
        target = "https://productionresultssa1.blob.core.windows.net/actions/logs/signed"
        redirected = _SafeJobLogRedirectHandler().redirect_request(
            source, None, 302, "Found", {}, target
        )
        self.assertEqual(redirected.full_url, target)
        headers = {key.lower(): value for key, value in redirected.header_items()}
        self.assertNotIn("authorization", headers)
        self.assertEqual(headers.get("user-agent"), USER_AGENT)
        self.assertNotIn("secret_github_token", str(redirected.header_items()).lower())

    def test_redirect_rejects_untrusted_host_and_non_https_scheme(self):
        handler = _SafeJobLogRedirectHandler()
        source = urllib.request.Request("https://api.github.com/actions/jobs/123/logs")
        for target in (
            "http://productionresultssa1.blob.core.windows.net/logs",
            "https://evil.example/logs",
            "https://productionresultssa1.blob.core.windows.net:444/logs",
            "https://user@productionresultssa1.blob.core.windows.net/logs",
        ):
            with self.subTest(target=target):
                with self.assertRaises(urllib.error.URLError):
                    handler.redirect_request(source, None, 302, "Found", {}, target)


class IndependentVerifierTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.event = event_payload()
        self.report = evidence_report()
        self.install_reports()

    def log_text(self, job_id=301) -> str:
        return self.api.logs[job_id].decode("utf-8")

    def set_log_text(self, text: str, job_id=301) -> None:
        self.api.logs[job_id] = text.encode("utf-8")

    @staticmethod
    def junit_xml(suite_name, count, *, failure=False, skipped=False, dtd=False):
        cases = []
        for index in range(count):
            outcome = ""
            if failure and index == 0:
                outcome = '<failure type="AssertionError" message="test failed"/>'
            elif skipped and index == 0:
                outcome = '<skipped message="test skipped"/>'
            cases.append(
                f'<testcase classname="{suite_name}.Tests" name="test_{index}">{outcome}</testcase>'
            )
        root = (
            f'<testsuite name="{suite_name}" tests="{count}" '
            f'failures="{1 if failure else 0}" errors="0" '
            f'skipped="{1 if skipped else 0}">'
            + "".join(cases)
            + "</testsuite>"
        )
        xml = f'<testsuites tests="{count}" failures="{1 if failure else 0}" errors="0" skipped="{1 if skipped else 0}">{root}</testsuites>'
        if dtd:
            xml = '<!DOCTYPE testsuites [<!ENTITY x "x">]>' + xml
        return xml.encode("utf-8")

    @staticmethod
    def raw_marker(name: str, payload: bytes) -> list[str]:
        """Build a marker bypassing the production emitter to test malformed input."""
        digest = hashlib.sha256(payload).hexdigest()
        compressed = gzip.compress(payload, compresslevel=9, mtime=0)
        encoded = base64.b64encode(compressed).decode("ascii")
        chunks = [encoded[i:i+5000] for i in range(0, len(encoded), 5000)]
        return [
            f"UAI_JUNIT_LOG_V1|{name}|{digest}|{len(payload)}|{index}/{len(chunks)}|{chunk}"
            for index, chunk in enumerate(chunks, 1)
        ]

    def install_reports(
        self,
        *,
        required_source_job="validate",
        reports=None,
        omit=None,
        failure_report=None,
        skipped_report=None,
        dtd_report=None,
        malformed_report=None,
    ):
        if required_source_job == "validate":
            job_id = 301
            files = {
                "upkb-contract-tests.xml": self.junit_xml("upkb", 100),
                "worker-contract-tests.xml": self.junit_xml("worker", 5),
            }
        else:
            job_id = 302
            files = {
                "factory-core-tests.xml": self.junit_xml("factory_core", 50),
                "event-intelligence-e0.xml": self.junit_xml("event_intelligence", 10),
                "upkb-contract-tests.xml": self.junit_xml("upkb", 100),
            }
        if reports:
            files.update(reports)
        if omit:
            files.pop(omit, None)
        if failure_report:
            minimum = 100 if failure_report == "upkb-contract-tests.xml" else 5
            files[failure_report] = self.junit_xml("failure", minimum, failure=True)
        if skipped_report:
            minimum = 100 if skipped_report == "upkb-contract-tests.xml" else 5
            files[skipped_report] = self.junit_xml("skipped", minimum, skipped=True)
        if dtd_report:
            minimum = 100 if dtd_report == "upkb-contract-tests.xml" else 5
            files[dtd_report] = self.junit_xml("dtd", minimum, dtd=True)

        lines = []
        for name, payload in sorted(files.items()):
            lines.extend(build_log_markers(name, payload))
        self.api.logs[job_id] = (
            "\n".join("2026-12-15T10:00:00Z " + line for line in lines) + "\n"
        ).encode("utf-8")

        if required_source_job == "core-tests":
            self.api.runs[123]["name"] = "Factory Core & Scientific Center Tests"
            self.api.runs[123]["path"] = ".github/workflows/factory-core-tests.yml"
            self.api.jobs[123] = [{
                "id": job_id, "name": "core-tests", "status": "completed",
                "conclusion": "success", "runner_id": 11,
            }]
            self.report["run"]["name"] = "Factory Core & Scientific Center Tests"
            self.report["run"]["path"] = ".github/workflows/factory-core-tests.yml"
            self.report["required_jobs"] = ["core-tests"]
            self.report["jobs"] = [{
                "id": job_id, "name": "core-tests", "status": "completed",
                "conclusion": "success", "started_at": None, "completed_at": None,
                "runner_id": 11, "runner_name": "ubuntu", "runner_group_name": "GitHub Actions",
                "check_run_url": None, "html_url": None, "steps": [],
            }]
        else:
            self.report["verification_class"] = "PLATFORM_METADATA_ONLY"
            self.report["artifacts"] = []

        if malformed_report:
            self.set_log_text(
                self.log_text(job_id) + "UAI_JUNIT_LOG_V1|malformed\n",
                job_id,
            )

        return job_id

    def verify(self, **overrides):
        args = {
            "repository": REPO,
            "observer_run_id": 900,
            "required_source_job": "validate",
        }
        args.update(overrides)
        return verify_collected_evidence(self.api, self.event, self.report, **args)

    def test_passes_only_after_fresh_api_recheck_and_three_runner_ids(self):
        result = self.verify()
        self.assertEqual(result["verification_status"], "PASS")
        self.assertEqual(
            result["verification_class"],
            "PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK",
        )
        semantic = result["semantic_tests"]
        self.assertEqual(semantic["status"], "PASS")
        self.assertEqual(semantic["transport"], "GITHUB_ACTIONS_JOB_LOGS_API")
        self.assertEqual(semantic["source_job_id"], 301)
        self.assertEqual(semantic["source_job_runner_id"], 11)
        self.assertEqual(semantic["total_tests"], 105)
        self.assertEqual(semantic["failures"], 0)
        self.assertEqual(semantic["errors"], 0)
        self.assertEqual(semantic["skipped"], 0)
        self.assertEqual(
            {item["path"] for item in semantic["reports"]},
            {"upkb-contract-tests.xml", "worker-contract-tests.xml"},
        )
        self.assertTrue(result["runner_separation"]["distinct_platform_runner_ids"])
        self.assertEqual(
            [11, 22, 33],
            [
                result["runner_separation"]["source_runner_id"],
                result["runner_separation"]["collector_runner_id"],
                result["runner_separation"]["verifier_runner_id"],
            ],
        )
        schema = json.loads(
            (ROOT / "SCHEMA" / "independent_verification_result.schema.json").read_text(encoding="utf-8")
        )
        errors = list(Draft202012Validator(
            schema, format_checker=FormatChecker()
        ).iter_errors(result))
        self.assertEqual([], errors)

    def test_rejects_missing_or_incomplete_junit_log_markers(self):
        self.set_log_text("no semantic JUnit markers present\n")
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.install_reports(omit="worker-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_marker_sha_mismatch(self):
        lines = self.log_text().splitlines()
        marker_index = next(i for i, line in enumerate(lines) if "UAI_JUNIT_LOG_V1|" in line)
        prefix, marker = lines[marker_index].split("UAI_JUNIT_LOG_V1|", 1)
        fields = marker.split("|")
        fields[1] = "0" * 64
        lines[marker_index] = prefix + "UAI_JUNIT_LOG_V1|" + "|".join(fields)
        self.set_log_text("\n".join(lines) + "\n")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_junit_report_with_failure_or_skip(self):
        self.install_reports(failure_report="upkb-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.install_reports(skipped_report="upkb-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_report_below_reviewed_minimum(self):
        raw = self.junit_xml("upkb", 99)
        self.install_reports(reports={"upkb-contract-tests.xml": raw})
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_duplicate_chunks_and_incomplete_chunk_sequences(self):
        lines = self.log_text().splitlines()
        self.set_log_text("\n".join(lines + [lines[0]]) + "\n")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_unexpected_report_names(self):
        malicious = self.raw_marker("../unexpected.xml", self.junit_xml("escape", 5))
        self.set_log_text(self.log_text() + "\n".join(malicious) + "\n")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_dtd_and_entity_declarations(self):
        raw = self.junit_xml("dtd", 100, dtd=True)
        markers = self.raw_marker("upkb-contract-tests.xml", raw)
        self.set_log_text("\n".join(markers) + "\n")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_malformed_gzip_chunks(self):
        self.set_log_text(
            "UAI_JUNIT_LOG_V1|upkb-contract-tests.xml|" + ("a" * 64) +
            "|100|1/1|QUJDREVGR0g=\n"
        )
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_inconsistent_junit_root_counts(self):
        report = self.junit_xml("upkb", 100).replace(
            b'<testsuites tests="100"',
            b'<testsuites tests="99"',
            1,
        )
        self.install_reports(reports={"upkb-contract-tests.xml": report})
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rechecks_factory_core_workflow_report_set(self):
        self.install_reports(required_source_job="core-tests")
        result = self.verify(required_source_job="core-tests")
        semantic = result["semantic_tests"]
        self.assertEqual(semantic["source_job_id"], 302)
        self.assertEqual(semantic["total_tests"], 160)
        self.assertEqual(
            {item["path"] for item in semantic["reports"]},
            {
                "factory-core-tests.xml",
                "event-intelligence-e0.xml",
                "upkb-contract-tests.xml",
            },
        )


    def test_rejects_observer_workflow_path_mismatch(self):
        self.api.runs[900]["path"] = ".github/workflows/untrusted.yml"
        with self.assertRaisesRegex(
            IndependentVerificationError, "reviewed trusted workflow path"
        ):
            self.verify()

    def test_rejects_observer_run_not_from_default_branch(self):
        self.api.runs[900]["head_branch"] = "attacker-branch"
        with self.assertRaisesRegex(
            IndependentVerificationError, "authoritative default branch"
        ):
            self.verify()

    def test_rejects_unavailable_authoritative_default_branch(self):
        self.api.get_repository = lambda: {"full_name": REPO}
        with self.assertRaisesRegex(
            IndependentVerificationError, "default branch is unavailable"
        ):
            self.verify()

    def test_rejects_completed_unsuccessful_observer_run(self):
        self.api.runs[900]["status"] = "completed"
        self.api.runs[900]["conclusion"] = "failure"
        with self.assertRaisesRegex(
            IndependentVerificationError, "completed unsuccessfully"
        ):
            self.verify()

    def test_rejects_source_workflow_path_or_required_job_mismatch(self):
        self.api.runs[123]["path"] = ".github/workflows/attacker.yml"
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.api.runs[123]["path"] = ".github/workflows/upkb-validation.yml"
        with self.assertRaises(IndependentVerificationError):
            self.verify(required_source_job="core-tests")

    def test_rejects_collector_report_commit_tampering(self):
        self.report["run"]["checked_out_commit_sha"] = "d" * 40
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_collector_report_source_sha_tampering(self):
        self.report["run"]["source_commit_sha"] = "e" * 40
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_event_api_pr_source_disagreement(self):
        self.api.runs[123]["pull_requests"][0]["head"]["sha"] = "f" * 40
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_source_job_inventory_entry(self):
        self.report["jobs"] = []
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_source_job_failure(self):
        self.api.jobs[123][0]["conclusion"] = "failure"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_or_ambiguous_required_job(self):
        self.api.jobs[123][0]["name"] = "other"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_reused_runner_id_between_executor_and_collector(self):
        self.api.jobs[900][0]["runner_id"] = 11
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_reused_runner_id_between_collector_and_verifier(self):
        self.api.jobs[900][1]["runner_id"] = 22
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_platform_runner_id(self):
        self.api.jobs[123][0]["runner_id"] = None
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_unfinished_or_unsuccessful_collector_job(self):
        self.api.jobs[900][0]["conclusion"] = "failure"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_verifier_not_actively_running(self):
        self.api.jobs[900][1]["status"] = "queued"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_wrong_observer_repository_or_event(self):
        self.api.runs[900]["repository"] = {"full_name": "attacker/repo"}
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.api = FakeAPI()
        self.api.runs[900]["event"] = "push"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_non_collected_report(self):
        self.report["collection_status"] = "REJECTED"
        self.report["verification_class"] = "NONE"
        self.report["error"] = "collector failed"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_source_and_observer_run_id_alias(self):
        with self.assertRaises(IndependentVerificationError):
            self.verify(observer_run_id=123)


if __name__ == "__main__":
    unittest.main()
