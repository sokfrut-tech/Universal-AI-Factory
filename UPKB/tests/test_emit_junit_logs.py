"""Tests for bounded JUnit-to-GitHub-job-log transport."""
from __future__ import annotations

import base64
import gzip
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from emit_junit_logs import (  # noqa: E402
    JUnitLogEmissionError,
    build_log_markers,
    emit_reports,
)


class JUnitLogTransportTests(unittest.TestCase):
    @staticmethod
    def report(count: int = 3) -> bytes:
        cases = "".join(
            f'<testcase classname="suite.Tests" name="test_{i}"/>'
            for i in range(count)
        )
        return (
            f'<testsuite name="suite" tests="{count}" failures="0" errors="0" skipped="0">'
            f'{cases}</testsuite>'
        ).encode("utf-8")

    def test_round_trip_markers_recover_exact_report_bytes(self):
        raw = self.report(25)
        markers = build_log_markers("upkb-contract-tests.xml", raw)
        parts = {}
        expected = None
        for line in markers:
            fields = line.split("|")
            self.assertEqual(fields[0], "UAI_JUNIT_LOG_V1")
            self.assertEqual(fields[1], "upkb-contract-tests.xml")
            digest, size = fields[2], int(fields[3])
            index, total = map(int, fields[4].split("/"))
            expected = (digest, size, total)
            parts[index] = fields[5]
        self.assertEqual(len(parts), expected[2])
        encoded = "".join(parts[index] for index in range(1, expected[2] + 1))
        recovered = gzip.decompress(base64.b64decode(encoded, validate=True))
        self.assertEqual(recovered, raw)
        self.assertEqual(hashlib.sha256(recovered).hexdigest(), expected[0])
        self.assertEqual(len(recovered), expected[1])

    def test_rejects_unreviewed_report_filename(self):
        with self.assertRaises(JUnitLogEmissionError):
            build_log_markers("unexpected.txt", self.report())

    def test_rejects_dtd_and_entity_declarations(self):
        malicious = b'<!DOCTYPE testsuite [<!ENTITY x "x">]><testsuite tests="0"/>'
        with self.assertRaises(JUnitLogEmissionError):
            build_log_markers("worker-contract-tests.xml", malicious)

    def test_rejects_empty_or_oversized_report(self):
        with self.assertRaises(JUnitLogEmissionError):
            build_log_markers("worker-contract-tests.xml", b"")
        with self.assertRaises(JUnitLogEmissionError):
            build_log_markers(
                "worker-contract-tests.xml",
                b"x" * (1024 * 1024 + 1),
            )

    def test_emitter_rejects_duplicate_and_missing_paths_without_partial_output(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "worker-contract-tests.xml"
            path.write_bytes(self.report())
            with self.assertRaises(JUnitLogEmissionError):
                emit_reports([str(path), str(path)])
            with self.assertRaises(JUnitLogEmissionError):
                emit_reports([str(Path(temp) / "missing.xml")])


if __name__ == "__main__":
    unittest.main()
