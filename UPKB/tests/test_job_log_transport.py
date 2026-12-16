"""Tests for safe in-memory GitHub job-log ZIP and marker payload handling."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

from emit_json_logs import build_markers  # noqa: E402
from job_log_transport import (  # noqa: E402
    JobLogTransportError,
    extract_chunked_payload,
    extract_payload_from_job_log_zip,
    read_job_log_archive,
)


class JobLogTransportTests(unittest.TestCase):
    def make_zip(self, members: dict[str, bytes]) -> bytes:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, payload in members.items():
                archive.writestr(name, payload)
        return stream.getvalue()

    def test_round_trip_json_payload_from_realistic_job_log_zip(self):
        value = {"contract": "factory.test", "status": "PASS", "numbers": list(range(100))}
        raw = json.dumps(value, sort_keys=True).encode("utf-8")
        markers = build_markers("verify", raw)
        log_text = "2026-12-16T08:00:00Z normal workflow output\n" + "\n".join(markers)
        archive = self.make_zip({
            "1_Set up job.txt": b"setup ok\n",
            "2_Verify evidence.txt": log_text.encode("utf-8"),
        })
        recovered, payload_sha, archive_sha = extract_payload_from_job_log_zip(
            archive,
            marker="UAI_JSON_LOG_V1",
            key="verify",
            max_raw_bytes=2 * 1024 * 1024,
        )
        self.assertEqual(recovered, raw)
        self.assertEqual(payload_sha, hashlib.sha256(raw).hexdigest())
        self.assertEqual(archive_sha, hashlib.sha256(archive).hexdigest())

    def test_round_trip_junit_marker(self):
        raw = b'<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="A" name="test_ok"/></testsuite>'
        markers = [
            line.replace("UAI_JSON_LOG_V1|verify|", "UAI_JUNIT_LOG_V1|upkb-contract-tests.xml|")
            for line in build_markers("verify", raw)
        ]
        recovered, _ = extract_chunked_payload(
            markers,
            marker="UAI_JUNIT_LOG_V1",
            key="upkb-contract-tests.xml",
            max_raw_bytes=1024 * 1024,
        )
        self.assertEqual(recovered, raw)

    def test_rejects_duplicate_chunks_and_incomplete_payload(self):
        raw = b'{"ok":true}'
        markers = build_markers("collect", raw)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(markers + [markers[0]], marker="UAI_JSON_LOG_V1", key="collect", max_raw_bytes=1000)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(markers[:-1], marker="UAI_JSON_LOG_V1", key="collect", max_raw_bytes=1000)

    def test_rejects_marker_digest_or_key_mismatch(self):
        markers = build_markers("collect", b'{"ok":true}')
        fields = markers[0].split("|")
        fields[2] = "0" * 64
        bad = "|".join(fields)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload([bad], marker="UAI_JSON_LOG_V1", key="collect", max_raw_bytes=1000)
        with self.assertRaises(JobLogTransportError):
            extract_chunked_payload(markers, marker="UAI_JSON_LOG_V1", key="verify", max_raw_bytes=1000)

    def test_rejects_zip_traversal_symlink_and_non_text_members(self):
        with self.assertRaises(JobLogTransportError):
            read_job_log_archive(self.make_zip({"../escape.txt": b"x"}))
        with self.assertRaises(JobLogTransportError):
            read_job_log_archive(self.make_zip({"step.bin": b"x"}))
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            info = zipfile.ZipInfo("symlink.txt")
            info.external_attr = (0o120777 << 16)
            archive.writestr(info, "target")
        with self.assertRaises(JobLogTransportError):
            read_job_log_archive(output.getvalue())

    def test_rejects_invalid_utf8_and_duplicate_member_names(self):
        with self.assertRaises(JobLogTransportError):
            read_job_log_archive(self.make_zip({"step.txt": b"\xff"}))
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("step.txt", b"first")
            archive.writestr("step.txt", b"second")
        with self.assertRaises(JobLogTransportError):
            read_job_log_archive(output.getvalue())


if __name__ == "__main__":
    unittest.main()
