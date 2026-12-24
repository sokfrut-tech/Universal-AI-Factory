"""Tests for bounded GitHub Actions plain-text job-log marker transport."""
from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

from emit_json_logs import build_markers as build_json_markers  # noqa: E402
from emit_junit_logs import build_log_markers as build_junit_markers  # noqa: E402
from job_log_transport import (  # noqa: E402
    MAX_JOB_LOG_BYTES,
    JobLogTransportError,
    extract_chunked_payload,
    extract_payload_from_job_logs,
    read_job_log_text,
)


class JobLogTransportTests(unittest.TestCase):
    def test_round_trip_json_payload_from_plain_job_log(self):
        value = {"contract": "factory.test", "status": "PASS", "numbers": list(range(100))}
        raw = json.dumps(value, sort_keys=True).encode("utf-8")
        markers = build_json_markers("verify", raw)
        text = "2026-12-16T08:00:00Z normal workflow output\n" + "\n".join(markers)
        logs = text.encode("utf-8")

        recovered, payload_sha, logs_sha = extract_payload_from_job_logs(
            logs,
            marker="UAI_JSON_LOG_V1",
            key="verify",
            max_raw_bytes=2 * 1024 * 1024,
        )
        self.assertEqual(recovered, raw)
        self.assertEqual(payload_sha, hashlib.sha256(raw).hexdigest())
        self.assertEqual(logs_sha, hashlib.sha256(logs).hexdigest())

    def test_ignores_json_summary_line_before_bounded_payload(self):
        raw = json.dumps({"contract": "factory.test", "status": "PASS"}).encode("utf-8")
        markers = build_json_markers("collect", raw)
        summary = "UAI_JSON_LOG_V1_SUMMARY: kind=collect chunks=1 status=EMITTED"
        log_text = summary + "\n" + "\n".join(markers)

        recovered, digest = extract_chunked_payload(
            log_text,
            marker="UAI_JSON_LOG_V1",
            key="collect",
            max_raw_bytes=2 * 1024 * 1024,
        )
        self.assertEqual(recovered, raw)
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())

    def test_ignores_junit_summary_line_before_bounded_payload(self):
        raw = (
            b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
            b'<testcase classname="A" name="test_ok"/></testsuite>'
        )
        markers = build_junit_markers("worker-contract-tests.xml", raw)
        summary = "UAI_JUNIT_LOG_V1_SUMMARY: reports=1 chunks=1 status=EMITTED"
        log_text = summary + "\n" + "\n".join(markers)

        recovered, digest = extract_chunked_payload(
            log_text,
            marker="UAI_JUNIT_LOG_V1",
            key="worker-contract-tests.xml",
            max_raw_bytes=1024 * 1024,
        )
        self.assertEqual(recovered, raw)
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())

    def test_summary_only_log_still_rejects_missing_payload(self):
        summary = "UAI_JSON_LOG_V1_SUMMARY: kind=collect chunks=1 status=EMITTED"
        with self.assertRaisesRegex(JobLogTransportError, "required payload marker"):
            extract_chunked_payload(
                summary,
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=1024,
            )

    def test_rejects_malformed_marker_mention_without_delimiter(self):
        malformed = "workflow output: UAI_JSON_LOG_V1 collect payload"
        with self.assertRaisesRegex(JobLogTransportError, "malformed payload marker"):
            extract_chunked_payload(
                malformed,
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=1024,
            )

    def test_round_trip_junit_marker(self):
        raw = (
            b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
            b'<testcase classname="A" name="test_ok"/></testsuite>'
        )
        markers = build_junit_markers("worker-contract-tests.xml", raw)
        recovered, digest = extract_chunked_payload(
            "\n".join(markers),
            marker="UAI_JUNIT_LOG_V1",
            key="worker-contract-tests.xml",
            max_raw_bytes=1024 * 1024,
        )
        self.assertEqual(recovered, raw)
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())

    def test_extracts_one_junit_report_from_a_multi_report_job_log(self):
        report_a = b'<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="A" name="test_a"/></testsuite>'
        report_b = b'<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="B" name="test_b"/></testsuite>'
        lines = (
            build_junit_markers("upkb-contract-tests.xml", report_a)
            + build_junit_markers("worker-contract-tests.xml", report_b)
        )
        log_text = "\n".join(lines)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                log_text,
                marker="UAI_JUNIT_LOG_V1",
                key="upkb-contract-tests.xml",
                max_raw_bytes=1024 * 1024,
            )
        recovered, digest = extract_chunked_payload(
            log_text,
            marker="UAI_JUNIT_LOG_V1",
            key="upkb-contract-tests.xml",
            max_raw_bytes=1024 * 1024,
            allow_other_keys=True,
        )
        self.assertEqual(recovered, report_a)
        self.assertEqual(digest, hashlib.sha256(report_a).hexdigest())

    def test_rejects_duplicate_chunks_and_incomplete_payload(self):
        raw = b'{"ok":true}'
        markers = build_json_markers("collect", raw)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                markers + [markers[0]],
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=1000,
            )
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                markers[:-1],
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=1000,
            )

    def test_rejects_marker_digest_or_key_mismatch(self):
        markers = build_json_markers("collect", b'{"ok":true}')
        fields = markers[0].split("|")
        fields[2] = "0" * 64
        bad = "|".join(fields)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                [bad],
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=1000,
            )
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                markers,
                marker="UAI_JSON_LOG_V1",
                key="verify",
                max_raw_bytes=1000,
            )

    def test_plain_text_reader_is_bounded_and_utf8_strict(self):
        self.assertEqual(read_job_log_text(b"hello\nworld"), "hello\nworld")
        with self.assertRaises(JobLogTransportError):
            read_job_log_text(b"\xff")
        with self.assertRaises(JobLogTransportError):
            read_job_log_text(b"x" * (MAX_JOB_LOG_BYTES + 1))
        with self.assertRaises(JobLogTransportError):
            read_job_log_text(b"")

    def test_rejects_wrong_marker_metadata_and_invalid_gzip(self):
        marker = "UAI_JSON_LOG_V1|collect|" + ("a" * 64) + "|10|1/1|QUJDREVGR0g="
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                marker,
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=100,
            )
        bad_size = "UAI_JSON_LOG_V1|collect|" + ("a" * 64) + "|2|1/1|QUJDREVGR0g="
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(
                bad_size,
                marker="UAI_JSON_LOG_V1",
                key="collect",
                max_raw_bytes=100,
            )


if __name__ == "__main__":
    unittest.main()
